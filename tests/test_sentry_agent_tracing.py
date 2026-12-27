import asyncio
import json
from typing import Any, Dict, List

import httpx
import pytest
import sentry_sdk
from sentry_sdk.transport import Transport

from backend.coordinator import SentinelCoordinator
from backend.core.bus import EventBus
from backend.core.concierge_bot import SentinelConciergeBot
from backend.core.mcp_server import handle_mcp_jsonrpc


class CaptureSpanTransport(Transport):
    """In-memory Sentry transport capturing v2 span envelopes emitted by sentry-sdk 3.x."""

    def __init__(self) -> None:
        self.spans: List[Dict[str, Any]] = []
        self.events: List[Dict[str, Any]] = []

    def capture_envelope(self, envelope) -> None:
        for item in envelope:
            item_type = item.headers.get("type")
            payload = item.payload.json
            if item_type == "span" and isinstance(payload, dict):
                self.spans.extend(payload.get("items", []))
            elif item_type in ("event", "error") and isinstance(payload, dict):
                self.events.append(payload)


def _attr(span: Dict[str, Any], key: str) -> Any:
    entry = (span.get("attributes") or {}).get(key)
    if isinstance(entry, dict) and "value" in entry:
        return entry["value"]
    return entry


@pytest.fixture
def captured_sentry():
    transport = CaptureSpanTransport()
    client = sentry_sdk.Client(
        dsn="https://123456@o0.ingest.sentry.io/0",
        transport=transport,
        traces_sample_rate=1.0,
        environment="test-sentry-lab",
        data_collection={
            "gen_ai": {"inputs": True, "outputs": True},
            "mcp": {"inputs": True, "outputs": True},
        },
    )
    with sentry_sdk.new_scope() as scope:
        scope.set_client(client)
        yield transport, client


def test_coordinator_search_emits_multi_agent_waterfall(captured_sentry):
    transport, client = captured_sentry
    coord = SentinelCoordinator(EventBus())

    state = asyncio.run(
        coord.execute_search(
            query="Sony WH-1000XM5",
            country="US",
            currency="USD",
            session_id="conv-swarm-001",
        )
    )
    client.flush()

    assert state.is_complete
    assert len(state.final_options) >= 1

    agent_names = [_attr(s, "gen_ai.agent.name") for s in transport.spans if _attr(s, "sentry.op") == "gen_ai.invoke_agent"]
    assert "SentinelCoordinator" in agent_names
    assert "Tier1ScoutSwarm" in agent_names
    assert "Tier2ProcessingSwarm" in agent_names
    assert "PricePredictorAgent" in agent_names
    assert "Tier3StrategyCompiler" in agent_names

    tool_names = [_attr(s, "gen_ai.tool.name") for s in transport.spans if _attr(s, "sentry.op") == "gen_ai.execute_tool"]
    assert "finalize_consumer_proof" in tool_names

    root_spans = [s for s in transport.spans if s.get("name") == "invoke_agent SentinelCoordinator"]
    assert root_spans
    root_span_id = root_spans[0]["span_id"]
    assert _attr(root_spans[0], "gen_ai.conversation.id") == "conv-swarm-001"
    assert _attr(root_spans[0], "gen_ai.operation.name") == "invoke_agent"

    # Concurrent sibling agents must parent to SentinelCoordinator, not cross-nest inside Tier1ScoutSwarm
    community_spans = [s for s in transport.spans if s.get("name") == "invoke_agent CommunityHivemindAgent"]
    assert community_spans
    assert community_spans[0].get("parent_span_id") == root_span_id

    scout_spans = [s for s in transport.spans if s.get("name") == "invoke_agent Tier1ScoutSwarm"]
    assert scout_spans
    assert scout_spans[0].get("parent_span_id") == root_span_id
    assert _attr(scout_spans[0], "sentinel.circuit_breaker_tripped") is False


def test_concierge_bot_traces_conversations_tokens_and_http_errors(captured_sentry, monkeypatch):
    transport, client = captured_sentry

    # Turn 1: deterministic knowledge-base tool path
    res1 = SentinelConciergeBot.answer_query(
        query="How does open box OTP work?",
        session_id="conv-chat-42",
    )
    assert res1.intent == "OPEN_BOX_VERIFICATION"

    # Turn 2: Gemini 404 -> OpenAI 200 fallback path (exposes broken/deprecated model call + token usage)
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai-key")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)

    def fake_post(self, url, *args, **kwargs):
        req = httpx.Request("POST", url)
        if "generativelanguage.googleapis.com" in str(url):
            return httpx.Response(404, json={"error": {"message": "gemini-1.5-flash not found"}}, request=req)
        return httpx.Response(
            200,
            json={
                "model": "gpt-4o-mini-2024-07-18",
                "choices": [{"message": {"content": "Sony WH-1000XM5 is the top ANC pick around $348 with verified warranty."}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 112, "completion_tokens": 24, "total_tokens": 136},
            },
            request=req,
        )

    monkeypatch.setattr(httpx.Client, "post", fake_post)
    res2 = SentinelConciergeBot.answer_query(
        query="Which ANC headphones should I buy under 30000?",
        active_product="Sony WH-1000XM5",
        session_id="conv-chat-42",
    )
    client.flush()

    assert res2.intent == "LIVE_AI_GENERATION"

    tool_spans = [s for s in transport.spans if _attr(s, "gen_ai.tool.name") == "concierge_knowledge_base"]
    assert len(tool_spans) == 1

    chat_spans = [s for s in transport.spans if _attr(s, "sentry.op") == "gen_ai.chat"]
    assert len(chat_spans) == 2

    gemini_span = next(s for s in chat_spans if _attr(s, "gen_ai.provider.name") == "google_genai")
    assert gemini_span["status"] == "error"
    assert _attr(gemini_span, "http.response.status_code") == 404

    openai_span = next(s for s in chat_spans if _attr(s, "gen_ai.provider.name") == "openai")
    assert openai_span["status"] == "ok"
    assert _attr(openai_span, "gen_ai.usage.input_tokens") == 112
    assert _attr(openai_span, "gen_ai.usage.output_tokens") == 24
    assert _attr(openai_span, "gen_ai.usage.total_tokens") == 136
    assert _attr(openai_span, "gen_ai.conversation.id") == "conv-chat-42"


def test_mcp_server_tools_call_emits_mcp_and_tool_spans(captured_sentry):
    transport, client = captured_sentry
    resp = asyncio.run(
        handle_mcp_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": 9,
                "method": "tools/call",
                "params": {"name": "audit_consumer_proof", "arguments": {"query": "MacBook Pro"}},
            }
        )
    )
    client.flush()

    assert resp["result"]["isError"] is False
    mcp_spans = [s for s in transport.spans if _attr(s, "sentry.op") == "mcp.server"]
    tool_spans = [s for s in transport.spans if _attr(s, "sentry.op") == "gen_ai.execute_tool" and _attr(s, "gen_ai.tool.name") == "audit_consumer_proof"]
    assert len(mcp_spans) == 1
    assert len(tool_spans) == 1
    assert _attr(mcp_spans[0], "mcp.tool.name") == "audit_consumer_proof"
    assert _attr(mcp_spans[0], "mcp.tool.result.is_error") is False


def test_reasoning_token_exhaustion_is_flagged_on_chat_span(captured_sentry, monkeypatch):
    transport, client = captured_sentry

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "test-groq-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-20b")

    def fake_post(self, url, *args, **kwargs):
        req = httpx.Request("POST", url)
        return httpx.Response(
            200,
            json={
                "model": "openai/gpt-oss-20b",
                "choices": [{"message": {"content": ""}, "finish_reason": "length"}],
                "usage": {
                    "prompt_tokens": 83,
                    "completion_tokens": 1200,
                    "total_tokens": 1283,
                    "completion_tokens_details": {"reasoning_tokens": 1198},
                },
            },
            request=req,
        )

    monkeypatch.setattr(httpx.Client, "post", fake_post)
    res = SentinelConciergeBot.answer_query(
        query="What warranty red flags should I check when buying headphones online?",
        session_id="conv-reasoning-waste",
    )
    client.flush()

    assert res.intent == "AUDIO_RECOMMENDATION"  # Also verifies word-boundary fix ("phone" in "headphones")
    chat_spans = [s for s in transport.spans if _attr(s, "sentry.op") == "gen_ai.chat"]
    assert len(chat_spans) == 1
    assert chat_spans[0]["status"] == "error"
    assert _attr(chat_spans[0], "gen_ai.usage.reasoning.output_tokens") == 1198
    assert _attr(chat_spans[0], "sentinel.wasted_reasoning_tokens") is True


def test_groq_429_rate_limit_falls_back_cleanly(captured_sentry, monkeypatch):
    transport, client = captured_sentry

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "test-groq-key")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-20b")
    monkeypatch.setenv("GROQ_FALLBACK_MODEL", "qwen/qwen3.8-27b")

    calls = []

    def fake_post(self, url, *args, **kwargs):
        model = (kwargs.get("json") or {}).get("model")
        calls.append(model)
        req = httpx.Request("POST", url)
        if model == "openai/gpt-oss-20b":
            return httpx.Response(429, json={"error": {"message": "Rate limit reached (RPM 10)"}}, request=req)
        return httpx.Response(
            200,
            json={
                "model": "qwen/qwen3.8-27b",
                "choices": [{"message": {"content": "Check official OEM warranty coverage and authorized seller invoice."}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 55, "completion_tokens": 18, "total_tokens": 73},
            },
            request=req,
        )

    monkeypatch.setattr(httpx.Client, "post", fake_post)
    res = SentinelConciergeBot.answer_query(
        query="What warranty red flags should I check when buying headphones online?",
        session_id="conv-429-fallback",
    )
    client.flush()

    assert calls == ["openai/gpt-oss-20b", "qwen/qwen3.8-27b"]
    assert res.intent == "LIVE_AI_GENERATION"
    assert "OEM warranty" in res.reply

    chat_spans = [s for s in transport.spans if _attr(s, "sentry.op") == "gen_ai.chat"]
    assert len(chat_spans) == 2
    assert chat_spans[0]["status"] == "error"
    assert _attr(chat_spans[0], "http.response.status_code") == 429
    assert chat_spans[1]["status"] == "ok"
    assert _attr(chat_spans[1], "gen_ai.request.model") == "qwen/qwen3.8-27b"
    handoff_spans = [s for s in transport.spans if _attr(s, "sentry.op") == "gen_ai.handoff"]
    assert len(handoff_spans) == 1

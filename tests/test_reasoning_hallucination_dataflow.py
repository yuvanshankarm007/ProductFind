import asyncio
import json
from typing import Any, Dict, List

import httpx
import pytest
import sentry_sdk
from sentry_sdk.transport import Transport

from backend.coordinator import SentinelCoordinator
from backend.core.agent_shield import CommerceAgentShield
from backend.core.bus import EventBus
from backend.core.concierge_bot import SentinelConciergeBot
from backend.core.reddit_consensus import RedditConsensusEngine
from backend.schemas import RiskPreferences


class CaptureSpanTransport(Transport):
    def __init__(self) -> None:
        self.spans: List[Dict[str, Any]] = []

    def capture_envelope(self, envelope) -> None:
        for item in envelope:
            if item.headers.get("type") == "span" and isinstance(item.payload.json, dict):
                self.spans.extend(item.payload.json.get("items", []))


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
        data_collection={"gen_ai": {"inputs": True, "outputs": True}},
    )
    with sentry_sdk.new_scope() as scope:
        scope.set_client(client)
        yield transport, client


def test_end_to_end_data_flow_constraints_and_zero_secret_leak(captured_sentry, monkeypatch):
    transport, client = captured_sentry
    secret_groq = "gsk_SUPER_SECRET_SHOULD_NEVER_LEAK"
    monkeypatch.setenv("GROQ_API_KEY", secret_groq)

    coord = SentinelCoordinator(EventBus())
    state = asyncio.run(
        coord.execute_search(
            query="Apple MacBook Pro 16 M1 Max 64GB no out of stock no 404s under $3500",
            country="US",
            currency="USD",
            session_id="dataflow-check-001",
        )
    )
    client.flush()

    assert state.is_complete
    assert state.prompt_constraints.get("in_stock_only") is True
    assert state.prompt_constraints.get("no_404_dead_links") is True
    assert state.prompt_constraints.get("max_budget") == 3500.0
    assert len(state.final_options) >= 1
    for opt in state.final_options:
        assert opt.listing.in_stock is True
        assert opt.listing.is_dead_link is False
        assert opt.listing.listing_url.startswith("https://")
        assert opt.converted_cash_outlay <= 3500.0 * 1.06

    # Ensure secrets never leak into Sentry span attributes or serialized state
    serialized_spans = json.dumps(transport.spans)
    serialized_state = json.dumps(state.model_dump(), default=str)
    assert secret_groq not in serialized_spans
    assert secret_groq not in serialized_state


def test_concierge_grounds_llm_with_blackboard_context(captured_sentry, monkeypatch):
    transport, client = captured_sentry
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "test-groq-key")

    captured_payloads: List[Dict[str, Any]] = []

    def fake_post(self, url, *args, **kwargs):
        captured_payloads.append(kwargs.get("json") or {})
        req = httpx.Request("POST", url)
        return httpx.Response(
            200,
            json={
                "model": "openai/gpt-oss-20b",
                "choices": [
                    {
                        "message": {
                            "content": "Amazon Direct is Rank 1 at USD 348.0 with RiskAdjustedTCO USD 322.5 and 12 months warranty."
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 90, "completion_tokens": 22, "total_tokens": 112},
            },
            request=req,
        )

    monkeypatch.setattr(httpx.Client, "post", fake_post)
    state_ctx = {
        "final_options": [
            {
                "rank": 1,
                "recommendation_tier": "OPTIMAL_VALUE",
                "display_currency": "USD",
                "converted_cash_outlay": 348.0,
                "risk_adjusted_tco": 322.5,
                "listing": {"merchant": "Amazon Direct", "product_title": "Sony WH-1000XM5"},
                "warranty": {"oem_warranty_months": 12},
            }
        ]
    }
    res = SentinelConciergeBot.answer_query(
        query="Summarize the top option's TCO and warranty.",
        active_product="Sony WH-1000XM5",
        state_context=state_ctx,
        session_id="grounded-conv-001",
    )
    client.flush()

    assert res.intent == "LIVE_AI_GENERATION"
    assert len(captured_payloads) == 1
    user_msg = captured_payloads[0]["messages"][1]["content"]
    assert "Amazon Direct" in user_msg
    assert "322.5" in user_msg
    assert "never invent URLs" in user_msg

    chat_spans = [s for s in transport.spans if _attr(s, "sentry.op") == "gen_ai.chat"]
    assert len(chat_spans) == 1
    assert _attr(chat_spans[0], "sentinel.grounded_context_present") is True


def test_anti_hallucination_guards_clamp_llm_scores_and_sanitize_urls(monkeypatch):
    # 1. AgentShield rejects phishing, search URLs, and absurd prices
    phishing_listing = {
        "merchant": "ShadyTech",
        "merchant_domain": "amazon.com",
        "listing_url": "https://phishing-deals.biz/steal-card",
        "base_price": -100.0,
    }
    CommerceAgentShield.validate_listing(phishing_listing, query="Sony WH-1000XM5", dest_country="US")
    assert "phishing-deals.biz" not in phishing_listing["listing_url"]
    assert phishing_listing["base_price"] > 0

    search_url = CommerceAgentShield.sanitize_url("https://www.amazon.com/s?k=sony", query="Sony WH-1000XM5", merchant_domain="amazon.com", dest_country="US")
    assert "/s?k=" not in search_url

    # 2. RedditConsensus clamps out-of-range LLM scores and ignores fabricated LLM URLs
    async def fake_threads(q: str):
        return ([], [], "none")

    async def fake_llm(q: str, evidence: List[str], timeout_s: float = 6.0):
        return {
            "sentiment_score": 999,
            "sentiment_label": "Overwhelmingly Positive",
            "verdict_summary": "Verified owners praise battery life.",
            "top_praises": ["Great ANC"],
            "top_complaints": ["Warm earcups"],
            "failure_modes_after_1yr": "Earpad wear",
            "bifl_certified": True,
            "citations": [{"url": "https://evil-hallucinated.example/fake"}],
        }

    monkeypatch.setattr("backend.core.reddit_consensus.fetch_live_community_threads_async", fake_threads)
    monkeypatch.setattr("backend.core.reddit_consensus._synthesize_via_llm_async", fake_llm)
    monkeypatch.setenv("GROQ_API_KEY", "test-groq-key")

    consensus = asyncio.run(RedditConsensusEngine.analyze_community_consensus_async("Sony WH-1000XM5"))
    assert 40 <= consensus.sentiment_score <= 98
    assert all("evil-hallucinated.example" not in c.url for c in consensus.citations)
    assert all(c.url.startswith("https://") for c in consensus.citations)


def test_agent_reasoning_reranking_and_challenge_handoffs(captured_sentry):
    transport, client = captured_sentry
    coord = SentinelCoordinator(EventBus())

    state = asyncio.run(
        coord.execute_search(
            query="Sony WH-1000XM5",
            country="US",
            currency="USD",
            session_id="reasoning-check-001",
            risk_prefs=RiskPreferences(warranty_priority=1.0, speed_priority=0.0, trust_tolerance=1.0),
        )
    )
    high_warranty_tco = [o.risk_adjusted_tco for o in state.final_options]

    reranked = asyncio.run(
        coord.re_rank_current_state(
            RiskPreferences(warranty_priority=0.0, speed_priority=1.0, trust_tolerance=0.1),
            session_id="reasoning-check-001",
        )
    )
    client.flush()

    assert reranked is not None
    low_warranty_tco = [o.risk_adjusted_tco for o in reranked.final_options]
    assert high_warranty_tco != low_warranty_tco
    # Challenge handoffs (e.g. PriceAnomaly or CrossBorder or Spec) emit gen_ai.handoff when triggered
    assert any(_attr(s, "sentry.op") == "gen_ai.invoke_agent" for s in transport.spans)

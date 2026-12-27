"""
Shared Sentry Agent Tracing helpers for ProductFind Sentinel (sentry-sdk 3.x).

Follows Sentry GenAI & MCP semantic conventions so custom async multi-agent
orchestration (Coordinator -> Tier 1 Scouts -> Tier 2 Processors -> Tier 3 Compiler),
raw httpx LLM calls (Gemini, OpenAI, Groq), and MCP tools populate Sentry's
AI Agents dashboards, AI Spans waterfall, and Conversations view.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from contextlib import contextmanager
from typing import Any, Coroutine, Dict, Iterator, Optional, Sequence, TypeVar

import sentry_sdk
from sentry_sdk.ai.utils import set_conversation_id, set_data_normalized
from sentry_sdk.consts import OP, SPANDATA
from sentry_sdk.integrations.fastapi import FastApiIntegration
from sentry_sdk.integrations.httpx import HttpxIntegration
from sentry_sdk.traces import SpanStatus

T = TypeVar("T")

logger = logging.getLogger("sentinel.sentry")

_INITIALIZED = False
_ORIGIN = "manual.ai.sentinel"


def init_sentry(*, force: bool = False) -> bool:
    """
    Initialize Sentry SDK once for ProductFind Sentinel.
    Returns True if a non-empty SENTRY_DSN is active, False otherwise.
    """
    global _INITIALIZED
    dsn = (os.getenv("SENTRY_DSN") or "").strip()
    if _INITIALIZED and not force:
        return bool(dsn)

    if not dsn:
        _INITIALIZED = True
        logger.info("SENTRY_DSN not set; Sentry Agent Tracing running in local-only/no-op mode.")
        return False

    try:
        traces_sample_rate = float(os.getenv("SENTRY_TRACES_SAMPLE_RATE", "1.0"))
    except ValueError:
        traces_sample_rate = 1.0

    sentry_sdk.init(
        dsn=dsn,
        traces_sample_rate=traces_sample_rate,
        environment=os.getenv("SENTRY_ENVIRONMENT", "sentry-lab"),
        release=os.getenv("SENTRY_RELEASE", "productfind-sentinel@2.0.0-lab"),
        data_collection={
            "gen_ai": {"inputs": True, "outputs": True},
            "mcp": {"inputs": True, "outputs": True},
        },
        integrations=[
            FastApiIntegration(),
            HttpxIntegration(),
        ],
    )
    _INITIALIZED = True
    logger.info(
        "Sentry Agent Tracing initialized (env=%s, sample_rate=%.2f).",
        os.getenv("SENTRY_ENVIRONMENT", "sentry-lab"),
        traces_sample_rate,
    )
    return True


def bind_conversation(conversation_id: Optional[str]) -> Optional[str]:
    """Attach a stable conversation/session ID to the current Sentry scope."""
    cid = (conversation_id or "").strip()
    if not cid:
        return None
    try:
        set_conversation_id(cid)
    except Exception:
        pass
    return cid


def _safe_json_str(value: Any, limit: int = 8000) -> str:
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, default=str, ensure_ascii=False)
        except Exception:
            text = str(value)
    if len(text) > limit:
        return text[: limit - 3] + "..."
    return text


def set_span_attr(span: Any, key: str, value: Any) -> None:
    """Safely set an attribute on a Sentry 3.x span (or no-op span)."""
    if span is None or not hasattr(span, "set_attribute"):
        return
    if isinstance(value, (str, int, float, bool)):
        span.set_attribute(key, value)
    elif isinstance(value, list) and all(isinstance(v, (str, int, float, bool)) for v in value):
        span.set_attribute(key, value)
    else:
        span.set_attribute(key, _safe_json_str(value))


def mark_span_error(span: Any, exc: Optional[BaseException] = None, detail: Optional[str] = None) -> None:
    """Mark a Sentry 3.x span as errored and attach exception/detail metadata."""
    if span is None:
        return
    try:
        span.status = SpanStatus.ERROR
    except Exception:
        pass
    if exc is not None:
        set_span_attr(span, "error.type", type(exc).__name__)
        set_span_attr(span, "error.message", str(exc)[:500])
    elif detail:
        set_span_attr(span, "error.message", detail[:500])


def set_span_messages(span: Any, key: str, messages: Sequence[Dict[str, Any]]) -> None:
    """Normalize and attach GenAI input/output messages onto a span."""
    if span is None or not hasattr(span, "set_attribute"):
        return
    try:
        set_data_normalized(span, key, list(messages), unpack=False)
    except Exception:
        set_span_attr(span, key, _safe_json_str(list(messages)))


@contextmanager
def agent_span(
    agent_name: str,
    *,
    conversation_id: Optional[str] = None,
    input_messages: Optional[Sequence[Dict[str, Any]]] = None,
    pipeline_name: str = "productfind_sentinel",
    extra_data: Optional[Dict[str, Any]] = None,
    parent_span: Optional[Any] = None,
) -> Iterator[Any]:
    """Emit a Sentry `gen_ai.invoke_agent` span for an autonomous agent hop."""
    cid = bind_conversation(conversation_id)
    attrs: Dict[str, Any] = {
        "sentry.op": OP.GEN_AI_INVOKE_AGENT,
        "sentry.origin": _ORIGIN,
        SPANDATA.GEN_AI_OPERATION_NAME: "invoke_agent",
        "gen_ai.operation.type": "agent",
        SPANDATA.GEN_AI_AGENT_NAME: agent_name,
        SPANDATA.GEN_AI_PIPELINE_NAME: pipeline_name,
    }
    if cid:
        attrs[SPANDATA.GEN_AI_CONVERSATION_ID] = cid

    span_kwargs: Dict[str, Any] = {"name": f"invoke_agent {agent_name}", "attributes": attrs}
    if parent_span is not None:
        span_kwargs["parent_span"] = parent_span

    with sentry_sdk.start_span(**span_kwargs) as span:
        if input_messages:
            set_span_messages(span, SPANDATA.GEN_AI_INPUT_MESSAGES, input_messages)
        if extra_data:
            for k, v in extra_data.items():
                set_span_attr(span, k, v)
        try:
            yield span
        except Exception as exc:
            mark_span_error(span, exc)
            raise


@contextmanager
def chat_span(
    provider: str,
    model: str,
    *,
    agent_name: str,
    input_messages: Sequence[Dict[str, Any]],
    system_instructions: Optional[str] = None,
    temperature: Optional[float] = None,
    max_tokens: Optional[int] = None,
    conversation_id: Optional[str] = None,
) -> Iterator[Any]:
    """Emit a Sentry `gen_ai.chat` span for an LLM/VLM inference request."""
    cid = bind_conversation(conversation_id)
    attrs: Dict[str, Any] = {
        "sentry.op": OP.GEN_AI_CHAT,
        "sentry.origin": _ORIGIN,
        SPANDATA.GEN_AI_OPERATION_NAME: "chat",
        "gen_ai.operation.type": "ai_client",
        SPANDATA.GEN_AI_PROVIDER_NAME: provider,
        SPANDATA.GEN_AI_REQUEST_MODEL: model,
        SPANDATA.GEN_AI_AGENT_NAME: agent_name,
    }
    if cid:
        attrs[SPANDATA.GEN_AI_CONVERSATION_ID] = cid
    if system_instructions:
        attrs[SPANDATA.GEN_AI_SYSTEM_INSTRUCTIONS] = _safe_json_str(system_instructions, 2000)
    if temperature is not None:
        attrs[SPANDATA.GEN_AI_REQUEST_TEMPERATURE] = float(temperature)
    if max_tokens is not None:
        attrs[SPANDATA.GEN_AI_REQUEST_MAX_TOKENS] = int(max_tokens)

    with sentry_sdk.start_span(name=f"chat {model}", attributes=attrs) as span:
        set_span_messages(span, SPANDATA.GEN_AI_INPUT_MESSAGES, input_messages)
        try:
            yield span
        except Exception as exc:
            mark_span_error(span, exc)
            raise


def record_chat_response(
    span: Any,
    output_text: str,
    *,
    response_model: Optional[str] = None,
    input_tokens: Optional[int] = None,
    output_tokens: Optional[int] = None,
    reasoning_tokens: Optional[int] = None,
    total_tokens: Optional[int] = None,
    finish_reason: Optional[str] = None,
) -> None:
    """Record LLM completion output and token usage on an active `gen_ai.chat` span."""
    if span is None:
        return
    set_span_messages(span, SPANDATA.GEN_AI_OUTPUT_MESSAGES, [{"role": "assistant", "content": output_text}])
    if response_model:
        set_span_attr(span, SPANDATA.GEN_AI_RESPONSE_MODEL, response_model)
    if finish_reason:
        set_span_attr(span, SPANDATA.GEN_AI_RESPONSE_FINISH_REASONS, [finish_reason])
    if input_tokens is not None:
        set_span_attr(span, SPANDATA.GEN_AI_USAGE_INPUT_TOKENS, int(input_tokens))
    if output_tokens is not None:
        set_span_attr(span, SPANDATA.GEN_AI_USAGE_OUTPUT_TOKENS, int(output_tokens))
    if reasoning_tokens is not None:
        set_span_attr(span, SPANDATA.GEN_AI_USAGE_REASONING_OUTPUT_TOKENS, int(reasoning_tokens))
    if total_tokens is not None:
        set_span_attr(span, SPANDATA.GEN_AI_USAGE_TOTAL_TOKENS, int(total_tokens))
    elif input_tokens is not None and output_tokens is not None:
        set_span_attr(span, SPANDATA.GEN_AI_USAGE_TOTAL_TOKENS, int(input_tokens) + int(output_tokens))


def record_gemini_response(span: Any, data: Dict[str, Any], output_text: str, model: str) -> None:
    """Extract Gemini `usageMetadata` and finishReason onto a `gen_ai.chat` span."""
    usage = data.get("usageMetadata") or {}
    candidates = data.get("candidates") or []
    finish_reason = candidates[0].get("finishReason") if candidates else None
    record_chat_response(
        span,
        output_text,
        response_model=data.get("modelVersion") or model,
        input_tokens=usage.get("promptTokenCount"),
        output_tokens=usage.get("candidatesTokenCount"),
        total_tokens=usage.get("totalTokenCount"),
        finish_reason=finish_reason,
    )


def record_openai_response(span: Any, data: Dict[str, Any], output_text: str, model: str) -> None:
    """Extract OpenAI/Groq `usage`, reasoning tokens, and finish_reason onto a `gen_ai.chat` span."""
    usage = data.get("usage") or {}
    choices = data.get("choices") or []
    finish_reason = choices[0].get("finish_reason") if choices else None
    details = usage.get("completion_tokens_details") or {}
    reasoning_tokens = details.get("reasoning_tokens")
    record_chat_response(
        span,
        output_text,
        response_model=data.get("model") or model,
        input_tokens=usage.get("prompt_tokens"),
        output_tokens=usage.get("completion_tokens"),
        reasoning_tokens=reasoning_tokens,
        total_tokens=usage.get("total_tokens"),
        finish_reason=finish_reason,
    )
    if not (output_text or "").strip() and finish_reason == "length":
        set_span_attr(span, "sentinel.wasted_reasoning_tokens", True)
        mark_span_error(span, detail="Empty output: reasoning tokens exhausted max_tokens")


def record_span_http_failure(span: Any, status_code: int, body_preview: str = "") -> None:
    """Mark a `gen_ai.chat` or tool span as failed on non-200 HTTP responses and report to Sentry."""
    if span is None:
        return
    mark_span_error(span, detail=body_preview or f"HTTP {status_code}")
    set_span_attr(span, "http.response.status_code", int(status_code))
    sentry_sdk.capture_message(
        f"LLM HTTP {status_code}: {(body_preview or 'request failed')[:200]}",
        level="error",
    )


def get_groq_model_chain(primary: Optional[str] = None) -> list[str]:
    """Return ordered Groq models (primary + fallback) for 429/5xx resilience."""
    first = (primary or os.getenv("GROQ_MODEL") or "openai/gpt-oss-20b").strip()
    fallback = (os.getenv("GROQ_FALLBACK_MODEL") or "qwen/qwen3.8-27b").strip()
    chain = [first]
    if fallback and fallback != first:
        chain.append(fallback)
    return chain


@contextmanager
def tool_span(
    tool_name: str,
    *,
    agent_name: str,
    arguments: Optional[Dict[str, Any]] = None,
    description: Optional[str] = None,
    mcp_method: Optional[str] = None,
) -> Iterator[Any]:
    """Emit a Sentry `gen_ai.execute_tool` span for a deterministic tool or MCP invocation."""
    attrs: Dict[str, Any] = {
        "sentry.op": OP.GEN_AI_EXECUTE_TOOL,
        "sentry.origin": _ORIGIN,
        SPANDATA.GEN_AI_OPERATION_NAME: "execute_tool",
        "gen_ai.operation.type": "tool",
        SPANDATA.GEN_AI_TOOL_NAME: tool_name,
        SPANDATA.GEN_AI_AGENT_NAME: agent_name,
    }
    if description:
        attrs[SPANDATA.GEN_AI_TOOL_DESCRIPTION] = description
    if arguments is not None:
        attrs[SPANDATA.GEN_AI_TOOL_CALL_ARGUMENTS] = _safe_json_str(arguments)
    if mcp_method:
        attrs[SPANDATA.MCP_METHOD_NAME] = mcp_method
        attrs[SPANDATA.MCP_TOOL_NAME] = tool_name

    with sentry_sdk.start_span(name=f"execute_tool {tool_name}", attributes=attrs) as span:
        try:
            yield span
        except Exception as exc:
            mark_span_error(span, exc)
            raise


def record_tool_result(span: Any, result: Any, *, is_error: bool = False) -> None:
    """Attach tool execution output and error status onto a `gen_ai.execute_tool` span."""
    if span is None:
        return
    set_span_attr(span, SPANDATA.GEN_AI_TOOL_CALL_RESULT, _safe_json_str(result))
    if is_error:
        mark_span_error(span, detail="tool_error")
        set_span_attr(span, SPANDATA.MCP_TOOL_RESULT_IS_ERROR, True)


@contextmanager
def handoff_span(
    from_agent: str,
    to_agent: str,
    *,
    reason: Optional[str] = None,
) -> Iterator[Any]:
    """Emit a Sentry `gen_ai.handoff` span for inter-agent delegation or challenge."""
    attrs: Dict[str, Any] = {
        "sentry.op": OP.GEN_AI_HANDOFF,
        "sentry.origin": _ORIGIN,
        SPANDATA.GEN_AI_OPERATION_NAME: "handoff",
        "gen_ai.operation.type": "handoff",
        SPANDATA.GEN_AI_AGENT_NAME: to_agent,
        "sentinel.handoff.from": from_agent,
        "sentinel.handoff.to": to_agent,
    }
    if reason:
        attrs["sentinel.handoff.reason"] = reason[:300]

    with sentry_sdk.start_span(name=f"handoff {from_agent} -> {to_agent}", attributes=attrs) as span:
        yield span


def spawn_isolated_task(
    coro: Coroutine[Any, Any, T],
    *,
    span_name: Optional[str] = None,
    op: str = "task.async",
) -> asyncio.Task[T]:
    """
    Create an asyncio.Task with an isolated Sentry scope anchored to the caller's
    current span so concurrent sibling tasks never corrupt each other's parent_span_id.
    """
    parent_span = sentry_sdk.get_current_span()

    async def _runner() -> T:
        with sentry_sdk.new_scope():
            if span_name and parent_span is not None:
                with sentry_sdk.start_span(
                    name=span_name,
                    parent_span=parent_span,
                    attributes={"sentry.op": op, "sentry.origin": _ORIGIN},
                ):
                    return await coro
            if parent_span is not None:
                sentry_sdk.get_current_scope().span = parent_span
            return await coro

    return asyncio.create_task(_runner())

---
title: "Debugging a 4-Tier Multi-Agent Swarm with Sentry Agent Tracing"
published: true
tags: devchallenge, sentrychallenge
---

*This is a submission for the [Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02)*

## What I Built

Most agent demos trace a single ReAct loop. I traced **ProductFind Sentinel**, a 4-tier Python (`FastAPI`) + **MCP** commerce swarm that finds products, verifies live links/warranties, and calculates **Risk-Adjusted Total Cost of Ownership (TCO)** using the open-weight **`openai/gpt-oss-20b`** model on Groq (with automatic fallback to `qwen/qwen3.8-27b`).

- **`SentinelCoordinator`**: Parses budget/stock constraints and orchestrates parallel tiers + challenge loops.
- **`Tier1ScoutSwarm`**: Scrapes live retailer offers under a `CircuitBreaker` SLA.
- **`Tier2ProcessingSwarm` & `Tier3StrategyCompiler`**: Audits warranty, trust, FX/duties, and hardware specs, then ranks TCO options.
- **`CommunityHivemindAgent`, `SentinelConciergeBot`, & MCP**: Synthesizes Reddit/HN/iFixit proof, answers grounded follow-ups, and exposes MCP `tools/call`.

## Demo

{% youtube cMIiRy8eP_k %}

[Watch the demo video on YouTube](https://youtu.be/cMIiRy8eP_k)

## Code

- **GitHub Repository:** [yuvanshankarm007/ProductFind](https://github.com/yuvanshankarm007/ProductFind) (`backend/core/sentry_tracing.py`, `backend/coordinator.py`, `backend/agents/web_scout_engine.py`, `backend/core/concierge_bot.py`, `backend/core/reddit_consensus.py`, `backend/core/mcp_server.py`, `frontend/public/js/concierge_bot.js`)

## How I Traced My Agent with Sentry

Because ProductFind Sentinel uses custom `asyncio` tiers and raw `httpx` calls instead of LangChain or CrewAI, I built a shared `sentry-sdk==3.1.0` tracing layer (`backend/core/sentry_tracing.py`) emitting Sentry's GenAI and MCP spans:

- **`gen_ai.invoke_agent`** & **`gen_ai.handoff`** for each tier and agent-to-agent handoff.
- **`gen_ai.chat`** capturing model, messages, `input_tokens`, `output_tokens`, and `reasoning.output_tokens`.
- **`gen_ai.execute_tool`** & **`mcp.server`** for deterministic KB lookups (`0` tokens), thread fetchers, and MCP `tools/call`.
- **`set_conversation_id()`** to group multi-turn chats in **Conversations**, plus `capture_message(..., level="error")` to surface failed LLM HTTP calls in **Issues**.

## What the Traces Showed

### 1. Performance Snapshot (Before vs. After)

| Span / Flow | Before | After |
| --- | --- | --- |
| Full Swarm (`SentinelCoordinator`) | `2097ms` (tripped fallback) | **`1675.2ms`** (`live_web_llm`, 0 errors) |
| `Tier1ScoutSwarm` | `1706ms` (`error`, timeout) | **`1224.8ms`** (`ok`) |
| `ConciergeBot` (Groq `gpt-oss-20b`) | `4049ms` / `33` chars out | **`1381.2ms`** (`875` tokens, `2,747` chars) |
| Reasoning Token Overhead | `1,198 / 1,200` tokens (`99.8%`) | **`9–16` tokens** (`-99.2%`) |
| Grounded E2E Cost (`grounded-e2e-001`) | Ungrounded (`$0.00` / no LLM) | **`$0.00018`** (`768` tokens across `2` calls, `<$0.01` in Sentry UI) |

Across all `after-fix` runs in Sentry (`Dashboards → AI Agents`: [`Overview`](https://yuvan-sf.sentry.io/dashboard/6357806/) · [`Models`](https://yuvan-sf.sentry.io/dashboard/6357801/) · [`Tools`](https://yuvan-sf.sentry.io/dashboard/6357802/)), `openai/gpt-oss-20b` averaged `805–875ms` per LLM call (`3,962` total tokens across `8` token-bearing spans over 24h), with top traced agent activity from `CommunityHivemindAgent` (`27`), `SentinelCoordinator` (`16`), `SentinelConciergeBot` (`14`), `Tier1ScoutSwarm` (`8`), and `PricePredictorAgent` (`8`).

### 2. What Went Wrong & How I Fixed It

1. **Inverted Timeouts & `3751ms` Stacked Fallback** ([`f5bb4c24...`](https://yuvan-sf.sentry.io/explore/traces/trace/f5bb4c2436744ac8bc5853a1e2167d3c))  
   - *Trace showed:* `Tier1ScoutSwarm` tripped `CircuitBreaker` at `1.65s` because the inner scraper waited `2.2s`, and `html.duckduckgo.com` stacked two `2.0s` timeouts (`3751ms`).  
   - *Fix:* Enforced one shared monotonic deadline across HTTP clients and set inner scrape wait (`1.15s`) below `_SCOUT_TIMEOUT = 2.0s`.
2. **Cross-Nested `asyncio` Spans** ([`f5bb4c24...`](https://yuvan-sf.sentry.io/explore/traces/trace/f5bb4c2436744ac8bc5853a1e2167d3c) → [`5fb0a003...`](https://yuvan-sf.sentry.io/explore/traces/trace/5fb0a0034c9d4abeb4e50c31f4da4c84))  
   - *Trace showed:* Parallel `asyncio.create_task()` siblings shared one Sentry scope, nesting `CommunityHivemindAgent` inside `Tier1ScoutSwarm`.  
   - *Fix:* Added `spawn_isolated_task()` using `sentry_sdk.new_scope()` anchored to `parent_span`, restoring clean parallel siblings.
3. **Silent `404` Model & `99.8%` Wasted Reasoning Tokens** ([`7bcd0759...`](https://yuvan-sf.sentry.io/explore/traces/trace/7bcd07593e8841f88fdb1230fda656a1) → [`c257b588...`](https://yuvan-sf.sentry.io/explore/traces/trace/c257b588e8e847649199f8a87b533291))  
   - *Trace showed:* `llama-3.1-8b-instant` returned `404` with `null` tokens; switching to `openai/gpt-oss-20b` burned `1,198 / 1,200` tokens on hidden reasoning (`0` output chars).  
   - *Fix:* Tracked `gen_ai.usage.reasoning.output_tokens`, set `reasoning_effort="low"`, and added automatic `429` fallback to `qwen/qwen3.8-27b` (resolving Sentry issue [`PRODUCTFIND-SENTINEL-1`](https://yuvan-sf.sentry.io/issues/PRODUCTFIND-SENTINEL-1)).
4. **Blackboard Context Drop** ([`bd140a30...`](https://yuvan-sf.sentry.io/explore/traces/trace/bd140a30a5f5482cb3947fe04704d5a8))  
   - *What we caught:* The Concierge UI and backend dropped `state_context`, causing ungrounded answers.  
   - *Fix:* Forwarded `session_id` + `final_options` from the browser into `_build_grounded_prompt`, so the LLM now cites exact verified TCO (`$2,835.53`) and warranty terms verbatim.

## Traces and Screenshots

1. **Before Fix — Cross-Nested Swarm & Stacked `3.75s` / `4.06s` Orphan Bleed** ([`f5bb4c2436744ac8bc5853a1e2167d3c`](https://yuvan-sf.sentry.io/explore/traces/trace/f5bb4c2436744ac8bc5853a1e2167d3c))  
   *36 spans (`2.0.0-baseline`): `CommunityHivemindAgent` nested inside `Tier1ScoutSwarm`, `gen_ai.handoff` triggered fallback, and `POST https://html.duckduckgo.com/html/` (`3.75s`) kept executing past `6s` after `SentinelCoordinator` returned.*

![Before fix waterfall top](https://raw.githubusercontent.com/yuvanshankarm007/ProductFind/main/demo/screenshots/01_before_waterfall_top.jpg)

![Before fix orphan bleed past 6s](https://raw.githubusercontent.com/yuvanshankarm007/ProductFind/main/demo/screenshots/02_before_waterfall_orphan_bleed.jpg)

2. **After Fix — Parallel Bounded Siblings in `1.68s` with `0` Errors** ([`5fb0a0034c9d4abeb4e50c31f4da4c84`](https://yuvan-sf.sentry.io/explore/traces/trace/5fb0a0034c9d4abeb4e50c31f4da4c84))  
   *14 spans (`2.0.0-fixed`): `Tier1ScoutSwarm` (`1.22s`) and `CommunityHivemindAgent` (`1.66s`, live Groq `openai/gpt-oss-20b` call in `442.58ms`) run cleanly as siblings under `SentinelCoordinator`.*

![After fix bounded waterfall](https://raw.githubusercontent.com/yuvanshankarm007/ProductFind/main/demo/screenshots/04_after_waterfall_fixed.jpg)

3. **Grounded E2E Conversation & Unified Trace** ([`grounded-e2e-001`](https://yuvan-sf.sentry.io/explore/conversations/grounded-e2e-001/) · [`bd140a30a5f5482cb3947fe04704d5a8`](https://yuvan-sf.sentry.io/explore/traces/trace/bd140a30a5f5482cb3947fe04704d5a8))  
   *Full transcript + trace (`2.06s`, `17` spans, `2` LLM calls, `768` tokens, `<$0.01`, `0` errors) showing `SentinelConciergeBot` grounded directly in Walmart Marketplace's verified `USD 2,835.53` Risk-Adjusted TCO and `12 months` warranty.*

![Grounded E2E Sentry Conversation](https://raw.githubusercontent.com/yuvanshankarm007/ProductFind/main/demo/screenshots/05_conversations_grounded_e2e.jpg)

![Unified Grounded E2E Trace](https://raw.githubusercontent.com/yuvanshankarm007/ProductFind/main/demo/screenshots/06_unified_grounded_trace.jpg)

4. **Resolved Rate-Limit Issue** ([`PRODUCTFIND-SENTINEL-1`](https://yuvan-sf.sentry.io/issues/PRODUCTFIND-SENTINEL-1))  
   *Groq `HTTP 429` captured during `invoke_agent ExternalMCPClient`, then resolved via automatic fallback to `qwen/qwen3.8-27b`.*

![Resolved Sentry HTTP 429 Issue](https://raw.githubusercontent.com/yuvanshankarm007/ProductFind/main/demo/screenshots/07_resolved_429_issue.jpg)

## Bonus

- **Conversations:** Unified multi-turn Concierge threads mixing **0-token** deterministic KB tool calls with live `openai/gpt-oss-20b` inference.
- **Wasted Tokens & Broken Calls:** Caught `404` model failures, `429` RPM limits, and `99.8%` reasoning-token exhaustion directly via Sentry spans.

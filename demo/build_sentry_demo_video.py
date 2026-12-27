"""
Generates a 1080p AI-narrated demo video for ProductFind Sentinel x Sentry Agent Tracing Challenge.
Combines:
  - Neural AI voiceover (edge-tts)
  - Real live Playwright browser recording of FastAPI + Groq openai/gpt-oss-20b + Sentry Agent Tracing
  - Animated 1080p Sentry trace & telemetry walkthrough scenes (Before vs After)
  - ffmpeg muxing via imageio_ffmpeg into demo/ProductFind_Sentinel_Sentry_Demo.mp4
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import edge_tts
import imageio_ffmpeg
from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parent.parent
DEMO_DIR = ROOT / "demo"
BUILD_DIR = DEMO_DIR / "_build"
OUT_MP4 = DEMO_DIR / "ProductFind_Sentinel_Sentry_Demo.mp4"
FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
VOICE = "en-US-AndrewNeural"

SCENES = [
    {
        "id": "01_intro",
        "kind": "slide",
        "narration": (
            "Most AI agent demos trace a single loop. "
            "ProductFind Sentinel is a four-tier multi-agent commerce swarm and MCP server "
            "that arbitrates Risk-Adjusted Total Cost of Ownership in real time. "
            "Using Sentry SDK three-point-one, I instrumented every agent hop, MCP tool call, "
            "and open-weight Groq inference span."
        ),
    },
    {
        "id": "02_live_app",
        "kind": "live_app",
        "narration": (
            "Here is the live FastAPI application running with Sentry Agent Tracing enabled. "
            "When a user searches for a sixty-four gigabyte M1 Max MacBook Pro under thirty-five hundred dollars, "
            "Tier One scouts, Tier Two warranty and hardware auditors, and Tier Three TCO compilers run in parallel. "
            "Then the Sentinel Concierge grounds its Groq GPT-OSS-20B response directly in the verified blackboard."
        ),
    },
    {
        "id": "03_before_traces",
        "kind": "slide",
        "narration": (
            "When I inspected the first Sentry waterfall, six real bugs jumped out. "
            "An inverted timeout budget caused Tier One scouts to trip the circuit breaker while a stacked fallback stalled for nearly four seconds. "
            "Concurrent asyncio tasks cross-nested inside each other. "
            "Worse, our reasoning model burned ninety-nine percent of its token budget on hidden thinking, leaving zero output characters, "
            "and Sentry Issues caught an upstream four-twenty-nine rate limit."
        ),
    },
    {
        "id": "04_after_traces",
        "kind": "slide",
        "narration": (
            "Fixing those traces transformed the swarm. "
            "Isolating asyncio task scopes and aligning a single monotonic deadline cut full swarm latency to sixteen hundred seventy-five milliseconds with zero errors. "
            "Setting low reasoning effort slashed wasted reasoning tokens by ninety-nine percent, "
            "automatic model fallback resolved the four-twenty-nine issue, and grounded prompts eliminated price hallucinations."
        ),
    },
    {
        "id": "05_outro",
        "kind": "slide",
        "narration": (
            "Every fix is backed by real before and after traces in Sentry, live Conversations replay, "
            "and passing automated reasoning and data-flow tests. Thanks for watching."
        ),
    },
]


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _probe_duration(media_path: Path) -> float:
    proc = subprocess.run(
        [FFMPEG, "-i", str(media_path)],
        capture_output=True,
        text=True,
    )
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.\d+)", proc.stderr or "")
    if not m:
        return 10.0
    h, mn, sec = int(m.group(1)), int(m.group(2)), float(m.group(3))
    return h * 3600 + mn * 60 + sec


async def _generate_tts(scene_id: str, text: str) -> tuple[Path, float]:
    out_mp3 = BUILD_DIR / f"{scene_id}.mp3"
    comm = edge_tts.Communicate(text, VOICE, rate="+4%")
    await comm.save(str(out_mp3))
    dur = _probe_duration(out_mp3)
    return out_mp3, dur


def _slide_html(scene_id: str) -> str:
    common_css = """
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      width: 1920px; height: 1080px; overflow: hidden;
      font-family: 'Segoe UI', system-ui, -apple-system, sans-serif;
      background: radial-gradient(circle at 18% 18%, #1e1b4b 0%, #090d16 55%, #030712 100%);
      color: #f8fafc;
      padding: 64px 80px;
      display: flex; flex-direction: column; justify-content: space-between;
    }
    .topbar { display: flex; justify-content: space-between; align-items: center; }
    .pill {
      display: inline-flex; align-items: center; gap: 10px;
      padding: 10px 20px; border-radius: 999px;
      background: rgba(139, 92, 246, 0.16); border: 1px solid rgba(167, 139, 250, 0.45);
      color: #ddd6fe; font-size: 20px; font-weight: 700; letter-spacing: 0.4px;
    }
    .dot { width: 11px; height: 11px; border-radius: 50%; background: #34d399; box-shadow: 0 0 12px #34d399; }
    .brand { color: #94a3b8; font-size: 22px; font-weight: 600; }
    h1 { font-size: 64px; line-height: 1.12; font-weight: 800; letter-spacing: -1.2px; }
    .accent { background: linear-gradient(90deg, #a78bfa, #38bdf8, #34d399); -webkit-background-clip: text; color: transparent; }
    .sub { font-size: 28px; color: #cbd5e1; margin-top: 16px; max-width: 1450px; line-height: 1.4; }
    .grid { display: grid; gap: 24px; margin-top: 32px; }
    .card {
      background: rgba(15, 23, 42, 0.78);
      border: 1px solid rgba(148, 163, 184, 0.22);
      border-radius: 20px; padding: 28px 32px;
      box-shadow: 0 20px 50px rgba(0,0,0,0.45);
      animation: rise 0.65s ease-out both;
    }
    @keyframes rise {
      from { opacity: 0; transform: translateY(18px); }
      to { opacity: 1; transform: translateY(0); }
    }
    .tag { font-size: 16px; font-weight: 700; text-transform: uppercase; letter-spacing: 1px; margin-bottom: 10px; }
    .purple { color: #c4b5fd; } .cyan { color: #38bdf8; } .green { color: #34d399; } .red { color: #f87171; } .amber { color: #fbbf24; }
    .mono { font-family: 'Cascadia Code', Consolas, monospace; }
    .bar-row { display: flex; align-items: center; gap: 18px; margin: 13px 0; font-size: 21px; }
    .bar-label { width: 470px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; color: #e2e8f0; }
    .bar-track { flex: 1; height: 28px; background: rgba(30, 41, 59, 0.8); border-radius: 8px; overflow: hidden; position: relative; }
    .bar-fill { height: 100%; border-radius: 8px; animation: grow 1.1s ease-out both; }
    @keyframes grow { from { width: 0%; } }
    .bar-val { width: 170px; text-align: right; font-weight: 700; font-size: 20px; }
    .footer { display: flex; justify-content: space-between; align-items: center; color: #94a3b8; font-size: 20px; border-top: 1px solid rgba(148,163,184,0.16); padding-top: 20px; }
    """

    if scene_id == "01_intro":
        body = """
        <div class="topbar">
          <div class="pill"><span class="dot"></span> SENTRY AGENT TRACING CHALLENGE (#sentrychallenge)</div>
          <div class="brand">ProductFind Sentinel · Python + FastAPI + MCP</div>
        </div>
        <div>
          <h1>Tracing a <span class="accent">4-Tier Multi-Agent Swarm</span><br/>with Sentry Agent Tracing</h1>
          <p class="sub">Instead of a single ReAct loop, ProductFind Sentinel coordinates competing scout, warranty, hardware-spec, TCO, and LLM consensus agents—all instrumented via <span class="mono" style="color:#38bdf8">sentry-sdk==3.1.0</span>.</p>
          <div class="grid" style="grid-template-columns: repeat(4, 1fr);">
            <div class="card"><div class="tag purple">Orchestrator</div><div style="font-size:28px;font-weight:800">SentinelCoordinator</div><p style="color:#94a3b8;margin-top:10px;font-size:20px">Blackboard state, constraint parsing, challenge loops &amp; <span class="mono">gen_ai.invoke_agent</span></p></div>
            <div class="card" style="animation-delay:.1s"><div class="tag cyan">Tier 1 &amp; Proof</div><div style="font-size:28px;font-weight:800">Scout &amp; Hivemind</div><p style="color:#94a3b8;margin-top:10px;font-size:20px">Concurrent store scrapers, CircuitBreaker &amp; Groq <span class="mono">openai/gpt-oss-20b</span></p></div>
            <div class="card" style="animation-delay:.2s"><div class="tag amber">Tier 2 &amp; 3</div><div style="font-size:28px;font-weight:800">Auditors &amp; TCO</div><p style="color:#94a3b8;margin-top:10px;font-size:20px">Warranty, trust, FX, PayPal Sec 13, spec audits &amp; TCO compiler</p></div>
            <div class="card" style="animation-delay:.3s"><div class="tag green">Q&amp;A &amp; MCP</div><div style="font-size:28px;font-weight:800">Concierge &amp; Tools</div><p style="color:#94a3b8;margin-top:10px;font-size:20px">Multi-turn <span class="mono">Conversations</span>, 0-token KB tools &amp; <span class="mono">mcp.server</span></p></div>
          </div>
        </div>
        <div class="footer"><span>Open-weight model: <strong style="color:#f8fafc">openai/gpt-oss-20b</strong> (Groq)</span><span>Sentry Project: <strong style="color:#c4b5fd">yuvan-sf/productfind-sentinel</strong></span></div>
        """
    elif scene_id == "03_before_traces":
        body = """
        <div class="topbar">
          <div class="pill" style="background:rgba(239,68,68,0.16);border-color:rgba(248,113,113,0.5);color:#fecaca"><span class="dot" style="background:#f87171;box-shadow:0 0 12px #f87171"></span> BEFORE FIXES · TRACE f5bb4c2436744ac8bc5853a1e2167d3c</div>
          <div class="brand">env: baseline-before-fix</div>
        </div>
        <div>
          <h1>6 Real Bugs Exposed by <span style="color:#f87171">Sentry AI Spans</span></h1>
          <div class="grid" style="grid-template-columns: 1.3fr 1fr;">
            <div class="card">
              <div class="tag red">Corrupted Waterfall &amp; Timeout Inversion</div>
              <div class="bar-row"><div class="bar-label mono">invoke_agent SentinelCoordinator</div><div class="bar-track"><div class="bar-fill" style="width:56%;background:#8b5cf6"></div></div><div class="bar-val">2097 ms</div></div>
              <div class="bar-row"><div class="bar-label mono">├─ Tier1ScoutSwarm (DEADLINE)</div><div class="bar-track"><div class="bar-fill" style="width:45%;background:#ef4444"></div></div><div class="bar-val red">1706 ms ERR</div></div>
              <div class="bar-row"><div class="bar-label mono">│  └─ CommunityHivemind (nested!)</div><div class="bar-track"><div class="bar-fill" style="width:54%;background:#f59e0b"></div></div><div class="bar-val amber">2047 ms</div></div>
              <div class="bar-row"><div class="bar-label mono">POST html.duckduckgo.com (2s+2s)</div><div class="bar-track"><div class="bar-fill" style="width:100%;background:#dc2626"></div></div><div class="bar-val red">3751 ms</div></div>
              <div class="bar-row"><div class="bar-label mono">handoff CircuitBreaker -&gt; Fallback</div><div class="bar-track"><div class="bar-fill" style="width:8%;background:#fbbf24"></div></div><div class="bar-val amber">56 ms</div></div>
            </div>
            <div class="card" style="animation-delay:.15s">
              <div class="tag amber">LLM, Token &amp; Data-Flow Failures</div>
              <ul style="list-style:none;display:flex;flex-direction:column;gap:18px;font-size:22px;line-height:1.35;margin-top:8px">
                <li><strong class="red">1. HTTP 404 Model:</strong> <span class="mono">llama-3.1-8b-instant</span> silently fell back with <span class="mono">null</span> tokens.</li>
                <li><strong class="red">2. Wasted Reasoning Tokens:</strong> <span class="mono">gpt-oss-20b</span> burned <strong>1,198 / 1,200</strong> tokens on hidden thinking (<span class="mono">0</span> output chars!).</li>
                <li><strong class="amber">3. Sentry Issue:</strong> <span class="mono">PRODUCTFIND-SENTINEL-1</span> caught live Groq <span class="mono">HTTP 429</span> (10 RPM).</li>
                <li><strong class="amber">4. Context Drop:</strong> Concierge dropped <span class="mono">state_context</span> into static FAQ rules.</li>
              </ul>
            </div>
          </div>
        </div>
        <div class="footer"><span>Before: <strong style="color:#f87171">CircuitBreaker trips + 1,198 wasted reasoning tokens</strong></span><span>Traces: <span class="mono">f5bb4c24... · 7bcd0759... · 03e3fb15...</span></span></div>
        """
    elif scene_id == "04_after_traces":
        body = """
        <div class="topbar">
          <div class="pill" style="background:rgba(16,185,129,0.16);border-color:rgba(52,211,153,0.5);color:#a7f3d0"><span class="dot"></span> AFTER FIXES · TRACES 5fb0a0034c9d4abeb4e50c31f4da4c84 &amp; bd140a30a5f5482cb3947fe04704d5a8</div>
          <div class="brand">env: after-fix</div>
        </div>
        <div>
          <h1>Clean Parallel Spans &amp; <span class="accent">99.2% Fewer Wasted Tokens</span></h1>
          <div class="grid" style="grid-template-columns: 1.3fr 1fr;">
            <div class="card">
              <div class="tag green">Verified After-Fix Waterfall (0 Errors)</div>
              <div class="bar-row"><div class="bar-label mono">invoke_agent SentinelCoordinator</div><div class="bar-track"><div class="bar-fill" style="width:100%;background:#8b5cf6"></div></div><div class="bar-val green">1675.2 ms</div></div>
              <div class="bar-row"><div class="bar-label mono">├─ CommunityHivemind (isolated)</div><div class="bar-track"><div class="bar-fill" style="width:98%;background:#38bdf8"></div></div><div class="bar-val">1655.7 ms</div></div>
              <div class="bar-row"><div class="bar-label mono">│  └─ chat openai/gpt-oss-20b</div><div class="bar-track"><div class="bar-fill" style="width:28%;background:#34d399"></div></div><div class="bar-val green">442.6 ms</div></div>
              <div class="bar-row"><div class="bar-label mono">├─ Tier1ScoutSwarm (no fallback!)</div><div class="bar-track"><div class="bar-fill" style="width:73%;background:#10b981"></div></div><div class="bar-val green">1224.8 ms</div></div>
              <div class="bar-row"><div class="bar-label mono">├─ Tier2 + PricePredictor + Tier3</div><div class="bar-track"><div class="bar-fill" style="width:6%;background:#a78bfa"></div></div><div class="bar-val">72.2 ms</div></div>
            </div>
            <div class="card" style="animation-delay:.15s">
              <div class="tag cyan">Measured Before → After Impact</div>
              <ul style="list-style:none;display:flex;flex-direction:column;gap:20px;font-size:23px;line-height:1.35;margin-top:8px">
                <li><strong class="green">Reasoning Tokens:</strong> <span class="mono">1,198 → 9–16</span> tokens (<span class="mono">reasoning_effort="low"</span>), output restored to <strong>2,747 chars</strong>.</li>
                <li><strong class="green">Grounded E2E:</strong> Concierge cites exact blackboard TCO (<span class="mono">$2,835.53</span>) verbatim.</li>
                <li><strong class="green">429 Resilience:</strong> Auto-handoff to <span class="mono">qwen/qwen3.8-27b</span>; <span class="mono">PRODUCTFIND-SENTINEL-1</span> resolved.</li>
              </ul>
            </div>
          </div>
        </div>
        <div class="footer"><span>Conversations: <span class="mono">concierge-final-demo-002 · grounded-e2e-001</span></span><span>0 Errors · Live Consensus: <strong style="color:#34d399">live_web_llm</strong></span></div>
        """
    else:
        body = """
        <div class="topbar">
          <div class="pill"><span class="dot"></span> VERIFIED &amp; READY FOR PRODUCTION</div>
          <div class="brand">#sentrychallenge</div>
        </div>
        <div style="text-align:center;margin:auto 0;">
          <h1 style="font-size:76px"><span class="accent">ProductFind Sentinel</span><br/>Debugged with Sentry Agent Tracing</h1>
          <p class="sub" style="margin:24px auto 0;text-align:center">Full GenAI + MCP span visibility · Conversations replay · Reasoning-token telemetry · Automated anti-hallucination &amp; data-flow tests</p>
          <div class="grid" style="grid-template-columns: repeat(3, 1fr); margin-top:44px; text-align:left">
            <div class="card"><div class="tag green">Verified Tests</div><div style="font-size:36px;font-weight:800">21 + 21 Passed</div><p style="color:#94a3b8;margin-top:8px;font-size:20px">Sentry spans, reasoning, anti-hallucination, data-flow &amp; E2E suites</p></div>
            <div class="card"><div class="tag purple">Live Project</div><div style="font-size:32px;font-weight:800" class="mono">yuvan-sf/productfind-sentinel</div><p style="color:#94a3b8;margin-top:8px;font-size:20px">Before/After traces, Conversations &amp; resolved Issues</p></div>
            <div class="card"><div class="tag cyan">Open-Weight LLM</div><div style="font-size:32px;font-weight:800" class="mono">openai/gpt-oss-20b</div><p style="color:#94a3b8;margin-top:8px;font-size:20px">With automatic <span class="mono">qwen/qwen3.8-27b</span> 429 fallback</p></div>
          </div>
        </div>
        <div class="footer"><span>DEV Sentry Agent Tracing Challenge</span><span>December 2026</span></div>
        """

    return f"<!DOCTYPE html><html><head><meta charset='utf-8'><style>{common_css}</style></head><body>{body}</body></html>"


async def _record_slide(playwright, scene_id: str, duration_s: float) -> Path:
    html_path = BUILD_DIR / f"{scene_id}.html"
    html_path.write_text(_slide_html(scene_id), encoding="utf-8")
    vid_dir = BUILD_DIR / f"vid_{scene_id}"
    shutil.rmtree(vid_dir, ignore_errors=True)
    vid_dir.mkdir(parents=True, exist_ok=True)

    browser = await playwright.chromium.launch(headless=True)
    ctx = await browser.new_context(
        viewport={"width": 1920, "height": 1080},
        record_video_dir=str(vid_dir),
        record_video_size={"width": 1920, "height": 1080},
    )
    page = await ctx.new_page()
    await page.goto(html_path.as_uri())
    await asyncio.sleep(duration_s + 0.6)
    await ctx.close()
    await browser.close()

    webm = next(vid_dir.glob("*.webm"))
    return webm


async def _record_live_app(playwright, target_dur: float) -> Path:
    port = _pick_free_port()
    env = os.environ.copy()
    env["PORT"] = str(port)
    env["PYTHONUNBUFFERED"] = "1"
    server_proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.server:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    vid_dir = BUILD_DIR / "vid_02_live_app"
    shutil.rmtree(vid_dir, ignore_errors=True)
    vid_dir.mkdir(parents=True, exist_ok=True)

    try:
        # Wait for server health
        import urllib.request
        for _ in range(40):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1.0) as r:
                    if r.status == 200:
                        break
            except Exception:
                await asyncio.sleep(0.3)

        browser = await playwright.chromium.launch(headless=True)
        ctx = await browser.new_context(
            viewport={"width": 1920, "height": 1080},
            record_video_dir=str(vid_dir),
            record_video_size={"width": 1920, "height": 1080},
        )
        page = await ctx.new_page()
        t0 = time.monotonic()
        await page.goto(f"http://127.0.0.1:{port}/", wait_until="networkidle")
        await asyncio.sleep(1.2)

        # Fill search and trigger live multi-agent swarm
        await page.fill("#search-input", "Apple MacBook Pro 16 M1 Max 64GB no out of stock no 404s under $3500")
        await asyncio.sleep(0.7)
        await page.click("#main-search-submit-btn")

        # Wait for results or swarm telemetry to render
        for _ in range(25):
            txt = await page.evaluate("document.body.innerText")
            if "TCO" in txt or "Walmart" in txt or "MacBook" in txt:
                break
            await asyncio.sleep(0.5)
        await asyncio.sleep(2.5)
        await page.evaluate("window.scrollBy({top: 420, behavior: 'smooth'})")
        await asyncio.sleep(2.0)

        # Open Sentinel Concierge and ask grounded question
        await page.click("#sentinel-concierge-launcher")
        await asyncio.sleep(0.7)
        before_count = await page.locator("#concierge-messages .concierge-message.assistant").count()
        await page.fill("#concierge-chat-input", "Summarize the top option's TCO and warranty.")
        await asyncio.sleep(0.4)
        await page.click("#concierge-send-btn")
        for _ in range(20):
            cur_count = await page.locator("#concierge-messages .concierge-message.assistant").count()
            if cur_count > before_count:
                break
            await asyncio.sleep(0.4)
        await asyncio.sleep(3.5)

        elapsed = time.monotonic() - t0
        if elapsed < target_dur:
            await asyncio.sleep(target_dur - elapsed + 0.5)

        await ctx.close()
        await browser.close()
    finally:
        server_proc.terminate()
        try:
            server_proc.wait(timeout=5)
        except Exception:
            server_proc.kill()

    return next(vid_dir.glob("*.webm"))


def _mux_scene(webm_path: Path, mp3_path: Path, dur: float, out_mp4: Path) -> None:
    # Trim or pad video seamlessly to exact voiceover duration + 0.35s tail
    target_t = dur + 0.35
    cmd = [
        FFMPEG, "-y",
        "-i", str(webm_path),
        "-i", str(mp3_path),
        "-filter_complex", f"[0:v]fps=30,scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,tpad=stop_mode=clone:stop_duration=10[v]",
        "-map", "[v]",
        "-map", "1:a",
        "-t", f"{target_t:.2f}",
        "-c:v", "libx264", "-preset", "medium", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "192k",
        str(out_mp4),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"ffmpeg failed on {out_mp4.name}: {res.stderr[-400:]}")


async def main() -> None:
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    print("Generating AI voiceovers via edge-tts...")
    audio_info = {}
    for sc in SCENES:
        mp3, dur = await _generate_tts(sc["id"], sc["narration"])
        audio_info[sc["id"]] = (mp3, dur)
        print(f"  {sc['id']}: {dur:.2f}s")

    segment_mp4s: list[Path] = []
    async with async_playwright() as p:
        for sc in SCENES:
            sid = sc["id"]
            mp3, dur = audio_info[sid]
            print(f"Recording {sid} ({sc['kind']})...")
            if sc["kind"] == "live_app":
                webm = await _record_live_app(p, dur)
            else:
                webm = await _record_slide(p, sid, dur)
            seg = BUILD_DIR / f"{sid}.mp4"
            _mux_scene(webm, mp3, dur, seg)
            segment_mp4s.append(seg)
            print(f"  muxed -> {seg.name}")

    concat_file = BUILD_DIR / "concat.txt"
    concat_file.write_text(
        "\n".join(f"file '{p.as_posix()}'" for p in segment_mp4s),
        encoding="utf-8",
    )
    res = subprocess.run(
        [FFMPEG, "-y", "-f", "concat", "-safe", "0", "-i", str(concat_file), "-c", "copy", str(OUT_MP4)],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f"concat failed: {res.stderr[-400:]}")

    total_dur = _probe_duration(OUT_MP4)
    size_mb = OUT_MP4.stat().st_size / (1024 * 1024)
    print(f"DONE: {OUT_MP4} ({total_dur:.1f}s, {size_mb:.2f} MB)")


if __name__ == "__main__":
    asyncio.run(main())

"""V1.1 Phase D release regression over real MCP (isolated server :8766).

Covers: auth/health/7 tools; real videos of several lengths (short, 6 min,
69 min start/middle/tail, multi-P pages); full-range coverage through several
partial continuations; cache hits; frames/audio; download path. The production
service on :8765 is not touched.

    .venv\\Scripts\\python.exe tests/v11_phase_d_regression.py

Writes reports/evidence/v1.1_phase_d_regression.json.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import io
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PORT = 8766
TOKEN = "phase-d-regression-token"
MCP_URL = f"http://127.0.0.1:{PORT}/mcp"
EVIDENCE = ROOT / "reports" / "evidence" / "v1.1_phase_d_regression.json"
SHORT = "https://www.bilibili.com/video/BV1MUtP6PEnd/"
SIX_MIN = "https://www.bilibili.com/video/BV1JmBEBmE9N/"
LONG = "https://www.bilibili.com/video/BV1V21yzUEZM/"
MULTI = "https://www.bilibili.com/video/BV1qW411N7FU/?p={page}"

RESULTS: list[dict] = []
CHECKS: dict = {}
FAILURES: list[str] = []


def check(name: str, condition: bool, detail) -> None:
    CHECKS[name] = {"pass": bool(condition), "detail": detail}
    if not condition:
        FAILURES.append(name)
    print(f"[{'PASS' if condition else 'FAIL'}] {name}: {json.dumps(detail, ensure_ascii=False)[:400]}")


def start_server() -> subprocess.Popen:
    env = os.environ.copy()
    env.update({
        "BILIVISION_HOST": "127.0.0.1", "BILIVISION_PORT": str(PORT),
        "BILIVISION_PUBLIC_URL": f"http://127.0.0.1:{PORT}",
        "BILIVISION_ALLOWED_HOSTS": "", "BILIVISION_ACCESS_TOKEN": TOKEN,
        "BILIVISION_MAX_VIDEO_SECONDS": "14400",
        "BILIVISION_MAX_VIDEO_BYTES": str(2 * 1024 ** 3),
        "BILIVISION_CACHE_LIMIT_BYTES": str(8 * 1024 ** 3),
        "BILIVISION_TRANSCRIPT_CHUNK_SECONDS": "60",
        "BILIVISION_TRANSCRIPT_MAX_ASR_SECONDS": "60",
        "BILIVISION_TRANSCRIPT_INFERENCE_CONCURRENCY": "1",
        "BILIVISION_TRANSCRIPT_MAX_WAITERS": "2",
    })
    env.pop("BILIVISION_OAUTH_PASSWORD", None)
    (ROOT / "logs").mkdir(parents=True, exist_ok=True)
    process = subprocess.Popen(
        [sys.executable, "-m", "bili_vision.server"], cwd=str(ROOT), env=env,
        stdout=open(ROOT / "logs" / "v11_phase_d_regression.out.log", "wb"),
        stderr=open(ROOT / "logs" / "v11_phase_d_regression.err.log", "wb"),
    )
    deadline = time.time() + 60
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/healthz", timeout=2) as response:
                if response.status == 200:
                    return process
        except Exception:  # noqa: BLE001
            time.sleep(1)
    raise RuntimeError("regression server did not become healthy")


def stop_server(process: subprocess.Popen) -> None:
    subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, text=True)
    time.sleep(1)


def http_status(method: str, url: str, headers: dict, body: bytes | None = None) -> int:
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code


async def scenario(session, name: str, video: str, start: float, end: float | None,
                   expect: dict, timeout: float = 240.0) -> dict:
    from mcp import ClientSession  # noqa: F401

    started = time.perf_counter()
    record: dict = {"name": name, "video": video, "start": start, "end": end}
    try:
        result = await asyncio.wait_for(
            session.call_tool("get_transcript", {"video_url": video, "start": start, "end": end}),
            timeout=timeout,
        )
        elapsed = round(time.perf_counter() - started, 2)
        payload = json.loads(result.content[0].text) if result.content else {}
        timings = payload.get("timings") or {}
        record.update({
            "elapsed": elapsed,
            "status": payload.get("status"),
            "complete": payload.get("complete"),
            "source": payload.get("source"),
            "language": payload.get("language"),
            "cache_hit": payload.get("cache_hit"),
            "segments": len(payload.get("segments") or []),
            "covered": payload.get("covered_ranges"),
            "missing": payload.get("missing_ranges"),
            "next_start": payload.get("next_start"),
            "asr_audio_seconds": timings.get("asr_audio_seconds"),
            "model_init_seconds": timings.get("model_init_seconds"),
            "total_seconds": timings.get("total_seconds"),
            "vad": payload.get("vad"),
            "error": payload.get("error"),
        })
        for key, expected in expect.items():
            if key == "asr_audio_at_least":
                actual = record.get("asr_audio_seconds")
                ok = (actual or 0) >= expected - 0.1
            elif key == "asr_audio_seconds":
                actual = record.get("asr_audio_seconds")
                ok = abs((actual or 0) - expected) <= 0.05
            else:
                actual = record.get(key)
                ok = actual == expected
            check(f"{name}.{key}", bool(ok), {"expected": expected, "actual": actual})
    except Exception as exc:  # noqa: BLE001
        record["error"] = f"{type(exc).__name__}: {exc}"
        check(f"{name}.call", False, record)
    RESULTS.append(record)
    return record


async def frames_and_audio(session) -> None:
    from PIL import Image

    for name, video in (("frames_short", SHORT), ("frames_six_min", SIX_MIN),
                        ("frames_long", LONG), ("frames_multi_p8", MULTI.format(page=8))):
        result = await session.call_tool("get_frames", {"video_url": video, "count": 3, "grid": True})
        images = [block for block in result.content if block.type == "image"]
        image = Image.open(io.BytesIO(base64.b64decode(images[0].data))) if images else None
        check(f"{name}.grid", bool(image) and image.size[0] > 0,
              {"size": list(image.size) if image else None})

    audio = await session.call_tool("get_audio", {"video_url": LONG, "start": 2096, "end": 2106})
    blocks = [block for block in audio.content if block.type == "audio"]
    check("audio.long_segment", len(blocks) == 1 and blocks[0].mimeType == "audio/mpeg",
          {"mime": blocks[0].mimeType if blocks else None})


async def mcp_suite() -> None:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}).encode()
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    check("auth.healthz", http_status("GET", f"http://127.0.0.1:{PORT}/healthz", {}) == 200, "healthz")
    check("auth.no_token_401", http_status("POST", MCP_URL, headers, body) == 401, "no token")
    check("auth.bearer_200",
          http_status("POST", MCP_URL, {**headers, "Authorization": f"Bearer {TOKEN}"}, body) == 200,
          "bearer")
    check("auth.x_api_key_200", http_status("POST", MCP_URL, {**headers, "X-API-Key": TOKEN}, body) == 200,
          "x-api-key")

    async with streamablehttp_client(
        MCP_URL, headers={"Authorization": f"Bearer {TOKEN}"}, timeout=30, sse_read_timeout=3600
    ) as (read_stream, write_stream, _):
        async with ClientSession(read_stream, write_stream, read_timeout_seconds=None) as session:
            await session.initialize()
            tools = await session.list_tools()
            check("tools.seven", len(tools.tools) == 7, sorted(tool.name for tool in tools.tools))
            ping = await session.call_tool("ping", {})
            check("tools.ping", ping.content and ping.content[0].text == "BILIVISION_PROBE_OK", "ping")

            info = json.loads((await session.call_tool("get_video_info", {"video_url": LONG})).content[0].text)
            check("info.long", abs((info.get("duration_seconds") or 0) - 4191.935) < 1.0,
                  {"duration": info.get("duration_seconds"), "limits": info.get("limits")})

            # short video, cold transcript
            await scenario(session, "short_0_20", SHORT, 0.0, 20.0,
                           {"status": "complete", "asr_audio_at_least": 20.0})
            # 6 min video: download + transcript
            await scenario(session, "six_min_0_30", SIX_MIN, 0.0, 30.0,
                           {"status": "complete", "asr_audio_at_least": 30.0})
            # multi-P pages (download rate limit: 3 downloads total in this run)
            await scenario(session, "multi_p8_0_20", MULTI.format(page=8), 0.0, 20.0,
                           {"status": "complete"})
            await scenario(session, "multi_p11_0_20", MULTI.format(page=11), 0.0, 20.0,
                           {"status": "complete"})
            # 69 min: start / middle / tail
            await scenario(session, "long_start_0_60", LONG, 0.0, 60.0,
                           {"status": "complete", "asr_audio_at_least": 60.0})
            await scenario(session, "long_middle_2096_2156", LONG, 2096.0, 2156.0,
                           {"status": "complete", "asr_audio_at_least": 60.0})
            await scenario(session, "long_tail_60", LONG, 4131.9, 4191.9,
                           {"status": "complete", "asr_audio_at_least": 59.0})
            # repeat + subrange: zero new ASR
            await scenario(session, "long_middle_repeat", LONG, 2096.0, 2156.0,
                           {"status": "complete", "asr_audio_seconds": 0.0, "cache_hit": True})
            await scenario(session, "long_middle_subrange", LONG, 2100.0, 2110.0,
                           {"status": "complete", "asr_audio_seconds": 0.0, "cache_hit": True})
            # full coverage through explicit partial continuations (0-240, 60 s budget)
            first = await scenario(session, "continue_0_240_step1", LONG, 0.0, 240.0,
                                   {"status": "partial"})
            next_start = first.get("next_start")
            second = await scenario(session, "continue_step2", LONG, next_start or 120.0, 240.0,
                                    {"status": "partial"})
            next_start2 = second.get("next_start")
            await scenario(session, "continue_step3", LONG, next_start2 or 180.0, 240.0,
                           {"status": "complete"})
            check("continue.progress",
                  (first.get("next_start") or 0) > 0
                  and (second.get("next_start") or 0) > (first.get("next_start") or 0)
                  and (second.get("next_start") or 0) <= 240,
                  {"next1": first.get("next_start"), "next2": second.get("next_start")})

            await frames_and_audio(session)


def clear_transcript_caches() -> list[str]:
    cache_dir = ROOT / "artifacts" / "transcript"
    removed = []
    for key in ("BV1MUtP6PEnd", "BV1JmBEBmE9N", "BV1V21yzUEZM",
                "BV1qW411N7FU_p8", "BV1qW411N7FU_p11"):
        path = cache_dir / f"{key}.v5.transcript.json"
        if path.exists():
            path.unlink()
            removed.append(path.name)
    return removed


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(EVIDENCE))
    args = parser.parse_args()
    started = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    removed = clear_transcript_caches()
    process = start_server()
    try:
        asyncio.run(mcp_suite())
    finally:
        stop_server(process)
    evidence = {
        "schema": 1, "phase": "V1.1-D-regression", "generated_at": started,
        "server": {"port": PORT, "production_touched": False},
        "cleared_caches": removed,
        "videos": {"short": SHORT, "six_min": SIX_MIN, "long": LONG,
                   "multi_p": [MULTI.format(page=8), MULTI.format(page=11)]},
        "scenarios": RESULTS,
        "checks": CHECKS,
        "failures": FAILURES,
        "verdict": "PASS" if not FAILURES else "FAIL",
    }
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"verdict: {evidence['verdict']} failures={FAILURES} -> {out_path}")
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    sys.exit(main())

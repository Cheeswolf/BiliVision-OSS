"""D2 pre-deploy check: the real MCP busy contract for a same-video request.

Starts an isolated server, runs one 60 s ASR, then calls the same range from a
second client while it is running: the bounded video lock must return a
retryable MCP error (not a JSON payload), and a retry after the first call
finishes must hit the cache with 0 s new ASR.

    .venv\\Scripts\\python.exe tests\\v11_phase_d2_busy.py
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

VIDEO = "https://www.bilibili.com/video/BV1V21yzUEZM/"
KEY = "BV1V21yzUEZM"
PORT = 8766
TOKEN = "phase-d2-busy-token"
CACHE = ROOT / "artifacts" / "transcript" / f"{KEY}.v5.transcript.json"
OUT = ROOT / "reports" / "evidence" / "v1.1_d2_busy.json"
RANGE = (3000.0, 3060.0)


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
        "BILIVISION_TRANSCRIPT_VIDEO_LOCK_TIMEOUT_SECONDS": "5",
    })
    env.pop("BILIVISION_OAUTH_PASSWORD", None)
    (ROOT / "logs").mkdir(parents=True, exist_ok=True)
    process = subprocess.Popen(
        [sys.executable, "-m", "bili_vision.server"], cwd=str(ROOT), env=env,
        stdout=open(ROOT / "logs" / "v11_d2_busy.out.log", "wb"),
        stderr=open(ROOT / "logs" / "v11_d2_busy.err.log", "wb"),
    )
    deadline = time.time() + 60
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/healthz", timeout=2) as response:
                if response.status == 200:
                    return process
        except Exception:  # noqa: BLE001
            time.sleep(1)
    raise RuntimeError("busy test server did not become healthy")


def stop_server(process: subprocess.Popen) -> None:
    subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, text=True)
    time.sleep(1)


async def call(timeout: float = 240.0) -> dict:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    started = time.perf_counter()
    async with streamablehttp_client(
        f"http://127.0.0.1:{PORT}/mcp", headers={"Authorization": f"Bearer {TOKEN}"},
        timeout=30, sse_read_timeout=3600,
    ) as (read_stream, write_stream, _):
        async with ClientSession(read_stream, write_stream, read_timeout_seconds=None) as session:
            await session.initialize()
            try:
                result = await asyncio.wait_for(
                    session.call_tool("get_transcript",
                                      {"video_url": VIDEO, "start": RANGE[0], "end": RANGE[1]}),
                    timeout=timeout,
                )
            except asyncio.TimeoutError:
                return {"kind": "timeout", "elapsed": round(time.perf_counter() - started, 2)}
            except Exception as exc:  # noqa: BLE001 - MCP tool errors arrive as exceptions
                return {
                    "kind": "mcp_error",
                    "error_type": type(exc).__name__,
                    "error_text": str(exc)[:400],
                    "elapsed": round(time.perf_counter() - started, 2),
                }
            texts = [block.text for block in result.content if block.type == "text"]
            raw = texts[0] if texts else ""
            if getattr(result, "isError", False):
                return {
                    "kind": "tool_error",
                    "is_error": True,
                    "error_text": raw[:400],
                    "elapsed": round(time.perf_counter() - started, 2),
                }
            payload = json.loads(raw) if raw else {}
            return {
                "kind": "json",
                "is_error": False,
                "payload": payload,
                "elapsed": round(time.perf_counter() - started, 2),
            }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(OUT))
    args = parser.parse_args()
    if CACHE.exists():
        CACHE.unlink()
    started = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    process = start_server()
    results: dict = {}
    try:
        def first():
            results["first"] = asyncio.run(call(timeout=180))

        thread = threading.Thread(target=first)
        thread.start()
        time.sleep(3.0)
        results["busy"] = asyncio.run(call(timeout=120))
        thread.join(timeout=240)
        results["retry"] = asyncio.run(call(timeout=120))
    finally:
        stop_server(process)

    busy = results.get("busy", {})
    retry = results.get("retry", {})
    payload = retry.get("payload") or {}
    checks = {
        "first_complete": (results.get("first", {}).get("payload") or {}).get("status") == "complete",
        "busy_is_mcp_error": busy.get("kind") in {"mcp_error", "tool_error"} and busy.get("is_error") is True,
        "busy_text_mentions_video": "another transcript request" in (busy.get("error_text") or "").lower(),
        "retry_cache_hit": retry.get("kind") == "json"
        and (payload.get("timings") or {}).get("asr_audio_seconds") == 0.0
        and payload.get("status") == "complete",
    }
    evidence = {
        "schema": 1, "phase": "V1.1-D2-busy", "generated_at": started,
        "range": list(RANGE), "video_url": VIDEO,
        "first": {k: v for k, v in (results.get("first") or {}).items() if k != "payload"}
        | {"status": (results.get("first", {}).get("payload") or {}).get("status")},
        "busy": busy,
        "retry": {k: v for k, v in retry.items() if k != "payload"}
        | {"status": payload.get("status"),
           "asr_audio_seconds": (payload.get("timings") or {}).get("asr_audio_seconds")},
        "checks": checks,
        "verdict": "PASS" if all(checks.values()) else "FAIL",
    }
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(evidence, ensure_ascii=False, indent=2))
    return 0 if evidence["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())

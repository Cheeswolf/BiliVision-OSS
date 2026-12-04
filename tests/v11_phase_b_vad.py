"""V1.1 Phase B: real VAD-segmented path on the 69-minute video.

The 60 s default chunk uses the SenseVoice single-pass path; this run configures
an isolated dev server with a 90 s chunk so the VAD path is exercised on real
audio (chunk > BILIVISION_SHORT_AUDIO_SECONDS), then checks that every
discovered range was processed (no [:400] truncation) and the timestamps are
absolute.

    .venv\\Scripts\\python.exe tests\\v11_phase_b_vad.py
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
PORT = 8766
TOKEN = "phaseb-vad-token"
VIDEO = "https://www.bilibili.com/video/BV1V21yzUEZM/"
KEY = "BV1V21yzUEZM"
EVIDENCE = ROOT / "reports" / "evidence" / "v1.1_phase_b_vad.json"


def start_server() -> subprocess.Popen:
    env = os.environ.copy()
    env.update({
        "BILIVISION_HOST": "127.0.0.1", "BILIVISION_PORT": str(PORT),
        "BILIVISION_PUBLIC_URL": f"http://127.0.0.1:{PORT}",
        "BILIVISION_ALLOWED_HOSTS": "", "BILIVISION_ACCESS_TOKEN": TOKEN,
        "BILIVISION_MAX_VIDEO_SECONDS": "14400",
        "BILIVISION_MAX_VIDEO_BYTES": str(2 * 1024 ** 3),
        "BILIVISION_CACHE_LIMIT_BYTES": str(8 * 1024 ** 3),
        "BILIVISION_TRANSCRIPT_CHUNK_SECONDS": "90",
        "BILIVISION_TRANSCRIPT_MAX_ASR_SECONDS": "180",
    })
    env.pop("BILIVISION_OAUTH_PASSWORD", None)
    (ROOT / "logs").mkdir(parents=True, exist_ok=True)
    process = subprocess.Popen(
        [sys.executable, "-m", "bili_vision.server"], cwd=str(ROOT), env=env,
        stdout=open(ROOT / "logs" / "v11_phase_b_vad.out.log", "wb"),
        stderr=open(ROOT / "logs" / "v11_phase_b_vad.err.log", "wb"),
    )
    deadline = time.time() + 60
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/healthz", timeout=2) as response:
                if response.status == 200:
                    return process
        except Exception:  # noqa: BLE001
            time.sleep(1)
    raise RuntimeError("VAD test server did not become healthy")


async def run() -> dict:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    cache = ROOT / "artifacts" / "transcript" / f"{KEY}.v4.transcript.json"
    if cache.exists():
        cache.unlink()
    async with streamablehttp_client(
        f"http://127.0.0.1:{PORT}/mcp", headers={"Authorization": f"Bearer {TOKEN}"},
        timeout=30, sse_read_timeout=1200,
    ) as (read_stream, write_stream, _):
        async with ClientSession(read_stream, write_stream, read_timeout_seconds=None) as session:
            await session.initialize()
            started = time.perf_counter()
            result = await session.call_tool(
                "get_transcript", {"video_url": VIDEO, "start": 900.0, "end": 990.0}
            )
            elapsed = round(time.perf_counter() - started, 2)
            payload = json.loads(result.content[0].text)
    return {"elapsed_seconds": elapsed, "payload": payload,
            "is_error": bool(getattr(result, "isError", False))}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(EVIDENCE))
    args = parser.parse_args()
    process = start_server()
    try:
        outcome = asyncio.run(run())
    finally:
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                       capture_output=True, text=True)
        time.sleep(1)
    payload = outcome["payload"]
    diagnostics = payload.get("vad") or {}
    segments = payload.get("segments") or []
    checks = {
        "no_error": outcome["is_error"] is False,
        "complete": payload.get("complete") is True,
        "asr_audio_90": abs((payload.get("timings", {}).get("asr_audio_seconds") or 0) - 90.0) <= 1.0,
        "vad_used": diagnostics.get("ranges_discovered", 0) > 0,
        "vad_all_processed": diagnostics.get("ranges_processed") == diagnostics.get("ranges_discovered"),
        "vad_none_skipped": diagnostics.get("ranges_skipped") == 0,
        "segments_present": len(segments) > 0,
        "timestamps_in_range": all(900.0 <= seg["start"] <= seg["end"] <= 990.5 for seg in segments),
        "vad_seconds_positive": (payload.get("timings", {}).get("vad_seconds") or 0) > 0,
    }
    evidence = {
        "schema": 1, "phase": "V1.1-B-vad",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "server": {"port": PORT, "chunk_seconds": 90, "max_asr_seconds": 180},
        "elapsed_seconds": outcome["elapsed_seconds"],
        "timings": payload.get("timings"),
        "vad": diagnostics,
        "segments_count": len(segments),
        "segment_bounds": [segments[0]["start"], segments[-1]["end"]] if segments else None,
        "checks": checks,
        "verdict": "PASS" if all(checks.values()) else "FAIL",
    }
    if segments:
        print(f"sample: {segments[0]['start']}-{segments[-1]['end']} "
              f"{segments[0]['text'][:40]!r} ... {segments[-1]['text'][:40]!r}")
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: evidence[key] for key in ("elapsed_seconds", "timings", "vad",
                                                     "segments_count", "segment_bounds", "checks")},
                     ensure_ascii=False, indent=2))
    print(f"verdict: {evidence['verdict']} -> {out_path}")
    return 0 if evidence["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())


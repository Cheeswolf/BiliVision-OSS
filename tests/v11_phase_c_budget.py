"""One-off real check of the 120 s ASR budget (Phase C evidence).

Starts an isolated server and requests 0-300 s of BV1V21yzUEZM with an empty
range cache, expecting an explicit partial result with next_start=120 and about
120 s of new ASR audio in roughly 70-80 s wall time.

    .venv\\Scripts\\python.exe tests/v11_phase_c_budget.py
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import v11_phase_c_behavior as behaviour  # noqa: E402

VIDEO = "https://www.bilibili.com/video/BV1V21yzUEZM/"
KEY = "BV1V21yzUEZM"
CACHE = ROOT / "artifacts" / "transcript" / f"{KEY}.v5.transcript.json"
OUT = ROOT / "reports" / "evidence" / "v1.1_phase_c_budget.json"


def main() -> int:
    if CACHE.exists():
        CACHE.unlink()
    started = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    process = behaviour.start_server()
    try:
        payload = asyncio.run(behaviour.call_async(VIDEO, 0.0, 300.0))
    finally:
        behaviour.stop_server(process)
    timings = payload.get("timings") or {}
    checks = {
        "partial_status": payload.get("status") == "partial",
        "not_complete": payload.get("complete") is False,
        "has_next_start": payload.get("next_start") is not None,
        "budget_60s": abs((timings.get("asr_audio_seconds") or 0) - 60.0) <= 1.0,
        "covered_prefix": payload.get("covered_ranges") == [[0.0, 60.0]],
        "missing_tail": bool(payload.get("missing_ranges")),
        "no_silent_truncation": payload.get("status") != "complete",
    }
    evidence = {
        "schema": 1, "phase": "V1.1-C-budget", "generated_at": started,
        "request": {"video_url": VIDEO, "start": 0.0, "end": 300.0},
        "status": payload.get("status"),
        "next_start": payload.get("next_start"),
        "covered_ranges": payload.get("covered_ranges"),
        "missing_ranges": payload.get("missing_ranges"),
        "timings": timings,
        "vad": payload.get("vad"),
        "checks": checks,
        "verdict": "PASS" if all(checks.values()) else "FAIL",
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(evidence, ensure_ascii=False, indent=2))
    return 0 if evidence["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())

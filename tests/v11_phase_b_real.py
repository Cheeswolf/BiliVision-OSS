"""V1.1 Phase B real MCP runs on the 69-minute video (isolated dev server).

Starts a dev server on 127.0.0.1:8766 with a static token, then calls
``get_transcript`` through a real MCP client with the media already cached:

  * 2096-2156 cold (model cold, transcript cache empty), repeated three times
    with the v4 cache removed between runs;
  * the same range again (warm transcript cache), plus a subrange and an
    overlapping range that only needs the 4 s gap;
  * 0-60, 1800-1860 and the final 60 s;
  * a long request 0-300 that must return partial + next_start, then continue;
  * end=None on the short default video.

It also asserts that the new pipeline never creates a full-video WAV and leaves
no temporary files behind. The production service on :8765 is not touched.

    .venv\\Scripts\\python.exe tests\\v11_phase_b_real.py

Writes reports/evidence/v1.1_phase_b_real.json.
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

VIDEO = "https://www.bilibili.com/video/BV1V21yzUEZM/"
SHORT_VIDEO = "https://b23.tv/gXjTO7A"
KEY = "BV1V21yzUEZM"
PORT = 8766
TOKEN = "phaseb-local-token"
CACHE_V4 = ROOT / "artifacts" / "transcript"
AUDIO_DIR = ROOT / "artifacts" / "audio"
TMP_DIR = ROOT / "artifacts" / "tmp"
EVIDENCE = ROOT / "reports" / "evidence" / "v1.1_phase_b_real.json"
RESULTS: list[dict] = []
FAILURES: list[str] = []


def clear_v4_cache() -> None:
    path = CACHE_V4 / f"{KEY}.v4.transcript.json"
    if path.exists():
        path.unlink()


async def call(session, tool: str, arguments: dict, timeout: float = 240.0) -> dict:
    from mcp import ClientSession  # noqa: F401  (type only)

    started = time.perf_counter()
    outcome: dict = {"tool": tool, "arguments": arguments}
    try:
        result = await asyncio.wait_for(session.call_tool(tool, arguments), timeout=timeout)
        outcome["elapsed_seconds"] = round(time.perf_counter() - started, 2)
        outcome["is_error"] = bool(getattr(result, "isError", False))
        texts = [block.text for block in result.content if block.type == "text"]
        raw = texts[0] if texts else ""
        outcome["payload"] = json.loads(raw) if raw else None
        outcome["raw_length"] = len(raw)
    except asyncio.TimeoutError:
        outcome["elapsed_seconds"] = round(time.perf_counter() - started, 2)
        outcome["is_error"] = True
        outcome["timeout"] = True
        outcome["payload"] = None
    except Exception as exc:  # noqa: BLE001
        outcome["elapsed_seconds"] = round(time.perf_counter() - started, 2)
        outcome["is_error"] = True
        outcome["error"] = f"{type(exc).__name__}: {exc}"
        outcome["payload"] = None
    return outcome


def summarize(name: str, outcome: dict, expect: dict, checks: dict) -> None:
    payload = outcome.get("payload") or {}
    timings = payload.get("timings") or {}
    segments = payload.get("segments") or []
    record = {
        "name": name,
        "arguments": outcome["arguments"],
        "elapsed_seconds": outcome.get("elapsed_seconds"),
        "is_error": outcome.get("is_error"),
        "timeout": outcome.get("timeout", False),
        "error": outcome.get("error"),
        "status": payload.get("status"),
        "complete": payload.get("complete"),
        "source": payload.get("source"),
        "cache_hit": payload.get("cache_hit"),
        "covered_ranges": payload.get("covered_ranges"),
        "missing_ranges": payload.get("missing_ranges"),
        "next_start": payload.get("next_start"),
        "effective_start": payload.get("effective_start"),
        "effective_end": payload.get("effective_end"),
        "segments_count": len(segments),
        "segment_bounds": (
            [segments[0]["start"], segments[-1]["end"]] if segments else None
        ),
        "segments_sorted": all(
            segments[index]["start"] <= segments[index + 1]["start"]
            for index in range(len(segments) - 1)
        ),
        "asr_audio_seconds": timings.get("asr_audio_seconds"),
        "model_init_seconds": timings.get("model_init_seconds"),
        "extract_seconds": timings.get("extract_seconds"),
        "vad_seconds": timings.get("vad_seconds"),
        "asr_seconds": timings.get("asr_seconds"),
        "total_seconds": timings.get("total_seconds"),
        "vad": payload.get("vad"),
    }
    if segments:
        print(f"  sample: {segments[0]['start']}-{segments[-1]['end']} "
              f"{segments[0]['text'][:40]!r} ... {segments[-1]['text'][:40]!r}")
    RESULTS.append(record)

    for check_name, condition in checks.items():
        if not condition:
            FAILURES.append(f"{name}:{check_name}")
            print(f"  [FAIL] {name}:{check_name}")
    print(f"  {name}: status={record['status']} complete={record['complete']} "
          f"asr_audio={record['asr_audio_seconds']} elapsed={record['elapsed_seconds']}s")


def require_fields(payload: dict) -> bool:
    required = {"video_id", "source", "language", "start", "end", "segments", "full_text",
                "complete", "status", "covered_ranges", "missing_ranges", "next_start",
                "cache_hit", "effective_start", "effective_end", "timings"}
    return required.issubset(payload.keys())


def start_server() -> subprocess.Popen:
    env = os.environ.copy()
    env.update({
        "BILIVISION_HOST": "127.0.0.1",
        "BILIVISION_PORT": str(PORT),
        "BILIVISION_PUBLIC_URL": f"http://127.0.0.1:{PORT}",
        "BILIVISION_ALLOWED_HOSTS": "",
        "BILIVISION_ACCESS_TOKEN": TOKEN,
        "BILIVISION_MAX_VIDEO_SECONDS": "14400",
        "BILIVISION_MAX_VIDEO_BYTES": str(2 * 1024 ** 3),
        "BILIVISION_CACHE_LIMIT_BYTES": str(8 * 1024 ** 3),
        "BILIVISION_TRANSCRIPT_MAX_ASR_SECONDS": "120",
        "BILIVISION_TRANSCRIPT_CHUNK_SECONDS": "60",
    })
    env.pop("BILIVISION_OAUTH_PASSWORD", None)
    (ROOT / "logs").mkdir(parents=True, exist_ok=True)
    process = subprocess.Popen(
        [sys.executable, "-m", "bili_vision.server"],
        cwd=str(ROOT),
        env=env,
        stdout=open(ROOT / "logs" / "v11_phase_b_server.out.log", "wb"),
        stderr=open(ROOT / "logs" / "v11_phase_b_server.err.log", "wb"),
    )
    deadline = time.time() + 60
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/healthz", timeout=2) as response:
                if response.status == 200:
                    return process
        except Exception:  # noqa: BLE001
            time.sleep(1)
    raise RuntimeError("dev MCP server did not become healthy")


def ranges_close(actual, expected, tolerance: float = 0.15) -> bool:
    if not actual or len(actual) != len(expected):
        return False
    return all(abs(float(a[0]) - float(b[0])) <= tolerance and
               abs(float(a[1]) - float(b[1])) <= tolerance
               for a, b in zip(actual, expected))


async def run_scenarios() -> None:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async with streamablehttp_client(
        f"http://127.0.0.1:{PORT}/mcp",
        headers={"Authorization": f"Bearer {TOKEN}"},
        timeout=30,
        sse_read_timeout=3600,
    ) as (read_stream, write_stream, _):
        async with ClientSession(read_stream, write_stream, read_timeout_seconds=None) as session:
            await session.initialize()

            # --- key 60 s range: three cold runs ---------------------------
            for index in (1, 2, 3):
                clear_v4_cache()
                outcome = await call(session, "get_transcript",
                                     {"video_url": VIDEO, "start": 2096, "end": 2156})
                payload = outcome.get("payload") or {}
                summarize(f"key60_cold_{index}", outcome, {}, {
                    "no_error": outcome.get("is_error") is False,
                    "fields": require_fields(payload),
                    "complete": payload.get("complete") is True,
                    "status": payload.get("status") == "complete",
                    "asr_audio_60": abs((payload.get("timings", {}).get("asr_audio_seconds") or 0) - 60.0) <= 0.2,
                    "covered": ranges_close(payload.get("covered_ranges"), [[2096.0, 2156.0]]),
                    "bounds": all(2096.0 <= seg["start"] <= seg["end"] <= 2156.5
                                  for seg in payload.get("segments") or []),
                })

            # --- warm cache, subrange, overlapping gap --------------------
            outcome = await call(session, "get_transcript",
                                 {"video_url": VIDEO, "start": 2096, "end": 2156})
            payload = outcome.get("payload") or {}
            summarize("key60_cache_warm", outcome, {}, {
                "no_error": outcome.get("is_error") is False,
                "asr_zero": payload.get("timings", {}).get("asr_audio_seconds") == 0.0,
                "cache_hit": payload.get("cache_hit") is True,
                "complete": payload.get("complete") is True,
            })

            outcome = await call(session, "get_transcript",
                                 {"video_url": VIDEO, "start": 2100, "end": 2110})
            payload = outcome.get("payload") or {}
            summarize("key60_subrange", outcome, {}, {
                "no_error": outcome.get("is_error") is False,
                "asr_zero": payload.get("timings", {}).get("asr_audio_seconds") == 0.0,
                "cache_hit": payload.get("cache_hit") is True,
                "complete": payload.get("complete") is True,
            })

            outcome = await call(session, "get_transcript",
                                 {"video_url": VIDEO, "start": 2100, "end": 2160})
            payload = outcome.get("payload") or {}
            summarize("key60_overlap_gap", outcome, {}, {
                "no_error": outcome.get("is_error") is False,
                "asr_gap_4s": abs((payload.get("timings", {}).get("asr_audio_seconds") or 0) - 4.0) <= 0.2,
                "complete": payload.get("complete") is True,
                "covered": ranges_close(payload.get("covered_ranges"), [[2100.0, 2160.0]]),
            })

            # --- other cold ranges ---------------------------------------
            for name, start, end in (("range_0_60", 0.0, 60.0),
                                     ("range_1800_1860", 1800.0, 1860.0),
                                     ("range_tail_60", 4131.9, 4191.9)):
                outcome = await call(session, "get_transcript",
                                     {"video_url": VIDEO, "start": start, "end": end})
                payload = outcome.get("payload") or {}
                summarize(name, outcome, {}, {
                    "no_error": outcome.get("is_error") is False,
                    "complete": payload.get("complete") is True,
                    "asr_audio_60": abs((payload.get("timings", {}).get("asr_audio_seconds") or 0) - 60.0) <= 1.0,
                })

            # --- long request: partial + continuation ---------------------
            outcome = await call(session, "get_transcript",
                                 {"video_url": VIDEO, "start": 0.0, "end": 300.0})
            payload = outcome.get("payload") or {}
            summarize("long_0_300_partial", outcome, {}, {
                "no_error": outcome.get("is_error") is False,
                "partial": payload.get("complete") is False and payload.get("status") == "partial",
                "budget": abs((payload.get("timings", {}).get("asr_audio_seconds") or 0) - 120.0) <= 1.0,
                "has_next": payload.get("next_start") is not None,
                "missing": bool(payload.get("missing_ranges")),
            })
            next_start = payload.get("next_start") or 300.0

            outcome = await call(session, "get_transcript",
                                 {"video_url": VIDEO, "start": next_start, "end": 300.0})
            payload = outcome.get("payload") or {}
            summarize("long_continue", outcome, {}, {
                "no_error": outcome.get("is_error") is False,
                "covered_from_next": payload.get("effective_start") == next_start,
                "budget": abs((payload.get("timings", {}).get("asr_audio_seconds") or 0) - 120.0) <= 1.0,
            })

            # --- end=None on the short video ------------------------------
            outcome = await call(session, "get_transcript",
                                 {"video_url": SHORT_VIDEO, "start": 0.0, "end": None})
            payload = outcome.get("payload") or {}
            summarize("short_video_end_none", outcome, {}, {
                "no_error": outcome.get("is_error") is False,
                "complete": payload.get("complete") is True,
                "end_null": payload.get("end") is None,
                "has_segments": len(payload.get("segments") or []) > 0,
            })


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(EVIDENCE))
    args = parser.parse_args()
    started = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    started_clock = time.perf_counter()

    full_wav = AUDIO_DIR / f"{KEY}.wav"
    wav_before = full_wav.exists()
    leftovers_before = sorted(path.name for path in TMP_DIR.glob("*")) if TMP_DIR.exists() else []
    process = start_server()
    try:
        asyncio.run(run_scenarios())
    finally:
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                       capture_output=True, text=True)
        time.sleep(1)

    residue_full_wav = full_wav.exists() and not wav_before
    leftovers_after = sorted(path.name for path in TMP_DIR.glob("*")) if TMP_DIR.exists() else []
    cache_path = CACHE_V4 / f"{KEY}.v4.transcript.json"
    cache_payload = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}

    if residue_full_wav:
        FAILURES.append("full_video_wav_created")
    if leftovers_after:
        FAILURES.append("temp_files_left")

    evidence = {
        "schema": 1,
        "phase": "V1.1-B-real",
        "generated_at": started,
        "elapsed_seconds": round(time.perf_counter() - started_clock, 1),
        "video_url": VIDEO,
        "short_video_url": SHORT_VIDEO,
        "server": {"host": "127.0.0.1", "port": PORT, "isolated": True,
                   "production_port_8765": "not touched"},
        "environment": {
            "python": sys.version.split()[0],
            "limits": {"MAX_VIDEO_SECONDS": os.environ.get("BILIVISION_MAX_VIDEO_SECONDS", "14400"),
                       "TRANSCRIPT_CHUNK_SECONDS": 60, "TRANSCRIPT_MAX_ASR_SECONDS": 120},
        },
        "integrity": {
            "full_video_wav_before": wav_before,
            "full_video_wav_created": residue_full_wav,
            "tmp_files_before": leftovers_before,
            "tmp_files_after": leftovers_after,
            "cache_intervals": len(cache_payload.get("intervals") or []),
            "cache_schema": cache_payload.get("schema"),
        },
        "runs": RESULTS,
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



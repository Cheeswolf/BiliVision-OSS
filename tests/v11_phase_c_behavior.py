"""V1.1 Phase C behaviour tests (real model, isolated server :8766).

Sections:
  * language   - SenseVoice automatic language ID on the installed English and
                 Chinese test WAVs through the engine's decoder;
  * whisper    - whether the local faster-whisper fallback can actually run on
                 this CPU (CTranslate2 needs AVX2; the Tremont Celeron has none);
  * fault      - real controlled SenseVoice failure (model file renamed): the
                 engine must fall back, report both engine errors and keep the
                 MCP server alive;
  * concurrency- one 60 s ASR running while another video's cached transcript
                 and get_video_info are requested, plus a duplicate request of
                 the same gap (single-flight + cache).

    .venv\\Scripts\\python.exe tests\\v11_phase_c_behavior.py

Writes reports/evidence/v1.1_phase_c_behavior.json.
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

from bili_vision import on_demand as od  # noqa: E402

VIDEO = "https://www.bilibili.com/video/BV1V21yzUEZM/"
SHORT_VIDEO = "https://b23.tv/gXjTO7A"
KEY = "BV1V21yzUEZM"
PORT = 8766
TOKEN = "phasec-behavior-token"
CACHE = ROOT / "artifacts" / "transcript" / f"{KEY}.v5.transcript.json"
EVIDENCE = ROOT / "reports" / "evidence" / "v1.1_phase_c_behavior.json"
CHECKS: dict = {}
FAILURES: list[str] = []


def check(name: str, condition: bool, detail) -> None:
    CHECKS[name] = {"pass": bool(condition), "detail": detail}
    if not condition:
        FAILURES.append(name)
    print(f"[{'PASS' if condition else 'FAIL'}] {name}: {json.dumps(detail, ensure_ascii=False)[:500]}")


def start_server(extra_env: dict | None = None) -> subprocess.Popen:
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
    if extra_env:
        env.update(extra_env)
    (ROOT / "logs").mkdir(parents=True, exist_ok=True)
    process = subprocess.Popen(
        [sys.executable, "-m", "bili_vision.server"], cwd=str(ROOT), env=env,
        stdout=open(ROOT / "logs" / "v11_phase_c_behaviour.out.log", "wb"),
        stderr=open(ROOT / "logs" / "v11_phase_c_behaviour.err.log", "wb"),
    )
    deadline = time.time() + 60
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/healthz", timeout=2) as response:
                if response.status == 200:
                    return process
        except Exception:  # noqa: BLE001
            time.sleep(1)
    raise RuntimeError("behaviour server did not become healthy")


def stop_server(process: subprocess.Popen) -> None:
    subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, text=True)
    time.sleep(1)


async def call_async(video: str, start: float, end: float | None, timeout: float = 240.0) -> dict:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    wall = time.perf_counter()
    async with streamablehttp_client(
        f"http://127.0.0.1:{PORT}/mcp", headers={"Authorization": f"Bearer {TOKEN}"},
        timeout=30, sse_read_timeout=3600,
    ) as (read_stream, write_stream, _):
        async with ClientSession(read_stream, write_stream, read_timeout_seconds=None) as session:
            await session.initialize()
            result = await asyncio.wait_for(
                session.call_tool("get_transcript", {"video_url": video, "start": start, "end": end}),
                timeout=timeout,
            )
    payload = json.loads(result.content[0].text)
    payload["_wall_seconds"] = round(time.perf_counter() - wall, 2)
    return payload


def call_tool(tool: str, arguments: dict, timeout: float = 120.0) -> dict:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async def run():
        wall = time.perf_counter()
        async with streamablehttp_client(
            f"http://127.0.0.1:{PORT}/mcp", headers={"Authorization": f"Bearer {TOKEN}"},
            timeout=30, sse_read_timeout=3600,
        ) as (read_stream, write_stream, _):
            async with ClientSession(read_stream, write_stream, read_timeout_seconds=None) as session:
                await session.initialize()
                result = await asyncio.wait_for(session.call_tool(tool, arguments), timeout=timeout)
        payload = json.loads(result.content[0].text) if result.content and result.content[0].text else {}
        return payload, round(time.perf_counter() - wall, 2)

    return asyncio.run(run())


def language_section() -> dict:
    model_dir = od.SENSEVOICE_DIR / "test_wavs"
    recognizer = od.MODELS.sensevoice()
    results = {}
    for name, expected in (("en.wav", "en"), ("zh.wav", "zh")):
        sample_rate, samples = od._load_wav(model_dir / name)
        duration = len(samples) / sample_rate
        segments, language = od._decode_sensevoice_range(recognizer, samples, sample_rate, 0.0, duration)
        results[name] = {
            "language": language,
            "segments": len(segments),
            "text_chars": sum(len(item["text"]) for item in segments),
            "seconds": round(duration, 2),
        }
        check(f"language.{name}", language == expected and bool(segments), results[name])
    check("language.policy_auto", od.CACHE_CONFIG.get("language_policy") == "auto",
          {"policy": od.CACHE_CONFIG.get("language_policy")})
    return results


def whisper_section() -> dict:
    supported = od._cpu_supports_avx2()
    outcome = {"cpu_avx2": supported, "real_whisper": "BLOCKED" if not supported else "NOT RUN"}
    if supported:
        try:
            model = od.MODELS.whisper()
            sample_rate, samples = od._load_wav(
                od.SENSEVOICE_DIR / "test_wavs" / "en.wav")
            pieces, info = model.transcribe(samples, language=None, beam_size=1, vad_filter=False)
            text = "".join(piece.text for piece in pieces)
            outcome.update({"real_whisper": "PASS", "language": getattr(info, "language", None),
                            "text_chars": len(text.strip())})
            check("whisper.real_smoke", bool(text.strip()), outcome)
        except Exception as exc:  # noqa: BLE001
            outcome.update({"real_whisper": "FAIL", "error": f"{type(exc).__name__}: {exc}"})
            check("whisper.real_smoke", False, outcome)
    else:
        try:
            od.MODELS.whisper()
            outcome["error"] = "expected TranscriptEngineError, none raised"
        except od.TranscriptEngineError as exc:
            outcome["error"] = str(exc)
            outcome["clean_error"] = "AVX2" in str(exc)
        check("whisper.unsupported_clean_error",
              outcome.get("clean_error") is True and outcome["real_whisper"] == "BLOCKED",
              outcome)
    outcome["models"] = od.MODELS.snapshot()
    return outcome


def fallback_fault_section() -> dict:
    model_path = od.SENSEVOICE_DIR / "model.int8.onnx"
    backup = model_path.with_suffix(".onnx.bak")
    if CACHE.exists():
        CACHE.unlink()
    if backup.exists():
        backup.unlink()
    model_path.rename(backup)
    process = None
    outcome: dict = {}
    try:
        process = start_server()
        payload = asyncio.run(call_async(VIDEO, 2096.0, 2156.0))
        health = urllib.request.urlopen(f"http://127.0.0.1:{PORT}/healthz", timeout=5).status
        outcome = {
            "status": payload.get("status"),
            "error_class": payload.get("error_class"),
            "error": (payload.get("error") or "")[:300],
            "health_after": health,
            "cache_written": CACHE.exists(),
        }
        check("fallback.real_fault_graceful",
              payload.get("status") == "error"
              and "both ASR engines failed" in (payload.get("error") or "")
              and "AVX2" in (payload.get("error") or "")
              and health == 200 and not CACHE.exists(),
              outcome)
    finally:
        if process is not None:
            stop_server(process)
        if backup.exists():
            backup.rename(model_path)
    return outcome


def concurrency_section() -> dict:
    if CACHE.exists():
        CACHE.unlink()
    process = start_server()
    outcome: dict = {}
    try:
        # warm the short video transcript cache first (different video)
        warm = asyncio.run(call_async(SHORT_VIDEO, 0.0, 20.0))
        short_cache_ok = warm.get("status") in {"complete", "partial"}
        results: dict = {}

        def worker(name, function):
            try:
                results[name] = function()
            except Exception as exc:  # noqa: BLE001
                results[name] = {"_error": f"{type(exc).__name__}: {exc}"}

        long_thread = threading.Thread(
            target=worker, args=("long_asr", lambda: asyncio.run(call_async(VIDEO, 3000.0, 3060.0))),
            daemon=True,
        )
        long_thread.start()
        time.sleep(2.0)  # let the ASR start and hold the inference slot

        other_cache_thread = threading.Thread(
            target=worker, args=("other_video_cache", lambda: asyncio.run(call_async(SHORT_VIDEO, 0.0, 20.0))),
            daemon=True,
        )
        duplicate_thread = threading.Thread(
            target=worker, args=("duplicate_gap", lambda: asyncio.run(call_async(VIDEO, 3000.0, 3060.0))),
            daemon=True,
        )
        tool_thread = threading.Thread(
            target=worker, args=("video_info", lambda: call_tool("get_video_info", {"video_url": SHORT_VIDEO})),
            daemon=True,
        )

        def healthz_probe():
            started = time.perf_counter()
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/healthz", timeout=10) as response:
                body = response.read().decode("utf-8", "replace")
            return {"status": response.status, "wall": round(time.perf_counter() - started, 2), "body": body}

        health_thread = threading.Thread(target=worker, args=("healthz", healthz_probe), daemon=True)
        other_cache_thread.start()
        duplicate_thread.start()
        tool_thread.start()
        health_thread.start()

        long_thread.join(timeout=240)
        duplicate_thread.join(timeout=240)
        duplicate_first = results.get("duplicate_gap", {})
        duplicate_retry = None
        busy_first = (
            "_error" in duplicate_first
            or duplicate_first.get("error_class") == "TranscriptBusyError"
            or duplicate_first.get("status") == "error"
        )
        if busy_first:
            duplicate_retry = asyncio.run(call_async(VIDEO, 3000.0, 3060.0))
        other_cache_thread.join(timeout=60)
        tool_thread.join(timeout=60)
        health_thread.join(timeout=60)

        long_payload = results.get("long_asr", {})
        other_payload = results.get("other_video_cache", {})
        duplicate_payload = results.get("duplicate_gap", {})
        info_payload = results.get("video_info", {})
        outcome = {
            "long": {"status": long_payload.get("status"),
                     "wall": long_payload.get("_wall_seconds"),
                     "asr_audio": (long_payload.get("timings") or {}).get("asr_audio_seconds")},
            "other_video_cache": {"status": other_payload.get("status"),
                                  "wall": other_payload.get("_wall_seconds"),
                                  "asr_audio": (other_payload.get("timings") or {}).get("asr_audio_seconds")},
            "duplicate_gap": {"status": duplicate_payload.get("status"),
                              "wall": duplicate_payload.get("_wall_seconds"),
                              "asr_audio": (duplicate_payload.get("timings") or {}).get("asr_audio_seconds"),
                              "cache_hit": duplicate_payload.get("cache_hit"),
                              "error_class": duplicate_payload.get("error_class"),
                              "first_error": duplicate_payload.get("_error"),
                              "wait_after_busy": (duplicate_retry or {}).get("_wall_seconds"),
                              "retry_status": (duplicate_retry or {}).get("status"),
                              "retry_asr_audio": ((duplicate_retry or {}).get("timings") or {}).get("asr_audio_seconds")},
            "video_info": {"wall": info_payload[1] if isinstance(info_payload, tuple) else None,
                           "duration": (info_payload[0] or {}).get("duration_seconds")
                           if isinstance(info_payload, tuple) else None},
            "healthz": results.get("healthz"),
            "short_cache_warm": short_cache_ok,
        }
        check("concurrency.long_asr_complete",
              long_payload.get("status") == "complete"
              and (long_payload.get("timings") or {}).get("asr_audio_seconds") == 60.0,
              outcome["long"])
        check("concurrency.other_video_not_blocked",
              other_payload.get("status") == "complete"
              and (other_payload.get("_wall_seconds") or 999) < 8.0
              and (other_payload.get("timings") or {}).get("asr_audio_seconds") == 0.0,
              outcome["other_video_cache"])
        duplicate_ok = (
            duplicate_payload.get("status") == "complete"
            and (duplicate_payload.get("timings") or {}).get("asr_audio_seconds") == 0.0
            and duplicate_payload.get("cache_hit") is True
        ) or (
            busy_first
            and duplicate_retry is not None
            and duplicate_retry.get("status") == "complete"
            and (duplicate_retry.get("timings") or {}).get("asr_audio_seconds") == 0.0
        )
        check("concurrency.duplicate_single_flight", duplicate_ok, outcome["duplicate_gap"])
        check("concurrency.tools_responsive",
              outcome["video_info"]["duration"] is not None
              and (outcome["video_info"]["wall"] or 999) < 6.0
              and (outcome["healthz"] or {}).get("status") == 200
              and ((outcome["healthz"] or {}).get("wall") or 999) < 2.0,
              {"video_info": outcome["video_info"], "healthz": outcome["healthz"]})
    finally:
        stop_server(process)
    return outcome


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(EVIDENCE))
    args = parser.parse_args()
    started = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    language = language_section()
    whisper = whisper_section()
    fallback = fallback_fault_section()
    concurrency = concurrency_section()

    evidence = {
        "schema": 1, "phase": "V1.1-C-behaviour", "generated_at": started,
        "server": {"port": PORT, "production_touched": False},
        "language": language,
        "whisper": whisper,
        "fallback_fault": fallback,
        "concurrency": concurrency,
        "checks": CHECKS,
        "failures": FAILURES,
        "verdict": "PASS" if not FAILURES else "FAIL",
    }
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"whisper": whisper, "fallback_fault": fallback}, ensure_ascii=False, indent=2))
    print(f"verdict: {evidence['verdict']} failures={FAILURES} -> {out_path}")
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    sys.exit(main())

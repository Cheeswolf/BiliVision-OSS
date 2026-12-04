"""V1.1 Phase C performance benchmark (isolated dev server, :8766).

Measures the same 60 s request (2096-2156 of BV1V21yzUEZM) with:

  * cold model + cold transcript cache (fresh server, cache cleared), 3 runs;
  * warm model + cold transcript cache (same server, cache cleared), 3 runs;
  * warm transcript cache (same request repeated), 3 runs;
  * the 4 s overlap gap (2100-2160) after caching.

RSS is sampled from the server process tree during each call; the payload
timings give extract/VAD/ASR/model-init/queue/total seconds. The production
service on :8765 is never touched.

    .venv\\Scripts\\python.exe tests\\v11_phase_c_bench.py

Writes reports/evidence/v1.1_phase_c_bench.json.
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
TOKEN = "phasec-bench-token"
CACHE = ROOT / "artifacts" / "transcript" / f"{KEY}.v5.transcript.json"
EVIDENCE = ROOT / "reports" / "evidence" / "v1.1_phase_c_bench.json"


def clear_cache() -> None:
    if CACHE.exists():
        CACHE.unlink()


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
        stdout=open(ROOT / "logs" / "v11_phase_c_bench.out.log", "wb"),
        stderr=open(ROOT / "logs" / "v11_phase_c_bench.err.log", "wb"),
    )
    deadline = time.time() + 60
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/healthz", timeout=2) as response:
                if response.status == 200:
                    return process
        except Exception:  # noqa: BLE001
            time.sleep(1)
    raise RuntimeError("bench server did not become healthy")


def stop_server(process: subprocess.Popen) -> None:
    subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, text=True)
    time.sleep(1)


class Sampler(threading.Thread):
    def __init__(self, root_pid: int, interval: float = 0.5) -> None:
        super().__init__(daemon=True)
        self.root_pid = root_pid
        self.interval = interval
        self.peak_rss_mb = 0.0
        self.peak_cpu_percent = 0.0
        self._stop_event = threading.Event()

    def run(self) -> None:
        import psutil

        while not self._stop_event.is_set():
            try:
                root = psutil.Process(self.root_pid)
                processes = [root, *root.children(recursive=True)]
                rss = sum(proc.memory_info().rss for proc in processes) / 1024 / 1024
                self.peak_rss_mb = max(self.peak_rss_mb, rss)
                usage = psutil.cpu_percent(interval=None)
                self.peak_cpu_percent = max(self.peak_cpu_percent, usage)
            except Exception:  # noqa: BLE001
                pass
            self._stop_event.wait(self.interval)

    def stop(self) -> float:
        self._stop_event.set()
        self.join(timeout=3)
        return round(self.peak_rss_mb, 1), round(self.peak_cpu_percent, 1)


async def call(start: float, end: float, timeout: float = 240.0) -> dict:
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
                session.call_tool("get_transcript", {"video_url": VIDEO, "start": start, "end": end}),
                timeout=timeout,
            )
    payload = json.loads(result.content[0].text)
    payload["_wall_seconds"] = round(time.perf_counter() - wall, 2)
    payload["_is_error"] = bool(getattr(result, "isError", False))
    return payload


def run_with_sampler(process: subprocess.Popen, start: float, end: float) -> dict:
    sampler = Sampler(process.pid)
    sampler.start()
    try:
        payload = asyncio.run(call(start, end))
    finally:
        peak_rss, peak_cpu = sampler.stop()
    payload["_peak_rss_mb"] = peak_rss
    payload["_peak_cpu_percent"] = peak_cpu
    return payload


def summarize(name: str, payload: dict) -> dict:
    timings = payload.get("timings") or {}
    record = {
        "name": name,
        "status": payload.get("status"),
        "complete": payload.get("complete"),
        "source": payload.get("source"),
        "language": payload.get("language"),
        "cache_hit": payload.get("cache_hit"),
        "engines": payload.get("engines"),
        "asr_audio_seconds": timings.get("asr_audio_seconds"),
        "extract_seconds": timings.get("extract_seconds"),
        "vad_seconds": timings.get("vad_seconds"),
        "asr_seconds": timings.get("asr_seconds"),
        "model_init_seconds": timings.get("model_init_seconds"),
        "queue_seconds": timings.get("queue_seconds"),
        "subtitle_seconds": timings.get("subtitle_seconds"),
        "total_seconds": timings.get("total_seconds"),
        "wall_seconds": payload.get("_wall_seconds"),
        "peak_rss_mb": payload.get("_peak_rss_mb"),
        "peak_cpu_percent": payload.get("_peak_cpu_percent"),
        "segment_count": len(payload.get("segments") or []),
        "covered_ranges": payload.get("covered_ranges"),
        "next_start": payload.get("next_start"),
        "vad": payload.get("vad"),
        "fallback_reason": payload.get("fallback_reason"),
    }
    print(json.dumps(record, ensure_ascii=False))
    return record


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(EVIDENCE))
    args = parser.parse_args()
    started = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    runs: list[dict] = []
    failures: list[str] = []

    # cold model + cold cache: a fresh server process for each run
    for index in range(1, 4):
        clear_cache()
        process = start_server()
        try:
            payload = run_with_sampler(process, 2096, 2156)
        finally:
            stop_server(process)
        record = summarize(f"cold_model_cold_cache_{index}", payload)
        runs.append(record)
        if record["status"] != "complete" or record["asr_audio_seconds"] != 60.0:
            failures.append(record["name"])

    # warm model + cold cache: one server process, cache cleared per run
    process = start_server()
    try:
        for index in range(1, 4):
            clear_cache()
            payload = run_with_sampler(process, 2096, 2156)
            record = summarize(f"warm_model_cold_cache_{index}", payload)
            runs.append(record)
            if record["status"] != "complete" or record["asr_audio_seconds"] != 60.0:
                failures.append(record["name"])

        # warm transcript cache: three repeats
        for index in range(1, 4):
            payload = run_with_sampler(process, 2096, 2156)
            record = summarize(f"warm_cache_{index}", payload)
            runs.append(record)
            if record["asr_audio_seconds"] != 0.0 or not record["cache_hit"]:
                failures.append(record["name"])

        # 4 s overlap gap
        payload = run_with_sampler(process, 2100, 2160)
        record = summarize("overlap_gap_4s", payload)
        runs.append(record)
        if abs((record["asr_audio_seconds"] or 0) - 4.0) > 0.2:
            failures.append(record["name"])
    finally:
        stop_server(process)

    cold = [run for run in runs if run["name"].startswith("cold_model")]
    warm = [run for run in runs if run["name"].startswith("warm_model")]
    cache = [run for run in runs if run["name"].startswith("warm_cache")]

    def average(records, key):
        values = [record[key] for record in records if record.get(key) is not None]
        return round(sum(values) / len(values), 3) if values else None

    evidence = {
        "schema": 1,
        "phase": "V1.1-C-bench",
        "generated_at": started,
        "video_url": VIDEO,
        "server": {"port": PORT, "production_port_8765": "not touched"},
        "averages": {
            "cold_model_total_seconds": average(cold, "total_seconds"),
            "cold_model_wall_seconds": average(cold, "wall_seconds"),
            "cold_model_model_init_seconds": average(cold, "model_init_seconds"),
            "cold_model_peak_rss_mb": average(cold, "peak_rss_mb"),
            "cold_model_peak_cpu_percent": average(cold, "peak_cpu_percent"),
            "warm_model_total_seconds": average(warm, "total_seconds"),
            "warm_model_model_init_seconds": average(warm, "model_init_seconds"),
            "warm_model_peak_rss_mb": average(warm, "peak_rss_mb"),
            "warm_cache_total_seconds": average(cache, "total_seconds"),
            "warm_cache_wall_seconds": average(cache, "wall_seconds"),
        },
        "phase_b_reference": {"cold_total_seconds": 41.08, "warm_cache_seconds": 1.67,
                              "overlap_gap_seconds": 8.51},
        "runs": runs,
        "failures": failures,
        "verdict": "PASS" if not failures else "FAIL",
    }
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(evidence["averages"], ensure_ascii=False, indent=2))
    print(f"verdict: {evidence['verdict']} failures={failures} -> {out_path}")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())

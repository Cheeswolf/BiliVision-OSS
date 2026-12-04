"""V1.1 Phase A baseline benchmark against the v1.0 transcript pipeline.

Measures, separately, for the 69-minute test video BV1V21yzUEZM:

  * metadata extraction (yt-dlp) and media download (or cache reuse);
  * ffprobe probe;
  * full-audio extraction to 16 kHz mono WAV (the v1.0 behaviour);
  * SenseVoice recognizer construction and VAD model construction;
  * Silero VAD pass over the full audio;
  * SenseVoice inference on real VAD ranges (RTF);
  * a bounded full-file attempt in a subprocess that is killed after a budget;
  * one real MCP round trip against an isolated dev server on port 8766:
    ping, get_video_info, and get_transcript(2096-2156) with a 120 s budget.

The production service (port 8765, D:\\BiliVision) is not touched.

Run:
    .venv\\Scripts\\python.exe tests\\v11_baseline_bench.py
    .venv\\Scripts\\python.exe tests\\v11_baseline_bench.py --skip-mcp --skip-budget

Writes reports/evidence/v1.1_baseline.json.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import sys
import time
import wave
from pathlib import Path

# Controlled temporary configuration for the 69-minute baseline (plan §4A).
os.environ.setdefault("BILIVISION_MAX_VIDEO_SECONDS", "14400")
os.environ.setdefault("BILIVISION_MAX_VIDEO_BYTES", str(2 * 1024 ** 3))
os.environ.setdefault("BILIVISION_CACHE_LIMIT_BYTES", str(8 * 1024 ** 3))
os.environ.setdefault("BILIVISION_SHORT_AUDIO_SECONDS", "60")
os.environ.pop("BILIVISION_ACCESS_TOKEN", None)
os.environ.pop("BILIVISION_OAUTH_PASSWORD", None)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import psutil  # noqa: E402
import sherpa_onnx  # noqa: E402

from bili_vision import transcript_source as ts  # noqa: E402
from bili_vision import video_frames, video_source  # noqa: E402

VIDEO_URL = "https://www.bilibili.com/video/BV1V21yzUEZM/"
EVIDENCE = ROOT / "reports" / "evidence" / "v1.1_baseline.json"
LOG_DIR = ROOT / "logs"
MCP_PORT = 8766
MCP_TOKEN = "baseline-local-token"
RANGE = (2096.0, 2156.0)


def git_sha() -> str:
    try:
        return subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def package_versions() -> dict:
    import importlib.metadata as meta

    out = {}
    for name in ("mcp", "sherpa-onnx", "sherpa-onnx-core", "faster-whisper", "ctranslate2",
                 "yt-dlp", "onnxruntime", "numpy", "av", "uvicorn", "Pillow"):
        try:
            out[name] = meta.version(name)
        except Exception:  # noqa: BLE001
            out[name] = "missing"
    return out


def wav_seconds(path: Path) -> float:
    with wave.open(str(path), "rb") as handle:
        return handle.getnframes() / float(handle.getframerate())


def rss_mb() -> float:
    return round(psutil.Process(os.getpid()).memory_info().rss / 1024 / 1024, 1)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-mcp", action="store_true")
    parser.add_argument("--skip-budget", action="store_true")
    parser.add_argument("--budget-seconds", type=int, default=90)
    parser.add_argument("--mcp-timeout", type=int, default=120)
    parser.add_argument("--out", default=str(EVIDENCE))
    args = parser.parse_args()

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    started_wall = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    result: dict = {
        "schema": 1,
        "phase": "V1.1-A",
        "generated_at": started_wall,
        "dev_sha": git_sha(),
        "production_service": {"url": "http://127.0.0.1:8765", "note": "not touched by this benchmark"},
        "video_url": VIDEO_URL,
        "machine": {
            "host": os.environ.get("COMPUTERNAME"),
            "cpu": "Intel Celeron N5095 (4C/4T)",
            "python": sys.version.split()[0],
            "packages": package_versions(),
        },
        "limits_env": {
            "BILIVISION_MAX_VIDEO_SECONDS": os.environ["BILIVISION_MAX_VIDEO_SECONDS"],
            "BILIVISION_MAX_VIDEO_BYTES": os.environ["BILIVISION_MAX_VIDEO_BYTES"],
            "BILIVISION_CACHE_LIMIT_BYTES": os.environ["BILIVISION_CACHE_LIMIT_BYTES"],
            "BILIVISION_SHORT_AUDIO_SECONDS": os.environ["BILIVISION_SHORT_AUDIO_SECONDS"],
        },
        "stages": {},
    }
    stages = result["stages"]
    try:
        # ---------------------------------------------------------------- media
        memory_before = psutil.virtual_memory().available / 1024 / 1024
        t0 = time.perf_counter()
        info = video_source.get_info(VIDEO_URL)
        metadata_seconds = round(time.perf_counter() - t0, 2)
        key = video_source.video_key(VIDEO_URL)
        media_path = video_source.CACHE_DIR / f"{key}.mp4"
        media_cached = media_path.exists() and media_path.stat().st_size > 0
        download_seconds = None
        if not media_cached:
            t0 = time.perf_counter()
            media_path = video_source.ensure_video(VIDEO_URL)
            download_seconds = round(time.perf_counter() - t0, 2)
        stages["media"] = {
            "status": "CACHED" if media_cached else "DOWNLOADED",
            "metadata_seconds": metadata_seconds,
            "download_seconds": download_seconds,
            "size_bytes": media_path.stat().st_size if media_path.exists() else None,
            "duration_seconds": info.get("duration_seconds"),
            "video_id": info.get("video_id"),
        }
        print(json.dumps({"stage": "media", **stages["media"]}, ensure_ascii=False))

        # ---------------------------------------------------------------- probe
        t0 = time.perf_counter()
        probe = video_frames.probe(media_path)
        stages["probe"] = {
            "status": "OK",
            "probe_seconds": round(time.perf_counter() - t0, 3),
            "duration_seconds": probe.get("duration_seconds"),
            "width": probe.get("width"),
            "height": probe.get("height"),
            "codec": probe.get("codec"),
        }
        print(json.dumps({"stage": "probe", **stages["probe"]}, ensure_ascii=False))

        # ---------------------------------------------------------------- audio
        t0 = time.perf_counter()
        audio_path = ts.ensure_audio(media_path)
        audio_seconds = round(time.perf_counter() - t0, 2)
        stages["audio_extraction"] = {
            "status": "OK",
            "extract_seconds": audio_seconds,
            "wav_bytes": audio_path.stat().st_size,
            "wav_seconds": round(wav_seconds(audio_path), 3),
        }
        print(json.dumps({"stage": "audio_extraction", **stages["audio_extraction"]}, ensure_ascii=False))

        # ---------------------------------------------------------------- models
        sense_dir = ts.SENSEVOICE_DIR
        t0 = time.perf_counter()
        recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(sense_dir / "model.int8.onnx"),
            tokens=str(sense_dir / "tokens.txt"),
            num_threads=4,
            use_itn=True,
            language="zh",
        )
        sense_init_seconds = round(time.perf_counter() - t0, 2)

        t0 = time.perf_counter()
        vad_config = sherpa_onnx.VadModelConfig()
        vad_config.silero_vad.model = str(ts.VAD_MODEL)
        vad_config.silero_vad.min_silence_duration = 0.25
        vad_config.silero_vad.min_speech_duration = 0.25
        vad_config.silero_vad.max_speech_duration = 20.0
        vad_config.sample_rate = 16000
        detector = sherpa_onnx.VoiceActivityDetector(vad_config, buffer_size_in_seconds=120)
        vad_init_seconds = round(time.perf_counter() - t0, 2)
        stages["model_init"] = {
            "status": "OK",
            "sensevoice_init_seconds": sense_init_seconds,
            "vad_init_seconds": vad_init_seconds,
            "rss_after_models_mb": rss_mb(),
            "system_available_mb_before": round(memory_before),
        }
        print(json.dumps({"stage": "model_init", **stages["model_init"]}, ensure_ascii=False))

        # ---------------------------------------------------------------- VAD
        t0 = time.perf_counter()
        sample_rate, samples = ts._load_wav(audio_path)
        load_seconds = round(time.perf_counter() - t0, 2)
        t0 = time.perf_counter()
        ranges = ts._vad_ranges(samples, sample_rate)
        vad_seconds = round(time.perf_counter() - t0, 2)
        speech_seconds = sum(end - start for start, end in ranges)
        ranges_processed = ranges[:400]
        processed_speech_seconds = sum(end - start for start, end in ranges_processed)
        stages["vad"] = {
            "status": "OK",
            "load_wav_seconds": load_seconds,
            "vad_seconds": vad_seconds,
            "ranges_discovered": len(ranges),
            "ranges_processed_by_v1_0": len(ranges_processed),
            "speech_seconds_discovered": round(speech_seconds, 1),
            "speech_seconds_processed": round(processed_speech_seconds, 1),
            "max_range_seconds": round(max((end - start for start, end in ranges), default=0), 2),
            "rss_after_vad_mb": rss_mb(),
        }
        print(json.dumps({"stage": "vad", **stages["vad"]}, ensure_ascii=False))

        # ---------------------------------------------------------------- ASR slices
        slices = []
        for index, (start, end) in enumerate(ranges_processed[:3]):
            chunk = samples[int(start * sample_rate):int(end * sample_rate)]
            if len(chunk) < int(0.1 * sample_rate):
                continue
            t0 = time.perf_counter()
            stream = recognizer.create_stream()
            stream.accept_waveform(sample_rate, chunk)
            recognizer.decode_stream(stream)
            elapsed = round(time.perf_counter() - t0, 2)
            audio_len = round((end - start), 2)
            slices.append({
                "range_index": index,
                "audio_seconds": audio_len,
                "wall_seconds": elapsed,
                "rtf": round(elapsed / audio_len, 3) if audio_len else None,
                "text_length": len(stream.result.text.strip()),
                "rss_mb": rss_mb(),
            })
        mean_rtf = (
            sum(item["wall_seconds"] for item in slices) / sum(item["audio_seconds"] for item in slices)
            if slices else None
        )
        stages["asr_inference"] = {
            "status": "OK" if slices else "NO_RANGES",
            "slices": slices,
            "mean_rtf": round(mean_rtf, 3) if mean_rtf else None,
        }
        print(json.dumps({"stage": "asr_inference", **stages["asr_inference"]}, ensure_ascii=False))

        # ---------------------------------------------------------------- extrapolation
        if mean_rtf:
            estimated_asr = mean_rtf * processed_speech_seconds
            stages["extrapolation"] = {
                "status": "EXTRAPOLATED",
                "basis": "mean RTF x speech seconds processed by v1.0 (first 400 VAD ranges)",
                "estimated_asr_seconds": round(estimated_asr, 1),
                "estimated_cold_total_seconds": round(
                    audio_seconds + load_seconds + vad_seconds + sense_init_seconds + estimated_asr, 1
                ),
                "note": "v1.0 also rebuilds the recognizer per call; init counted once here",
            }
            print(json.dumps({"stage": "extrapolation", **stages["extrapolation"]}, ensure_ascii=False))

        # ---------------------------------------------------------------- bounded full run
        if not args.skip_budget:
            budget_log = LOG_DIR / "v11_baseline_budget.log"
            t0 = time.perf_counter()
            timed_out = False
            child = subprocess.Popen(
                [sys.executable, str(ROOT / "tests" / "v11_asr_budget.py"), str(audio_path)],
                cwd=str(ROOT),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            try:
                output, _ = child.communicate(timeout=args.budget_seconds)
            except subprocess.TimeoutExpired:
                timed_out = True
                subprocess.run(["taskkill", "/PID", str(child.pid), "/T", "/F"],
                               capture_output=True, text=True)
                output, _ = child.communicate()
            elapsed = round(time.perf_counter() - t0, 1)
            budget_log.write_text(output or "", encoding="utf-8", errors="replace")
            stages["full_file_budget"] = {
                "status": "TIMEOUT" if timed_out else "FINISHED",
                "budget_seconds": args.budget_seconds,
                "elapsed_seconds": elapsed,
                "child_exit_code": child.returncode,
                "stdout_tail": (output or "")[-400:],
            }
            print(json.dumps({"stage": "full_file_budget", **{k: v for k, v in stages["full_file_budget"].items() if k != "stdout_tail"}}, ensure_ascii=False))

        # ---------------------------------------------------------------- MCP
        if not args.skip_mcp:
            stages["mcp"] = run_mcp_stage(args.mcp_timeout)
            print(json.dumps({"stage": "mcp", **{k: v for k, v in stages["mcp"].items() if k != "server_log_tail"}}, ensure_ascii=False))

    except Exception as exc:  # noqa: BLE001 - record and keep partial evidence
        result["error"] = f"{type(exc).__name__}: {exc}"
        print(json.dumps({"error": result["error"]}, ensure_ascii=False))
    finally:
        result["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        result["system_available_mb_after"] = round(psutil.virtual_memory().available / 1024 / 1024)
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"evidence: {out_path}")

    return 0 if "error" not in result else 1


async def _mcp_calls(timeout_seconds: int) -> dict:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    out: dict = {}
    async with streamablehttp_client(
        f"http://127.0.0.1:{MCP_PORT}/mcp",
        headers={"Authorization": f"Bearer {MCP_TOKEN}"},
        timeout=15,
        sse_read_timeout=300,
    ) as (read_stream, write_stream, _):
        async with ClientSession(read_stream, write_stream, read_timeout_seconds=None) as session:
            await session.initialize()
            started = time.perf_counter()
            await session.call_tool("ping", {})
            out["ping_seconds"] = round(time.perf_counter() - started, 3)

            started = time.perf_counter()
            info = await session.call_tool("get_video_info", {"video_url": VIDEO_URL})
            out["get_video_info_seconds"] = round(time.perf_counter() - started, 3)
            if info.content and info.content[0].text:
                payload = json.loads(info.content[0].text)
                out["duration_seconds"] = payload.get("duration_seconds")
                out["limits"] = payload.get("limits")

            started = time.perf_counter()
            try:
                await asyncio.wait_for(
                    session.call_tool("get_transcript", {"video_url": VIDEO_URL, "start": RANGE[0], "end": RANGE[1]}),
                    timeout=timeout_seconds,
                )
                out["transcript_status"] = "RETURNED"
            except asyncio.TimeoutError:
                out["transcript_status"] = "TIMEOUT"
            out["transcript_elapsed_seconds"] = round(time.perf_counter() - started, 1)
    return out


def run_mcp_stage(timeout_seconds: int) -> dict:
    env = os.environ.copy()
    env.update({
        "BILIVISION_HOST": "127.0.0.1",
        "BILIVISION_PORT": str(MCP_PORT),
        "BILIVISION_PUBLIC_URL": f"http://127.0.0.1:{MCP_PORT}",
        "BILIVISION_ALLOWED_HOSTS": "",
        "BILIVISION_ACCESS_TOKEN": MCP_TOKEN,
    })
    env.pop("BILIVISION_OAUTH_PASSWORD", None)
    stdout_path = LOG_DIR / "v11_baseline_mcp.out.log"
    stderr_path = LOG_DIR / "v11_baseline_mcp.err.log"
    proc = subprocess.Popen(
        [sys.executable, "-m", "bili_vision.server"],
        cwd=str(ROOT),
        env=env,
        stdout=open(stdout_path, "wb"),
        stderr=open(stderr_path, "wb"),
    )
    stage: dict = {"status": "STARTING", "port": MCP_PORT, "server_pid": proc.pid}
    try:
        import urllib.request

        deadline = time.time() + 60
        healthy = False
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{MCP_PORT}/healthz", timeout=2) as response:
                    if response.status == 200:
                        healthy = True
                        break
            except Exception:  # noqa: BLE001
                time.sleep(1)
        stage["server_healthy"] = healthy
        if healthy:
            stage.update(asyncio.run(_mcp_calls(timeout_seconds)))
            stage["status"] = "OK"
        else:
            stage["status"] = "SERVER_NOT_HEALTHY"
    except Exception as exc:  # noqa: BLE001
        stage["status"] = "ERROR"
        stage["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, text=True)
        time.sleep(1)
        tail = ""
        try:
            tail = stderr_path.read_text(encoding="utf-8", errors="replace")[-600:]
        except Exception:  # noqa: BLE001
            pass
        stage["server_log_tail"] = tail
    return stage


if __name__ == "__main__":
    sys.exit(main())

"""Small head-to-head ASR comparison: faster-whisper small vs SenseVoice.

Metrics only (runtime, coverage, text length); the texts themselves stay in
logs/ for local review and are not committed.
"""
from __future__ import annotations

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse
import json
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODEL_ROOT = ROOT / "artifacts" / "models"
WHISPER_DIR = MODEL_ROOT / "whisper"
SENSEVOICE_DIR = MODEL_ROOT / "sensevoice" / "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"


def run_whisper(audio: Path) -> dict:
    from bili_vision.transcript_source import transcribe_whisper

    started = time.perf_counter()
    result = transcribe_whisper(audio, model_size="small")
    elapsed = time.perf_counter() - started
    segments = result["segments"]
    return {
        "engine": "faster-whisper small int8",
        "runtime_seconds": round(elapsed, 2),
        "segments": len(segments),
        "text_chars": len(result["full_text"] if "full_text" in result else " ".join(s["text"] for s in segments)),
        "first_start": segments[0]["start"] if segments else None,
        "last_end": segments[-1]["end"] if segments else None,
        "text": " ".join(segment["text"] for segment in segments),
    }


def run_sensevoice(audio: Path) -> dict:
    import sherpa_onnx

    model = SENSEVOICE_DIR / "model.int8.onnx"
    tokens = SENSEVOICE_DIR / "tokens.txt"
    if not model.exists():
        raise FileNotFoundError(f"SenseVoice model missing: {model}")
    started = time.perf_counter()
    recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=str(model), tokens=str(tokens), num_threads=4, use_itn=True, language="zh"
    )
    stream = recognizer.create_stream()
    import wave

    import numpy as np

    with wave.open(str(audio), "rb") as handle:
        sample_rate = handle.getframerate()
        frames = handle.readframes(handle.getnframes())
    samples = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    stream.accept_waveform(sample_rate, samples)
    recognizer.decode_stream(stream)
    elapsed = time.perf_counter() - started
    result = stream.result
    timestamps = list(getattr(result, "timestamps", []) or [])
    return {
        "engine": "sherpa-onnx SenseVoiceSmall int8",
        "runtime_seconds": round(elapsed, 2),
        "segments": None,
        "text_chars": len(result.text),
        "first_start": timestamps[0] if timestamps else None,
        "last_end": timestamps[-1] if timestamps else None,
        "text": result.text,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--audio", default=str(ROOT / "artifacts" / "audio" / "BV1MUtP6PEnd.wav")
    )
    parser.add_argument(
        "--out", default=str(Path(__file__).resolve().parent / "results" / "asr_compare.json")
    )
    args = parser.parse_args()
    audio = Path(args.audio)

    results = {}
    for name, runner in (("whisper_small", run_whisper), ("sensevoice_small", run_sensevoice)):
        try:
            results[name] = runner(audio)
        except Exception as exc:  # noqa: BLE001
            results[name] = {"engine": name, "error": f"{type(exc).__name__}: {exc}"}

    duration = None
    try:
        import subprocess

        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(audio)],
            capture_output=True, text=True, timeout=30,
        )
        duration = float(probe.stdout.strip())
    except Exception:  # noqa: BLE001
        pass

    for item in results.values():
        if duration and item.get("last_end") is not None:
            item["coverage_ratio"] = round(min(1.0, item["last_end"] / duration), 3)

    report = {"audio": audio.name, "duration_seconds": duration, "results": results}
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    for name, item in results.items():
        print(f"== {name}")
        for key in ("runtime_seconds", "segments", "text_chars", "first_start", "last_end", "coverage_ratio", "error"):
            if key in item:
                print(f"  {key}: {item[key]}")
        print("  text:", item.get("text", ""))
    print("report:", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

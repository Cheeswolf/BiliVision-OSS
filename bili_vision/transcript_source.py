"""Subtitle-first, local-Whisper transcript source.

Subtitle flow follows BiliNote's bilibili_subtitle.py (MIT): Bilibili view API
-> cid -> player API subtitle list -> signed subtitle_url JSON. The ASR fallback
follows BiliNote's whisper.py: faster-whisper on CPU with int8 compute.

No paid API is called. If Bilibili exposes no subtitle, the local Whisper model
runs on an extracted 16 kHz mono WAV.
"""
from __future__ import annotations

import json
import math
import os
import ssl
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

from .video_source import (
    USER_AGENT,
    ensure_video,
    page_number,
    resolve_url,
    video_id,
    video_key,
)

ROOT = Path(__file__).resolve().parents[1]
AUDIO_DIR = ROOT / "artifacts" / "audio"
TRANSCRIPT_DIR = ROOT / "artifacts" / "transcript"
MODEL_DIR = ROOT / "artifacts" / "models" / "whisper"
SENSEVOICE_DIR = (
    ROOT / "artifacts" / "models" / "sensevoice"
    / "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"
)
MODEL_SIZE = "small"
_lock = threading.Lock()

# V1.1 on-demand cache schema. The engine lives in bili_vision/on_demand.py;
# this module keeps the v1.0 full-file helpers below for Phase A reproduction.
SCHEMA = 5
TMP_DIR = ROOT / "artifacts" / "tmp"



def _ssl_context() -> ssl.SSLContext:
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:  # noqa: BLE001
        return ssl.create_default_context()


def _get_json(url: str) -> dict:
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Referer": "https://www.bilibili.com"}
    )
    with urllib.request.urlopen(request, timeout=20, context=_ssl_context()) as response:
        return json.loads(response.read())


def _signed_url(url: str) -> str:
    if url.startswith("//"):
        return f"https:{url}"
    return url


def fetch_subtitles(url: str = "") -> dict | None:
    canonical = resolve_url(url)
    vid = video_id(canonical)
    view = _get_json(f"https://api.bilibili.com/x/web-interface/view?bvid={vid}")
    if view.get("code") != 0:
        return None
    pages = (view.get("data") or {}).get("pages") or []
    if not pages:
        return None
    page = page_number(canonical)
    if page > len(pages):
        return None
    cid = pages[page - 1]["cid"]
    player = _get_json(f"https://api.bilibili.com/x/player/wbi/v2?bvid={vid}&cid={cid}")
    subtitles = ((player.get("data") or {}).get("subtitle") or {}).get("subtitles") or []
    if not subtitles:
        return None
    subtitles.sort(key=lambda item: 0 if "zh" in (item.get("lan") or "").lower() else 1)
    chosen = subtitles[0]
    body = _get_json(_signed_url(chosen["subtitle_url"]))
    segments = [
        {"start": round(float(item["from"]), 2), "end": round(float(item["to"]), 2),
         "text": str(item.get("content", "")).strip()}
        for item in body.get("body") or []
        if str(item.get("content", "")).strip()
    ]
    if not segments:
        return None
    return {
        "source": "bilibili_subtitle",
        "language": chosen.get("lan"),
        "video_id": video_key(canonical),
        "segments": segments,
    }


def ensure_audio(video_path: Path) -> Path:
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    target = AUDIO_DIR / f"{video_path.stem}.wav"
    if target.exists() and target.stat().st_size > 44:
        return target
    import subprocess

    command = [
        "ffmpeg", "-v", "error", "-y", "-i", str(video_path),
        "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(target),
    ]
    result = subprocess.run(command, capture_output=True, timeout=300)
    if result.returncode != 0 or not target.exists():
        raise RuntimeError(f"audio extraction failed: {result.stderr.decode('utf-8', 'replace')[:300]}")
    return target


def transcribe_whisper(audio_path: Path, model_size: str = MODEL_SIZE) -> dict:
    from faster_whisper import WhisperModel

    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    model = WhisperModel(model_size, device="cpu", compute_type="int8", download_root=str(MODEL_DIR))
    segments_iter, info = model.transcribe(
        str(audio_path), language="zh", vad_filter=True, beam_size=5
    )
    segments = [
        {"start": round(segment.start, 2), "end": round(segment.end, 2), "text": segment.text.strip()}
        for segment in segments_iter
        if segment.text.strip()
    ]
    return {
        "source": "faster_whisper",
        "model": model_size,
        "language": info.language,
        "segments": segments,
    }


def _sensevoice_segments(tokens: list[str], timestamps: list[float]) -> list[dict]:
    """Group token-level timestamps into punctuation-anchored segments."""
    boundaries = set("，。！？；、,.!?;")
    segments: list[dict] = []
    buffer: list[str] = []
    start: float | None = None
    last = 0.0
    for token, stamp in zip(tokens, timestamps):
        if start is None:
            start = stamp
        buffer.append(token)
        last = stamp
        if token in boundaries:
            text = "".join(buffer).strip()
            if text:
                segments.append({"start": round(start, 2), "end": round(last, 2), "text": text})
            buffer = []
            start = None
    if buffer:
        text = "".join(buffer).strip()
        if text:
            segments.append({"start": round(start, 2), "end": round(last, 2), "text": text})

    merged: list[dict] = []
    for segment in segments:
        if merged and segment["end"] - segment["start"] < 0.6:
            merged[-1]["end"] = segment["end"]
            merged[-1]["text"] += segment["text"]
        else:
            merged.append(segment)
    return merged


VAD_MODEL = ROOT / "artifacts" / "models" / "vad" / "silero_vad.onnx"
SHORT_AUDIO_SECONDS = float(os.environ.get("BILIVISION_SHORT_AUDIO_SECONDS", "60"))


def _load_wav(audio_path: Path):
    import wave

    import numpy as np

    with wave.open(str(audio_path), "rb") as handle:
        sample_rate = handle.getframerate()
        frames = handle.readframes(handle.getnframes())
    return sample_rate, np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0


def _vad_ranges(samples, sample_rate: int) -> list[tuple[float, float]]:
    """Silero VAD speech ranges; keeps SenseVoice inputs short (<=20 s)."""
    import sherpa_onnx

    if not VAD_MODEL.exists():
        raise FileNotFoundError(f"VAD model missing: {VAD_MODEL}")
    config = sherpa_onnx.VadModelConfig()
    config.silero_vad.model = str(VAD_MODEL)
    config.silero_vad.min_silence_duration = 0.25
    config.silero_vad.min_speech_duration = 0.25
    config.silero_vad.max_speech_duration = 20.0
    config.sample_rate = sample_rate
    detector = sherpa_onnx.VoiceActivityDetector(config, buffer_size_in_seconds=120)

    ranges: list[tuple[float, float]] = []

    def drain() -> None:
        while not detector.empty():
            segment = detector.front
            start = segment.start / sample_rate
            end = (segment.start + len(segment.samples)) / sample_rate
            ranges.append((start, end))
            detector.pop()

    chunk = 512
    for offset in range(0, len(samples), chunk):
        detector.accept_waveform(samples[offset:offset + chunk])
        drain()
    detector.flush()
    drain()
    return ranges


def _fixed_ranges(duration: float, window: float = 25.0, hop: float = 24.0) -> list[tuple[float, float]]:
    ranges = []
    start = 0.0
    while start < duration:
        ranges.append((start, min(start + window, duration)))
        start += hop
    return ranges


def transcribe_sensevoice(audio_path: Path) -> dict:
    """Legacy v1.0 full-file transcription (kept for Phase A reproduction).

    Not used by ``get_transcript`` any more: the V1.1 on-demand pipeline calls
    ``_asr_chunk`` on extracted ranges only. The VAD branch used to cut ranges
    at 400 silently; it now reports ``vad_segments_processed`` and
    ``vad_segments_skipped`` so the limit is explicit.
    """
    import sherpa_onnx

    model = SENSEVOICE_DIR / "model.int8.onnx"
    tokens = SENSEVOICE_DIR / "tokens.txt"
    if not model.exists() or not tokens.exists():
        raise FileNotFoundError(f"SenseVoice model missing under {SENSEVOICE_DIR}")

    sample_rate, samples = _load_wav(audio_path)
    duration = len(samples) / sample_rate if sample_rate else 0.0

    recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=str(model), tokens=str(tokens), num_threads=4, use_itn=True, language="zh"
    )

    # Short clips stay on the fast single pass (same behavior as before VAD).
    if duration <= SHORT_AUDIO_SECONDS:
        stream = recognizer.create_stream()
        stream.accept_waveform(sample_rate, samples)
        recognizer.decode_stream(stream)
        result = stream.result
        segments = _sensevoice_segments(
            list(result.tokens or []), [float(value) for value in (result.timestamps or [])]
        )
        if not segments and result.text.strip():
            segments = [{"start": 0.0, "end": round(duration, 2), "text": result.text.strip()}]
        return {
            "source": "sensevoice_small",
            "model": "sensevoice-small-int8",
            "language": "zh",
            "segments": segments,
            "vad_segments": 0,
        }

    try:
        ranges = _vad_ranges(samples, sample_rate)
    except Exception:  # noqa: BLE001 - fall back to fixed windows
        ranges = []
    if not ranges:
        ranges = _fixed_ranges(duration)

    segments = []
    processed_ranges = ranges[:400]
    for start, end in processed_ranges:
        chunk = samples[int(start * sample_rate):int(end * sample_rate)]
        if len(chunk) < int(0.1 * sample_rate):
            continue
        stream = recognizer.create_stream()
        stream.accept_waveform(sample_rate, chunk)
        recognizer.decode_stream(stream)
        text = stream.result.text.strip()
        if text:
            segments.append(
                {"start": round(start, 2), "end": round(min(end, duration), 2), "text": text}
            )
    return {
        "source": "sensevoice_small",
        "model": "sensevoice-small-int8-vad",
        "language": "zh",
        "segments": segments,
        "vad_segments": len(ranges),
        "vad_segments_processed": len(processed_ranges),
        "vad_segments_skipped": max(0, len(ranges) - len(processed_ranges)),
    }


def transcribe(audio_path: Path) -> dict:
    """SenseVoice first (faster, full coverage); Whisper small as fallback."""
    try:
        return transcribe_sensevoice(audio_path)
    except Exception as exc:  # noqa: BLE001 - fall back to the previous engine
        result = transcribe_whisper(audio_path)
        result["fallback_reason"] = f"{type(exc).__name__}: {exc}"
        return result


def get_transcript(url: str = "", start: float = 0.0, end: float | None = None,
                   refresh: bool = False) -> dict:
    """Delegate to the V1.1 on-demand engine (see bili_vision.on_demand)."""
    from .on_demand import get_transcript as _impl

    return _impl(url, start=start, end=end, refresh=refresh)


def slice_segments(transcript: dict, start: float = 0.0, end: float | None = None) -> list[dict]:
    start = max(0.0, float(start))
    end = None if end is None else float(end)
    selected = [
        segment for segment in transcript.get("segments", [])
        if segment["end"] >= start and (end is None or segment["start"] <= end)
    ]
    return selected


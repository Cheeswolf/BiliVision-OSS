"""Audio helpers for the Phase 0 probe: tone probe + video audio segments."""
from __future__ import annotations

import io
import math
import random
import struct
import wave

from .video_source import protect_path

SAMPLE_RATE = 16000
NOTE_HZ = [392, 440, 494, 523, 587, 659, 784, 880]


def random_tone_wav() -> tuple[bytes, dict]:
    """Generate a short random tone sequence (WAV, 16 kHz mono).

    The pattern is recorded locally so a human can grade what the model says
    it heard; the MCP response contains audio only.
    """
    rng = random.SystemRandom()
    count = rng.randint(3, 5)
    notes = [rng.choice(NOTE_HZ) for _ in range(count)]
    if abs(notes[-1] - notes[0]) < 100:  # make the direction unambiguous
        notes[-1] = 880 if notes[0] < 700 else 392
    duration, gap = 0.35, 0.20

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(SAMPLE_RATE)
        for frequency in notes:
            total = int(SAMPLE_RATE * duration)
            for index in range(total):
                envelope = min(1.0, index / 120, (total - index) / 120)
                sample = int(12000 * envelope * math.sin(2 * math.pi * frequency * index / SAMPLE_RATE))
                handle.writeframesraw(struct.pack("<h", sample))
            handle.writeframesraw(b"\x00\x00" * int(SAMPLE_RATE * gap))

    meta = {
        "tones": count,
        "notes_hz": notes,
        "first_hz": notes[0],
        "last_hz": notes[-1],
        "direction": "up" if notes[-1] > notes[0] else "down",
        "duration_seconds": round(count * (duration + gap), 2),
    }
    return buffer.getvalue(), meta


def audio_segment(video_path, start: float, end: float) -> bytes:
    """Extract [start, end) as a mono 64 kbps MP3 for MCP AudioContent."""
    duration = max(0.2, float(end) - float(start))
    command = [
        "ffmpeg", "-v", "error",
        "-ss", f"{max(0.0, float(start)):.3f}",
        "-t", f"{duration:.3f}",
        "-i", str(video_path),
        "-vn", "-ac", "1", "-ar", "16000",
        "-c:a", "libmp3lame", "-b:a", "64k",
        "-f", "mp3", "pipe:1",
    ]
    import subprocess

    with protect_path(video_path):
        result = subprocess.run(command, capture_output=True, timeout=120)
    if result.returncode != 0 or not result.stdout:
        raise RuntimeError(
            f"ffmpeg audio extraction failed: {result.stderr.decode('utf-8', 'replace')[:300]}"
        )
    return result.stdout


def extract_pcm_wav(video_path, start: float, duration: float, out_path, timeout: int = 300):
    """Extract [start, start+duration) as 16 kHz mono PCM WAV on disk.

    Local seek keeps the work proportional to the requested window; callers
    verify the decoded length from the WAV header before running ASR.
    """
    import subprocess
    from pathlib import Path

    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    command = [
        "ffmpeg", "-v", "error", "-y",
        "-ss", f"{max(0.0, float(start)):.3f}",
        "-t", f"{max(0.05, float(duration)):.3f}",
        "-i", str(video_path),
        "-vn", "-ac", "1", "-ar", f"{SAMPLE_RATE}",
        "-c:a", "pcm_s16le",
        "-f", "wav", str(target),
    ]
    result = subprocess.run(command, capture_output=True, timeout=timeout)
    if result.returncode != 0 or not target.exists() or target.stat().st_size <= 44:
        raise RuntimeError(
            f"ffmpeg PCM extraction failed: {result.stderr.decode('utf-8', 'replace')[:300]}"
        )
    return target


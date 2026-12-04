"""V1.1 Phase A baseline: spies that reproduce the full-audio transcription issue.

These tests are deterministic and use no real ASR, no network and no downloaded
media. They exercise the exact v1.0 code paths that ``get_transcript`` uses:

  * ``server.get_transcript`` calls ``transcript_source.get_transcript(url)``
    without start/end, then slices the already-transcribed result;
  * ``transcript_source.get_transcript`` keys its cache by video only (schema 3),
    so every range of one video shares one full transcription;
  * ``transcribe_sensevoice`` processes at most ``ranges[:400]`` but reports
    ``vad_segments`` as the number of discovered ranges;
  * ``transcribe_sensevoice`` builds a fresh SenseVoice recognizer per call.

Run:
    .venv\\Scripts\\python.exe tests\\v11_baseline_spy.py

Writes reports/evidence/v1.1_baseline_spy.json and exits non-zero on failure.
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
import types
import wave
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bili_vision import transcript_source as ts  # noqa: E402
from bili_vision.transcript_source import slice_segments  # noqa: E402

EVIDENCE = ROOT / "reports" / "evidence" / "v1.1_baseline_spy.json"
RESULTS: dict = {}
FAILURES: list[str] = []


def check(name: str, condition: bool, detail: dict) -> None:
    RESULTS[name] = {"pass": bool(condition), **detail}
    if not condition:
        FAILURES.append(name)
    print(f"[{'PASS' if condition else 'FAIL'}] {name}: {json.dumps(detail, ensure_ascii=False)}")


def wav_seconds(path: Path) -> float:
    with wave.open(str(path), "rb") as handle:
        return handle.getnframes() / float(handle.getframerate())


def make_silence(path: Path, seconds: int, sample_rate: int = 16000) -> None:
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(b"\x00\x00" * (sample_rate * seconds))


def make_fake_model_dir(base: Path) -> Path:
    model_dir = base / "sensevoice-fake"
    model_dir.mkdir(parents=True, exist_ok=True)
    (model_dir / "model.int8.onnx").write_bytes(b"fake")
    (model_dir / "tokens.txt").write_text("fake\n", encoding="ascii")
    return model_dir


def test_short_range_transcribes_full_audio() -> None:
    """A 60 s range of a 1800 s video still feeds 1800 s to the ASR engine."""
    with tempfile.TemporaryDirectory(prefix="v11-spy-") as tmp:
        base = Path(tmp)
        audio = base / "synthetic-1800s.wav"
        make_silence(audio, 1800)
        seen: dict = {"transcribe_calls": 0, "asr_input_seconds": None}
        url = "https://www.bilibili.com/video/BV1BASELINE1"

        def fake_transcribe(audio_path: Path) -> dict:
            seen["transcribe_calls"] += 1
            seen["asr_input_seconds"] = wav_seconds(audio_path)
            return {
                "source": "sensevoice_small",
                "language": "zh",
                "segments": [
                    {"start": 0.0, "end": 600.0, "text": "synthetic-segment-a"},
                    {"start": 600.0, "end": 1200.0, "text": "synthetic-segment-b"},
                    {"start": 1200.0, "end": 1800.0, "text": "synthetic-segment-c"},
                ],
            }

        with mock.patch.object(ts, "TRANSCRIPT_DIR", base / "transcript"), \
                mock.patch.object(ts, "AUDIO_DIR", base / "audio"), \
                mock.patch.object(ts, "resolve_url", return_value=url), \
                mock.patch.object(ts, "video_key", return_value="BV1BASELINE1"), \
                mock.patch.object(ts, "fetch_subtitles", return_value=None), \
                mock.patch.object(ts, "ensure_video", return_value=base / "fake.mp4"), \
                mock.patch.object(ts, "ensure_audio", return_value=audio), \
                mock.patch.object(ts, "transcribe", side_effect=fake_transcribe):
            data = ts.get_transcript(url, refresh=True)
            sliced = slice_segments(data, 600, 660)

        check(
            "short_range_feeds_full_audio",
            seen["asr_input_seconds"] == 1800.0,
            {
                "requested_range_seconds": 60,
                "requested_start": 600,
                "requested_end": 660,
                "asr_input_seconds": seen["asr_input_seconds"],
                "asr_input_over_requested_ratio": round(seen["asr_input_seconds"] / 60.0, 1),
                "sliced_segments": len(sliced),
                "transcribe_calls": seen["transcribe_calls"],
            },
        )
        check(
            "slice_after_full_transcription",
            len(sliced) == 2 and any(seg["text"] == "synthetic-segment-b" for seg in sliced),
            {
                "slice_text_lengths": [len(seg["text"]) for seg in sliced],
                "slice_spans_boundary": True,
            },
        )


def test_cache_key_has_no_range() -> None:
    """Different ranges reuse one full-video transcription (schema 3 cache)."""
    with tempfile.TemporaryDirectory(prefix="v11-spy-cache-") as tmp:
        base = Path(tmp)
        audio = base / "synthetic-600s.wav"
        make_silence(audio, 600)
        calls = {"n": 0}
        url = "https://www.bilibili.com/video/BV1BASELINE2"

        def fake_transcribe(audio_path: Path) -> dict:
            calls["n"] += 1
            return {
                "source": "sensevoice_small",
                "language": "zh",
                "segments": [{"start": 0.0, "end": 600.0, "text": "synthetic"}],
            }

        cache_dir = base / "transcript"
        with mock.patch.object(ts, "TRANSCRIPT_DIR", cache_dir), \
                mock.patch.object(ts, "AUDIO_DIR", base / "audio"), \
                mock.patch.object(ts, "resolve_url", return_value=url), \
                mock.patch.object(ts, "video_key", return_value="BV1BASELINE2"), \
                mock.patch.object(ts, "fetch_subtitles", return_value=None), \
                mock.patch.object(ts, "ensure_video", return_value=base / "fake.mp4"), \
                mock.patch.object(ts, "ensure_audio", return_value=audio), \
                mock.patch.object(ts, "transcribe", side_effect=fake_transcribe):
            first = ts.get_transcript(url, refresh=True)
            second = ts.get_transcript(url)  # same video, different range upstream
            slice_a = slice_segments(second, 0, 10)
            slice_b = slice_segments(second, 500, 560)

        cache_file = cache_dir / "BV1BASELINE2.transcript.json"
        cached = json.loads(cache_file.read_text(encoding="utf-8")) if cache_file.exists() else {}
        check(
            "cache_key_has_no_range",
            calls["n"] == 1 and "start" not in cached and "end" not in cached,
            {
                "transcribe_calls_for_two_ranges": calls["n"],
                "cache_file": str(cache_file.relative_to(base)),
                "cache_top_level_keys": sorted(cached.keys()),
                "slice_a_segments": len(slice_a),
                "slice_b_segments": len(slice_b),
                "first_is_full": bool(first.get("full_text")),
            },
        )


def test_vad_truncation_and_model_reinit() -> None:
    """500 VAD ranges -> only 400 decoded, yet vad_segments reports 500."""
    with tempfile.TemporaryDirectory(prefix="v11-spy-vad-") as tmp:
        base = Path(tmp)
        model_dir = make_fake_model_dir(base)
        samples = np.zeros(16000 * 300, dtype=np.float32)  # 300 s fake audio
        ranges = [(index * 0.6, index * 0.6 + 0.5) for index in range(500)]
        counters = {"decode": 0, "init": 0}

        class FakeStream:
            def accept_waveform(self, sample_rate: int, chunk) -> None:
                pass

            def decode_stream(self) -> None:
                counters["decode"] += 1

            @property
            def result(self):
                return types.SimpleNamespace(text="synthetic", tokens=["synthetic"], timestamps=[0.0])

        class FakeRecognizer:
            @staticmethod
            def from_sense_voice(**kwargs):
                counters["init"] += 1
                return FakeRecognizer()

            def create_stream(self):
                return FakeStream()

            def decode_stream(self, stream) -> None:
                counters["decode"] += 1

        fake_sherpa = types.ModuleType("sherpa_onnx")
        fake_sherpa.OfflineRecognizer = FakeRecognizer

        with mock.patch.dict(sys.modules, {"sherpa_onnx": fake_sherpa}), \
                mock.patch.object(ts, "SENSEVOICE_DIR", model_dir), \
                mock.patch.object(ts, "SHORT_AUDIO_SECONDS", 60.0), \
                mock.patch.object(ts, "_load_wav", return_value=(16000, samples)), \
                mock.patch.object(ts, "_vad_ranges", return_value=ranges):
            first = ts.transcribe_sensevoice(base / "fake.wav")
            second = ts.transcribe_sensevoice(base / "fake.wav")

        check(
            "vad_ranges_truncated_at_400",
            counters["decode"] == 800 and first.get("vad_segments") == 500,
            {
                "discovered_ranges": 500,
                "processed_ranges_total_two_calls": counters["decode"],
                "processed_ranges_per_call": counters["decode"] // 2,
                "reported_vad_segments_first_call": first.get("vad_segments"),
                "reported_model": first.get("model"),
                "silently_truncated": (counters["decode"] // 2) < 500,
            },
        )
        check(
            "recognizer_rebuilt_per_call",
            counters["init"] == 2,
            {"recognizer_inits_for_two_calls": counters["init"], "calls": 2},
        )


def test_server_does_not_pass_range_down() -> None:
    """Static check of the server tool: range is applied only after load."""
    source = (ROOT / "bili_vision" / "server.py").read_text(encoding="utf-8")
    lines = [line.strip() for line in source.splitlines() if "load_transcript(" in line]
    joined = " ".join(lines)
    check(
        "server_slices_after_full_load",
        "load_transcript(video_url or DEFAULT_VIDEO_URL)" in joined and "slice_segments(" in source,
        {
            "load_transcript_lines": lines,
            "slice_segments_present": "slice_segments(" in source,
        },
    )


def main() -> int:
    # Historical report: this script reproduces the v1.0 (schema 3) behaviour.
    # On the V1.1 on-demand implementation it is expected not to apply, so it
    # skips instead of reporting a misleading failure.
    if getattr(ts, "SCHEMA", 3) != 3:
        print(f"SKIP: v1.0 baseline reproduction; current transcript schema is {ts.SCHEMA}")
        return 0
    started = time.perf_counter()
    print(f"baseline spy tests: repo={ROOT}")
    test_short_range_transcribes_full_audio()
    test_cache_key_has_no_range()
    test_vad_truncation_and_model_reinit()
    test_server_does_not_pass_range_down()

    payload = {
        "schema": 1,
        "phase": "V1.1-A",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "repo": str(ROOT),
        "python": sys.version.split()[0],
        "elapsed_seconds": round(time.perf_counter() - started, 3),
        "results": RESULTS,
        "failures": FAILURES,
        "verdict": "PASS" if not FAILURES else "FAIL",
    }
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"verdict: {payload['verdict']} -> {EVIDENCE}")
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    sys.exit(main())

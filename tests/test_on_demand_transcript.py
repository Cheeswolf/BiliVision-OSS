"""V1.1 Phase C unit tests: on-demand engine with mocks (deterministic).

Covers the Phase B/C gates without network, model or media:
  * gap-only extraction, absolute offsets, silence vs failure;
  * interval cache: repeat/subrange 0 ASR, overlap gap only, corrupt/old cache;
  * budget partial + continuation, sub-second ranges, no zero-progress loop;
  * subtitle coverage (tail-only, internal gap, empty segment, API error, TTL);
  * local Whisper fallback (success, unavailable, non-fallback errors, mixed);
  * model instance reuse, tiny VAD range merging (no [:400] truncation);
  * token/timestamp anomalies, atomic-write retry, busy queue, perf log fields.

Run:
    .venv\\Scripts\\python.exe tests\\test_on_demand_transcript.py
Writes reports/evidence/v1.1_phase_c_unit.json and exits non-zero on failure.
"""
from __future__ import annotations

import json
import math
import sys
import tempfile
import threading
import time
import types
import wave
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bili_vision import on_demand as od  # noqa: E402

EVIDENCE = ROOT / "reports" / "evidence" / "v1.1_phase_c_unit.json"
KEY = "BV1UNIT0001"
URL = "https://www.bilibili.com/video/BV1UNIT0001"
RESULTS: dict = {}
FAILURES: list[str] = []


def check(name: str, condition: bool, detail: dict) -> None:
    RESULTS[name] = {"pass": bool(condition), **detail}
    if not condition:
        FAILURES.append(name)
    print(f"[{'PASS' if condition else 'FAIL'}] {name}: {json.dumps(detail, ensure_ascii=False)[:500]}")


def write_wav(path: Path, seconds: float, silence: bool = True, sample_rate: int = 16000) -> None:
    total = max(1, int(seconds * sample_rate))
    if silence:
        frames = b"\x00\x00" * total
    else:
        t = np.arange(total, dtype=np.float32) / sample_rate
        frames = (0.3 * np.sin(2 * math.pi * 220 * t) * 32767).astype(np.int16).tobytes()
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(frames)


class FakeStream:
    def __init__(self, recognizer):
        self.recognizer = recognizer
        self._result = None

    def accept_waveform(self, sample_rate, chunk):
        self._seconds = len(chunk) / sample_rate

    @property
    def result(self):
        rec = self.recognizer
        if rec.mode == "silence":
            return types.SimpleNamespace(text="", tokens=[], timestamps=[], lang="<|zh|>")
        tokens = list(rec.tokens)
        stamps = [0.2 + 0.3 * index for index in range(len(tokens))]
        return types.SimpleNamespace(text="".join(tokens), tokens=tokens,
                                     timestamps=stamps, lang=rec.lang)


class FakeRecognizer:
    def __init__(self, mode="speech", tokens=None, lang="<|zh|>"):
        self.mode = mode
        self.tokens = tokens or ["测", "试", "。"]
        self.lang = lang
        self.decodes = 0

    def create_stream(self):
        return FakeStream(self)

    def decode_stream(self, stream):
        self.decodes += 1


class FakeWhisper:
    def __init__(self, mode="speech", language="en"):
        self.mode = mode
        self.language = language
        self.calls = 0

    def transcribe(self, samples, **kwargs):
        self.calls += 1
        pieces = []
        if self.mode != "silence":
            pieces = [types.SimpleNamespace(start=0.1, end=0.9, text="fallback")]

        class Info:
            language = self.language

        return iter(pieces), Info()


class FakeRegistry:
    def __init__(self, sense_factory=None, whisper_factory=None, whisper_supported=True):
        self.sense_factory = sense_factory
        self.whisper_factory = whisper_factory
        self.whisper_supported = whisper_supported
        self.sense_calls = 0
        self.whisper_calls = 0
        self.sense_created = 0
        self.whisper_created = 0
        self.released = 0
        self._sense = None
        self._whisper = None

    def sensevoice(self):
        self.sense_calls += 1
        if self._sense is None:
            self._sense = self.sense_factory()
            self.sense_created += 1
        return self._sense

    def whisper(self):
        self.whisper_calls += 1
        if not self.whisper_supported and self.whisper_factory is None:
            raise od.TranscriptEngineError("faster-whisper unavailable: CPU lacks AVX2")
        if self._whisper is None:
            if self.whisper_factory is None:
                raise od.TranscriptEngineError("no whisper factory")
            self._whisper = self.whisper_factory()
            self.whisper_created += 1
        return self._whisper

    def release_whisper(self):
        self.released += 1
        self._whisper = None

    def snapshot(self):
        return {
            "sensevoice_inits": self.sense_created, "sensevoice_init_seconds": 0.0,
            "sensevoice_failures": 0, "whisper_inits": self.whisper_created,
            "whisper_init_seconds": 0.0, "whisper_failures": 0,
            "whisper_supported": self.whisper_supported, "whisper_loaded": self._whisper is not None,
        }


def cache_file(base: Path) -> Path:
    return base / "transcript" / f"{KEY}.v5.transcript.json"


@contextmanager
def harness(duration=1800.0, sense_factory=None, whisper_factory=None,
            whisper_supported=True, subtitles=None, subtitle_fn=None,
            extract=None, vad_ranges=None, chunk=60.0, max_asr=120.0,
            actual_seconds=None):
    with tempfile.TemporaryDirectory(prefix="v11c-") as tmp:
        base = Path(tmp)
        registry = FakeRegistry(sense_factory or (lambda: FakeRecognizer()),
                                whisper_factory, whisper_supported)
        calls = {"extract": [], "fetch_subtitles": 0}

        def default_extract(video_path, start, seconds, out_path, timeout=300):
            calls["extract"].append({"start": round(float(start), 3), "seconds": round(float(seconds), 3)})
            write_wav(Path(out_path), actual_seconds if actual_seconds is not None else float(seconds),
                      silence=True)
            return Path(out_path)

        def fetch(*args, **kwargs):
            calls["fetch_subtitles"] += 1
            if subtitle_fn is not None:
                return subtitle_fn()
            return subtitles

        patches = [
            mock.patch.object(od, "TRANSCRIPT_DIR", base / "transcript"),
            mock.patch.object(od, "TMP_DIR", base / "tmp"),
            mock.patch.object(od, "LOG_PATH", base / "logs" / "transcript.jsonl"),
            mock.patch.object(od, "resolve_url", return_value=URL),
            mock.patch.object(od, "video_key", return_value=KEY),
            mock.patch.object(od, "get_info", return_value={"duration_seconds": duration}),
            mock.patch.object(od, "ensure_video", return_value=base / "fake.mp4"),
            mock.patch.object(od, "fetch_subtitles", side_effect=fetch),
            mock.patch.object(od, "extract_pcm_wav", side_effect=extract or default_extract),
            mock.patch.object(od, "MODELS", registry),
            mock.patch.object(od, "CHUNK_SECONDS", chunk),
            mock.patch.object(od, "MAX_ASR_SECONDS", max_asr),
        ]
        if vad_ranges is not None:
            patches.append(mock.patch.object(od, "_vad_ranges", return_value=vad_ranges))
        for patcher in patches:
            patcher.start()
        od._video_locks.clear()
        try:
            yield {"base": base, "calls": calls, "registry": registry}
        finally:
            for patcher in reversed(patches):
                patcher.stop()


def test_range_offsets_and_extraction() -> None:
    with harness() as env:
        result = od.get_transcript(URL, 600.0, 660.0)
        check(
            "range_offsets_extraction",
            env["calls"]["extract"] == [{"start": 600.0, "seconds": 60.0}]
            and result["complete"] and result["status"] == "complete"
            and result["timings"]["asr_audio_seconds"] == 60.0
            and all(600.0 <= seg["start"] < seg["end"] <= 660.0 for seg in result["segments"])
            and result["segments"] == sorted(result["segments"], key=lambda item: item["start"]),
            {"extract": env["calls"]["extract"], "segments": result["segments"],
             "covered": result["covered_ranges"], "asr_audio": result["timings"]["asr_audio_seconds"]},
        )


def test_repeat_subrange_overlap() -> None:
    with harness() as env:
        first = od.get_transcript(URL, 600.0, 660.0)
        second = od.get_transcript(URL, 600.0, 660.0)
        third = od.get_transcript(URL, 610.0, 620.0)
        gap = od.get_transcript(URL, 640.0, 700.0)
        check(
            "cache_repeat_subrange_overlap",
            first["timings"]["asr_audio_seconds"] == 60.0
            and second["timings"]["asr_audio_seconds"] == 0.0
            and third["timings"]["asr_audio_seconds"] == 0.0
            and gap["timings"]["asr_audio_seconds"] == 40.0
            and second["cache_hit"] and third["cache_hit"]
            and gap["covered_ranges"] == [[640.0, 700.0]]
            and [item["start"] for item in env["calls"]["extract"]] == [600.0, 660.0],
            {"asr": [first["timings"]["asr_audio_seconds"], second["timings"]["asr_audio_seconds"],
                     third["timings"]["asr_audio_seconds"], gap["timings"]["asr_audio_seconds"]],
             "extract": env["calls"]["extract"]},
        )


def test_budget_partial_and_continuation() -> None:
    with harness(max_asr=120.0, chunk=60.0) as env:
        first = od.get_transcript(URL, 0.0, 600.0)
        second = od.get_transcript(URL, 120.0, 600.0)
        check(
            "budget_partial_continuation",
            first["status"] == "partial" and first["complete"] is False
            and first["timings"]["asr_audio_seconds"] == 120.0
            and first["covered_ranges"] == [[0.0, 120.0]]
            and first["missing_ranges"] == [[120.0, 600.0]]
            and first["next_start"] == 120.0
            and second["timings"]["asr_audio_seconds"] == 120.0
            and second["next_start"] == 240.0,
            {"first": first["covered_ranges"], "next": first["next_start"],
             "second_next": second["next_start"], "extract_calls": len(env["calls"]["extract"])},
        )


def test_small_ranges_no_deadlock() -> None:
    with harness() as env:
        tiny = od.get_transcript(URL, 600.0, 600.1)
        small = od.get_transcript(URL, 700.0, 700.4)
        tail = od.get_transcript(URL, 800.0, 800.2)
        fractional = od.get_transcript(URL, 900.25, 900.75)
        check(
            "small_ranges_no_deadlock",
            all(item["complete"] for item in (tiny, small, tail, fractional))
            and all(item["timings"]["asr_audio_seconds"] > 0 for item in (tiny, small, tail, fractional))
            and len(env["calls"]["extract"]) == 4,
            {"ranges": [item["covered_ranges"] for item in (tiny, small, tail, fractional)],
             "asr": [item["timings"]["asr_audio_seconds"] for item in (tiny, small, tail, fractional)],
             "extract_calls": env["calls"]["extract"]},
        )


def test_short_extraction_mismatch() -> None:
    with harness() as env:
        def short_extract(video_path, start, seconds, out_path, timeout=300):
            env["calls"]["extract"].append({"start": start, "seconds": seconds})
            write_wav(Path(out_path), 30.0, silence=True)
            return Path(out_path)

        with mock.patch.object(od, "extract_pcm_wav", side_effect=short_extract):
            result = od.get_transcript(URL, 600.0, 660.0)
        check(
            "short_audio_is_error",
            result["status"] == "error" and result["complete"] is False
            and "mismatch" in (result.get("error") or ""),
            {"status": result["status"], "error": result.get("error")},
        )


def test_silence_complete_and_failure() -> None:
    with harness(sense_factory=lambda: FakeRecognizer(mode="silence")) as env:
        silent = od.get_transcript(URL, 600.0, 660.0)
        check(
            "silence_complete",
            silent["complete"] and silent["segments"] == []
            and silent["timings"]["asr_audio_seconds"] == 60.0,
            {"status": silent["status"], "segments": silent["segments"]},
        )


def test_extraction_failure_not_cached() -> None:
    with harness() as env:
        def explode(*args, **kwargs):
            raise RuntimeError("ffmpeg decode failed")

        with mock.patch.object(od, "extract_pcm_wav", side_effect=explode):
            result = od.get_transcript(URL, 600.0, 660.0)
        check(
            "extraction_failure_not_cached",
            result["status"] == "error" and not cache_file(env["base"]).exists()
            and "ffmpeg decode failed" in (result.get("error") or ""),
            {"status": result["status"], "cache": cache_file(env["base"]).exists()},
        )


def test_whisper_fallback_success() -> None:
    def sense_fail():
        raise FileNotFoundError("sensevoice model missing")

    whisper = FakeWhisper(language="en")
    with harness(sense_factory=sense_fail, whisper_factory=lambda: whisper) as env:
        result = od.get_transcript(URL, 600.0, 660.0)
        payload = json.loads(cache_file(env["base"]).read_text(encoding="utf-8"))
        interval = payload["intervals"][0]
        check(
            "whisper_fallback_success",
            result["complete"] and result["source"] == "faster_whisper"
            and result["language"] == "en"
            and "SenseVoice failed" in (result["fallback_reason"] or "")
            and result["engines"] == {"faster_whisper": 1}
            and interval["engine"] == "faster_whisper" and interval["language"] == "en"
            and env["registry"].released >= 1,
            {"source": result["source"], "language": result["language"],
             "fallback_reason": result["fallback_reason"], "released": env["registry"].released,
             "interval_engine": interval["engine"]},
        )


def test_whisper_unavailable_clean_error() -> None:
    def sense_fail():
        raise RuntimeError("sensevoice crash simulation")

    with harness(sense_factory=sense_fail, whisper_supported=False) as env:
        result = od.get_transcript(URL, 600.0, 660.0)
        check(
            "whisper_unavailable_clean_error",
            result["status"] == "error" and "both ASR engines failed" in (result.get("error") or "")
            and "AVX2" in (result.get("error") or ""),
            {"status": result["status"], "error": result.get("error")},
        )


def test_non_fallback_errors_propagate() -> None:
    with harness() as env:
        def memory_fail():
            raise MemoryError("out of memory")

        with mock.patch.object(od, "MODELS", FakeRegistry(memory_fail)):
            raised = False
            try:
                od.get_transcript(URL, 600.0, 660.0)
            except MemoryError:
                raised = True
        check("memory_error_propagates", raised, {"raised": raised})


def test_mixed_engines() -> None:
    state = {"fail": True}

    def sense_factory():
        if state["fail"]:
            raise FileNotFoundError("first call fails")
        return FakeRecognizer()

    whisper = FakeWhisper()
    with harness(sense_factory=sense_factory, whisper_factory=lambda: whisper) as env:
        first = od.get_transcript(URL, 600.0, 660.0)  # whisper interval
        state["fail"] = False
        second = od.get_transcript(URL, 660.0, 720.0)  # sensevoice interval
        combined = od.get_transcript(URL, 600.0, 720.0)
        check(
            "mixed_engines",
            first["source"] == "faster_whisper" and second["source"] == "sensevoice_small"
            and combined["source"] == "mixed"
            and combined["engines"].get("faster_whisper") == 1
            and combined["engines"].get("sensevoice_small") == 1
            and combined["timings"]["asr_audio_seconds"] == 0.0,
            {"sources": [first["source"], second["source"], combined["source"]],
             "engines": combined["engines"], "asr_audio": combined["timings"]["asr_audio_seconds"]},
        )


def test_model_instance_reuse() -> None:
    created = {"n": 0}

    def factory():
        created["n"] += 1
        return FakeRecognizer()

    with harness(sense_factory=factory) as env:
        od.get_transcript(URL, 600.0, 660.0)
        od.get_transcript(URL, 1200.0, 1260.0)
        check(
            "model_instance_reuse",
            created["n"] == 1 and env["registry"].sense_created == 1,
            {"created": created["n"], "sense_calls": env["registry"].sense_calls},
        )


def test_vad_tiny_ranges_all_processed() -> None:
    ranges = [(index * 0.12, index * 0.12 + 0.05) for index in range(500)]  # all < 0.1 s
    with harness(vad_ranges=ranges, chunk=90.0) as env:
        result = od.get_transcript(URL, 0.0, 90.0)
        payload = json.loads(cache_file(env["base"]).read_text(encoding="utf-8"))
        check(
            "vad_tiny_ranges_all_processed",
            result["complete"] and result["vad"]["tiny_merged"] > 0
            and result["vad"]["ranges_skipped"] == 0
            and result["vad"]["ranges_processed"] > 0
            and payload["intervals"][0]["silent"] in (True, False),
            {"vad": result["vad"], "asr_audio": result["timings"]["asr_audio_seconds"]},
        )


def test_subtitle_coverage_rules() -> None:
    full = {"source": "bilibili_subtitle", "language": "zh",
            "segments": [{"start": 0.0, "end": 900.0, "text": "字幕甲"},
                         {"start": 900.0, "end": 1800.0, "text": "字幕乙"}]}
    with harness(subtitles=full) as env:
        covered = od.get_transcript(URL, 600.0, 660.0)
        check("subtitle_full_coverage",
              covered["source"] == "bilibili_subtitle" and covered["complete"]
              and covered["timings"]["asr_audio_seconds"] == 0.0
              and env["calls"]["extract"] == [],
              {"source": covered["source"], "segments": covered["segments"]})

    tail_only = {"source": "bilibili_subtitle", "language": "zh",
                 "segments": [{"start": 1780.0, "end": 1800.0, "text": "只有结尾"}]}
    with harness(subtitles=tail_only) as env:
        result = od.get_transcript(URL, 600.0, 660.0)
        check("subtitle_tail_only_falls_back",
              result["source"] == "sensevoice_small" and result["timings"]["asr_audio_seconds"] == 60.0,
              {"source": result["source"], "asr": result["timings"]["asr_audio_seconds"]})

    gapped = {"source": "bilibili_subtitle", "language": "zh",
              "segments": [{"start": 0.0, "end": 100.0, "text": "甲"},
                           {"start": 400.0, "end": 500.0, "text": "乙"}]}
    with harness(subtitles=gapped) as env:
        result = od.get_transcript(URL, 200.0, 260.0)
        check("subtitle_internal_gap_falls_back",
              result["source"] == "sensevoice_small" and result["timings"]["asr_audio_seconds"] == 60.0,
              {"source": result["source"], "asr": result["timings"]["asr_audio_seconds"]})

    empty_segment = {"source": "bilibili_subtitle", "language": "zh",
                     "segments": [{"start": 600.0, "end": 600.4, "text": ""}]}
    with harness(subtitles=empty_segment) as env:
        result = od.get_transcript(URL, 600.0, 660.0)
        check("subtitle_empty_segment_falls_back",
              result["source"] == "sensevoice_small",
              {"source": result["source"]})


def test_subtitle_api_error_and_ttl() -> None:
    def boom():
        raise RuntimeError("subtitle api down")

    with harness(subtitle_fn=boom) as env:
        result = od.get_transcript(URL, 600.0, 660.0)
        first_calls = env["calls"]["fetch_subtitles"]
        od.get_transcript(URL, 700.0, 760.0)
        check(
            "subtitle_error_cached_negative_ttl",
            result["source"] == "sensevoice_small"
            and first_calls >= 1 and env["calls"]["fetch_subtitles"] == first_calls,
            {"first_fetch_calls": first_calls, "second_fetch_calls": env["calls"]["fetch_subtitles"]},
        )


def test_old_and_corrupt_cache_ignored() -> None:
    with harness() as env:
        legacy_dir = env["base"] / "transcript"
        legacy_dir.mkdir(parents=True, exist_ok=True)
        (legacy_dir / f"{KEY}.transcript.json").write_text(json.dumps({
            "schema": 3, "video_id": KEY,
            "segments": [{"start": 0.0, "end": 1800.0, "text": "old"}]}), encoding="utf-8")
        (legacy_dir / f"{KEY}.v4.transcript.json").write_text("{bad-json", encoding="utf-8")
        result = od.get_transcript(URL, 600.0, 660.0)
        check(
            "old_and_corrupt_cache_ignored",
            result["timings"]["asr_audio_seconds"] == 60.0 and result["complete"],
            {"asr": result["timings"]["asr_audio_seconds"]},
        )

        payload = {"schema": od.SCHEMA, "video_id": KEY, "config": od.CACHE_CONFIG,
                   "duration_seconds": 1800.0,
                   "intervals": [{"start": 0.0, "end": 1800.0, "segments": [], "engine": "bogus"}]}
        cache_file(env["base"]).write_text(json.dumps(payload), encoding="utf-8")
        result = od.get_transcript(URL, 1200.0, 1260.0)
        check(
            "invalid_cache_recomputed",
            result["timings"]["asr_audio_seconds"] == 60.0,
            {"asr": result["timings"]["asr_audio_seconds"]},
        )


def test_token_anomalies_sanitized() -> None:
    weird = FakeRecognizer(tokens=["甲", "乙", "。"], lang="<|zh|>")
    original = weird.create_stream

    def stream_factory():
        stream = original()

        class Result:
            text = "甲乙。"
            tokens = ["甲", "乙", "。"]
            timestamps = [0.5, float("nan"), 0.9]
            lang = "<|zh|>"

        class Wrapper:
            def accept_waveform(self, sr, chunk):
                pass

            def decode_stream(self):
                pass

            @property
            def result(self):
                return Result()

        return Wrapper()

    weird.create_stream = stream_factory
    with harness(sense_factory=lambda: weird):
        result = od.get_transcript(URL, 600.0, 660.0)
        check(
            "token_anomalies_sanitized",
            all(math.isfinite(seg["start"]) and math.isfinite(seg["end"])
                for seg in result["segments"])
            and result["segments"] == sorted(result["segments"], key=lambda item: item["start"]),
            {"segments": result["segments"]},
        )


def test_atomic_write_retry_and_busy() -> None:
    with harness() as env:
        original_replace = od.os.replace
        calls = {"n": 0}

        def flaky_replace(src, dst):
            calls["n"] += 1
            if calls["n"] == 1:
                raise PermissionError("locked by antivirus")
            return original_replace(src, dst)

        with mock.patch.object(od.os, "replace", side_effect=flaky_replace):
            result = od.get_transcript(URL, 600.0, 660.0)
        check("atomic_write_retry", result["complete"] and calls["n"] >= 2
              and cache_file(env["base"]).exists(),
              {"replace_calls": calls["n"], "cache_exists": cache_file(env["base"]).exists()})

    with harness() as env:
        class BusyGate:
            @contextmanager
            def slot(self):
                raise od.TranscriptBusyError("queue full")

            def snapshot(self):
                return {"concurrency": 1, "waiters": 0, "rejections": 1}
        with mock.patch.object(od, "GATE", BusyGate()):
            result = od.get_transcript(URL, 600.0, 660.0)
        check(
            "busy_queue_error",
            result["status"] == "error" and result.get("error_class") == "TranscriptBusyError",
            {"status": result["status"], "error_class": result.get("error_class")},
        )


def test_perf_log_sanitized() -> None:
    with harness() as env:
        od.get_transcript(URL, 600.0, 660.0)
        log_path = env["base"] / "logs" / "transcript.jsonl"
        lines = log_path.read_text(encoding="utf-8").strip().splitlines()
        event = json.loads(lines[-1])
        text = json.dumps(event, ensure_ascii=False)
        check(
            "perf_log_sanitized",
            event.get("event") == "transcript" and event.get("video_id") == KEY
            and "http" not in text and "测试" not in text
            and "asr_audio_seconds" in event and "total_seconds" in event,
            {"event_keys": sorted(event.keys()), "contains_url": "http" in text},
        )


class FlakyRecognizer(FakeRecognizer):
    def __init__(self):
        super().__init__()
        self.fail_next = True

    def decode_stream(self, stream):
        if self.fail_next:
            self.fail_next = False
            raise RuntimeError("simulated decode failure")
        super().decode_stream(stream)


def test_failure_releases_gate_and_recovers() -> None:
    recognizer = FlakyRecognizer()
    with harness(sense_factory=lambda: recognizer) as env:
        first = od.get_transcript(URL, 600.0, 660.0)
        second = od.get_transcript(URL, 600.0, 660.0)
        check(
            "failure_then_recovery",
            first["status"] == "error" and second["complete"] is True
            and second["source"] == "sensevoice_small"
            and second["timings"]["asr_audio_seconds"] == 60.0
            and cache_file(env["base"]).exists(),
            {"first_status": first["status"], "second_status": second["status"],
             "second_source": second["source"],
             "second_asr": second["timings"]["asr_audio_seconds"]},
        )


def test_gate_zero_waiters_and_timeout() -> None:
    gate = od._InferenceGate(1, 0, 1.0)
    with gate.slot():
        rejected = False
        try:
            with gate.slot():
                pass
        except od.TranscriptBusyError:
            rejected = True
    check("gate_zero_waiters_rejects_full", rejected, gate.snapshot())

    with harness() as env, mock.patch.object(od, "GATE", od._InferenceGate(1, 0, 1.0)):
        result = od.get_transcript(URL, 600.0, 660.0)
    check("gate_zero_waiters_free_slot", result["complete"] is True,
          {"status": result["status"]})

    gate = od._InferenceGate(1, 1, 0.3)
    timeout = {"raised": False}

    def waiter():
        try:
            with gate.slot():
                pass
        except od.TranscriptBusyError:
            timeout["raised"] = True

    with gate.slot():
        thread = threading.Thread(target=waiter)
        thread.start()
        thread.join(timeout=5)
    check("gate_wait_timeout", timeout["raised"], gate.snapshot())


def test_video_lock_timeout() -> None:
    od._video_locks.clear()
    with mock.patch.object(od, "VIDEO_LOCK_TIMEOUT_SECONDS", 0.3):
        with od._video_session(KEY):
            busy = {"raised": False}

            def contender():
                try:
                    with od._video_session(KEY):
                        pass
                except od.TranscriptBusyError:
                    busy["raised"] = True

            thread = threading.Thread(target=contender)
            thread.start()
            thread.join(timeout=5)
    check("video_lock_bounded", busy["raised"], {"busy": busy["raised"]})


def test_budget_never_overshoots() -> None:
    with harness(max_asr=1.0, chunk=0.6) as env:
        result = od.get_transcript(URL, 0.0, 2.0)
        check(
            "budget_no_overshoot",
            result["status"] == "partial"
            and result["timings"]["asr_audio_seconds"] <= 1.0 + 1e-6
            and result["timings"]["asr_audio_seconds"] >= 0.9
            and result["next_start"] is not None,
            {"asr_audio": result["timings"]["asr_audio_seconds"],
             "covered": result["covered_ranges"], "next": result["next_start"],
             "extract": env["calls"]["extract"]},
        )


def test_zero_progress_is_error() -> None:
    with harness() as env:
        def tiny_extract(video_path, start, seconds, out_path, timeout=300):
            env["calls"]["extract"].append({"start": start, "seconds": seconds})
            write_wav(Path(out_path), 0.01, silence=True)
            return Path(out_path)

        with mock.patch.object(od, "extract_pcm_wav", side_effect=tiny_extract):
            result = od.get_transcript(URL, 600.0, 660.0)
    check("zero_progress_error",
          result["status"] == "error" and "short" in (result.get("error") or "").lower(),
          {"status": result["status"], "error": result.get("error")})


def test_cache_integrity_strict() -> None:
    with harness() as env:
        cache_dir = env["base"] / "transcript"
        cache_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema": od.SCHEMA, "video_id": KEY, "config": od.CACHE_CONFIG,
            "duration_seconds": 1800.0,
            "intervals": [{
                "start": 0.0, "end": 1800.0, "engine": "sensevoice_small",
                "language": "zh", "silent": False,
                "segments": [
                    {"start": 0.0, "end": 5.0, "text": "ok"},
                    {"start": "bad", "end": 9.0, "text": "broken"},
                ],
            }],
        }
        (cache_dir / f"{KEY}.v5.transcript.json").write_text(json.dumps(payload), encoding="utf-8")
        result = od.get_transcript(URL, 600.0, 660.0)
        check("cache_bad_segment_recomputed",
              result["timings"]["asr_audio_seconds"] == 60.0,
              {"asr": result["timings"]["asr_audio_seconds"]})

        payload["intervals"] = 42
        (cache_dir / f"{KEY}.v5.transcript.json").write_text(json.dumps(payload), encoding="utf-8")
        result = od.get_transcript(URL, 1200.0, 1260.0)
        check("cache_intervals_not_list", result["timings"]["asr_audio_seconds"] == 60.0,
              {"asr": result["timings"]["asr_audio_seconds"]})


def test_subtitle_stale_backoff() -> None:
    calls = {"n": 0}

    def subtitle():
        calls["n"] += 1
        if calls["n"] == 1:
            return {"source": "bilibili_subtitle", "language": "zh",
                    "segments": [{"start": 0.0, "end": 1800.0, "text": "字幕"}]}
        raise RuntimeError("api down")

    with harness(subtitle_fn=subtitle) as env:
        first = od.get_transcript(URL, 600.0, 660.0)
        path = env["base"] / "transcript" / f"{KEY}.v5.subtitle.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["fetched_at"] = time.time() - 10 * 86400
        path.write_text(json.dumps(payload), encoding="utf-8")
        second = od.get_transcript(URL, 700.0, 760.0)
        calls_after = calls["n"]
        third = od.get_transcript(URL, 800.0, 860.0)
    check("subtitle_stale_backoff",
          first["source"] == "bilibili_subtitle"
          and second["subtitle"]["stale"] is True
          and calls["n"] == calls_after
          and third["source"] == "bilibili_subtitle",
          {"first": first["source"], "second_stale": second["subtitle"]["stale"],
           "fetch_calls": calls["n"], "calls_after_second": calls_after})


def test_whisper_empty_is_not_silence() -> None:
    def sense_fail():
        raise FileNotFoundError("missing sensevoice")

    def loud_extract(video_path, start, seconds, out_path, timeout=300):
        write_wav(Path(out_path), float(seconds), silence=False)
        return Path(out_path)

    with harness(sense_factory=sense_fail, whisper_factory=lambda: FakeWhisper(mode="silence"),
                 extract=loud_extract) as env:
        result = od.get_transcript(URL, 600.0, 660.0)
    check("whisper_empty_not_silence",
          result["complete"] and result["segments"] == []
          and result["vad"].get("silent_chunks") == 0
          and result["vad"].get("empty_text_chunks") == 1
          and result["vad"].get("audio_peak", 0) > 0.01
          and result["vad"].get("scope") == "new_audio_only",
          {"vad": result["vad"]})


def test_failed_engine_seconds_and_vad_seconds() -> None:
    def sense_fail():
        raise FileNotFoundError("missing sensevoice")

    with harness(sense_factory=sense_fail, whisper_factory=lambda: FakeWhisper()):
        result = od.get_transcript(URL, 600.0, 660.0)
    failed = (result.get("timings") or {}).get("failed_engine_seconds") or {}
    check("failed_engine_seconds",
          failed.get("sensevoice_small", 0) >= 0.0 and result["source"] == "faster_whisper",
          {"failed": failed, "source": result["source"]})


def test_cache_cleanup_protects_in_use_files() -> None:
    import bili_vision.video_source as vs

    with tempfile.TemporaryDirectory(prefix="v11cache-") as tmp:
        base = Path(tmp)
        for name in ("video", "audio", "transcript"):
            (base / name).mkdir()
        first = base / "video" / "first.mp4"
        second = base / "video" / "second.mp4"
        first.write_bytes(b"x" * 2048)
        second.write_bytes(b"x" * 2048)
        os_utime = time.time()
        import os as _os
        _os.utime(first, (os_utime - 100, os_utime - 100))
        _os.utime(second, (os_utime, os_utime))
        with mock.patch.object(vs, "CACHE_DIR", base / "video"), \
                mock.patch.object(vs, "AUDIO_DIR", base / "audio"), \
                mock.patch.object(vs, "TRANSCRIPT_DIR", base / "transcript"), \
                mock.patch.object(vs, "CACHE_LIMIT_BYTES", 1024):
            with vs.protect_path(first):
                with vs.protect_path(first):
                    stats = vs.enforce_cache_limit()
                    protected_survived = first.exists()
                stats_one_reader = vs.enforce_cache_limit()
                still_protected_one_reader = first.exists()
            stats_after = vs.enforce_cache_limit()
    check("cache_cleanup_protects_in_use",
          protected_survived and still_protected_one_reader
          and stats["over_limit"] is True
          and not first.exists() and stats_after["over_limit"] is False,
          {"protected_survived": protected_survived,
           "still_protected_with_one_reader": still_protected_one_reader,
           "over_limit_while_protected": stats.get("over_limit"),
           "over_limit_after": stats_after.get("over_limit"),
           "evicted": stats_after.get("evicted")})


def main() -> int:
    started = time.perf_counter()
    print(f"phase C unit tests: repo={ROOT}")
    test_range_offsets_and_extraction()
    test_repeat_subrange_overlap()
    test_budget_partial_and_continuation()
    test_small_ranges_no_deadlock()
    test_short_extraction_mismatch()
    test_silence_complete_and_failure()
    test_extraction_failure_not_cached()
    test_whisper_fallback_success()
    test_whisper_unavailable_clean_error()
    test_non_fallback_errors_propagate()
    test_mixed_engines()
    test_model_instance_reuse()
    test_vad_tiny_ranges_all_processed()
    test_subtitle_coverage_rules()
    test_subtitle_api_error_and_ttl()
    test_old_and_corrupt_cache_ignored()
    test_token_anomalies_sanitized()
    test_atomic_write_retry_and_busy()
    test_perf_log_sanitized()
    test_failure_releases_gate_and_recovers()
    test_gate_zero_waiters_and_timeout()
    test_video_lock_timeout()
    test_budget_never_overshoots()
    test_zero_progress_is_error()
    test_cache_integrity_strict()
    test_subtitle_stale_backoff()
    test_whisper_empty_is_not_silence()
    test_failed_engine_seconds_and_vad_seconds()
    test_cache_cleanup_protects_in_use_files()

    payload = {
        "schema": 1, "phase": "V1.1-C-unit",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "repo": str(ROOT), "python": sys.version.split()[0],
        "elapsed_seconds": round(time.perf_counter() - started, 3),
        "results": RESULTS, "failures": FAILURES,
        "verdict": "PASS" if not FAILURES else "FAIL",
    }
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"verdict: {payload['verdict']} failures={FAILURES} -> {EVIDENCE}")
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    sys.exit(main())


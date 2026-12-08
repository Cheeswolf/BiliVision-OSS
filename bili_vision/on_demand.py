"""V1.1 on-demand transcript engine (Phase C).

The engine transcribes only the uncached gaps of a requested range:

  * subtitle track first, but only when its own segments cover the request;
  * per-range ASR cache (schema 5) with strict validation, atomic writes and
    the shared ``artifacts`` cache budget;
  * local FFmpeg extraction of the gap (16 kHz mono PCM), length verified;
  * SenseVoice primary engine with automatic language detection and a local
    faster-whisper fallback on the same PCM chunk (when the CPU can run it);
  * lazy model singletons, serial inference by default with a bounded waiting
    queue, per-video single-flight locks and cache hits that do not wait for
    another video's ASR;
  * a per-request ASR budget that yields an explicit partial result with
    ``next_start`` (never a silent truncation), including sub-second ranges;
  * structured, sanitised JSONL performance logs.
"""
from __future__ import annotations

import ctypes
import gc
import json
import math
import os
import re
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from .audio_tools import extract_pcm_wav
from .limits import (
    TRANSCRIPT_CHUNK_SECONDS,
    TRANSCRIPT_INFERENCE_CONCURRENCY,
    TRANSCRIPT_KEEP_FALLBACK_MODEL,
    TRANSCRIPT_MAX_ASR_SECONDS,
    TRANSCRIPT_MAX_WAITERS,
    TRANSCRIPT_MIN_ASR_SECONDS,
    TRANSCRIPT_QUEUE_TIMEOUT_SECONDS,
    TRANSCRIPT_SUBTITLE_ERROR_TTL_SECONDS,
    TRANSCRIPT_SUBTITLE_NEGATIVE_TTL_SECONDS,
    TRANSCRIPT_SUBTITLE_TTL_SECONDS,
    TRANSCRIPT_VIDEO_LOCK_TIMEOUT_SECONDS,
)
from .transcript_source import (
    MODEL_DIR as WHISPER_DIR,
    SENSEVOICE_DIR,
    SHORT_AUDIO_SECONDS,
    TRANSCRIPT_DIR,
    TMP_DIR,
    VAD_MODEL,
    _load_wav,
    _sensevoice_segments,
    _vad_ranges,
)
from .subtitles import cookie_status as subtitle_cookie_status
from .subtitles import fetch_subtitles_detailed
from .video_source import (
    ensure_video,
    enforce_cache_limit,
    get_info,
    protect_path,
    resolve_url,
    video_key,
)

ROOT = Path(__file__).resolve().parents[1]
LOG_PATH = ROOT / "logs" / "transcript.jsonl"

SCHEMA = 5
# Subtitle cache is versioned separately: V1.2 stores the chosen track's
# language/generation metadata next to the segments. The ASR cache schema above
# is unchanged, so existing ASR progress stays valid.
SUBTITLE_SCHEMA = 6
SENSEVOICE_MODEL_ID = "sensevoice-small-int8-v5"
WHISPER_MODEL_ID = "faster-whisper-small-int8"
LANGUAGE_POLICY = "auto"
SILENCE_PEAK = 0.003
MIN_AUDIO_SECONDS = 0.03
SUBTITLE_PAD_START = 0.15
SUBTITLE_PAD_END = 0.75
# A subtitle track normally ends a little before the video does; a trailing gap
# no larger than this still counts as covered so a full-video subtitle request
# is not forced into ASR just for the last second. Likewise a tiny leading gap
# (subtitle starts slightly after 0) is treated as covered.
SUBTITLE_END_TOLERANCE = 2.0
SUBTITLE_START_TOLERANCE = 0.5
MAX_LOOP_ITERATIONS = 64
VAD_MIN_RANGE_SECONDS = 0.10


def _positive(value, default: float, minimum: float = 0.01, maximum: float = 3600.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number) or number < minimum or number > maximum:
        return default
    return number


CHUNK_SECONDS = _positive(TRANSCRIPT_CHUNK_SECONDS, 60.0)
MAX_ASR_SECONDS = _positive(TRANSCRIPT_MAX_ASR_SECONDS, 120.0)
MIN_ASR_SECONDS = min(_positive(TRANSCRIPT_MIN_ASR_SECONDS, 0.2, 0.05, 5.0), CHUNK_SECONDS)
REQUESTED_INFERENCE_CONCURRENCY = int(min(2, max(1, TRANSCRIPT_INFERENCE_CONCURRENCY)))
# Only serial inference is validated for shared recognizers on this 8 GB CPU box.
INFERENCE_CONCURRENCY = 1
MAX_WAITERS = int(min(20, max(0, TRANSCRIPT_MAX_WAITERS)))
QUEUE_TIMEOUT_SECONDS = _positive(TRANSCRIPT_QUEUE_TIMEOUT_SECONDS, 30.0, 1.0, 600.0)
VIDEO_LOCK_TIMEOUT_SECONDS = _positive(TRANSCRIPT_VIDEO_LOCK_TIMEOUT_SECONDS, 30.0, 1.0, 600.0)
KEEP_FALLBACK_MODEL = bool(TRANSCRIPT_KEEP_FALLBACK_MODEL)
SUBTITLE_TTL = max(0, int(TRANSCRIPT_SUBTITLE_TTL_SECONDS))
SUBTITLE_NEGATIVE_TTL = max(0, int(TRANSCRIPT_SUBTITLE_NEGATIVE_TTL_SECONDS))
SUBTITLE_ERROR_TTL = max(0, int(TRANSCRIPT_SUBTITLE_ERROR_TTL_SECONDS))

CACHE_CONFIG = {
    "schema": SCHEMA,
    "model": SENSEVOICE_MODEL_ID,
    "fallback_model": WHISPER_MODEL_ID,
    "language_policy": LANGUAGE_POLICY,
    "sample_rate": 16000,
    "vad": {"min_silence": 0.25, "min_speech": 0.25, "max_speech": 20.0},
    "chunk_seconds": CHUNK_SECONDS,
}

_NON_FALLBACK_ERRORS = (MemoryError, KeyboardInterrupt, SystemExit)


class TranscriptBusyError(RuntimeError):
    """The bounded inference queue is full; the caller should retry later."""


class TranscriptRangeError(ValueError):
    """The requested range cannot be processed as asked."""


class TranscriptEngineError(RuntimeError):
    """Extraction or both ASR engines failed."""


# ---------------------------------------------------------------- models
def _cpu_supports_avx2() -> bool:
    """faster-whisper (CTranslate2) needs AVX/FMA3; Tremont Celerons lack it."""
    if os.name != "nt":
        return True
    try:
        PF_AVX2 = 40
        return bool(ctypes.windll.kernel32.IsProcessorFeaturePresent(PF_AVX2))
    except Exception:  # noqa: BLE001
        return False


class _ModelRegistry:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._sense = None
        self._whisper = None
        self._sense_inits = 0
        self._sense_failures = 0
        self._sense_init_seconds = 0.0
        self._whisper_inits = 0
        self._whisper_failures = 0
        self._whisper_init_seconds = 0.0
        self._whisper_supported = _cpu_supports_avx2()

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "sensevoice_inits": self._sense_inits,
                "sensevoice_init_seconds": round(self._sense_init_seconds, 3),
                "sensevoice_failures": self._sense_failures,
                "whisper_inits": self._whisper_inits,
                "whisper_init_seconds": round(self._whisper_init_seconds, 3),
                "whisper_failures": self._whisper_failures,
                "whisper_supported": self._whisper_supported,
                "whisper_loaded": self._whisper is not None,
            }

    def sensevoice(self):
        with self._lock:
            if self._sense is not None:
                return self._sense
            import sherpa_onnx

            model = SENSEVOICE_DIR / "model.int8.onnx"
            tokens = SENSEVOICE_DIR / "tokens.txt"
            if not model.exists() or not tokens.exists():
                self._sense_failures += 1
                raise FileNotFoundError("SenseVoice model files are missing")
            started = time.perf_counter()
            try:
                self._sense = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                    model=str(model), tokens=str(tokens), num_threads=4,
                    use_itn=True, language="",  # empty = automatic language ID
                )
            except Exception:
                self._sense_failures += 1
                raise
            self._sense_inits += 1
            self._sense_init_seconds += time.perf_counter() - started
            return self._sense

    def whisper(self):
        with self._lock:
            if self._whisper is not None:
                return self._whisper
            if not self._whisper_supported:
                self._whisper_failures += 1
                raise TranscriptEngineError(
                    "faster-whisper unavailable: CPU lacks AVX2 (CTranslate2 requirement)"
                )
            from faster_whisper import WhisperModel

            started = time.perf_counter()
            try:
                self._whisper = WhisperModel(
                    "small", device="cpu", compute_type="int8", download_root=str(WHISPER_DIR)
                )
            except Exception:
                self._whisper_failures += 1
                raise
            self._whisper_inits += 1
            self._whisper_init_seconds += time.perf_counter() - started
            return self._whisper

    def release_whisper(self) -> None:
        with self._lock:
            self._whisper = None
        gc.collect()


MODELS = _ModelRegistry()


# ---------------------------------------------------------------- inference gate
class _InferenceGate:
    """Bounded inference gate: a free slot is taken immediately, otherwise wait.

    A full gate never blocks forever: waiters are limited and the wait is bounded
    by ``QUEUE_TIMEOUT_SECONDS``; both cases raise a retryable TranscriptBusyError.
    """

    def __init__(self, concurrency: int, max_waiters: int, wait_timeout: float) -> None:
        self._condition = threading.Condition()
        self._concurrency = max(1, int(concurrency))
        self._requested_concurrency = REQUESTED_INFERENCE_CONCURRENCY
        self._max_waiters = max(0, int(max_waiters))
        self._wait_timeout = max(1.0, float(wait_timeout))
        self._active = 0
        self._waiters = 0
        self._rejections = 0
        self._timeouts = 0
        self._wait_seconds = 0.0

    def snapshot(self) -> dict:
        with self._condition:
            return {
                "concurrency": self._concurrency,
                "requested_concurrency": self._requested_concurrency,
                "max_waiters": self._max_waiters,
                "active": self._active,
                "waiters": self._waiters,
                "rejections": self._rejections,
                "timeouts": self._timeouts,
                "wait_timeout_seconds": self._wait_timeout,
                "wait_seconds_total": round(self._wait_seconds, 3),
            }

    @contextmanager
    def slot(self):
        started = time.perf_counter()
        waited = 0.0
        with self._condition:
            if self._active < self._concurrency and self._waiters == 0:
                self._active += 1  # free slot: no queueing at all
            else:
                if self._waiters >= self._max_waiters:
                    self._rejections += 1
                    raise TranscriptBusyError(
                        "transcript inference queue is full; retry shortly"
                    )
                self._waiters += 1
                deadline = time.monotonic() + self._wait_timeout
                try:
                    while self._active >= self._concurrency:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            self._timeouts += 1
                            raise TranscriptBusyError(
                                "timed out waiting for a transcript inference slot; retry shortly"
                            )
                        self._condition.wait(remaining)
                    self._active += 1
                finally:
                    self._waiters -= 1
                    self._condition.notify_all()
                waited = time.perf_counter() - started
        with self._condition:
            self._wait_seconds += waited
        try:
            yield waited
        finally:
            with self._condition:
                self._active -= 1
                self._condition.notify_all()


GATE = _InferenceGate(INFERENCE_CONCURRENCY, MAX_WAITERS, QUEUE_TIMEOUT_SECONDS)


# ---------------------------------------------------------------- logging
_log_lock = threading.Lock()
_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s'\"]+")
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)


def _sanitize_error(message: str, limit: int = 200) -> str:
    text = _PATH_RE.sub("<path>", str(message))
    text = _URL_RE.sub("<url>", text)
    text = " ".join(text.split())
    return text[:limit]


def _log_event(event: dict) -> None:
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        payload = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **event}
        line = json.dumps(payload, ensure_ascii=False, default=str)
        with _log_lock:
            with open(LOG_PATH, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")
    except (OSError, TypeError):
        pass


def _rss_mb() -> float | None:
    try:
        import psutil

        return round(psutil.Process().memory_info().rss / 1024 / 1024, 1)
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------- range helpers
def _finite(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _normalize_range(start: float, end: float | None, duration: float) -> tuple[float, float]:
    start_value = float(start)
    end_value = None if end is None else float(end)
    if not math.isfinite(start_value) or (end_value is not None and not math.isfinite(end_value)):
        raise ValueError("start and end must be finite numbers")
    start_value = min(max(0.0, start_value), duration)
    if end_value is None:
        end_value = duration
    end_value = min(max(0.0, end_value), duration)
    return start_value, end_value


def _merge_ranges(ranges) -> list[list[float]]:
    cleaned = []
    for item in ranges:
        try:
            a, b = float(item[0]), float(item[1])
        except (TypeError, ValueError, IndexError):
            continue
        if not (math.isfinite(a) and math.isfinite(b)) or b - a <= 1e-6:
            continue
        cleaned.append((a, b))
    cleaned.sort()
    merged: list[list[float]] = []
    for a, b in cleaned:
        if merged and a <= merged[-1][1] + 1e-6:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return merged


def _intersect_ranges(ranges, start: float, end: float) -> list[list[float]]:
    out = []
    for a, b in ranges:
        lo, hi = max(a, start), min(b, end)
        if hi - lo > 1e-6:
            out.append([lo, hi])
    return out


def _subtract_ranges(ranges, start: float, end: float) -> tuple[list, list]:
    covered = _intersect_ranges(ranges, start, end)
    missing: list[list[float]] = []
    cursor = start
    for a, b in covered:
        if a - cursor > 1e-6:
            missing.append([cursor, a])
        cursor = max(cursor, b)
    if end - cursor > 1e-6:
        missing.append([cursor, end])
    return covered, missing


def _overlaps(a: float, b: float, start: float, end: float) -> bool:
    return b > start + 1e-6 and a < end - 1e-6


# ---------------------------------------------------------------- cache I/O
def _cache_path(key: str) -> Path:
    return TRANSCRIPT_DIR / f"{key}.v5.transcript.json"


def _subtitle_path(key: str) -> Path:
    return TRANSCRIPT_DIR / f"{key}.v5.subtitle.json"


def _atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle_fd, temp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(handle_fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        last_error = None
        for attempt in range(3):
            try:
                os.replace(temp_name, path)
                return
            except OSError as exc:  # antivirus can briefly lock the target on Windows
                last_error = exc
                time.sleep(0.05 * (attempt + 1))
        raise last_error or OSError("atomic replace failed")
    finally:
        if os.path.exists(temp_name):
            try:
                os.unlink(temp_name)
            except OSError:
                pass


def _enforce_cache_budget(context: str = "write") -> dict:
    """Run eviction and report failures instead of hiding them."""
    try:
        stats = enforce_cache_limit()
    except Exception as exc:  # noqa: BLE001 - report, never fail the request on eviction
        _log_event({"event": "cache_enforce_error", "context": context,
                    "error_class": type(exc).__name__})
        return {"error": type(exc).__name__, "over_limit": True}
    if stats.get("over_limit"):
        _log_event({"event": "cache_over_limit", "context": context,
                    "bytes": stats.get("bytes"), "limit_bytes": stats.get("limit_bytes"),
                    "in_use_files": stats.get("in_use_files"),
                    "download_active": stats.get("download_active")})
    return stats


def _valid_segment(seg, low: float, high: float) -> dict | None:
    """Return a segment clamped into [low, high], or None if it is malformed."""
    if not isinstance(seg, dict):
        return None
    start, end, text = seg.get("start"), seg.get("end"), seg.get("text")
    if not (_finite(start) and _finite(end)) or not isinstance(text, str):
        return None
    start, end = float(start), float(end)
    text = text.strip()
    if not text or end <= start:
        return None
    if start < low - 0.5 or end > high + 0.5:
        return None
    low_bound = min(max(start, low), high)
    high_bound = min(max(end, low), high)
    if high_bound - low_bound < 0.01:
        return None
    return {"start": round(low_bound, 2), "end": round(high_bound, 2), "text": text}


def _valid_interval(item, duration: float) -> dict | None:
    if not isinstance(item, dict):
        return None
    start, end = item.get("start"), item.get("end")
    if not (_finite(start) and _finite(end)):
        return None
    start, end = float(start), float(end)
    if not (0.0 <= start < end <= duration + 1.0):
        return None
    engine = item.get("engine")
    if engine not in {"sensevoice_small", "faster_whisper"}:
        return None
    language = item.get("language")
    language = str(language) if isinstance(language, str) and language else "unknown"
    segments_input = item.get("segments")
    if not isinstance(segments_input, list):
        return None
    segments = []
    for raw in segments_input:
        segment = _valid_segment(raw, start, end)
        if segment is None:
            return None
        segments.append(segment)
    silent = bool(item.get("silent"))
    if segments and silent:
        silent = False
    return {
        "start": round(start, 3),
        "end": round(end, 3),
        "segments": sorted(segments, key=lambda seg: (seg["start"], seg["end"])),
        "silent": silent,
        "engine": engine,
        "language": language,
        "fallback_reason": item.get("fallback_reason") if isinstance(item.get("fallback_reason"), str) else None,
    }


def _load_asr_cache(key: str, duration: float) -> dict:
    empty = {"intervals": []}
    path = _cache_path(key)
    if not path.exists():
        return empty
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty
    if not isinstance(data, dict):
        return empty
    if data.get("schema") != SCHEMA or data.get("video_id") != key:
        return empty
    if data.get("config") != CACHE_CONFIG:
        return empty
    cached_duration = data.get("duration_seconds")
    if not _finite(cached_duration) or abs(float(cached_duration) - duration) > 1.0:
        return empty
    intervals_input = data.get("intervals")
    if not isinstance(intervals_input, list):
        return empty
    intervals = []
    for item in intervals_input:
        record = _valid_interval(item, duration)
        if record is None:
            return empty  # any malformed record means recompute the file
        intervals.append(record)
    return {"intervals": intervals}


def _save_asr_cache(key: str, duration: float, intervals: list[dict]) -> None:
    payload = {
        "schema": SCHEMA,
        "kind": "asr_ranges",
        "video_id": key,
        "config": CACHE_CONFIG,
        "duration_seconds": round(duration, 3),
        "intervals": sorted(intervals, key=lambda item: item["start"]),
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    _atomic_write_json(_cache_path(key), payload)
    _enforce_cache_budget("asr_cache")


# ---------------------------------------------------------------- subtitles
def _subtitle_ttl(state: dict) -> int:
    status = state.get("status")
    if status == "ok":
        return SUBTITLE_TTL
    if status == "none":
        return SUBTITLE_NEGATIVE_TTL
    failures = state.get("failures")
    failures = failures if isinstance(failures, int) and 0 < failures <= 20 else 1
    return min(3600, SUBTITLE_ERROR_TTL * (2 ** min(failures - 1, 5)))


def _valid_subtitle_segments(segments) -> list[dict]:
    """Strict validation: one malformed subtitle segment invalidates the set."""
    if not isinstance(segments, list) or not segments:
        return []
    out: list[dict] = []
    for raw in segments:
        if not isinstance(raw, dict):
            return []
        start, end, text = raw.get("start"), raw.get("end"), raw.get("text")
        if not (_finite(start) and _finite(end)) or not isinstance(text, str):
            return []
        start, end = float(start), float(end)
        text = text.strip()
        if not text or end <= start or start < 0:
            return []
        out.append({"start": round(start, 2), "end": round(end, 2), "text": text})
    out.sort(key=lambda item: (item["start"], item["end"]))
    return out


def _load_subtitle_state(key: str) -> tuple[dict | None, bool]:
    path = _subtitle_path(key)
    if not path.exists():
        return None, False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, False
    if not isinstance(data, dict) or data.get("schema") != SUBTITLE_SCHEMA or data.get("video_id") != key:
        return None, False
    status = data.get("status")
    if status not in {"ok", "none", "login_required", "login_expired", "access_denied", "error"}:
        return None, False
    fetched = data.get("fetched_at")
    if not _finite(fetched):
        return None, False
    failures = data.get("failures", 0)
    if not isinstance(failures, int) or failures < 0 or failures > 20:
        return None, False
    if status == "ok":
        segments = _valid_subtitle_segments(data.get("segments"))
        if not segments:
            return None, False
        data["segments"] = segments
    elif not isinstance(data.get("segments"), list):
        return None, False
    retry_after = data.get("retry_after")
    if _finite(retry_after) and time.time() < float(retry_after):
        return data, True  # serving a stale track while backing off
    age = time.time() - float(fetched)
    if age < 0 or age > _subtitle_ttl(data):
        return data, False
    return data, True


def fetch_subtitles(canonical: str, *, refresh: bool = False) -> dict:
    """Patchable indirection to the V1.2 subtitle discovery module.

    Kept as a module-level function so tests and local tooling can stub subtitle
    discovery without touching the network. The real implementation returns the
    detailed status dict (``status``/``tracks``/``segments``/track metadata).
    """
    return fetch_subtitles_detailed(canonical, refresh=refresh)


def _fetch_subtitle_state(canonical: str, key: str, *, refresh: bool = False) -> dict:
    """Fetch subtitle state via the V1.2 optional-login subtitle module."""
    base = {"schema": SUBTITLE_SCHEMA, "kind": "subtitle", "video_id": key,
            "segments": [], "fetched_at": time.time(), "failures": 1}
    try:
        detail = fetch_subtitles(canonical, refresh=refresh)
    except Exception as exc:  # noqa: BLE001 - subtitle failure falls back to ASR
        return {**base, "status": "error", "reason": "fetch_error",
                "error_class": type(exc).__name__, "language": None, "covered_end": 0.0}
    if detail is None:
        return {**base, "status": "none", "reason": "no_tracks",
                "language": None, "covered_end": 0.0, "failures": 0}
    if not isinstance(detail, dict):
        return {**base, "status": "error", "reason": "invalid_detail",
                "error_class": "SubtitleError", "language": None, "covered_end": 0.0}
    status = detail.get("status")
    if status is None:
        # Legacy/test stub shape: {"segments": [...], "language": ...}
        segments = _valid_subtitle_segments(detail.get("segments"))
        if not segments:
            return {**base, "status": "none", "reason": "invalid_segments",
                    "language": None, "covered_end": 0.0, "failures": 0}
        return {
            **base,
            "status": "ok",
            "segments": segments,
            "language": detail.get("language") or "unknown",
            "language_doc": detail.get("language_doc") or "",
            "generation_type": detail.get("generation_type"),
            "subtitle_type": detail.get("subtitle_type"),
            "ai_type": detail.get("ai_type"),
            "ai_status": detail.get("ai_status"),
            "track_id": detail.get("track_id"),
            "track_count": detail.get("track_count"),
            "source": detail.get("source") or "bilibili_subtitle",
            "covered_end": max(item["end"] for item in segments),
            "failures": 0,
        }
    if status == "ok":
        segments = _valid_subtitle_segments(detail.get("segments"))
        if not segments:
            return {**base, "status": "none", "reason": "invalid_segments",
                    "language": None, "covered_end": 0.0, "failures": 0}
        return {
            **base,
            "status": "ok",
            "segments": segments,
            "language": detail.get("language") or "unknown",
            "language_doc": detail.get("language_doc") or "",
            "generation_type": detail.get("generation_type"),
            "subtitle_type": detail.get("subtitle_type"),
            "ai_type": detail.get("ai_type"),
            "ai_status": detail.get("ai_status"),
            "track_id": detail.get("track_id"),
            "track_count": detail.get("track_count"),
            "source": detail.get("source") or "bilibili_subtitle",
            "covered_end": max(item["end"] for item in segments),
            "failures": 0,
        }
    if status == "none":
        return {**base, "status": "none", "reason": detail.get("reason"),
                "language": None, "covered_end": 0.0, "failures": 0}
    # login_required / login_expired / access_denied / error: keep the class for
    # the response and back off so a stale login is not retried on every call.
    return {
        **base,
        "status": status if status in {"login_required", "login_expired", "access_denied"} else "error",
        "reason": detail.get("reason"),
        "error_class": detail.get("error_class") or _SUBTITLE_STATUS_CLASS.get(status, "SubtitleError"),
        "language": None,
        "covered_end": 0.0,
    }


def _subtitle_state(canonical: str, key: str, *, refresh: bool = False) -> tuple[dict, bool]:
    cached = None
    fresh = False
    if not refresh:
        cached, fresh = _load_subtitle_state(key)
        if cached is not None and cached.get("status") == "login_required" \
                and subtitle_cookie_status().get("configured"):
            # Credentials were added after the negative cache was written; a
            # cached "login required" must not hide the newly available tracks.
            cached, fresh = None, False
        if cached is not None and fresh:
            return cached, True
    state = _fetch_subtitle_state(canonical, key, refresh=refresh)
    if state.get("status") != "ok" and cached is not None and cached.get("status") == "ok":
        stale = dict(cached)
        failures = int(cached.get("failures") or 0) + 1
        stale["stale"] = True
        stale["failures"] = failures
        stale["retry_after"] = time.time() + min(
            3600, SUBTITLE_ERROR_TTL * (2 ** min(failures - 1, 5))
        )
        try:
            _atomic_write_json(_subtitle_path(key), stale)
            _enforce_cache_budget("subtitle_cache")
        except OSError:
            pass
        return stale, True
    if state.get("status") not in {"ok", "none"}:
        state["failures"] = int((cached or {}).get("failures") or 0) + 1
    else:
        state["failures"] = 0
    try:
        _atomic_write_json(_subtitle_path(key), state)
        _enforce_cache_budget("subtitle_cache")
    except OSError:
        pass
    return state, False


_SUBTITLE_STATUS_CLASS = {
    "login_required": "SubtitleLoginRequired",
    "login_expired": "SubtitleLoginExpired",
    "access_denied": "SubtitleAccessDenied",
    "none": "SubtitleUnavailable",
    "error": "SubtitleError",
}


def _subtitle_info(state: dict, cached: bool, *, used: bool = False) -> dict:
    info = {
        "state": state.get("status", "error"),
        "used": bool(used),
        "cached": bool(cached),
        "language": state.get("language"),
        "language_doc": state.get("language_doc"),
        "source": state.get("source") if state.get("status") == "ok" else None,
        "generation_type": state.get("generation_type"),
        "subtitle_type": state.get("subtitle_type"),
        "ai_type": state.get("ai_type"),
        "track_id": state.get("track_id"),
        "track_count": state.get("track_count"),
        "stale": bool(state.get("stale")),
        "reason": state.get("reason"),
        "error_class": state.get("error_class"),
    }
    return info


def _subtitle_coverage(segments: list[dict], duration: float | None = None) -> list[list[float]]:
    ranges = [
        [max(0.0, item["start"] - SUBTITLE_PAD_START), item["end"] + SUBTITLE_PAD_END]
        for item in segments
    ]
    merged = _merge_ranges(ranges)
    if merged:
        if merged[0][0] <= SUBTITLE_START_TOLERANCE:
            merged[0][0] = 0.0
    if duration and merged:
        end_limit = float(duration)
        merged[-1][1] = min(merged[-1][1], end_limit)
        if merged[-1][1] >= end_limit - SUBTITLE_END_TOLERANCE:
            merged[-1][1] = end_limit
    return merged


# ---------------------------------------------------------------- text helpers
def _parse_language(value) -> str:
    if not isinstance(value, str):
        return "unknown"
    text = value.strip().lower()
    if text.startswith("<|") and text.endswith("|>"):
        text = text[2:-2]
    return text or "unknown"


def _safe_token_segments(tokens, timestamps) -> list[dict]:
    pairs: list[tuple[str, float]] = []
    for token, stamp in zip(tokens or [], timestamps or []):
        if not isinstance(token, str) or not _finite(stamp):
            continue
        value = float(stamp)
        if value < 0:
            continue
        pairs.append((token, value))
    if not pairs:
        return []
    cleaned_tokens, cleaned_stamps = [], []
    last = 0.0
    for token, value in pairs:
        value = max(value, last)
        last = value
        cleaned_tokens.append(token)
        cleaned_stamps.append(value)
    return _sensevoice_segments(cleaned_tokens, cleaned_stamps)


def _clean_segments(segments: list[dict], offset: float, length: float) -> list[dict]:
    """Shift chunk-relative segments by ``offset`` and clamp to that window."""
    low = max(0.0, float(offset))
    high = max(low, low + max(0.0, float(length)))
    out = []
    for item in segments:
        start, end, text = item.get("start"), item.get("end"), item.get("text")
        if not (_finite(start) and _finite(end)) or not isinstance(text, str):
            continue
        start, end = low + float(start), low + float(end)
        if end < start:
            start, end = end, start
        start = max(low, min(start, high))
        end = max(low, min(end, high))
        text = text.strip()
        if not text or end - start < 0.01:
            continue
        out.append({"start": round(start, 2), "end": round(end, 2), "text": text})
    out.sort(key=lambda item: (item["start"], item["end"]))
    deduped, seen = [], set()
    for item in out:
        marker = (item["start"], item["end"], item["text"])
        if marker in seen:
            continue
        seen.add(marker)
        deduped.append(item)
    return deduped


def _merge_tiny_ranges(ranges: list[tuple[float, float]], duration: float) -> tuple[list[list[float]], int]:
    cleaned = []
    for start, end in ranges:
        if not (_finite(start) and _finite(end)):
            continue
        start, end = max(0.0, float(start)), min(duration, float(end))
        if end <= start:
            continue
        cleaned.append([start, end])
    cleaned.sort(key=lambda item: item[0])
    merged: list[list[float]] = []
    tiny_merged = 0
    carry = None
    for start, end in cleaned:
        if end - start < VAD_MIN_RANGE_SECONDS:
            tiny_merged += 1
            if merged:
                merged[-1][1] = max(merged[-1][1], end)
                continue
            if carry is None:
                carry = [start, end]
                continue
            carry[1] = max(carry[1], end)
            continue
        if carry is not None:
            start = min(start, carry[0])
            end = max(end, carry[1])
            carry = None
        merged.append([start, end])
    if carry is not None:
        if merged:
            merged[-1][1] = max(merged[-1][1], carry[1])
        else:
            merged.append(carry)
    return merged, tiny_merged


# ---------------------------------------------------------------- engines
def _decode_sensevoice_range(recognizer, samples, sample_rate, offset, duration) -> tuple[list[dict], str]:
    import numpy as np

    chunk = samples
    if len(chunk) < int(0.05 * sample_rate):
        chunk = np.pad(chunk, (0, int(0.05 * sample_rate) - len(chunk)))
    stream = recognizer.create_stream()
    stream.accept_waveform(sample_rate, chunk)
    recognizer.decode_stream(stream)
    result = stream.result
    segments = _safe_token_segments(result.tokens, result.timestamps)
    if not segments and str(result.text).strip():
        segments = [{"start": 0.0, "end": round(len(chunk) / sample_rate, 2), "text": str(result.text).strip()}]
    return _clean_segments(segments, offset, duration), _parse_language(getattr(result, "lang", None))


def _run_sensevoice(samples, sample_rate, offset: float, duration: float, peak: float) -> dict:
    recognizer = MODELS.sensevoice()
    queue_seconds = 0.0
    vad_seconds = 0.0
    asr_seconds = 0.0
    discovered = processed = tiny_merged = 0
    segments: list[dict] = []
    languages: list[str] = []
    silent = False
    merged: list[list[float]] = []

    if duration <= SHORT_AUDIO_SECONDS:
        with GATE.slot() as waited:
            queue_seconds += waited
            started = time.perf_counter()
            decoded, language = _decode_sensevoice_range(recognizer, samples, sample_rate, offset, duration)
            asr_seconds += time.perf_counter() - started
        segments.extend(decoded)
        languages.append(language)
    else:
        vad_started = time.perf_counter()
        ranges = _vad_ranges(samples, sample_rate)
        vad_seconds += time.perf_counter() - vad_started
        ranges = [(start, end) for start, end in ranges if _finite(start) and _finite(end)]
        discovered = len(ranges)
        merged, tiny_merged = _merge_tiny_ranges(ranges, duration)
        if not merged:
            if peak < SILENCE_PEAK:
                silent = True
            else:
                raise TranscriptEngineError("VAD found no ranges on non-silent audio")
        for start, end in merged:
            with GATE.slot() as waited:
                queue_seconds += waited
                started = time.perf_counter()
                decoded, language = _decode_sensevoice_range(
                    recognizer, samples[int(start * sample_rate):int(end * sample_rate)],
                    sample_rate, offset + start, end - start,
                )
                asr_seconds += time.perf_counter() - started
            segments.extend(decoded)
            languages.append(language)
            processed += 1
    if not segments and peak < SILENCE_PEAK:
        silent = True
    language = _majority(languages)
    return {
        "segments": segments, "engine": "sensevoice_small", "language": language,
        "asr_seconds": asr_seconds, "vad_seconds": vad_seconds, "queue_seconds": queue_seconds,
        "vad": {"ranges_discovered": discovered, "ranges_processed": processed,
                "ranges_skipped": max(0, discovered - processed - tiny_merged),
                "tiny_merged": tiny_merged},
        "vad_decoded_seconds": round(sum(end - start for start, end in merged), 3),
        "silent": silent, "fallback_reason": None,
    }


def _run_whisper(samples, sample_rate, offset: float, duration: float, peak: float) -> dict:
    model = MODELS.whisper()
    with GATE.slot() as waited:
        started = time.perf_counter()
        iterator, info = model.transcribe(
            samples, language=None, vad_filter=False, beam_size=5,
            condition_on_previous_text=False,
        )
        raw = []
        for piece in iterator:
            text = (piece.text or "").strip()
            if not text:
                continue
            raw.append({"start": float(piece.start), "end": float(piece.end), "text": text})
        asr_seconds = time.perf_counter() - started
    segments = _clean_segments(raw, offset, duration)
    language = _parse_language(getattr(info, "language", None))
    return {
        "segments": segments, "engine": "faster_whisper", "language": language,
        "asr_seconds": asr_seconds, "vad_seconds": 0.0, "queue_seconds": waited,
        "vad": {"ranges_discovered": 0, "ranges_processed": 0, "ranges_skipped": 0, "tiny_merged": 0},
        "silent": (not segments) and peak < SILENCE_PEAK, "fallback_reason": None,
    }


def _transcribe_chunk(samples, sample_rate, offset: float, duration: float, peak: float) -> dict:
    primary_started = time.perf_counter()
    try:
        return _run_sensevoice(samples, sample_rate, offset, duration, peak)
    except _NON_FALLBACK_ERRORS:
        raise
    except TranscriptBusyError:
        raise
    except TranscriptRangeError:
        raise
    except Exception as sense_exc:  # noqa: BLE001 - try the local fallback engine
        primary_error = f"{type(sense_exc).__name__}: {_sanitize_error(str(sense_exc), 120)}"
    fallback_requested = True
    try:
        result = _run_whisper(samples, sample_rate, offset, duration, peak)
        result["fallback_reason"] = f"SenseVoice failed [{_sanitize_error(primary_error, 120)}]"
        result["failed_engine_seconds"] = {
            "sensevoice_small": round(time.perf_counter() - primary_started, 3)
        }
        return result
    except _NON_FALLBACK_ERRORS:
        raise
    except TranscriptBusyError:
        raise
    except Exception as whisper_exc:  # noqa: BLE001
        whisper_error = f"{type(whisper_exc).__name__}: {_sanitize_error(str(whisper_exc), 120)}"
        raise TranscriptEngineError(
            f"both ASR engines failed; primary=[{_sanitize_error(primary_error, 80)}] "
            f"fallback=[{_sanitize_error(whisper_error, 80)}]"
        )
    finally:
        if fallback_requested and not KEEP_FALLBACK_MODEL:
            MODELS.release_whisper()


def _majority(values: list[str]) -> str:
    cleaned = [value for value in values if value and value != "unknown"]
    if not cleaned:
        return "unknown"
    counts: dict[str, int] = {}
    for value in cleaned:
        counts[value] = counts.get(value, 0) + 1
    ordered = sorted(counts.items(), key=lambda item: item[1], reverse=True)
    if len(ordered) > 1 and ordered[0][1] == ordered[1][1]:
        return "unknown"
    return ordered[0][0]


# ---------------------------------------------------------------- extraction
def _cleanup_tmp(max_age_seconds: int = 3600) -> None:
    if not TMP_DIR.exists():
        return
    cutoff = time.time() - max_age_seconds
    for path in TMP_DIR.glob("*.wav"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            continue


def _extract_gap(canonical: str, key: str, chunk_start: float, chunk_seconds: float) -> dict:
    import numpy as np

    video = ensure_video(canonical)
    _cleanup_tmp()
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    handle_fd, temp_name = tempfile.mkstemp(prefix=f"{key}-", suffix=".wav", dir=str(TMP_DIR))
    os.close(handle_fd)
    wav_path = Path(temp_name)
    try:
        started = time.perf_counter()
        with protect_path(video):
            extract_pcm_wav(video, chunk_start, chunk_seconds, wav_path)
        extract_seconds = time.perf_counter() - started
        sample_rate, samples = _load_wav(wav_path)
        actual = (len(samples) / sample_rate) if sample_rate else 0.0
        if actual < MIN_AUDIO_SECONDS:
            raise TranscriptRangeError(
                f"extracted audio is too short ({actual:.3f}s); range cannot be processed"
            )
        if abs(actual - chunk_seconds) > max(0.5, 0.03 * chunk_seconds):
            raise TranscriptEngineError(
                f"extracted audio length mismatch: requested {chunk_seconds:.2f}s got {actual:.2f}s"
            )
        peak = float(np.max(np.abs(samples))) if len(samples) else 0.0
        result = _transcribe_chunk(samples, sample_rate, chunk_start, actual, peak)
        attempted = {result["engine"]: actual}
        if result.get("fallback_reason"):
            attempted["sensevoice_small"] = actual
        result["attempted_audio_seconds"] = attempted
        result["audio_seconds"] = actual
        result["extract_seconds"] = extract_seconds
        result["peak"] = round(peak, 4)
        return result
    finally:
        try:
            wav_path.unlink()
        except OSError:
            pass


# ---------------------------------------------------------------- result helpers
def _collect_segments(intervals: list[dict], start: float, end: float) -> list[dict]:
    collected = []
    for item in intervals:
        if item["end"] <= start or item["start"] >= end:
            continue
        collected.extend(item.get("segments") or [])
    ordered = sorted(collected, key=lambda seg: (seg["start"], seg["end"]))
    out, seen = [], set()
    for seg in ordered:
        marker = (seg["start"], seg["end"], seg["text"])
        if marker in seen:
            continue
        seen.add(marker)
        out.append(seg)
    return [seg for seg in out if seg["end"] > start and seg["start"] < end]


def _engine_counts(intervals: list[dict]) -> dict:
    counts: dict[str, int] = {}
    for item in intervals:
        counts[item["engine"]] = counts.get(item["engine"], 0) + 1
    return counts


def _intervals_in_range(intervals: list[dict], start: float, end: float) -> list[dict]:
    return [item for item in intervals if item["end"] > start and item["start"] < end]


def _source_for(engines: dict) -> str:
    used = [name for name, count in engines.items() if count]
    if len(used) == 1:
        return used[0]
    if not used:
        return "sensevoice_small"
    return "mixed"


def _fallback_reason(intervals: list[dict]) -> str | None:
    for item in intervals:
        if item.get("engine") == "faster_whisper" and item.get("fallback_reason"):
            return item["fallback_reason"]
    return None


def _build_result(*, key: str, request_id: str, request_start, request_end,
                  effective_start: float, effective_end: float, source: str,
                  language, segments: list[dict], covered, missing, cache_hit: bool,
                  timings: dict, counters: dict, total_seconds: float, engines: dict,
                  subtitle: dict, fallback_reason: str | None, status: str = "complete",
                  error: str | None = None, error_class: str | None = None,
                  model: str | None = SENSEVOICE_MODEL_ID, subtitle_only: bool = False) -> dict:
    complete = status == "complete"
    payload = {
        "video_id": key,
        "request_id": request_id,
        "source": source,
        "language": language,
        "start": request_start,
        "end": request_end,
        "effective_start": round(effective_start, 3),
        "effective_end": round(effective_end, 3),
        "segments": segments,
        "full_text": " ".join(item["text"] for item in segments),
        "complete": complete,
        "status": status,
        "covered_ranges": [[round(a, 3), round(b, 3)] for a, b in covered],
        "missing_ranges": [[round(a, 3), round(b, 3)] for a, b in missing],
        "next_start": round(missing[0][0], 3) if missing else None,
        "cache_hit": bool(cache_hit),
        "model": model,
        "subtitle_only": bool(subtitle_only),
        "engines": engines,
        "fallback_reason": fallback_reason,
        "subtitle": subtitle,
        "timings": {
            "total_seconds": round(total_seconds, 3),
            "subtitle_seconds": round(timings.get("subtitle_seconds", 0.0), 3),
            "queue_seconds": round(timings.get("queue_seconds", 0.0), 3),
            "extract_seconds": round(timings.get("extract_seconds", 0.0), 3),
            "vad_seconds": round(timings.get("vad_seconds", 0.0), 3),
            "asr_seconds": round(timings.get("asr_seconds", 0.0), 3),
            "asr_audio_seconds": round(timings.get("asr_audio_seconds", 0.0), 3),
            "model_init_seconds": round(timings.get("model_init_seconds", 0.0), 3),
            "engine_asr_seconds": {name: round(value, 3) for name, value in
                                   timings.get("engine_asr_seconds", {}).items()},
            "engine_audio_seconds": {name: round(value, 3) for name, value in
                                     timings.get("engine_audio_seconds", {}).items()},
            "attempted_audio_seconds": {name: round(value, 3) for name, value in
                                        timings.get("attempted_audio_seconds", {}).items()},
            "failed_engine_seconds": {name: round(value, 3) for name, value in
                                      timings.get("failed_engine_seconds", {}).items()},
            "vad_decoded_seconds": round(timings.get("vad_decoded_seconds", 0.0), 3),
        },
        "vad": {**counters, "scope": "new_audio_only"},
    }
    if error:
        payload["error"] = _sanitize_error(error)
    if error_class:
        payload["error_class"] = error_class
    return payload


def _empty_timings() -> dict:
    return {"subtitle_seconds": 0.0, "queue_seconds": 0.0, "extract_seconds": 0.0,
            "vad_seconds": 0.0, "asr_seconds": 0.0, "asr_audio_seconds": 0.0,
            "model_init_seconds": 0.0, "engine_asr_seconds": {}, "engine_audio_seconds": {},
            "attempted_audio_seconds": {}, "failed_engine_seconds": {},
            "vad_decoded_seconds": 0.0}


def _empty_counters() -> dict:
    return {"ranges_discovered": 0, "ranges_processed": 0, "ranges_skipped": 0,
            "tiny_merged": 0, "silent_chunks": 0, "empty_text_chunks": 0,
            "audio_peak": 0.0}


_video_locks: dict[str, threading.Lock] = {}
_video_locks_guard = threading.Lock()


def _video_lock(key: str) -> threading.Lock:
    with _video_locks_guard:
        lock = _video_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _video_locks[key] = lock
        return lock


@contextmanager
def _video_session(key: str):
    lock = _video_lock(key)
    if not lock.acquire(timeout=VIDEO_LOCK_TIMEOUT_SECONDS):
        raise TranscriptBusyError(
            "another transcript request for this video is still running; retry shortly"
        )
    try:
        yield
    finally:
        lock.release()


def _model_init_delta(before: dict) -> float:
    after = MODELS.snapshot()
    seconds = (after["sensevoice_init_seconds"] - before["sensevoice_init_seconds"]) + (
        after["whisper_init_seconds"] - before["whisper_init_seconds"]
    )
    return round(seconds, 3)


def _subtitle_only_result(*, key: str, request_id: str, request_start, request_end,
                          effective_start: float, effective_end: float, canonical: str,
                          refresh: bool, timings: dict, counters: dict,
                          wall_started: float, duration: float, subtitle_info: dict) -> dict:
    """Return a subtitle-only result without touching video, audio or ASR.

    ``subtitle_only=True`` promises that no video is downloaded, no audio is
    extracted and no ASR model is loaded. Missing subtitles / auth / access
    failures are reported as ``status="error"`` with a stable ``error_class``.
    """
    subtitle_started = time.perf_counter()
    state, subtitle_cached = _subtitle_state(canonical, key, refresh=refresh)
    timings["subtitle_seconds"] = time.perf_counter() - subtitle_started
    info = _subtitle_info(state, subtitle_cached)
    status = state.get("status")
    language = state.get("language") or "unknown"

    if status == "ok":
        coverage = _subtitle_coverage(state.get("segments") or [], duration)
        covered, missing = _subtract_ranges(coverage, effective_start, effective_end)
        segments = _slice_subtitle(state.get("segments") or [], effective_start, effective_end)
        info["used"] = True
        payload = _build_result(
            key=key, request_id=request_id, request_start=request_start,
            request_end=request_end, effective_start=effective_start,
            effective_end=effective_end, source="bilibili_subtitle",
            language=language, segments=segments, covered=covered, missing=missing,
            cache_hit=subtitle_cached, timings=timings, counters=counters,
            total_seconds=time.perf_counter() - wall_started,
            engines={"bilibili_subtitle": 1}, subtitle=info,
            fallback_reason=None,
            status="complete" if not missing else "partial",
            model=None, subtitle_only=True,
        )
        _log_request(payload, duration, extra={"subtitle_used": True, "subtitle_only": True})
        return payload

    if status == "none":
        error_class = "SubtitleUnavailable"
        message = (
            "no subtitle track is available for this video; subtitle_only mode "
            "never falls back to ASR"
        )
    elif status in {"login_required", "login_expired", "access_denied"}:
        error_class = _SUBTITLE_STATUS_CLASS[status]
        if status == "login_required":
            message = (
                "bilibili hides subtitle tracks for anonymous viewers; configure a local "
                "bilibili login cookie (BILIVISION_BILIBILI_COOKIE_FILE or "
                "BILIVISION_BILIBILI_COOKIE) to enable subtitle discovery; subtitle_only "
                "mode never falls back to ASR"
            )
        elif status == "login_expired":
            message = (
                "the configured bilibili login session is expired or invalid; refresh the "
                "local cookie; subtitle_only mode never falls back to ASR"
            )
        else:
            message = (
                "bilibili refused subtitle access for this video; subtitle_only mode never "
                "falls back to ASR"
            )
    else:
        error_class = state.get("error_class") or "SubtitleError"
        message = "subtitle discovery failed; subtitle_only mode never falls back to ASR"

    payload = _build_result(
        key=key, request_id=request_id, request_start=request_start,
        request_end=request_end, effective_start=effective_start,
        effective_end=effective_end, source="none", language=language,
        segments=[], covered=[], missing=[[effective_start, effective_end]],
        cache_hit=subtitle_cached, timings=timings, counters=counters,
        total_seconds=time.perf_counter() - wall_started, engines={},
        subtitle=info, fallback_reason=None, status="error",
        error=message, error_class=error_class, model=None, subtitle_only=True,
    )
    _log_request(payload, duration, extra={"subtitle_used": False, "subtitle_only": True})
    return payload


# ---------------------------------------------------------------- public API
def get_transcript(url: str = "", start: float = 0.0, end: float | None = None,
                   refresh: bool = False, subtitle_only: bool = False) -> dict:
    request_id = uuid.uuid4().hex[:12]
    wall_started = time.perf_counter()
    canonical = resolve_url(url)
    key = video_key(canonical)
    info = get_info(canonical)
    duration = float(info.get("duration_seconds") or 0.0)
    if duration <= 0:
        raise TranscriptRangeError("cannot determine video duration")

    request_start, request_end = start, end
    effective_start, effective_end = _normalize_range(start, end, duration)
    timings = _empty_timings()
    counters = _empty_counters()
    subtitle_info = {"state": "none", "used": False, "cached": False, "language": None}

    if effective_end - effective_start <= 1e-3:
        payload = _build_result(
            key=key, request_id=request_id, request_start=request_start,
            request_end=request_end, effective_start=effective_start,
            effective_end=effective_end, source="sensevoice_small", language="unknown",
            segments=[], covered=[], missing=[[effective_start, effective_end]],
            cache_hit=False, timings=timings, counters=counters,
            total_seconds=time.perf_counter() - wall_started,
            engines={}, subtitle=subtitle_info, fallback_reason=None,
            status="error", error="empty range: end must be greater than start",
            error_class="TranscriptRangeError",
            model=None if subtitle_only else SENSEVOICE_MODEL_ID,
            subtitle_only=subtitle_only,
        )
        _log_request(payload, duration)
        return payload

    if subtitle_only:
        return _subtitle_only_result(
            key=key, request_id=request_id, request_start=request_start,
            request_end=request_end, effective_start=effective_start,
            effective_end=effective_end, canonical=canonical, refresh=refresh,
            timings=timings, counters=counters, wall_started=wall_started,
            duration=duration, subtitle_info=subtitle_info,
        )

    with _video_session(key):
        # 1) subtitles only when their own segments cover the whole request
        subtitle_started = time.perf_counter()
        state, subtitle_cached = _subtitle_state(canonical, key)
        timings["subtitle_seconds"] = time.perf_counter() - subtitle_started
        subtitle_info = _subtitle_info(state, subtitle_cached)
        if state.get("status") == "ok":
            coverage = _subtitle_coverage(state.get("segments") or [], duration)
            covered, missing = _subtract_ranges(coverage, effective_start, effective_end)
            if not missing:
                segments = _slice_subtitle(state.get("segments") or [], effective_start, effective_end)
                subtitle_info["used"] = True
                payload = _build_result(
                    key=key, request_id=request_id, request_start=request_start,
                    request_end=request_end, effective_start=effective_start,
                    effective_end=effective_end, source="bilibili_subtitle",
                    language=state.get("language") or "unknown", segments=segments,
                    covered=[[effective_start, effective_end]], missing=[], cache_hit=subtitle_cached,
                    timings=timings, counters=counters,
                    total_seconds=time.perf_counter() - wall_started,
                    engines={"bilibili_subtitle": 1}, subtitle=subtitle_info,
                    fallback_reason=None,
                )
                _log_request(payload, duration, extra={"subtitle_used": True})
                return payload

        # 2) ASR cache + gap-only processing
        model_before = MODELS.snapshot()
        cache = _load_asr_cache(key, duration)
        intervals = list(cache["intervals"])
        if refresh:
            intervals = [item for item in intervals
                         if not _overlaps(item["start"], item["end"], effective_start, effective_end)]
        coverage = _merge_ranges([[item["start"], item["end"]] for item in intervals])
        covered, missing = _subtract_ranges(coverage, effective_start, effective_end)
        new_intervals: list[dict] = []

        try:
            guard = 0
            while missing and timings["asr_audio_seconds"] < MAX_ASR_SECONDS:
                guard += 1
                if guard > MAX_LOOP_ITERATIONS:
                    raise TranscriptRangeError("too many chunks for a single request")
                gap_start, gap_end = missing[0]
                gap_seconds = gap_end - gap_start
                remaining_budget = MAX_ASR_SECONDS - timings["asr_audio_seconds"]
                if remaining_budget <= 1e-6:
                    break
                take = min(CHUNK_SECONDS, gap_seconds, remaining_budget)
                if take < MIN_ASR_SECONDS:
                    # A short tail may only be processed when it fits the budget.
                    if gap_seconds <= MIN_ASR_SECONDS and gap_seconds <= remaining_budget + 1e-6:
                        take = gap_seconds
                    else:
                        break
                if take < MIN_AUDIO_SECONDS:
                    raise TranscriptRangeError(
                        "the remaining range is shorter than the minimum processable audio"
                    )
                chunk = _extract_gap(canonical, key, gap_start, take)
                actual = min(float(chunk["audio_seconds"]), gap_seconds)
                if actual < MIN_AUDIO_SECONDS:
                    raise TranscriptRangeError("extracted audio is too short")
                interval = {
                    "start": round(gap_start, 3),
                    "end": round(gap_start + actual, 3),
                    "segments": chunk["segments"],
                    "silent": bool(chunk.get("silent")),
                    "engine": chunk["engine"],
                    "language": chunk.get("language") or "unknown",
                    "fallback_reason": chunk.get("fallback_reason"),
                    "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                }
                new_intervals.append(interval)
                engine = chunk["engine"]
                timings["queue_seconds"] += chunk.get("queue_seconds", 0.0)
                timings["extract_seconds"] += chunk.get("extract_seconds", 0.0)
                timings["vad_seconds"] += chunk.get("vad_seconds", 0.0)
                timings["asr_seconds"] += chunk.get("asr_seconds", 0.0)
                timings["asr_audio_seconds"] += actual
                timings["engine_asr_seconds"][engine] = timings["engine_asr_seconds"].get(engine, 0.0) + chunk.get("asr_seconds", 0.0)
                timings["engine_audio_seconds"][engine] = timings["engine_audio_seconds"].get(engine, 0.0) + actual
                for name, seconds in (chunk.get("attempted_audio_seconds") or {}).items():
                    timings["attempted_audio_seconds"][name] = (
                        timings["attempted_audio_seconds"].get(name, 0.0) + seconds
                    )
                for name, seconds in (chunk.get("failed_engine_seconds") or {}).items():
                    timings["failed_engine_seconds"][name] = (
                        timings["failed_engine_seconds"].get(name, 0.0) + seconds
                    )
                timings["vad_decoded_seconds"] += chunk.get("vad_decoded_seconds", 0.0)
                for name in ("ranges_discovered", "ranges_processed", "ranges_skipped", "tiny_merged"):
                    counters[name] += (chunk.get("vad") or {}).get(name, 0)
                counters["audio_peak"] = round(max(counters.get("audio_peak", 0.0),
                                                   float(chunk.get("peak") or 0.0)), 4)
                if chunk.get("silent"):
                    counters["silent_chunks"] = counters.get("silent_chunks", 0) + 1
                if not chunk.get("segments"):
                    counters["empty_text_chunks"] = counters.get("empty_text_chunks", 0) + 1
                if actual < MIN_AUDIO_SECONDS or interval["end"] - interval["start"] < MIN_AUDIO_SECONDS:
                    raise TranscriptRangeError(
                        "processed audio did not advance the requested range"
                    )
                coverage = _merge_ranges(
                    [[item["start"], item["end"]] for item in intervals + new_intervals]
                )
                covered, missing = _subtract_ranges(coverage, effective_start, effective_end)
                if missing and missing[0][0] <= gap_start + 1e-6:
                    raise TranscriptRangeError(
                        "no progress while processing the requested range"
                    )
        except Exception as exc:  # noqa: BLE001 - report honestly, keep real progress
            if isinstance(exc, _NON_FALLBACK_ERRORS):
                raise
            if new_intervals:
                try:
                    _save_asr_cache(key, duration, _sorted_intervals(intervals + new_intervals))
                    timings["model_init_seconds"] = _model_init_delta(model_before)
                except OSError:
                    pass
            segments = _collect_segments(intervals + new_intervals, effective_start, effective_end)
            final_intervals = _sorted_intervals(intervals + new_intervals)
            request_intervals = _intervals_in_range(final_intervals, effective_start, effective_end)
            timings["model_init_seconds"] = _model_init_delta(model_before)
            payload = _build_result(
                key=key, request_id=request_id, request_start=request_start,
                request_end=request_end, effective_start=effective_start,
                effective_end=effective_end, source=_source_for(_engine_counts(request_intervals)),
                language=_majority([item.get("language", "unknown") for item in request_intervals]),
                segments=segments, covered=covered, missing=missing, cache_hit=not new_intervals,
                timings=timings, counters=counters,
                total_seconds=time.perf_counter() - wall_started,
                engines=_engine_counts(final_intervals), subtitle=subtitle_info,
                fallback_reason=_fallback_reason(final_intervals),
                status="error", error=f"{type(exc).__name__}: {exc}",
                error_class=type(exc).__name__,
            )
            _log_request(payload, duration, extra={"subtitle_used": False})
            return payload

        final_intervals = _sorted_intervals(intervals + new_intervals)
        timings["model_init_seconds"] = _model_init_delta(model_before)
        if new_intervals:
            try:
                _save_asr_cache(key, duration, final_intervals)
            except OSError as exc:
                _log_event({"request_id": request_id, "video_id": key,
                            "event": "cache_write_error", "error_class": type(exc).__name__})
        coverage = _merge_ranges([[item["start"], item["end"]] for item in final_intervals])
        covered, missing = _subtract_ranges(coverage, effective_start, effective_end)
        segments = _collect_segments(final_intervals, effective_start, effective_end)
        request_intervals = _intervals_in_range(final_intervals, effective_start, effective_end)
        engines = _engine_counts(request_intervals)
        source = _source_for(engines)
        language = _majority([item.get("language", "unknown") for item in request_intervals])
        payload = _build_result(
            key=key, request_id=request_id, request_start=request_start,
            request_end=request_end, effective_start=effective_start,
            effective_end=effective_end, source=source, language=language,
            segments=segments, covered=covered, missing=missing,
            cache_hit=not new_intervals, timings=timings, counters=counters,
            total_seconds=time.perf_counter() - wall_started, engines=engines,
            subtitle=subtitle_info, fallback_reason=_fallback_reason(request_intervals),
            status="complete" if not missing else "partial",
        )
        _log_request(payload, duration, extra={"subtitle_used": False})
        return payload


def _sorted_intervals(intervals: list[dict]) -> list[dict]:
    return sorted(intervals, key=lambda item: item["start"])


def _slice_subtitle(segments: list[dict], start: float, end: float) -> list[dict]:
    return [item for item in segments if item["end"] > start and item["start"] < end]


def _log_request(payload: dict, duration: float, extra: dict | None = None) -> None:
    engines = payload.get("engines") or {}
    timings = payload.get("timings") or {}
    event = {
        "event": "transcript",
        "request_id": payload.get("request_id"),
        "video_id": payload.get("video_id"),
        "duration_seconds": round(duration, 3),
        "requested_start": payload.get("start"),
        "requested_end": payload.get("end"),
        "effective_start": payload.get("effective_start"),
        "effective_end": payload.get("effective_end"),
        "covered_ranges": payload.get("covered_ranges"),
        "missing_ranges": payload.get("missing_ranges"),
        "status": payload.get("status"),
        "source": payload.get("source"),
        "engines": engines,
        "language": payload.get("language"),
        "cache_hit": payload.get("cache_hit"),
        "asr_audio_seconds": timings.get("asr_audio_seconds"),
        "queue_seconds": timings.get("queue_seconds"),
        "extract_seconds": timings.get("extract_seconds"),
        "vad_seconds": timings.get("vad_seconds"),
        "asr_seconds": timings.get("asr_seconds"),
        "model_init_seconds": timings.get("model_init_seconds"),
        "subtitle_seconds": timings.get("subtitle_seconds"),
        "total_seconds": timings.get("total_seconds"),
        "vad": payload.get("vad"),
        "fallback": bool(payload.get("fallback_reason")),
        "error_class": payload.get("error_class"),
        "rss_mb": _rss_mb(),
        "gate": GATE.snapshot(),
        # Pure subtitle mode must not touch the ASR registry at all.
        "models": None if payload.get("subtitle_only") else MODELS.snapshot(),
    }
    if extra:
        event.update(extra)
    _log_event(event)




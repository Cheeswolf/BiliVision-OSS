"""Process-wide resource limits for the temporary public probe.

These limits bound what an anonymous caller of the ngrok endpoint can consume:
call rate, download rate, video duration/size and total cache size. All values
can be overridden with BILIVISION_* environment variables.
"""
from __future__ import annotations

import os
import threading
import time
from collections import deque

MAX_CALLS_PER_MINUTE = int(os.environ.get("BILIVISION_MAX_CALLS_PER_MINUTE", "30"))
MAX_DOWNLOADS_PER_10_MINUTES = int(os.environ.get("BILIVISION_MAX_DOWNLOADS_PER_10_MINUTES", "3"))
MAX_VIDEO_SECONDS = int(os.environ.get("BILIVISION_MAX_VIDEO_SECONDS", "1800"))
MAX_VIDEO_BYTES = int(os.environ.get("BILIVISION_MAX_VIDEO_BYTES", str(300 * 1024 * 1024)))
CACHE_LIMIT_BYTES = int(os.environ.get("BILIVISION_CACHE_LIMIT_BYTES", str(2 * 1024 * 1024 * 1024)))
# V1.1 on-demand transcript budgets (seconds of new ASR audio).
TRANSCRIPT_CHUNK_SECONDS = float(os.environ.get("BILIVISION_TRANSCRIPT_CHUNK_SECONDS", "60"))
TRANSCRIPT_MAX_ASR_SECONDS = float(os.environ.get("BILIVISION_TRANSCRIPT_MAX_ASR_SECONDS", "60"))
TRANSCRIPT_MIN_ASR_SECONDS = float(os.environ.get("BILIVISION_TRANSCRIPT_MIN_ASR_SECONDS", "0.2"))
TRANSCRIPT_INFERENCE_CONCURRENCY = int(os.environ.get("BILIVISION_TRANSCRIPT_INFERENCE_CONCURRENCY", "1"))
TRANSCRIPT_MAX_WAITERS = int(os.environ.get("BILIVISION_TRANSCRIPT_MAX_WAITERS", "2"))
TRANSCRIPT_QUEUE_TIMEOUT_SECONDS = int(os.environ.get("BILIVISION_TRANSCRIPT_QUEUE_TIMEOUT_SECONDS", "30"))
TRANSCRIPT_VIDEO_LOCK_TIMEOUT_SECONDS = int(
    os.environ.get("BILIVISION_TRANSCRIPT_VIDEO_LOCK_TIMEOUT_SECONDS", "30")
)
TRANSCRIPT_SUBTITLE_TTL_SECONDS = int(os.environ.get("BILIVISION_TRANSCRIPT_SUBTITLE_TTL_SECONDS", "86400"))
TRANSCRIPT_SUBTITLE_NEGATIVE_TTL_SECONDS = int(
    os.environ.get("BILIVISION_TRANSCRIPT_SUBTITLE_NEGATIVE_TTL_SECONDS", "3600")
)
TRANSCRIPT_SUBTITLE_ERROR_TTL_SECONDS = int(
    os.environ.get("BILIVISION_TRANSCRIPT_SUBTITLE_ERROR_TTL_SECONDS", "300")
)
TRANSCRIPT_KEEP_FALLBACK_MODEL = os.environ.get(
    "BILIVISION_TRANSCRIPT_KEEP_FALLBACK_MODEL", "0"
).strip().lower() in {"1", "true", "yes", "on"}


class RateLimiter:
    def __init__(self) -> None:
        self._calls: deque[float] = deque()
        self._downloads: deque[float] = deque()
        self._lock = threading.Lock()

    def check_call(self, tool: str) -> None:
        now = time.monotonic()
        with self._lock:
            while self._calls and now - self._calls[0] > 60:
                self._calls.popleft()
            if len(self._calls) >= MAX_CALLS_PER_MINUTE:
                raise RuntimeError(
                    f"rate limit: at most {MAX_CALLS_PER_MINUTE} tool calls per minute; retry shortly"
                )
            self._calls.append(now)

    def check_download(self) -> None:
        """Called only when a download is actually about to start."""
        now = time.monotonic()
        with self._lock:
            while self._downloads and now - self._downloads[0] > 600:
                self._downloads.popleft()
            if len(self._downloads) >= MAX_DOWNLOADS_PER_10_MINUTES:
                raise RuntimeError(
                    "download limit: at most "
                    f"{MAX_DOWNLOADS_PER_10_MINUTES} new videos per 10 minutes; retry later"
                )
            self._downloads.append(now)

    def snapshot(self) -> dict:
        now = time.monotonic()
        with self._lock:
            calls = sum(1 for stamp in self._calls if now - stamp <= 60)
            downloads = sum(1 for stamp in self._downloads if now - stamp <= 600)
        return {
            "max_calls_per_minute": MAX_CALLS_PER_MINUTE,
            "calls_last_minute": calls,
            "max_downloads_per_10_minutes": MAX_DOWNLOADS_PER_10_MINUTES,
            "downloads_last_10_minutes": downloads,
            "max_video_seconds": MAX_VIDEO_SECONDS,
            "max_video_bytes": MAX_VIDEO_BYTES,
            "cache_limit_bytes": CACHE_LIMIT_BYTES,
        }


limiter = RateLimiter()

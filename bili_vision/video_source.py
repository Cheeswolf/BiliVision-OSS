"""Minimal Bilibili video acquisition for the Phase 0 probe.

Adapted from BiliNote's approach (MIT, https://github.com/JefferyHcool/BiliNote):
  * backend/app/downloaders/bilibili_downloader.py downloads with yt-dlp,
    a bilibili Referer and bestvideo+bestaudio merged to mp4;
  * backend/app/utils/video_reader.py samples frames with ffmpeg and builds
    timestamped grids.

Any public Bilibili video URL is accepted (BV link, b23.tv short link, and a
?p=N page selector). Resource limits bound duration, file size, cache size and
anonymous download rate; only Bilibili hosts are allowed.
"""
from __future__ import annotations

import json
import re
import ssl
import threading
import time
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path

import yt_dlp

from .limits import CACHE_LIMIT_BYTES, MAX_VIDEO_BYTES, MAX_VIDEO_SECONDS, limiter

ROOT = Path(__file__).resolve().parents[1]
CACHE_DIR = ROOT / "artifacts" / "video"
AUDIO_DIR = ROOT / "artifacts" / "audio"
TRANSCRIPT_DIR = ROOT / "artifacts" / "transcript"
DEFAULT_VIDEO_URL = "https://b23.tv/gXjTO7A"
ALLOWED_HOSTS = {"b23.tv", "bilibili.com", "www.bilibili.com", "m.bilibili.com"}
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
_BVID = re.compile(r"(BV[0-9A-Za-z]{10})")
_download_lock = threading.Lock()
CACHE_LOCK = threading.RLock()
_IN_USE: dict[str, int] = {}
_DOWNLOAD_ACTIVE = 0


def _path_key(path) -> str:
    try:
        return str(Path(path).resolve()).lower()
    except OSError:
        return str(path).lower()


@contextmanager
def protect_path(path):
    """Reference-counted in-use protection so cleanup never evicts a reader."""
    key = _path_key(path)
    with CACHE_LOCK:
        _IN_USE[key] = _IN_USE.get(key, 0) + 1
    try:
        yield
    finally:
        with CACHE_LOCK:
            remaining = _IN_USE.get(key, 1) - 1
            if remaining <= 0:
                _IN_USE.pop(key, None)
            else:
                _IN_USE[key] = remaining


@contextmanager
def protect_download():
    """While a download is running its fragment files must not be evicted."""
    global _DOWNLOAD_ACTIVE
    with CACHE_LOCK:
        _DOWNLOAD_ACTIVE += 1
    try:
        yield
    finally:
        with CACHE_LOCK:
            _DOWNLOAD_ACTIVE -= 1


def _is_protected(path) -> bool:
    return _path_key(path) in _IN_USE


def _validate_host(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_HOSTS and not host.endswith(".bilibili.com"):
        raise ValueError(f"unsupported host: {host}")
    if parsed.username or parsed.password:
        raise ValueError("URLs with embedded credentials are not allowed")
    if parsed.port not in (None, 443):
        raise ValueError(f"unsupported port: {parsed.port}")
    return url


def validate_url(url: str) -> str:
    url = (url or DEFAULT_VIDEO_URL).strip()
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https":
        raise ValueError("only https URLs are accepted")
    return _validate_host(url)


def _ssl_context() -> ssl.SSLContext:
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:  # noqa: BLE001 - fall back to the system store
        return ssl.create_default_context()


def resolve_url(url: str) -> str:
    """Follow b23.tv short links to the canonical video URL."""
    url = validate_url(url)
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    if host != "b23.tv":
        return url
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=20, context=_ssl_context()) as response:
        final_url = response.geturl()
    # A short link must resolve to a Bilibili page, never to a foreign host.
    return _validate_host(final_url)


def video_id(url: str) -> str:
    match = _BVID.search(url)
    if not match:
        raise ValueError("cannot find a BV id in the URL")
    return match.group(1)


def page_number(url: str) -> int:
    query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    try:
        return max(1, int(query.get("p", ["1"])[0]))
    except (TypeError, ValueError):
        return 1


def video_key(url: str) -> str:
    """Stable cache key: BV id, plus _pN for multi-page videos."""
    canonical = resolve_url(url)
    bvid = video_id(canonical)
    page = page_number(canonical)
    return bvid if page <= 1 else f"{bvid}_p{page}"


CACHE_SUFFIXES = {".mp4", ".wav", ".mp3", ".json"}


def _cache_files() -> list[Path]:
    files: list[Path] = []
    for folder in (CACHE_DIR, AUDIO_DIR, TRANSCRIPT_DIR):
        if not folder.exists():
            continue
        try:
            entries = list(folder.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.is_file() and entry.suffix.lower() in CACHE_SUFFIXES:
                files.append(entry)
    return files


def cache_stats() -> dict:
    with CACHE_LOCK:
        files = _cache_files()
        total = 0
        in_use = 0
        for path in files:
            try:
                total += path.stat().st_size
            except OSError:
                continue
            if _is_protected(path):
                in_use += 1
        return {"files": len(files), "bytes": total, "limit_bytes": CACHE_LIMIT_BYTES,
                "in_use_files": in_use, "download_active": _DOWNLOAD_ACTIVE > 0}


def enforce_cache_limit() -> dict:
    """Evict the oldest unprotected cache files until the cache is under limit.

    Files marked with ``protect_path`` and anything under an active download are
    never removed. The result reports ``over_limit`` when the budget cannot be
    met, so callers can surface a retryable/observable condition instead of
    growing without bound.
    """
    evicted = 0
    with CACHE_LOCK:
        files = _cache_files()
        total = 0
        candidates: list[Path] = []
        for path in files:
            try:
                total += path.stat().st_size
            except OSError:
                continue
            protected = _is_protected(path)
            if protected or (_DOWNLOAD_ACTIVE > 0 and path.parent == CACHE_DIR):
                continue
            candidates.append(path)
        for path in sorted(candidates, key=lambda item: item.stat().st_mtime):
            if total <= CACHE_LIMIT_BYTES:
                break
            try:
                size = path.stat().st_size
                path.unlink()
                total -= size
                evicted += 1
            except OSError:
                continue
        stats = cache_stats()
        stats["evicted"] = evicted
        stats["over_limit"] = stats["bytes"] > CACHE_LIMIT_BYTES
        return stats


def _check_duration(duration: float | None) -> None:
    if duration and duration > MAX_VIDEO_SECONDS:
        raise ValueError(
            f"video is {duration:.0f}s long; this probe accepts at most {MAX_VIDEO_SECONDS}s"
        )


def _ydl_options(download: bool) -> dict:
    options: dict = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
        "socket_timeout": 30,
        "retries": 2,
        "http_headers": {
            "Referer": "https://www.bilibili.com",
            "User-Agent": USER_AGENT,
        },
    }
    if download:
        options.update(
            {
                # 720p cap keeps the experiment files small.
                "format": "bv*[height<=1280][ext=mp4]+ba[ext=m4a]/b[height<=1280]/b",
                "merge_output_format": "mp4",
                "outtmpl": str(CACHE_DIR / "%(id)s.%(ext)s"),
                "overwrites": False,
                # Abort during download, not only after it finishes.
                "max_filesize": MAX_VIDEO_BYTES,
            }
        )
    else:
        options["skip_download"] = True
    return options


def get_info(url: str = "", refresh: bool = False) -> dict:
    """Return metadata for any public Bilibili video; never downloads the video."""
    canonical = resolve_url(url or DEFAULT_VIDEO_URL)
    key = video_key(canonical)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    info_file = CACHE_DIR / f"{key}.info.json"

    info: dict = {}
    if info_file.exists() and not refresh:
        info = json.loads(info_file.read_text(encoding="utf-8"))
        if info.get("schema") != 3:
            info = {}

    if not info:
        with yt_dlp.YoutubeDL(_ydl_options(download=False)) as ydl:
            raw = ydl.extract_info(canonical, download=False)
        webpage = raw.get("webpage_url")
        if webpage:
            _validate_host(webpage)
        duration = raw.get("duration")
        # Metadata and native subtitles do not download media. Enforce the
        # duration limit in ensure_video(), only before a new media download.
        info = {
            "schema": 3,
            "video_id": key,
            "bvid": video_id(canonical),
            "page": page_number(canonical),
            "title": raw.get("title"),
            "duration_seconds": duration,
            "source_width": raw.get("width"),
            "source_height": raw.get("height"),
            "fps": raw.get("fps"),
            "uploader": raw.get("uploader"),
            "webpage_url": f"https://www.bilibili.com/video/{video_id(canonical)}",
            "thumbnail": raw.get("thumbnail"),
        }
        info_file.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")

    path = CACHE_DIR / f"{key}.mp4"
    info["cached_video"] = path.exists() and path.stat().st_size > 0
    info["video_file"] = path.name if info["cached_video"] else None
    info["cache"] = cache_stats()
    info["limits"] = limiter.snapshot()
    if info["cached_video"]:
        from .video_frames import probe as probe_video

        frame_meta = probe_video(path)
        info["frame_width"] = frame_meta["width"]
        info["frame_height"] = frame_meta["height"]
        info["frame_codec"] = frame_meta["codec"]
    else:
        info["frame_width"] = None
        info["frame_height"] = None
        info["frame_codec"] = None
    return info


def ensure_video(url: str = "") -> Path:
    """Download any public Bilibili video once and return the cached mp4 path."""
    canonical = resolve_url(url or DEFAULT_VIDEO_URL)
    key = video_key(canonical)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = CACHE_DIR / f"{key}.mp4"

    if path.exists() and path.stat().st_size > 0:
        return path

    info = get_info(canonical)  # warms metadata; download limit is checked below
    _check_duration(info.get("duration_seconds"))

    with _download_lock:
        if path.exists() and path.stat().st_size > 0:
            return path
        limiter.check_download()
        with protect_download():
            with yt_dlp.YoutubeDL(_ydl_options(download=True)) as ydl:
                raw = ydl.extract_info(canonical, download=True)
            downloaded = CACHE_DIR / f"{raw.get('id', key)}.mp4"
            if not downloaded.exists():
                matches = sorted(CACHE_DIR.glob(f"{raw.get('id', key)}*.mp4"))
                matches += sorted(CACHE_DIR.glob(f"{key}*.mp4"))
                downloaded = matches[-1] if matches else None
            if not downloaded or not downloaded.exists():
                raise FileNotFoundError(f"download finished but no mp4 was found for {key}")
            if downloaded != path:
                downloaded.replace(path)
            with protect_path(path):
                size = path.stat().st_size
                if size > MAX_VIDEO_BYTES:
                    path.unlink(missing_ok=True)
                    raise ValueError(
                        f"downloaded video is {size} bytes; limit is {MAX_VIDEO_BYTES} bytes"
                    )
                enforce_cache_limit()
        return path

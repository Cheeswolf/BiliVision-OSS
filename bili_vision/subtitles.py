"""Optional-login Bilibili subtitle discovery for BiliVision V1.2.

The Bilibili web player only exposes subtitle tracks to a logged-in viewer
(anonymous ``x/player/wbi/v2`` responses carry an empty ``subtitles`` list), so
subtitle discovery supports an *optional* local login session:

* credentials are read from a local file (``secrets/bilibili_cookie.txt`` by
  default, gitignored) or from the ``BILIVISION_BILIBILI_COOKIE`` environment
  variable; they are only attached to the two metadata endpoints that need them
  (``x/player/wbi/v2`` and the login-state check) and are never logged, never
  written to cache files and never included in MCP responses;
* subtitle bodies are downloaded from the signed ``aisubtitle.hdslb.com`` URL
  with a plain HTTPS request that deliberately does **not** carry credentials;
* track selection priority: manual Chinese > AI Chinese > other available
  languages (manual tracks preferred over AI ones within each bucket).

The V1.1 new-player protobuf endpoint (``x/v2/subtitle/web/view``) is not used.
"""
from __future__ import annotations

import hashlib
import json
import os
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
REFERER = "https://www.bilibili.com"
VIEW_API = "https://api.bilibili.com/x/web-interface/view"
PLAYER_API = "https://api.bilibili.com/x/player/wbi/v2"
NAV_API = "https://api.bilibili.com/x/web-interface/nav"

COOKIE_ENV = "BILIVISION_BILIBILI_COOKIE"
COOKIE_FILE_ENV = "BILIVISION_BILIBILI_COOKIE_FILE"
DEFAULT_COOKIE_FILE = ROOT / "secrets" / "bilibili_cookie.txt"

CHINESE_LAN_PREFIXES = ("zh", "ai-zh")
MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49,
    33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16, 24, 55, 40,
    61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11,
    36, 20, 34, 44, 52,
]

# HTTP status codes / API codes that mean "the platform refused this request".
_ACCESS_HTTP_STATUS = {403, 412}
_ACCESS_API_CODES = {-403, -404, -10403}


class SubtitleError(RuntimeError):
    """Base class; ``status`` is a stable machine-readable string."""

    status = "error"

    def __init__(self, message: str, *, reason: str | None = None) -> None:
        super().__init__(message)
        self.reason = reason or self.status


class SubtitleUnavailable(SubtitleError):
    """No usable subtitle track is exposed for this video."""

    status = "none"


class SubtitleLoginRequired(SubtitleError):
    """Credentials are not configured but would be needed to see tracks."""

    status = "login_required"


class SubtitleLoginExpired(SubtitleError):
    """A credential is configured but Bilibili no longer treats it as logged in."""

    status = "login_expired"


class SubtitleAccessDenied(SubtitleError):
    """The platform refused the subtitle request (region/权限/风控)."""

    status = "access_denied"


_SSL_CONTEXT: ssl.SSLContext | None = None


def _ssl_context() -> ssl.SSLContext:
    """Reuse one TLS context: building it per request is measurable overhead."""
    global _SSL_CONTEXT
    if _SSL_CONTEXT is not None:
        return _SSL_CONTEXT
    try:
        import certifi

        _SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())
    except Exception:  # noqa: BLE001
        _SSL_CONTEXT = ssl.create_default_context()
    return _SSL_CONTEXT


def _cookie_file_path() -> Path:
    configured = os.environ.get(COOKIE_FILE_ENV, "").strip()
    if configured:
        return Path(configured).expanduser()
    return DEFAULT_COOKIE_FILE


def _normalise_cookie(value: str) -> str | None:
    """Accept a raw Cookie header, ``k=v; k=v`` or a small JSON document."""
    text = (value or "").strip()
    if not text:
        return None
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except ValueError:
            return None
        if isinstance(data, dict):
            if isinstance(data.get("cookie"), str):
                text = data["cookie"]
            elif isinstance(data.get("cookies"), dict):
                text = "; ".join(f"{key}={val}" for key, val in data["cookies"].items())
            else:
                pairs = [
                    f"{key}={val}"
                    for key, val in data.items()
                    if isinstance(val, str) and key not in {"cookie", "cookies"}
                ]
                text = "; ".join(pairs)
    pairs = []
    for part in text.split(";"):
        part = part.strip()
        if "=" in part and not part.lower().startswith(("http:", "https:")):
            pairs.append(part)
    if not pairs:
        return None
    return "; ".join(pairs)


def load_cookie() -> str | None:
    """Return the local Bilibili cookie header, or None when not configured.

    Values are never logged and callers must not echo them. Only the
    ``SESSDATA``-style key/value pairs are kept.
    """
    env_value = os.environ.get(COOKIE_ENV, "")
    if env_value:
        normalised = _normalise_cookie(env_value)
        if normalised:
            return normalised
    path = _cookie_file_path()
    try:
        if path.is_file():
            return _normalise_cookie(path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None
    return None


def cookie_status() -> dict:
    """Describe credential availability without exposing the value."""
    if _normalise_cookie(os.environ.get(COOKIE_ENV, "")):
        return {"configured": True, "source": "env", "file": None}
    path = _cookie_file_path()
    if path.is_file():
        try:
            configured = _normalise_cookie(
                path.read_text(encoding="utf-8", errors="replace")
            )
        except OSError:
            configured = None
        return {"configured": bool(configured), "source": "file" if configured else None,
                "file": str(path) if configured else None}
    return {"configured": False, "source": None, "file": None}


# ---------------------------------------------------------------- HTTP helpers
def _http_json(url: str, *, cookie: str | None = None, referer: str = REFERER,
               timeout: float = 20.0) -> dict:
    headers = {
        "User-Agent": USER_AGENT,
        "Referer": referer,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9",
    }
    if cookie:
        headers["Cookie"] = cookie
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=_ssl_context()) as response:
            payload = json.loads(response.read())
    except urllib.error.HTTPError as exc:
        if exc.code in _ACCESS_HTTP_STATUS:
            raise SubtitleAccessDenied(
                f"bilibili refused the subtitle metadata request (HTTP {exc.code})"
            ) from None
        raise SubtitleError(f"bilibili metadata request failed (HTTP {exc.code})") from None
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise SubtitleError(
            f"bilibili metadata request failed ({type(exc).__name__})"
        ) from None
    if not isinstance(payload, dict):
        raise SubtitleError("bilibili metadata response is not an object")
    return payload


def _http_json_anonymous(url: str, *, referer: str = REFERER, timeout: float = 30.0) -> dict:
    """Fetch a subtitle body URL without any credential header (requirement 6)."""
    headers = {
        "User-Agent": USER_AGENT,
        "Referer": referer,
        "Accept": "application/json, text/plain, */*",
    }
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=_ssl_context()) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        if exc.code in _ACCESS_HTTP_STATUS:
            raise SubtitleAccessDenied(
                f"bilibili refused the subtitle body request (HTTP {exc.code})"
            ) from None
        raise SubtitleError(f"subtitle body request failed (HTTP {exc.code})") from None
    except (urllib.error.URLError, TimeoutError) as exc:
        raise SubtitleError(
            f"subtitle body request failed ({type(exc).__name__})"
        ) from None
    try:
        payload = json.loads(raw)
    except ValueError:
        raise SubtitleError("subtitle body is not valid JSON") from None
    if not isinstance(payload, dict):
        raise SubtitleError("subtitle body is not an object")
    return payload


# ---------------------------------------------------------------- WBI signing
_wbi_cache: dict = {"keys": None, "fetched_at": 0.0}
_WBI_TTL = 600.0


def _wbi_keys(cookie: str | None) -> tuple[str, str] | None:
    cached = _wbi_cache.get("keys")
    if cached and time.time() - float(_wbi_cache.get("fetched_at", 0)) < _WBI_TTL:
        return cached
    try:
        payload = _http_json(NAV_API, cookie=cookie)
    except SubtitleError:
        return None
    wbi = ((payload.get("data") or {}).get("wbi_img")) or {}
    img_url = str(wbi.get("img_url") or "")
    sub_url = str(wbi.get("sub_url") or "")
    img = img_url.rsplit("/", 1)[-1].split(".")[0]
    sub = sub_url.rsplit("/", 1)[-1].split(".")[0]
    if len(img) != 32 or len(sub) != 32:
        return None
    _wbi_cache["keys"] = (img, sub)
    _wbi_cache["fetched_at"] = time.time()
    return img, sub


def _wbi_mixin_key(img_key: str, sub_key: str) -> str:
    raw = img_key + sub_key
    return "".join(raw[index] for index in MIXIN_KEY_ENC_TAB)[:32]


def sign_wbi(params: dict, cookie: str | None = None) -> str | None:
    """Return a WBI-signed query string, or None when keys are unavailable."""
    keys = _wbi_keys(cookie)
    if not keys:
        return None
    signed = {key: value for key, value in params.items() if value is not None}
    signed["wts"] = int(time.time())
    query = urllib.parse.urlencode(sorted(signed.items()))
    mixin = _wbi_mixin_key(*keys)
    signed["w_rid"] = hashlib.md5((query + mixin).encode()).hexdigest()
    return urllib.parse.urlencode(sorted(signed.items()))


# ---------------------------------------------------------------- API access
def _api_code(payload: dict) -> int:
    try:
        return int(payload.get("code") or 0)
    except (TypeError, ValueError):
        return -1


def _check_login(cookie: str) -> bool:
    payload = _http_json(NAV_API, cookie=cookie)
    if _api_code(payload) != 0:
        return False
    return bool((payload.get("data") or {}).get("isLogin"))


def _player_payload(bvid: str, cid: int, cookie: str | None) -> dict | None:
    """Call the logged-in-player subtitle/list endpoint; None if keys missing."""
    params = {
        "bvid": bvid,
        "cid": cid,
        "isGaiaAvoided": "false",
        "web_location": "1315873",
    }
    query = sign_wbi(params, cookie)
    url = f"{PLAYER_API}?{query}" if query else None
    if url is None:
        # WBI keys unavailable: still try the plain endpoint (works with a
        # logged-in cookie today, and keeps anonymous behaviour unchanged).
        url = f"{PLAYER_API}?" + urllib.parse.urlencode(params)
    payload = _http_json(url, cookie=cookie,
                         referer=f"https://www.bilibili.com/video/{bvid}/")
    return payload


# ---------------------------------------------------------------- track model
def _is_chinese(lan: str, lan_doc: str) -> bool:
    lan = (lan or "").lower()
    doc = (lan_doc or "").lower()
    return lan.startswith(CHINESE_LAN_PREFIXES) or "中文" in doc or "简体" in doc or "繁體" in doc


def _generation_type(subtitle_type: int, ai_type: int | None) -> str:
    if subtitle_type == 0:
        return "manual"
    if ai_type == 0:
        return "ai_transcription"
    return "ai_translation"


def _track_public(track: dict) -> dict:
    """Strip the signed download URL so it never reaches logs/responses."""
    return {
        "track_id": track.get("id_str") or track.get("id"),
        "language": track.get("lan") or "unknown",
        "language_doc": track.get("lan_doc") or "",
        "generation_type": track.get("_generation_type"),
        "subtitle_type": track.get("_subtitle_type"),
        "ai_type": track.get("_ai_type"),
        "ai_status": track.get("_ai_status"),
        "chinese": bool(track.get("_chinese")),
    }


def _track_sort_key(track: dict) -> tuple:
    chinese = bool(track.get("_chinese"))
    manual = track.get("_subtitle_type") == 0
    if manual and chinese:
        bucket = 0
    elif chinese:
        bucket = 1
    elif manual:
        bucket = 2
    else:
        bucket = 3
    lan = str(track.get("lan") or "").lower()
    if lan in {"zh", "zh-cn", "zh-hans", "ai-zh"}:
        lang_rank = 0
    elif lan in {"zh-hant", "ai-zh-hant"}:
        lang_rank = 1
    elif lan in {"ai-en", "en", "en-us"}:
        lang_rank = 2
    else:
        lang_rank = 3
    return (bucket, lang_rank, lan, str(track.get("id_str") or track.get("id") or ""))


def _normalise_tracks(raw_tracks) -> list[dict]:
    tracks: list[dict] = []
    for raw in raw_tracks or []:
        if not isinstance(raw, dict):
            continue
        url = raw.get("subtitle_url")
        if not isinstance(url, str) or not url.strip():
            continue
        try:
            subtitle_type = int(raw.get("type") or 0)
        except (TypeError, ValueError):
            subtitle_type = 0
        ai_type = raw.get("ai_type")
        try:
            ai_type = int(ai_type) if ai_type is not None else None
        except (TypeError, ValueError):
            ai_type = None
        try:
            ai_status = raw.get("ai_status")
            ai_status = int(ai_status) if ai_status is not None else None
        except (TypeError, ValueError):
            ai_status = None
        lan = str(raw.get("lan") or "unknown")
        lan_doc = str(raw.get("lan_doc") or "")
        track = dict(raw)
        track["_url"] = url if url.startswith("http") else f"https:{url}"
        track["lan"] = lan
        track["lan_doc"] = lan_doc
        track["_subtitle_type"] = subtitle_type
        track["_ai_type"] = ai_type
        track["_ai_status"] = ai_status
        track["_generation_type"] = _generation_type(subtitle_type, ai_type)
        track["_chinese"] = _is_chinese(lan, lan_doc)
        tracks.append(track)
    tracks.sort(key=_track_sort_key)
    return tracks


def select_track(tracks: list[dict]) -> dict | None:
    """Manual Chinese > AI Chinese > other available languages."""
    usable = [track for track in tracks if track.get("_url")]
    if not usable:
        return None
    return min(usable, key=_track_sort_key)


def _segments_from_body(payload: dict) -> list[dict]:
    cues = payload.get("body") or []
    if not isinstance(cues, list):
        raise SubtitleError("subtitle body has no cue list")
    segments: list[dict] = []
    for cue in cues:
        if not isinstance(cue, dict):
            raise SubtitleError("subtitle cue is not an object")
        try:
            start = float(cue["from"])
            end = float(cue["to"])
        except (KeyError, TypeError, ValueError):
            raise SubtitleError("subtitle cue has invalid timestamps") from None
        text = str(cue.get("content") or "").strip()
        if not text or end <= start or start < 0:
            continue
        segments.append({"start": round(start, 2), "end": round(end, 2), "text": text})
    segments.sort(key=lambda item: (item["start"], item["end"]))
    return segments


# ---------------------------------------------------------------- public API
def fetch_subtitles_detailed(url: str = "", *, refresh: bool = False,
                             with_body: bool = True) -> dict:
    """Discover tracks and, when ``with_body``, download the chosen body.

    Returns ``{"status": "ok", "segments": [...], <track metadata>}`` on
    success, or ``{"status": ..., "reason": ...}`` for every handled failure
    (``none`` / ``login_required`` / ``login_expired`` / ``access_denied`` /
    ``error``). Unexpected errors are raised as :class:`SubtitleError`.
    """
    from .video_source import page_number, resolve_url, video_id, video_key

    canonical = resolve_url(url)
    bvid = video_id(canonical)
    key = video_key(canonical)
    base: dict = {"video_id": key, "bvid": bvid}

    try:
        view = _http_json(f"{VIEW_API}?bvid={bvid}")
    except SubtitleAccessDenied as exc:
        return {**base, "status": "access_denied", "reason": exc.reason}
    if _api_code(view) != 0:
        return {**base, "status": "access_denied", "reason": "view_api_refused"}
    view_data = view.get("data") or {}
    pages = view_data.get("pages") or []
    if not pages:
        return {**base, "status": "none", "reason": "no_pages"}
    page = page_number(canonical)
    if page > len(pages):
        return {**base, "status": "none", "reason": "page_out_of_range"}
    cid = pages[page - 1]["cid"]
    cookie = load_cookie()
    base.update({"cid": cid, "duration_seconds": view_data.get("duration"), "page": page})

    try:
        payload = _player_payload(bvid, cid, cookie)
    except SubtitleAccessDenied as exc:
        return {**base, "status": "access_denied", "reason": exc.reason}
    except SubtitleError as exc:
        return {**base, "status": "error", "reason": "player_api_error",
                "error_class": type(exc).__name__}

    code = _api_code(payload or {})
    if code in _ACCESS_API_CODES:
        return {**base, "status": "access_denied", "reason": f"player_api_code_{code}"}
    if code == -101:
        if cookie:
            return {**base, "status": "login_expired", "reason": "player_api_not_logged_in"}
        return {**base, "status": "login_required", "reason": "anonymous_hides_tracks"}
    if code != 0:
        return {**base, "status": "error", "reason": f"player_api_code_{code}",
                "error_class": "SubtitleError"}

    subtitle = ((payload.get("data") or {}).get("subtitle")) or {}
    tracks = _normalise_tracks(subtitle.get("subtitles") or [])
    base.update({
        "track_count": len(tracks),
        "tracks": [_track_public(track) for track in tracks],
    })
    if not tracks:
        if not cookie:
            return {**base, "status": "login_required", "reason": "anonymous_hides_tracks"}
        try:
            logged_in = _check_login(cookie)
        except SubtitleError:
            return {**base, "status": "error", "reason": "login_check_failed",
                    "error_class": "SubtitleError"}
        if not logged_in:
            return {**base, "status": "login_expired", "reason": "nav_not_logged_in"}
        return {**base, "status": "none", "reason": "no_tracks"}

    chosen = select_track(tracks)
    if chosen is None:
        return {**base, "status": "none", "reason": "tracks_without_url"}
    base["chosen"] = _track_public(chosen)
    if not with_body:
        return {**base, "status": "ok", "source": "bilibili_subtitle",
                "language": chosen.get("lan") or "unknown",
                "language_doc": chosen.get("lan_doc") or "",
                "generation_type": chosen.get("_generation_type"),
                "subtitle_type": chosen.get("_subtitle_type"),
                "ai_type": chosen.get("_ai_type"),
                "ai_status": chosen.get("_ai_status"),
                "track_id": chosen.get("id_str") or chosen.get("id")}
    try:
        segments = _segments_from_body(_http_json_anonymous(chosen["_url"]))
    except SubtitleAccessDenied:
        if not refresh:
            # Signed subtitle URLs expire; refresh the track list once.
            fresh = fetch_subtitles_detailed(url, refresh=True)
            if fresh.get("status") == "ok":
                return fresh
            fresh.setdefault("reason", "body_access_denied")
            return {**base, "status": "access_denied", "reason": "body_access_denied"}
        return {**base, "status": "access_denied", "reason": "body_access_denied"}
    except SubtitleError as exc:
        return {**base, "status": "error", "reason": "body_error",
                "error_class": type(exc).__name__}
    if not segments:
        return {**base, "status": "none", "reason": "empty_body"}
    return {
        **base,
        "status": "ok",
        "source": "bilibili_subtitle",
        "segments": segments,
        "language": chosen.get("lan") or "unknown",
        "language_doc": chosen.get("lan_doc") or "",
        "generation_type": chosen.get("_generation_type"),
        "subtitle_type": chosen.get("_subtitle_type"),
        "ai_type": chosen.get("_ai_type"),
        "ai_status": chosen.get("_ai_status"),
        "track_id": chosen.get("id_str") or chosen.get("id"),
    }


def fetch_subtitles(url: str = "", *, refresh: bool = False) -> dict | None:
    """Backward-compatible wrapper for V1.1 callers.

    Returns the enriched dict when a subtitle body was obtained, and ``None``
    for every non-ok status so the legacy fallback behaviour is preserved.
    """
    detail = fetch_subtitles_detailed(url, refresh=refresh)
    return detail if detail.get("status") == "ok" else None

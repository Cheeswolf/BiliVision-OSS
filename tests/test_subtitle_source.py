"""V1.2 subtitle discovery tests: optional login, selection, isolation, statuses.

Run:
    .venv\\Scripts\\python.exe tests\\test_subtitle_source.py
Writes reports/evidence/v1.2_subtitle_unit.json and exits non-zero on failure.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import types
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bili_vision import on_demand as od  # noqa: E402
from bili_vision import subtitles as sub  # noqa: E402

OUT = ROOT / "reports" / "evidence" / "v1.2_subtitle_unit.json"
RESULTS: dict[str, dict] = {}
FAILURES: list[str] = []


def check(name: str, condition: bool, detail) -> None:
    RESULTS[name] = {"pass": bool(condition), "detail": detail}
    if not condition:
        FAILURES.append(name)
    print(f"[{'PASS' if condition else 'FAIL'}] {name}: {json.dumps(detail, ensure_ascii=False)[:300]}")


KEY = "BV1K412z3EYv"
URL = "https://www.bilibili.com/video/BV1K412z3EYv/"


# ---------------------------------------------------------------- credentials
def test_credentials() -> None:
    with tempfile.TemporaryDirectory(prefix="v12cred-") as tmp:
        path = Path(tmp) / "cookie.txt"
        with mock.patch.dict(os.environ, {}, clear=False):
            for key in (sub.COOKIE_ENV, sub.COOKIE_FILE_ENV):
                os.environ.pop(key, None)
            os.environ[sub.COOKIE_FILE_ENV] = str(path)
            check("credential.missing", sub.load_cookie() is None and
                  sub.cookie_status()["configured"] is False,
                  {"status": sub.cookie_status()})

            path.write_text("SESSDATA=secret-value; bili_jct=abc\n", encoding="utf-8")
            value = sub.load_cookie()
            status = sub.cookie_status()
            check("credential.file", value == "SESSDATA=secret-value; bili_jct=abc"
                  and status["configured"] and status["source"] == "file"
                  and "secret-value" not in json.dumps(status),
                  {"loaded": bool(value), "source": status["source"]})

            os.environ[sub.COOKIE_ENV] = "SESSDATA=env-secret"
            check("credential.env_wins", sub.load_cookie() == "SESSDATA=env-secret"
                  and sub.cookie_status()["source"] == "env",
                  {"source": sub.cookie_status()["source"]})

            path.write_text(json.dumps({"cookie": "SESSDATA=json-secret; x=1"}), encoding="utf-8")
            os.environ.pop(sub.COOKIE_ENV, None)
            check("credential.json_format",
                  sub.load_cookie() == "SESSDATA=json-secret; x=1", {"ok": True})
            for key in (sub.COOKIE_ENV, sub.COOKIE_FILE_ENV):
                os.environ.pop(key, None)


def test_wbi_signing() -> None:
    img = "7cd084941338484aae1ad9425b84077c"
    sub_key = "4932caff0ff746eab6f01bf08b70ac45"
    mixin = sub._wbi_mixin_key(img, sub_key)
    check("wbi.mixin_key_known_vector",
          mixin == "ea1db124af3c7062474693fa704f4ff8",
          {"mixin": mixin})
    with mock.patch.object(sub, "_wbi_keys", return_value=(img, sub_key)), \
            mock.patch.object(sub.time, "time", return_value=1700000000):
        query = sub.sign_wbi({"bvid": "BV1K412z3EYv", "cid": 43967644416})
    check("wbi.signed_query",
          bool(query) and "w_rid=" in query and "wts=1700000000" in query
          and query.startswith("bvid=BV1K412z3EYv"),
          {"query": query})


# ------------------------------------------------------------------ selection
def test_track_selection() -> None:
    raw = [
        {"id_str": "1", "lan": "ai-en", "lan_doc": "English", "subtitle_url": "//a",
         "type": 1, "ai_type": 1},
        {"id_str": "2", "lan": "ai-zh", "lan_doc": "中文", "subtitle_url": "//b",
         "type": 1, "ai_type": 0},
        {"id_str": "3", "lan": "zh-CN", "lan_doc": "中文（简体）", "subtitle_url": "//c",
         "type": 0},
        {"id_str": "4", "lan": "en", "lan_doc": "English", "subtitle_url": "//d",
         "type": 0},
    ]
    tracks = sub._normalise_tracks(raw)
    chosen = sub.select_track(tracks)
    check("selection.manual_chinese_first",
          chosen["id_str"] == "3"
          and chosen["_generation_type"] == "manual"
          and chosen["_subtitle_type"] == 0,
          {"chosen": sub._track_public(chosen)})

    without_manual_zh = sub._normalise_tracks([raw[0], raw[1], raw[3]])
    chosen = sub.select_track(without_manual_zh)
    check("selection.ai_chinese_second",
          chosen["id_str"] == "2" and chosen["_generation_type"] == "ai_transcription",
          {"chosen": sub._track_public(chosen)})

    ai_only = sub._normalise_tracks([raw[0], {"id_str": "5", "lan": "ai-ja",
                                              "lan_doc": "日本語", "subtitle_url": "//e",
                                              "type": 1, "ai_type": 1}])
    check("selection.other_language", sub.select_track(ai_only)["id_str"] == "1",
          {"chosen": sub._track_public(sub.select_track(ai_only))})

    no_url = sub._normalise_tracks([{k: v for k, v in raw[1].items() if k != "subtitle_url"}])
    check("selection.no_url_filtered", no_url == [] and sub.select_track(no_url) is None,
          {"tracks": no_url})

    translations = {t["id_str"]: t["_generation_type"] for t in tracks}
    check("selection.generation_types",
          translations["2"] == "ai_transcription" and translations["1"] == "ai_translation"
          and translations["3"] == "manual",
          translations)


# ---------------------------------------------------------------- HTTP shapes
class FakeResponse:
    def __init__(self, payload: bytes, status: int = 200, headers: dict | None = None):
        self._payload = payload
        self.status = status
        self.headers = headers or {"Content-Type": "application/json"}

    def read(self) -> bytes:
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_body_request_has_no_credentials() -> None:
    captured: list = []

    def fake_urlopen(request, timeout=None, context=None):
        captured.append({
            "url": request.full_url,
            "headers": {k.lower(): v for k, v in request.header_items()},
        })
        return FakeResponse(json.dumps({"body": [
            {"from": 0.0, "to": 1.0, "content": "hi"},
            {"from": 1.0, "to": 2.0, "content": "there"},
        ]}).encode())

    with mock.patch.object(sub.urllib.request, "urlopen", side_effect=fake_urlopen):
        segments = sub._segments_from_body(
            sub._http_json_anonymous("https://aisubtitle.hdslb.com/body.json")
        )
    headers = captured[0]["headers"]
    check("body.no_cookie_header",
          "cookie" not in headers and "referer" in headers
          and len(segments) == 2,
          {"headers": sorted(headers), "segments": len(segments)})


def test_player_request_headers() -> None:
    captured: list = []

    def fake_urlopen(request, timeout=None, context=None):
        captured.append({
            "url": request.full_url,
            "headers": {k.lower(): v for k, v in request.header_items()},
        })
        return FakeResponse(json.dumps({"code": 0, "data": {}}).encode())

    with mock.patch.object(sub.urllib.request, "urlopen", side_effect=fake_urlopen), \
            mock.patch.object(sub, "sign_wbi", return_value=None):
        sub._player_payload("BV1K412z3EYv", 43967644416, "SESSDATA=secret123")
    headers = captured[0]["headers"]
    check("player.cookie_header_present",
          headers.get("cookie") == "SESSDATA=secret123", {"headers": sorted(headers)})

    captured.clear()
    with mock.patch.object(sub.urllib.request, "urlopen", side_effect=fake_urlopen), \
            mock.patch.object(sub, "sign_wbi", return_value=None):
        sub._player_payload("BV1K412z3EYv", 43967644416, None)
    check("player.no_cookie_when_anonymous",
          "cookie" not in captured[0]["headers"], {"headers": sorted(captured[0]["headers"])})


# --------------------------------------------------------------- status logic
def _view_payload() -> dict:
    return {"code": 0, "data": {"duration": 924, "pages": [{"cid": 43967644416}]}}


def _player_payload(tracks) -> dict:
    return {"code": 0, "data": {"subtitle": {"need_login_subtitle": False,
                                             "subtitles": tracks}}}


def test_status_handling() -> None:
    secret = "SESSDATA=never-leak-me"
    seen: list = []
    missing_cookie_file = mock.patch.object(
        sub, "_cookie_file_path",
        return_value=Path(tempfile.gettempdir()) / "v12-no-such-cookie.txt")

    def http_json(url, *, cookie=None, referer=sub.REFERER, timeout=20.0):
        seen.append({"url": url, "cookie": cookie})
        if "web-interface/view" in url:
            return _view_payload()
        if "web-interface/nav" in url:
            return {"code": 0, "data": {"isLogin": False}}
        if "player/wbi/v2" in url:
            return _player_payload([])
        raise AssertionError(f"unexpected url {url}")

    with mock.patch.object(sub, "_http_json", side_effect=http_json), \
            mock.patch.object(sub, "sign_wbi", return_value=None), \
            mock.patch.dict(os.environ, clear=False), missing_cookie_file:
        os.environ.pop(sub.COOKIE_ENV, None)
        os.environ.pop(sub.COOKIE_FILE_ENV, None)
        detail = sub.fetch_subtitles_detailed(URL)
    check("status.anonymous_login_required",
          detail["status"] == "login_required"
          and secret not in json.dumps(detail),
          {"status": detail["status"]})
    view_calls = [item for item in seen if "web-interface/view" in item["url"]]
    check("status.view_has_no_cookie", all(item["cookie"] is None for item in view_calls),
          {"calls": len(view_calls)})

    with mock.patch.object(sub, "_http_json", side_effect=http_json), \
            mock.patch.object(sub, "sign_wbi", return_value=None), \
            mock.patch.dict(os.environ, {sub.COOKIE_ENV: secret}, clear=False):
        detail = sub.fetch_subtitles_detailed(URL)
    check("status.expired_login",
          detail["status"] == "login_expired" and secret not in json.dumps(detail),
          {"status": detail["status"]})

    def nav_logged_in(url, *, cookie=None, referer=sub.REFERER, timeout=20.0):
        if "web-interface/view" in url:
            return _view_payload()
        if "web-interface/nav" in url:
            return {"code": 0, "data": {"isLogin": True}}
        return _player_payload([])

    with mock.patch.object(sub, "_http_json", side_effect=nav_logged_in), \
            mock.patch.object(sub, "sign_wbi", return_value=None), \
            mock.patch.dict(os.environ, {sub.COOKIE_ENV: secret}, clear=False):
        detail = sub.fetch_subtitles_detailed(URL)
    check("status.logged_in_no_tracks", detail["status"] == "none", {"detail": detail})

    def restricted(url, *, cookie=None, referer=sub.REFERER, timeout=20.0):
        if "web-interface/view" in url:
            return _view_payload()
        return {"code": -403, "message": "forbidden"}

    with mock.patch.object(sub, "_http_json", side_effect=restricted), \
            mock.patch.object(sub, "sign_wbi", return_value=None), \
            mock.patch.dict(os.environ, clear=False), missing_cookie_file:
        os.environ.pop(sub.COOKIE_ENV, None)
        os.environ.pop(sub.COOKIE_FILE_ENV, None)
        detail = sub.fetch_subtitles_detailed(URL)
    check("status.access_denied", detail["status"] == "access_denied", {"detail": detail})


def test_body_access_denied_no_bypass() -> None:
    track = {"id_str": "9", "lan": "ai-en", "lan_doc": "English",
             "subtitle_url": "//aisubtitle.hdslb.com/x?auth=1", "type": 1, "ai_type": 1}

    def http_json(url, *, cookie=None, referer=sub.REFERER, timeout=20.0):
        if "web-interface/view" in url:
            return _view_payload()
        if "player/wbi/v2" in url:
            return _player_payload([track])
        raise AssertionError(url)

    calls = {"n": 0}

    def body_denied(url, *, referer=sub.REFERER, timeout=30.0):
        calls["n"] += 1
        raise sub.SubtitleAccessDenied("body refused")

    with mock.patch.object(sub, "_http_json", side_effect=http_json), \
            mock.patch.object(sub, "_http_json_anonymous", side_effect=body_denied), \
            mock.patch.object(sub, "sign_wbi", return_value=None), \
            mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop(sub.COOKIE_ENV, None)
        detail = sub.fetch_subtitles_detailed(URL)
    check("status.body_access_denied",
          detail["status"] == "access_denied" and calls["n"] == 2,
          {"detail": detail, "body_fetches": calls["n"]})


def _make_detail(status: str, **extra) -> dict:
    base = {"video_id": KEY, "bvid": KEY, "status": status}
    base.update(extra)
    return base


def _subtitle_only_env(state: dict, cached: bool = False):
    """Patches that make any video/audio/ASR access fail loudly."""

    def forbidden(*args, **kwargs):
        raise AssertionError("subtitle_only must not touch video/audio/ASR")

    class ForbiddenRegistry:
        def snapshot(self):
            raise AssertionError("subtitle_only must not touch the ASR registry")

    return [
        mock.patch.object(od, "resolve_url", return_value=URL),
        mock.patch.object(od, "video_key", return_value=KEY),
        mock.patch.object(od, "get_info", return_value={"duration_seconds": 924.0}),
        mock.patch.object(od, "_subtitle_state", return_value=(state, cached)),
        mock.patch.object(od, "ensure_video", side_effect=forbidden),
        mock.patch.object(od, "extract_pcm_wav", side_effect=forbidden),
        mock.patch.object(od, "_extract_gap", side_effect=forbidden),
        mock.patch.object(od, "MODELS", ForbiddenRegistry()),
        mock.patch.object(od, "TRANSCRIPT_DIR", Path(tempfile.gettempdir()) / "v12-nope"),
        mock.patch.object(od, "TMP_DIR", Path(tempfile.gettempdir()) / "v12-nope"),
    ]


def test_subtitle_only_mode() -> None:
    ok_state = {
        "schema": od.SUBTITLE_SCHEMA, "kind": "subtitle", "video_id": KEY,
        "status": "ok", "language": "en", "language_doc": "English",
        "generation_type": "ai_translation", "subtitle_type": 1, "ai_type": 1,
        "track_id": "2162972637221945088", "track_count": 1,
        "source": "bilibili_subtitle", "segments": [
            {"start": 0.0, "end": 40.0, "text": "hello"},
            {"start": 40.0, "end": 100.0, "text": "world"},
        ], "covered_end": 100.0, "fetched_at": time.time(), "failures": 0,
    }
    with tempfile.TemporaryDirectory(prefix="v12sub-") as tmp:
        with mock.patch.object(od, "LOG_PATH", Path(tmp) / "transcript.jsonl"):
            patchers = _subtitle_only_env(ok_state)
            for patcher in patchers:
                patcher.start()
            try:
                result = od.get_transcript(URL, 0.0, 100.0, subtitle_only=True)
            finally:
                for patcher in reversed(patchers):
                    patcher.stop()
    check("subtitle_only.complete",
          result["status"] == "complete" and result["complete"] is True
          and result["source"] == "bilibili_subtitle"
          and result["subtitle_only"] is True and result["model"] is None
          and result["engines"] == {"bilibili_subtitle": 1}
          and result["timings"]["asr_audio_seconds"] == 0.0
          and result["timings"]["asr_seconds"] == 0.0
          and result["timings"]["model_init_seconds"] == 0.0
          and result["subtitle"]["generation_type"] == "ai_translation"
          and result["subtitle"]["language"] == "en"
          and [seg["text"] for seg in result["segments"]] == ["hello", "world"],
          {"status": result["status"], "subtitle": result["subtitle"]})

    partial_state = dict(ok_state, segments=[
        {"start": 0.0, "end": 40.0, "text": "hello"},
    ], covered_end=40.0)
    with tempfile.TemporaryDirectory(prefix="v12sub-") as tmp:
        with mock.patch.object(od, "LOG_PATH", Path(tmp) / "transcript.jsonl"):
            patchers = _subtitle_only_env(partial_state)
            for patcher in patchers:
                patcher.start()
            try:
                result = od.get_transcript(URL, 0.0, 100.0, subtitle_only=True)
            finally:
                for patcher in reversed(patchers):
                    patcher.stop()
    missing = result.get("missing_ranges") or []
    check("subtitle_only.partial_no_asr",
          result["status"] == "partial"
          and len(missing) == 1
          and 40.0 <= missing[0][0] <= 40.75 and missing[0][1] == 100.0
          and result["next_start"] == missing[0][0]
          and result["engines"] == {"bilibili_subtitle": 1}
          and result["timings"]["asr_audio_seconds"] == 0.0,
          {"status": result["status"], "missing": result["missing_ranges"]})

    expectations = [
        ("none", "SubtitleUnavailable", "no subtitle track"),
        ("login_required", "SubtitleLoginRequired", "configure a local"),
        ("login_expired", "SubtitleLoginExpired", "expired or invalid"),
        ("access_denied", "SubtitleAccessDenied", "refused subtitle access"),
    ]
    for state_status, error_class, message_hint in expectations:
        state = {"schema": od.SUBTITLE_SCHEMA, "kind": "subtitle", "video_id": KEY,
                 "status": state_status, "segments": [], "language": None,
                 "fetched_at": time.time(), "failures": 1,
                 "reason": state_status, "error_class": error_class}
        with tempfile.TemporaryDirectory(prefix="v12sub-") as tmp:
            with mock.patch.object(od, "LOG_PATH", Path(tmp) / "transcript.jsonl"):
                patchers = _subtitle_only_env(state)
                for patcher in patchers:
                    patcher.start()
                try:
                    result = od.get_transcript(URL, 0.0, 60.0, subtitle_only=True)
                finally:
                    for patcher in reversed(patchers):
                        patcher.stop()
        check(f"subtitle_only.{state_status}",
              result["status"] == "error" and result["error_class"] == error_class
              and message_hint in (result.get("error") or "")
              and result["model"] is None and result["subtitle_only"] is True
              and result["timings"]["asr_audio_seconds"] == 0.0,
              {"status": result["status"], "error_class": result["error_class"]})


def test_subtitle_cache_metadata() -> None:
    with tempfile.TemporaryDirectory(prefix="v12cache-") as tmp:
        base = Path(tmp) / "transcript"
        base.mkdir(parents=True)
        key = KEY
        with mock.patch.object(od, "TRANSCRIPT_DIR", base):
            path = od._subtitle_path(key)
            # v1.1 schema 5 cache must be ignored by the V1.2 reader.
            path.write_text(json.dumps({
                "schema": 5, "kind": "subtitle", "video_id": key, "status": "ok",
                "segments": [{"start": 0.0, "end": 5.0, "text": "old"}],
                "language": "zh", "fetched_at": time.time(),
            }), encoding="utf-8")
            cached, fresh = od._load_subtitle_state(key)
            check("cache.v5_ignored", cached is None and fresh is False, {"cached": cached})

            path.write_text(json.dumps({
                "schema": od.SUBTITLE_SCHEMA, "kind": "subtitle", "video_id": key,
                "status": "ok", "segments": [{"start": 0.0, "end": 5.0, "text": "new"}],
                "language": "ai-en", "language_doc": "English",
                "generation_type": "ai_translation", "subtitle_type": 1, "ai_type": 1,
                "track_id": "42", "track_count": 1, "source": "bilibili_subtitle",
                "covered_end": 5.0, "fetched_at": time.time(), "failures": 0,
            }), encoding="utf-8")
            cached, fresh = od._load_subtitle_state(key)
            info = od._subtitle_info(cached or {}, fresh)
            check("cache.v6_metadata_roundtrip",
                  cached is not None and fresh is True
                  and info["generation_type"] == "ai_translation"
                  and info["language_doc"] == "English"
                  and info["track_id"] == "42",
                  {"info": info})


def test_login_required_cache_invalidated_by_credentials() -> None:
    def negative_cache(path: Path, key: str) -> None:
        path.write_text(json.dumps({
            "schema": od.SUBTITLE_SCHEMA, "kind": "subtitle", "video_id": key,
            "status": "login_required", "reason": "anonymous_hides_tracks",
            "segments": [], "language": None, "covered_end": 0.0,
            "fetched_at": time.time(), "failures": 1,
        }), encoding="utf-8")

    ok_detail = {
        "status": "ok", "segments": [{"start": 0.0, "end": 5.0, "text": "新字幕"}],
        "language": "ai-en", "language_doc": "English",
        "generation_type": "ai_translation", "subtitle_type": 1, "ai_type": 1,
        "track_id": "1", "track_count": 1, "source": "bilibili_subtitle",
    }
    with tempfile.TemporaryDirectory(prefix="v12cache2-") as tmp:
        base = Path(tmp) / "transcript"
        base.mkdir(parents=True)
        with mock.patch.object(od, "TRANSCRIPT_DIR", base):
            path = od._subtitle_path(KEY)
            negative_cache(path, KEY)
            with mock.patch.object(od, "fetch_subtitles", return_value=ok_detail) as fetch_mock, \
                    mock.patch.object(od, "subtitle_cookie_status",
                                      return_value={"configured": True}):
                state, _ = od._subtitle_state(URL, KEY)
            check("cache.login_required_refetched_with_credentials",
                  state.get("status") == "ok" and fetch_mock.call_count == 1,
                  {"status": state.get("status"), "fetches": fetch_mock.call_count})

            negative_cache(path, KEY)
            with mock.patch.object(od, "fetch_subtitles", return_value=ok_detail) as fetch_mock, \
                    mock.patch.object(od, "subtitle_cookie_status",
                                      return_value={"configured": False}):
                state, _ = od._subtitle_state(URL, KEY)
            check("cache.login_required_kept_without_credentials",
                  state.get("status") == "login_required" and fetch_mock.call_count == 0,
                  {"status": state.get("status"), "fetches": fetch_mock.call_count})


def main() -> int:
    test_credentials()
    test_wbi_signing()
    test_track_selection()
    test_body_request_has_no_credentials()
    test_player_request_headers()
    test_status_handling()
    test_body_access_denied_no_bypass()
    test_subtitle_only_mode()
    test_subtitle_cache_metadata()
    test_login_required_cache_invalidated_by_credentials()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"checks": RESULTS, "verdict": "PASS" if not FAILURES else "FAIL",
                               "failures": FAILURES}, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    print(f"verdict: {'PASS' if not FAILURES else 'FAIL'} failures={FAILURES} -> {OUT}")
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())

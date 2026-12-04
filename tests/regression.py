"""V1.0 RC regression: auth, seven tools, long/short audio, limits and URL policy.

    python tests/regression.py [--url http://127.0.0.1:8765/mcp]

Reads the access token from BILIVISION_ACCESS_TOKEN or secrets/access_token.txt.
Writes reports/evidence/rc_regression.json and exits non-zero on failure.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse
import asyncio
import base64
import io
import json
import time
import urllib.error
import urllib.request

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_TOOLS = {
    "ping", "visual_probe", "get_video_info", "get_frames",
    "audio_probe", "get_audio", "get_transcript",
}


def token() -> str:
    import os

    value = os.environ.get("BILIVISION_ACCESS_TOKEN", "").strip()
    if not value:
        path = ROOT / "secrets" / "access_token.txt"
        if path.exists():
            value = path.read_text(encoding="ascii").strip()
    return value


def _headers(value: str) -> dict:
    return {"Authorization": f"Bearer {value}"} if value else {}


def check_http(url: str, value: str) -> dict:
    base = url.rsplit("/mcp", 1)[0]
    payload = json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    ).encode()
    result = {}
    for label, headers in (("no_token", {}), ("bearer", _headers(value)), ("x_api_key", {"X-API-Key": value})):
        request = urllib.request.Request(
            url, data=payload,
            headers={"Content-Type": "application/json",
                     "Accept": "application/json, text/event-stream", **headers},
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                result[label] = response.status
        except urllib.error.HTTPError as exc:
            result[label] = exc.code
    result["healthz"] = urllib.request.urlopen(f"{base}/healthz", timeout=5).status
    return result


async def run(url: str, value: str) -> dict:
    checks: dict[str, bool] = {}
    details: dict = {}
    headers = _headers(value)
    async with streamablehttp_client(url, headers=headers) as (read_stream, write_stream, _):
        async with ClientSession(read_stream, write_stream) as session:
            init = await session.initialize()
            details["protocol"] = init.protocolVersion
            tools = await session.list_tools()
            names = sorted(tool.name for tool in tools.tools)
            details["tools"] = names
            checks["tools.seven"] = set(names) == EXPECTED_TOOLS

            ping = await session.call_tool("ping", {})
            checks["ping.text"] = (
                len(ping.content) == 1 and ping.content[0].text == "BILIVISION_PROBE_OK"
            )

            visual = await session.call_tool("visual_probe", {})
            images = [b for b in visual.content if b.type == "image"]
            if images:
                raw = base64.b64decode(images[0].data)
                img = Image.open(io.BytesIO(raw)); img.load()
                checks["visual.image"] = images[0].mimeType == "image/png" and img.size == (660, 240)
            else:
                checks["visual.image"] = False

            info = json.loads((await session.call_tool("get_video_info", {})).content[0].text)
            details["video"] = {k: info.get(k) for k in ("video_id", "duration_seconds", "cached_video")}
            checks["video.info"] = float(info.get("duration_seconds") or 0) > 0

            frames = await session.call_tool("get_frames", {"count": 6, "grid": True})
            frame_images = [b for b in frames.content if b.type == "image"]
            if frame_images:
                img = Image.open(io.BytesIO(base64.b64decode(frame_images[0].data))); img.load()
                checks["frames.grid"] = len(frame_images) == 1 and img.size == (960, 1138)
                details["grid_size"] = list(img.size)
            else:
                checks["frames.grid"] = False

            audio = await session.call_tool("get_audio", {"start": 5, "end": 10})
            audio_blocks = [b for b in audio.content if b.type == "audio"]
            checks["audio.block"] = len(audio_blocks) == 1 and audio_blocks[0].mimeType == "audio/mpeg"

            short = json.loads(
                (await session.call_tool("get_transcript", {"start": 0, "end": 20})).content[0].text
            )
            checks["transcript.short"] = len(short["segments"]) > 0 and short["source"] == "sensevoice_small"
            details["short_segments"] = len(short["segments"])

            long = json.loads(
                (await session.call_tool(
                    "get_transcript",
                    {"video_url": "https://www.bilibili.com/video/BV1JmBEBmE9N/", "start": 100, "end": 140},
                )).content[0].text
            )
            checks["transcript.long"] = len(long["segments"]) > 0
            details["long_segments"] = len(long["segments"])

    return {"checks": checks, "details": details}


def policy_checks() -> dict:
    from bili_vision import limits
    from bili_vision.video_source import _check_duration, validate_url

    results = {}
    try:
        validate_url("http://www.bilibili.com/video/BV1MUtP6PEnd")
        results["url.reject_http"] = False
    except ValueError:
        results["url.reject_http"] = True
    try:
        validate_url("https://example.com/video/BV1MUtP6PEnd")
        results["url.reject_foreign_host"] = False
    except ValueError:
        results["url.reject_foreign_host"] = True
    try:
        validate_url("https://www.bilibili.com/video/BV1MUtP6PEnd")
        results["url.accept_bilibili"] = True
    except ValueError:
        results["url.accept_bilibili"] = False

    try:
        _check_duration(999999)
        results["duration.reject_long"] = False
    except ValueError:
        results["duration.reject_long"] = True

    from unittest import mock

    from bili_vision import video_source

    options = video_source._ydl_options(download=True)
    results["download.max_filesize"] = options.get("max_filesize") == limits.MAX_VIDEO_BYTES

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def geturl(self):
            return "https://evil.example/redirected"

    with mock.patch("bili_vision.video_source.urllib.request.urlopen", return_value=FakeResponse()):
        try:
            video_source.resolve_url("https://b23.tv/abcdefg")
            results["download.reject_redirect"] = False
        except ValueError:
            results["download.reject_redirect"] = True

    original_calls = limits.MAX_CALLS_PER_MINUTE
    try:
        limits.MAX_CALLS_PER_MINUTE = 2
        limiter = limits.RateLimiter()
        limiter.check_call("a"); limiter.check_call("b")
        try:
            limiter.check_call("c")
            results["rate.call_limit"] = False
        except RuntimeError:
            results["rate.call_limit"] = True
    finally:
        limits.MAX_CALLS_PER_MINUTE = original_calls

    original_downloads = limits.MAX_DOWNLOADS_PER_10_MINUTES
    try:
        limits.MAX_DOWNLOADS_PER_10_MINUTES = 1
        limiter = limits.RateLimiter()
        limiter.check_download()
        try:
            limiter.check_download()
            results["rate.download_limit"] = False
        except RuntimeError:
            results["rate.download_limit"] = True
    finally:
        limits.MAX_DOWNLOADS_PER_10_MINUTES = original_downloads
    return results


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8765/mcp")
    args = parser.parse_args()

    value = token()
    started = time.perf_counter()
    http_checks = check_http(args.url, value)
    mcp = asyncio.run(run(args.url, value))
    checks = {
        **{f"http.{k}": v for k, v in http_checks.items() if k != "healthz"},
        "http.healthz": http_checks["healthz"] == 200,
        **mcp["checks"],
        **policy_checks(),
    }
    checks["auth.unauth_401"] = http_checks["no_token"] == 401
    checks["auth.bearer_200"] = http_checks["bearer"] == 200
    checks["auth.x_api_key_200"] = http_checks["x_api_key"] == 200

    report = {
        "version": "1.0.0rc1",
        "url": args.url,
        "elapsed_seconds": round(time.perf_counter() - started, 2),
        "verdict": "PASS" if all(checks.values()) else "FAIL",
        "checks": checks,
        "details": mcp["details"],
    }
    out = ROOT / "reports" / "evidence" / "rc_regression.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps({"verdict": report["verdict"], "checks": checks}, indent=2))
    print(f"report: {out}")
    failures = [name for name, ok in checks.items() if not ok]
    if failures:
        print("FAILED:", ", ".join(failures))
    return 0 if report["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())

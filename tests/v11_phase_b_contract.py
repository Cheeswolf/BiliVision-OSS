"""V1.1 Phase B contract regression: existing MCP/auth/tools still behave.

Starts an isolated dev server on :8766 with a static token and checks the v1.0
contract that must not regress:

  * /healthz, 401 without token, 200 with Bearer and X-API-Key;
  * seven tools listed;
  * ping, visual_probe image, get_video_info, get_frames grid, get_audio block;
  * get_transcript keeps the old fields and adds the V1.1 completeness fields;
  * URL/duration policy checks from tests/regression.py.

The production :8765 service is not touched. Media for the default short video
is expected to be cached already by the real-run test.

    .venv\\Scripts\\python.exe tests\\v11_phase_b_contract.py
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import io
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

PORT = 8766
TOKEN = "phaseb-contract-token"
MCP_URL = f"http://127.0.0.1:{PORT}/mcp"
EVIDENCE = ROOT / "reports" / "evidence" / "v1.1_phase_b_contract.json"
RESULTS: dict = {}
FAILURES: list[str] = []


def check(name: str, condition: bool, detail) -> None:
    RESULTS[name] = {"pass": bool(condition), "detail": detail}
    if not condition:
        FAILURES.append(name)
    print(f"[{'PASS' if condition else 'FAIL'}] {name}: {json.dumps(detail, ensure_ascii=False)[:400]}")


def start_server() -> subprocess.Popen:
    env = os.environ.copy()
    env.update({
        "BILIVISION_HOST": "127.0.0.1",
        "BILIVISION_PORT": str(PORT),
        "BILIVISION_PUBLIC_URL": f"http://127.0.0.1:{PORT}",
        "BILIVISION_ALLOWED_HOSTS": "",
        "BILIVISION_ACCESS_TOKEN": TOKEN,
        "BILIVISION_MAX_VIDEO_SECONDS": "14400",
        "BILIVISION_MAX_VIDEO_BYTES": str(2 * 1024 ** 3),
        "BILIVISION_CACHE_LIMIT_BYTES": str(8 * 1024 ** 3),
    })
    env.pop("BILIVISION_OAUTH_PASSWORD", None)
    (ROOT / "logs").mkdir(parents=True, exist_ok=True)
    process = subprocess.Popen(
        [sys.executable, "-m", "bili_vision.server"],
        cwd=str(ROOT), env=env,
        stdout=open(ROOT / "logs" / "v11_phase_b_contract.out.log", "wb"),
        stderr=open(ROOT / "logs" / "v11_phase_b_contract.err.log", "wb"),
    )
    deadline = time.time() + 60
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/healthz", timeout=2) as response:
                if response.status == 200:
                    return process
        except Exception:  # noqa: BLE001
            time.sleep(1)
    raise RuntimeError("contract server did not become healthy")


def http_status(method: str, url: str, headers: dict, body: bytes | None = None) -> int:
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code


async def mcp_checks() -> dict:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    body = json.dumps(payload).encode()
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    check("http.healthz", http_status("GET", f"http://127.0.0.1:{PORT}/healthz", {}) == 200, "GET /healthz")
    check("auth.no_token_401", http_status("POST", MCP_URL, headers, body) == 401, "no Authorization")
    check("auth.bearer_200",
          http_status("POST", MCP_URL, {**headers, "Authorization": f"Bearer {TOKEN}"}, body) == 200,
          "Authorization: Bearer")
    check("auth.x_api_key_200", http_status("POST", MCP_URL, {**headers, "X-API-Key": TOKEN}, body) == 200,
          "X-API-Key")

    async with streamablehttp_client(
        MCP_URL, headers={"Authorization": f"Bearer {TOKEN}"}, timeout=30, sse_read_timeout=600
    ) as (read_stream, write_stream, _):
        async with ClientSession(read_stream, write_stream, read_timeout_seconds=None) as session:
            await session.initialize()
            tools = await session.list_tools()
            names = sorted(tool.name for tool in tools.tools)
            check("tools.seven", len(names) == 7, names)

            ping = await session.call_tool("ping", {})
            check("tool.ping", ping.content and ping.content[0].text == "BILIVISION_PROBE_OK",
                  ping.content[0].text if ping.content else None)

            visual = await session.call_tool("visual_probe", {})
            images = [block for block in visual.content if block.type == "image"]
            from PIL import Image
            image = Image.open(io.BytesIO(base64.b64decode(images[0].data))) if images else None
            check("tool.visual_probe", bool(image) and image.size == (660, 240),
                  list(image.size) if image else None)

            info = json.loads((await session.call_tool("get_video_info", {})).content[0].text)
            check("tool.get_video_info", float(info.get("duration_seconds") or 0) > 0,
                  {"duration": info.get("duration_seconds"), "limits": info.get("limits")})

            frames = await session.call_tool("get_frames", {"count": 4, "grid": True})
            frame_images = [block for block in frames.content if block.type == "image"]
            grid = Image.open(io.BytesIO(base64.b64decode(frame_images[0].data))) if frame_images else None
            check("tool.get_frames", bool(grid) and grid.size[0] > 0,
                  list(grid.size) if grid else None)

            audio = await session.call_tool("get_audio", {"start": 1, "end": 5})
            audio_blocks = [block for block in audio.content if block.type == "audio"]
            check("tool.get_audio", len(audio_blocks) == 1 and audio_blocks[0].mimeType == "audio/mpeg",
                  audio_blocks[0].mimeType if audio_blocks else None)

            started = time.perf_counter()
            transcript = json.loads((await session.call_tool(
                "get_transcript", {"start": 0, "end": 20})).content[0].text)
            required_old = {"video_id", "source", "language", "start", "end", "segments", "full_text"}
            required_new = {"complete", "status", "covered_ranges", "missing_ranges", "next_start",
                            "cache_hit", "effective_start", "effective_end", "timings"}
            check("tool.get_transcript", bool(transcript.get("segments"))
                  and required_old.issubset(transcript) and required_new.issubset(transcript)
                  and transcript.get("complete") is True,
                  {"source": transcript.get("source"), "segments": len(transcript.get("segments") or []),
                   "status": transcript.get("status"),
                   "asr_audio_seconds": (transcript.get("timings") or {}).get("asr_audio_seconds"),
                   "seconds": round(time.perf_counter() - started, 2)})
    return RESULTS


def policy_checks() -> None:
    import regression  # noqa: WPS433 - tests/regression.py

    results = regression.policy_checks()
    check("policy.all", all(results.values()), results)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(EVIDENCE))
    args = parser.parse_args()
    process = start_server()
    try:
        asyncio.run(mcp_checks())
        policy_checks()
    finally:
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                       capture_output=True, text=True)
        time.sleep(1)
    evidence = {
        "schema": 1,
        "phase": "V1.1-B-contract",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "server": {"host": "127.0.0.1", "port": PORT, "production_touched": False},
        "results": RESULTS,
        "failures": FAILURES,
        "verdict": "PASS" if not FAILURES else "FAIL",
    }
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"verdict: {evidence['verdict']} failures={FAILURES} -> {out_path}")
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    sys.exit(main())

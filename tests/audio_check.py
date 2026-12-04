"""Verify audio_probe / get_audio / get_transcript through MCP."""
from __future__ import annotations

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse
import asyncio
import base64
import io
import json
import shutil
import subprocess
import wave
from pathlib import Path

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

EXPECTED_TOOLS = {
    "ping", "visual_probe", "get_video_info", "get_frames",
    "audio_probe", "get_audio", "get_transcript",
}
FFPROBE = shutil.which("ffprobe") or "ffprobe"



def _auth_headers() -> dict:
    import os
    token = os.environ.get("BILIVISION_ACCESS_TOKEN", "").strip()
    if not token:
        token_file = Path(__file__).resolve().parents[1] / "secrets" / "access_token.txt"
        if token_file.exists():
            token = token_file.read_text(encoding="ascii").strip()
    return {"Authorization": f"Bearer {token}"} if token else {}

def wav_duration(data: bytes) -> float:
    with wave.open(io.BytesIO(data), "rb") as handle:
        return handle.getnframes() / handle.getframerate()


def mp3_duration(path: Path) -> float:
    result = subprocess.run(
        [FFPROBE, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True, text=True, timeout=30,
    )
    return float(result.stdout.strip())


async def run(url: str, out_dir: Path) -> dict:
    checks: dict[str, bool] = {}
    details: dict = {}
    async with streamablehttp_client(url, headers=_auth_headers()) as (read_stream, write_stream, _):
        async with ClientSession(read_stream, write_stream) as session:
            init = await session.initialize()
            details["protocol_version"] = init.protocolVersion
            tools = await session.list_tools()
            names = sorted(tool.name for tool in tools.tools)
            details["tools"] = names
            checks["tools.expected_set"] = set(names) == EXPECTED_TOOLS

            out_dir.mkdir(parents=True, exist_ok=True)

            probe_result = await session.call_tool("audio_probe", {})
            audio_blocks = [block for block in probe_result.content if block.type == "audio"]
            checks["audio_probe.blocks"] = len(audio_blocks) == 1
            if audio_blocks:
                raw = base64.b64decode(audio_blocks[0].data, validate=True)
                (out_dir / "audio_probe.wav").write_bytes(raw)
                checks["audio_probe.mime_wav"] = audio_blocks[0].mimeType == "audio/wav"
                try:
                    duration = wav_duration(raw)
                    checks["audio_probe.wav_decodes"] = duration > 0.5
                    details["audio_probe"] = {"bytes": len(raw), "seconds": round(duration, 2)}
                except Exception as exc:  # noqa: BLE001
                    checks["audio_probe.wav_decodes"] = False
                    details["audio_probe_error"] = repr(exc)

            segment = await session.call_tool("get_audio", {"start": 5.0, "end": 10.0})
            segment_blocks = [block for block in segment.content if block.type == "audio"]
            checks["get_audio.blocks"] = len(segment_blocks) == 1
            if segment_blocks:
                raw = base64.b64decode(segment_blocks[0].data, validate=True)
                path = out_dir / "segment_5_10.mp3"
                path.write_bytes(raw)
                checks["get_audio.mime_mpeg"] = segment_blocks[0].mimeType == "audio/mpeg"
                try:
                    duration = mp3_duration(path)
                    checks["get_audio.mp3_decodes"] = 4.5 <= duration <= 5.6
                    details["get_audio"] = {"bytes": len(raw), "seconds": round(duration, 2)}
                except Exception as exc:  # noqa: BLE001
                    checks["get_audio.mp3_decodes"] = False
                    details["get_audio_error"] = repr(exc)

            transcript = await session.call_tool("get_transcript", {"start": 0.0, "end": 20.0})
            text = transcript.content[0].text if transcript.content else "{}"
            data = json.loads(text)
            segments = data.get("segments") or []
            details["transcript"] = {
                "source": data.get("source"),
                "language": data.get("language"),
                "segments": len(segments),
                "sample": segments[:2],
            }
            checks["transcript.segments"] = len(segments) >= 5
            checks["transcript.timestamps"] = all(
                isinstance(item.get("start"), (int, float))
                and isinstance(item.get("end"), (int, float))
                and item["end"] >= item["start"] >= 0
                for item in segments
            )
            checks["transcript.text"] = bool(data.get("full_text"))
            checks["transcript.source"] = data.get("source") in {"bilibili_subtitle", "faster_whisper", "sensevoice_small"}

    checks["all"] = all(checks.values())
    return {"checks": checks, "details": details, "verdict": "PASS" if checks["all"] else "FAIL"}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8765/mcp")
    parser.add_argument(
        "--out-dir", default=str(Path(__file__).resolve().parents[1] / "logs" / "task04" / "mcp")
    )
    parser.add_argument(
        "--out", default=str(Path(__file__).resolve().parent / "results" / "audio_check.json")
    )
    args = parser.parse_args()

    report = asyncio.run(run(args.url, Path(args.out_dir)))
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if report["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())

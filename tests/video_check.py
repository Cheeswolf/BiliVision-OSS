"""Verify get_video_info / get_frames through a real MCP client.

Works against the local probe or the public tunnel. Saves decoded images under
logs/task03/mcp/ for visual inspection and prints a JSON verdict.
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
from pathlib import Path

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from PIL import Image

EXPECTED_TOOLS = {"ping", "visual_probe", "get_video_info", "get_frames"}


def _auth_headers() -> dict:
    import os
    token = os.environ.get("BILIVISION_ACCESS_TOKEN", "").strip()
    if not token:
        token_file = Path(__file__).resolve().parents[1] / "secrets" / "access_token.txt"
        if token_file.exists():
            token = token_file.read_text(encoding="ascii").strip()
    return {"Authorization": f"Bearer {token}"} if token else {}

def decode_image(block) -> Image.Image:
    raw = base64.b64decode(block.data, validate=True)
    image = Image.open(io.BytesIO(raw))
    image.load()
    return image


def corner_is_label(image: Image.Image, origin: tuple[int, int] = (0, 0)) -> bool:
    x, y = origin
    r, g, b = image.getpixel((x + 2, y + 2))[:3]
    return r < 40 and g < 40 and b < 40


async def run(url: str, image_dir: Path) -> dict:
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

            info_result = await session.call_tool("get_video_info", {})
            info_text = info_result.content[0].text if info_result.content else ""
            info = json.loads(info_text)
            details["video_info"] = info
            checks["video_info.duration"] = float(info.get("duration_seconds") or 0) > 0
            checks["video_info.cached"] = bool(info.get("cached_video"))

            cases = [
                ("grid_3", {"timestamps": [2.0, 12.0, 24.0], "grid": True}, 1, (960, 569)),
                ("single_5s", {"timestamps": [5.0], "grid": False}, 1, (720, 1280)),
                ("multi_4", {"timestamps": [2.0, 10.0, 20.0, 30.0], "grid": False}, 4, (720, 1280)),
                ("auto_6", {"count": 6, "grid": True}, 1, (960, 1138)),
            ]
            for name, arguments, expected_blocks, expected_size in cases:
                image_dir.mkdir(parents=True, exist_ok=True)
                result = await session.call_tool("get_frames", arguments)
                images = [block for block in result.content if block.type == "image"]
                checks[f"{name}.blocks"] = len(images) == expected_blocks
                checks[f"{name}.mime_png"] = all(
                    block.mimeType == "image/png" for block in images
                )
                decoded = []
                for index, block in enumerate(images):
                    image = decode_image(block)
                    image.save(image_dir / f"{name}_{index}.png")
                    decoded.append(image)
                checks[f"{name}.size"] = bool(decoded) and all(
                    image.size == expected_size for image in decoded
                )
                checks[f"{name}.labelled"] = bool(decoded) and corner_is_label(decoded[0])
                details[name] = [image.size for image in decoded]

    checks["all"] = all(checks.values())
    return {"checks": checks, "details": details, "verdict": "PASS" if checks["all"] else "FAIL"}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8765/mcp")
    parser.add_argument(
        "--image-dir", default=str(Path(__file__).resolve().parents[1] / "logs" / "task03" / "mcp")
    )
    parser.add_argument(
        "--out", default=str(Path(__file__).resolve().parent / "results" / "video_check.json")
    )
    args = parser.parse_args()

    report = asyncio.run(run(args.url, Path(args.image_dir)))
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if report["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())

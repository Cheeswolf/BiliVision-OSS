"""Phase 0 MCP client verification for the BiliVision probe.

Connects to the local probe server with the official MCP Python SDK,
performs initialize / tools/list / ping / visual_probe, and checks that
visual_probe returns real PNG image content blocks (660x240) without any
textual answer channel.

This client never prints or stores the expected answer; it only records
protocol facts (content block types, MIME type, size, SHA-256, latency).
Generated images are written to a local-only directory for the separate
correlation check in verify_challenge_images.py.
"""
from __future__ import annotations

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse
import asyncio
import base64
import hashlib
import io
import json
import re
import sys
import time
from pathlib import Path

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from PIL import Image as PILImage

# Probe vocabulary: used only to prove that no colour/shape word leaks into
# any non-image part of the MCP response. Importing probe.py is safe because
# its server start is guarded by __main__.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from bili_vision.server import COLORS, SHAPES  # noqa: E402

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
EXPECTED_WIDTH = 660
EXPECTED_HEIGHT = 240
EXPECTED_TOOLS = {"ping", "visual_probe"}
ANSWER_WORDS = set(COLORS) | set(SHAPES)


class Checks:
    def __init__(self) -> None:
        self.items: list[dict] = []

    def add(self, name: str, ok: bool, detail: str = "") -> bool:
        self.items.append({"check": name, "pass": bool(ok), "detail": detail})
        return ok

    @property
    def failed(self) -> list[dict]:
        return [item for item in self.items if not item["pass"]]



def _auth_headers() -> dict:
    import os
    token = os.environ.get("BILIVISION_ACCESS_TOKEN", "").strip()
    if not token:
        token_file = Path(__file__).resolve().parents[1] / "secrets" / "access_token.txt"
        if token_file.exists():
            token = token_file.read_text(encoding="ascii").strip()
    return {"Authorization": f"Bearer {token}"} if token else {}

def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def answer_words_in(text: str) -> list[str]:
    words = set(re.findall(r"[a-z]+", text.lower()))
    return sorted(words & ANSWER_WORDS)


def inspect_image_block(block, checks: Checks, label: str) -> dict:
    """Validate one image content block and return protocol facts."""
    record = {"label": label}
    if not checks.add(f"{label}.content_is_image", block.type == "image", f"type={block.type}"):
        return record
    record["mime_type"] = block.mimeType
    checks.add(f"{label}.mime_png", block.mimeType == "image/png", str(block.mimeType))

    try:
        raw = base64.b64decode(block.data, validate=True)
    except Exception as exc:  # noqa: BLE001 - report any decode failure
        checks.add(f"{label}.base64_decodes", False, repr(exc))
        return record
    checks.add(f"{label}.base64_decodes", True, f"{len(raw)} bytes")
    record["bytes"] = len(raw)
    record["sha256"] = sha256_hex(raw)

    checks.add(
        f"{label}.png_signature",
        raw.startswith(PNG_SIGNATURE),
        raw[:8].hex(),
    )
    try:
        with PILImage.open(io.BytesIO(raw)) as image:
            image.load()
            width, height = image.size
            fmt = image.format
    except Exception as exc:  # noqa: BLE001
        checks.add(f"{label}.pillow_decodes", False, repr(exc))
        return record

    checks.add(f"{label}.pillow_decodes", True, f"{fmt} {width}x{height}")
    checks.add(f"{label}.format_png", fmt == "PNG", str(fmt))
    checks.add(
        f"{label}.dimensions",
        (width, height) == (EXPECTED_WIDTH, EXPECTED_HEIGHT),
        f"{width}x{height}",
    )
    record["width"] = width
    record["height"] = height
    record["format"] = fmt
    return record


async def run_session(url: str, image_calls: int, image_dir: Path, prefix: str,
                      checks: Checks, include_discovery: bool) -> dict:
    result: dict = {"image_calls": []}
    async with streamablehttp_client(url, headers=_auth_headers()) as (read_stream, write_stream, get_session_id):
        async with ClientSession(read_stream, write_stream) as session:
            started = time.perf_counter()
            init = await session.initialize()
            result["initialize_ms"] = round((time.perf_counter() - started) * 1000, 1)
            result["protocol_version"] = init.protocolVersion
            result["server_info"] = init.serverInfo.model_dump()
            result["capabilities"] = sorted(init.capabilities.model_dump(exclude_none=True))
            result["session_id_present"] = bool(get_session_id())

            if include_discovery:
                checks.add(
                    "initialize.protocol_version",
                    bool(init.protocolVersion),
                    init.protocolVersion,
                )
                checks.add(
                    "initialize.server_name",
                    init.serverInfo.name == "BiliVision Probe",
                    init.serverInfo.name,
                )

                tools = await session.list_tools()
                names = sorted(t.name for t in tools.tools)
                result["tools"] = [
                    {
                        "name": t.name,
                        "description": t.description,
                        "input_schema": t.inputSchema,
                        "annotations": t.annotations.model_dump() if t.annotations else None,
                    }
                    for t in tools.tools
                ]
                checks.add(
                    "tools.expected_set",
                    set(names) == EXPECTED_TOOLS,
                    ",".join(names),
                )

                tool_text = json.dumps(result["tools"], sort_keys=True)
                leaked = answer_words_in(tool_text)
                checks.add("tools.no_answer_words", not leaked, ",".join(leaked) or "none")

                for index in range(1, 4):
                    started = time.perf_counter()
                    ping = await session.call_tool("ping", {})
                    elapsed = round((time.perf_counter() - started) * 1000, 1)
                    text = ping.content[0].text if ping.content else ""
                    checks.add(
                        f"ping.{index}.exact_text",
                        len(ping.content) == 1
                        and ping.content[0].type == "text"
                        and text == "BILIVISION_PROBE_OK"
                        and not ping.isError,
                        f"text={text!r} isError={ping.isError}",
                    )
                    result.setdefault("ping_calls", []).append(
                        {"text": text, "ms": elapsed, "is_error": ping.isError}
                    )

                try:
                    await session.send_ping()
                    checks.add("protocol.ping", True, "EmptyResult")
                except Exception as exc:  # noqa: BLE001
                    checks.add("protocol.ping", False, repr(exc))

                try:
                    bad = await session.call_tool("does_not_exist", {})
                    checks.add(
                        "tools.unknown_tool_errors",
                        bool(bad.isError),
                        f"isError={bad.isError}",
                    )
                except Exception as exc:  # noqa: BLE001 - either signal is acceptable
                    checks.add("tools.unknown_tool_errors", True, type(exc).__name__)

            for index in range(1, image_calls + 1):
                label = f"{prefix}.visual_probe.{index}"
                started = time.perf_counter()
                response = await session.call_tool("visual_probe", {})
                elapsed = round((time.perf_counter() - started) * 1000, 1)

                call_record = {
                    "label": label,
                    "ms": elapsed,
                    "is_error": response.isError,
                    "block_types": [block.type for block in response.content],
                }
                checks.add(f"{label}.no_tool_error", not response.isError, str(response.isError))
                checks.add(
                    f"{label}.single_content_block",
                    len(response.content) == 1,
                    f"blocks={len(response.content)}",
                )

                # No text or structured side channel is allowed for the image tool.
                text_blocks = [b for b in response.content if b.type == "text"]
                checks.add(
                    f"{label}.no_text_block",
                    not text_blocks,
                    f"text_blocks={len(text_blocks)}",
                )
                checks.add(
                    f"{label}.no_structured_content",
                    not response.structuredContent,
                    str(response.structuredContent),
                )
                leaked = answer_words_in(
                    json.dumps([b.text for b in text_blocks]) + json.dumps(response.structuredContent)
                )
                checks.add(f"{label}.no_answer_words", not leaked, ",".join(leaked) or "none")

                image_blocks = [b for b in response.content if b.type == "image"]
                if image_blocks:
                    facts = inspect_image_block(image_blocks[0], checks, label)
                    call_record.update(facts)
                    image_dir.mkdir(parents=True, exist_ok=True)
                    (image_dir / f"{label}.png").write_bytes(
                        base64.b64decode(image_blocks[0].data)
                    )
                else:
                    checks.add(f"{label}.has_image_block", False, "no image content block")

                result["image_calls"].append(call_record)
    return result


async def main_async(args: argparse.Namespace) -> int:
    checks = Checks()
    image_dir = Path(args.image_dir)
    started_at = time.strftime("%Y-%m-%dT%H:%M:%S%z")

    report: dict = {
        "started_at": started_at,
        "url": args.url,
        "client": "mcp python sdk",
        "python": sys.version.split()[0],
    }

    session_one = await run_session(
        args.url, args.image_calls, image_dir, "s1", checks, include_discovery=True
    )
    report["session_primary"] = session_one

    hashes = [call["sha256"] for call in session_one["image_calls"] if "sha256" in call]
    checks.add(
        "images.all_unique",
        len(hashes) == len(set(hashes)) == args.image_calls,
        f"{len(set(hashes))}/{args.image_calls} unique",
    )

    # A second, independent HTTP session proves stateless operation and that the
    # tool keeps returning images across reconnects.
    session_two = await run_session(
        args.url, 2, image_dir, "s2", checks, include_discovery=False
    )
    report["session_reconnect"] = session_two
    reconnect_ok = all("sha256" in call for call in session_two["image_calls"])
    checks.add("reconnect.images_ok", reconnect_ok, f"{len(session_two['image_calls'])} calls")

    report["checks"] = checks.items
    report["failed_checks"] = checks.failed
    report["summary"] = {
        "total_checks": len(checks.items),
        "passed": len(checks.items) - len(checks.failed),
        "failed": len(checks.failed),
        "verdict": "PASS" if not checks.failed else "FAIL",
        "image_transfers": len(session_one["image_calls"]) + len(session_two["image_calls"]),
    }

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    print(json.dumps(report["summary"], indent=2))
    for item in checks.failed:
        print(f"FAILED: {item['check']} :: {item['detail']}")
    print(f"report: {out_path}")
    return 0 if not checks.failed else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify the BiliVision MCP probe")
    parser.add_argument("--url", default="http://127.0.0.1:8765/mcp")
    parser.add_argument("--image-calls", type=int, default=6)
    parser.add_argument(
        "--out",
        default=str(Path(__file__).resolve().parent / "results" / "client_run.json"),
    )
    parser.add_argument(
        "--image-dir",
        default=str(Path(__file__).resolve().parents[1] / "logs" / "phase0_images"),
    )
    args = parser.parse_args()
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())

"""Remote MCP check over an HTTPS tunnel (ngrok or Secure MCP Tunnel).

Verifies, through the public URL:
  * TLS certificate is valid and matches the host (unless --allow-http),
  * MCP initialize succeeds,
  * tools/list returns exactly the expected probe tools,
  * the ping tool returns BILIVISION_PROBE_OK.

Prints a JSON summary and exits non-zero on any failure. No answer data is
read, written or printed.
"""
from __future__ import annotations

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse
import asyncio
import json
import socket
import ssl
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

EXPECTED_TOOLS = {"ping", "visual_probe"}
PING_TEXT = "BILIVISION_PROBE_OK"



def _auth_headers() -> dict:
    import os
    token = os.environ.get("BILIVISION_ACCESS_TOKEN", "").strip()
    if not token:
        token_file = Path(__file__).resolve().parents[1] / "secrets" / "access_token.txt"
        if token_file.exists():
            token = token_file.read_text(encoding="ascii").strip()
    return {"Authorization": f"Bearer {token}"} if token else {}

def host_matches(host: str, sans: list[str]) -> bool:
    """Match a hostname against SAN DNS entries, including *.example.com wildcards."""
    host = host.lower()
    for pattern in sans:
        pattern = pattern.lower()
        if pattern == host:
            return True
        if pattern.startswith("*.") and host.count(".") == pattern.count("."):
            if host.endswith(pattern[1:]):
                return True
    return False


def tls_report(host: str) -> dict:
    ctx = ssl.create_default_context()
    with socket.create_connection((host, 443), timeout=20) as sock:
        with ctx.wrap_socket(sock, server_hostname=host) as tls:
            cert = tls.getpeercert()
            cipher = tls.cipher()
    issuer = {key: value for item in cert.get("issuer", ()) for key, value in item}
    subject = {key: value for item in cert.get("subject", ()) for key, value in item}
    sans = [value for kind, value in cert.get("subjectAltName", ()) if kind == "DNS"]
    return {
        "valid": True,
        "issuer": issuer.get("commonName") or issuer.get("organizationName"),
        "subject": subject.get("commonName"),
        "san": sans[:5],
        "not_after": cert.get("notAfter"),
        "cipher": cipher[0] if cipher else None,
        "protocol": tls.version(),
    }


async def mcp_report(url: str) -> dict:
    report: dict = {"initialize": {}, "tools": [], "ping": []}
    async with streamablehttp_client(url, headers=_auth_headers()) as (read_stream, write_stream, _):
        async with ClientSession(read_stream, write_stream) as session:
            started = time.perf_counter()
            init = await session.initialize()
            report["initialize"] = {
                "ms": round((time.perf_counter() - started) * 1000, 1),
                "protocol_version": init.protocolVersion,
                "server": init.serverInfo.model_dump(),
            }

            tools = await session.list_tools()
            report["tools"] = sorted(tool.name for tool in tools.tools)

            for index in range(1, 4):
                started = time.perf_counter()
                result = await session.call_tool("ping", {})
                text = result.content[0].text if result.content else ""
                report["ping"].append(
                    {
                        "call": index,
                        "text": text,
                        "is_error": result.isError,
                        "ms": round((time.perf_counter() - started) * 1000, 1),
                    }
                )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify MCP through a public HTTPS URL")
    parser.add_argument("--url", required=True, help="Public MCP URL, e.g. https://mcp.example.com/mcp")
    parser.add_argument("--allow-http", action="store_true", help="Skip TLS checks (local smoke test only)")
    parser.add_argument("--out", default=None, help="Optional JSON output path")
    args = parser.parse_args()

    parsed = urlparse(args.url)
    checks: dict[str, bool] = {}
    details: dict = {"url": args.url, "tls": None, "mcp": None}

    if parsed.scheme != "https" and not args.allow_http:
        print(json.dumps({"verdict": "FAIL", "reason": "URL must be https"}, indent=2))
        return 2

    if parsed.scheme == "https":
        try:
            details["tls"] = tls_report(parsed.hostname)
            checks["tls.valid"] = True
            checks["tls.host_match"] = host_matches(parsed.hostname, details["tls"]["san"])
        except Exception as exc:  # noqa: BLE001
            checks["tls.valid"] = False
            details["tls_error"] = f"{type(exc).__name__}: {exc}"
    else:
        checks["tls.skipped_local"] = True

    try:
        details["mcp"] = asyncio.run(mcp_report(args.url))
    except Exception as exc:  # noqa: BLE001
        details["mcp_error"] = f"{type(exc).__name__}: {exc}"
        checks["mcp.reachable"] = False
        print(json.dumps({"verdict": "FAIL", "checks": checks, "details": details}, indent=2))
        return 1

    mcp = details["mcp"]
    checks["mcp.initialize"] = bool(mcp["initialize"].get("protocol_version"))
    checks["mcp.tools_exact"] = set(mcp["tools"]) == EXPECTED_TOOLS
    checks["mcp.ping_exact"] = all(
        item["text"] == PING_TEXT and not item["is_error"] for item in mcp["ping"]
    ) and len(mcp["ping"]) == 3

    verdict = "PASS" if all(checks.values()) else "FAIL"
    summary = {
        "verdict": verdict,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "checks": checks,
        "details": details,
    }
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return 0 if verdict == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())

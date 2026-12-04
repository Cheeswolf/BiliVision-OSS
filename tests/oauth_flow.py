"""End-to-end OAuth 2.1 test for the BiliVision MCP server.

Flow: protected-resource metadata -> dynamic client registration -> PKCE
authorize -> login page -> code exchange -> MCP initialize with access token.

    python tests/oauth_flow.py --base http://127.0.0.1:8765

Password is read from BILIVISION_OAUTH_PASSWORD or secrets/oauth_password.txt.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import argparse
import asyncio
import base64
import hashlib
import json
import secrets
from urllib.parse import parse_qs, urlencode, urlparse

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

ROOT = Path(__file__).resolve().parents[1]


def password() -> str:
    import os

    value = os.environ.get("BILIVISION_OAUTH_PASSWORD", "").strip()
    if not value:
        path = ROOT / "secrets" / "oauth_password.txt"
        if path.exists():
            value = path.read_text(encoding="ascii").strip()
    return value


async def mcp_check(base: str, access_token: str) -> dict:
    async with streamablehttp_client(
        f"{base}/mcp", headers={"Authorization": f"Bearer {access_token}"}
    ) as (read_stream, write_stream, _):
        async with ClientSession(read_stream, write_stream) as session:
            init = await session.initialize()
            tools = await session.list_tools()
            ping = await session.call_tool("ping", {})
            info = await session.call_tool("get_video_info", {})
            info_data = json.loads(info.content[0].text) if info.content else {}
            return {
                "protocol": init.protocolVersion,
                "tools": sorted(t.name for t in tools.tools),
                "ping": ping.content[0].text if ping.content else "",
                "video_duration": info_data.get("duration_seconds"),
            }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8765")
    parser.add_argument("--out", default=str(ROOT / "reports" / "evidence" / "oauth_flow.json"))
    args = parser.parse_args()
    base = args.base.rstrip("/")
    checks: dict[str, bool] = {}
    details: dict = {}

    with httpx.Client(timeout=20, follow_redirects=False) as client:
        resource = client.get(f"{base}/.well-known/oauth-protected-resource").json()
        details["resource_metadata"] = resource
        checks["metadata.resource"] = resource.get("resource", "").rstrip("/") == base
        auth_meta = client.get(f"{base}/.well-known/oauth-authorization-server").json()
        details["auth_metadata"] = {k: auth_meta.get(k) for k in ("issuer", "authorization_endpoint", "token_endpoint", "registration_endpoint", "code_challenge_methods_supported")}
        checks["metadata.pkce_s256"] = "S256" in (auth_meta.get("code_challenge_methods_supported") or [])

        redirect_uri = f"{base}/callback"
        registration = client.post(
            f"{base}/register",
            json={
                "redirect_uris": [redirect_uri],
                "token_endpoint_auth_method": "none",
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "client_name": "bili-oauth-test",
            },
        )
        checks["register.ok"] = registration.status_code in (200, 201)
        client_info = registration.json()
        client_id = client_info.get("client_id")
        details["client_id_prefix"] = (client_id or "")[:10]

        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode()).digest()
        ).decode().rstrip("=")
        state = secrets.token_urlsafe(12)
        authorize_url = f"{base}/authorize?" + urlencode(
            {
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": base,
            }
        )
        authorize = client.get(authorize_url)
        checks["authorize.redirects_to_login"] = authorize.status_code == 302 and "/oauth/login" in authorize.headers.get("location", "")
        login_url = authorize.headers.get("location", "")
        rid = parse_qs(urlparse(login_url).query).get("rid", [""])[0]

        wrong = client.post(f"{base}/oauth/login", data={"rid": rid, "password": "definitely-wrong"})
        checks["login.wrong_password_401"] = wrong.status_code == 401

        login = client.post(f"{base}/oauth/login", data={"rid": rid, "password": password()})
        checks["login.redirects"] = login.status_code == 302
        location = login.headers.get("location", "")
        params = parse_qs(urlparse(location).query)
        code = params.get("code", [""])[0]
        checks["login.state"] = params.get("state", [""])[0] == state
        checks["login.iss"] = params.get("iss", [""])[0].rstrip("/") == base

        token = client.post(
            f"{base}/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": client_id,
                "code_verifier": verifier,
                "resource": base,
            },
        )
        checks["token.ok"] = token.status_code == 200
        token_data = token.json()
        access = token_data.get("access_token", "")
        details["token"] = {k: token_data.get(k) for k in ("token_type", "expires_in", "scope")}

        bad = client.post(
            f"{base}/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            headers={"Authorization": "Bearer invalid-token", "Accept": "application/json, text/event-stream"},
        )
        checks["mcp.invalid_token_401"] = bad.status_code == 401

    mcp = asyncio.run(mcp_check(base, access))
    details["mcp"] = mcp
    checks["mcp.authorized"] = len(mcp["tools"]) == 7
    checks["mcp.ping"] = mcp.get("ping") == "BILIVISION_PROBE_OK"
    checks["mcp.video_info"] = float(mcp.get("video_duration") or 0) > 0

    report = {
        "base": base,
        "verdict": "PASS" if all(checks.values()) else "FAIL",
        "checks": checks,
        "details": details,
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"verdict": report["verdict"], "checks": checks, "tools": mcp["tools"]}, indent=2))
    print(f"report: {out}")
    return 0 if report["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Production OAuth continuity probe across service restarts.

Phase 1 (issue) performs a real public OAuth 2.1 flow and stores the client_id,
access token and refresh token in a temporary file outside the repo.
Phase 2 (verify, run after a service restart) checks the same access token,
refresh grant, refreshed token and re-authorization with the same client_id
without dynamic registration.

    .venv\\Scripts\\python.exe tests/v11_oauth_prod_probe.py issue  --base https://... --token-file %TEMP%\\probe.json
    .venv\\Scripts\\python.exe tests/v11_oauth_prod_probe.py verify --base https://... --token-file %TEMP%\\probe.json

Tokens are never written to reports; delete the token file when done.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import os
import secrets
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def password() -> str:
    value = os.environ.get("BILIVISION_OAUTH_PASSWORD", "").strip()
    if not value:
        path = ROOT / "secrets" / "oauth_password.txt"
        if path.exists():
            value = path.read_text(encoding="ascii").strip()
    return value


def oauth(client: httpx.Client, base: str, client_id: str | None = None) -> dict:
    redirect_uri = f"{base}/callback"
    if client_id is None:
        registration = client.post(
            f"{base}/register",
            json={"redirect_uris": [redirect_uri], "token_endpoint_auth_method": "none",
                  "grant_types": ["authorization_code", "refresh_token"],
                  "response_types": ["code"], "client_name": "BiliVision restart probe"},
        )
        registration.raise_for_status()
        client_id = registration.json()["client_id"]
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    state = secrets.token_urlsafe(12)
    authorize = client.get(
        f"{base}/authorize?" + urlencode({
            "response_type": "code", "client_id": client_id,
            "redirect_uri": redirect_uri, "state": state,
            "code_challenge": challenge, "code_challenge_method": "S256",
            "resource": base,
        }))
    if authorize.status_code != 302:
        return {"ok": False, "stage": "authorize", "status": authorize.status_code,
                "body": authorize.text[:200]}
    rid = parse_qs(urlparse(authorize.headers.get("location", "")).query).get("rid", [""])[0]
    login = client.post(f"{base}/oauth/login", data={"rid": rid, "password": password()})
    code = parse_qs(urlparse(login.headers.get("location", "")).query).get("code", [""])[0]
    token = client.post(
        f"{base}/token",
        data={"grant_type": "authorization_code", "code": code,
              "redirect_uri": redirect_uri, "client_id": client_id,
              "code_verifier": verifier, "resource": base},
    )
    if token.status_code != 200:
        return {"ok": False, "stage": "token", "status": token.status_code,
                "body": token.text[:200]}
    payload = token.json()
    payload.update({"ok": True, "client_id": client_id})
    return payload


async def mcp_ping(base: str, access: str) -> dict:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async with streamablehttp_client(f"{base}/mcp",
                                     headers={"Authorization": f"Bearer {access}"}
                                     ) as (read_stream, write_stream, _):
        async with ClientSession(read_stream, write_stream) as session:
            init = await session.initialize()
            tools = await session.list_tools()
            ping = await session.call_tool("ping", {})
            return {"protocol": init.protocolVersion, "tools": len(tools.tools),
                    "ping": ping.content[0].text if ping.content else ""}


def save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=["issue", "verify"])
    parser.add_argument("--base", required=True, help="Authorized service base URL")
    parser.add_argument("--token-file", default=str(Path(os.environ.get("TEMP", ".")) /
                                                    "bilivision-oauth-probe.json"))
    args = parser.parse_args()
    base = args.base.rstrip("/")
    token_file = Path(args.token_file)
    checks: dict[str, bool] = {}

    if args.phase == "issue":
        with httpx.Client(timeout=30, follow_redirects=False) as client:
            data = oauth(client, base)
        if not data.get("ok"):
            print(json.dumps({"phase": "issue", "ok": False, "detail": data}, ensure_ascii=False))
            return 1
        save(token_file, {"client_id": data["client_id"],
                          "access": data["access_token"],
                          "refresh": data["refresh_token"]})
        ping = asyncio.run(mcp_ping(base, data["access_token"]))
        checks["issue.ping"] = ping.get("ping") == "BILIVISION_PROBE_OK"
        checks["issue.tools"] = ping.get("tools") == 7
        print(json.dumps({"phase": "issue", "ok": all(checks.values()),
                          "client_prefix": data["client_id"][:10],
                          "access_prefix": data["access_token"][:6],
                          "checks": checks}, ensure_ascii=False))
        return 0 if all(checks.values()) else 1

    if not token_file.exists():
        print(json.dumps({"phase": "verify", "ok": False, "error": "missing token file"}))
        return 1
    data = json.loads(token_file.read_text(encoding="utf-8"))
    with httpx.Client(timeout=30, follow_redirects=False) as client:
        ping = asyncio.run(mcp_ping(base, data["access"]))
        checks["verify.same_access_token"] = ping.get("ping") == "BILIVISION_PROBE_OK"
        refreshed = client.post(
            f"{base}/token",
            data={"grant_type": "refresh_token", "refresh_token": data["refresh"],
                  "client_id": data["client_id"], "resource": base},
        )
        checks["verify.refresh_grant"] = refreshed.status_code == 200
        body = refreshed.json() if refreshed.status_code == 200 else {}
        if body.get("access_token"):
            ping2 = asyncio.run(mcp_ping(base, body["access_token"]))
            checks["verify.refreshed_access"] = ping2.get("ping") == "BILIVISION_PROBE_OK"
            data["access"] = body["access_token"]
            data["refresh"] = body.get("refresh_token", data["refresh"])
            save(token_file, data)
        reauth = client.get(
            f"{base}/authorize?" + urlencode({
                "response_type": "code", "client_id": data["client_id"],
                "redirect_uri": f"{base}/callback", "state": "probe",
                "code_challenge": "probe-challenge", "code_challenge_method": "S256",
                "resource": base,
            }))
        checks["verify.client_known_no_register"] = (
            reauth.status_code == 302 and "/oauth/login" in reauth.headers.get("location", "")
        )
    print(json.dumps({"phase": "verify", "ok": all(checks.values()),
                      "client_prefix": data["client_id"][:10],
                      "checks": checks}, ensure_ascii=False))
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())

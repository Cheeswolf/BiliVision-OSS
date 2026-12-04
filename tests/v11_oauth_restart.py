"""Real process-restart OAuth regression for BiliVision.

Starts a dev server with a temporary durable state directory, completes the
OAuth 2.1 flow, then restarts the server process (from different working
directories) and verifies that the same access token, refresh token and DCR
client_id still work without registering again or deleting the client.

    .venv\\Scripts\\python.exe tests/v11_oauth_restart.py

This simulates a service restart and a cold machine boot (a new process with
no inherited memory).  A real hardware reboot is reported separately.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
PORT = 8768
BASE = f"http://127.0.0.1:{PORT}"
PASSWORD = "oauth-restart-test-password"
OUT = ROOT / "reports" / "evidence" / "v1.1.2_oauth_restart.json"
CHECKS: dict[str, dict] = {}
FAILURES: list[str] = []


def check(name: str, condition: bool, detail) -> None:
    CHECKS[name] = {"pass": bool(condition), "detail": detail}
    if not condition:
        FAILURES.append(name)
    print(f"[{'PASS' if condition else 'FAIL'}] {name}: {json.dumps(detail, ensure_ascii=False)[:300]}")


def start_server(state_dir: Path, cwd: Path) -> subprocess.Popen:
    env = os.environ.copy()
    env.update({
        "PYTHONPATH": str(ROOT),
        "BILIVISION_HOST": "127.0.0.1",
        "BILIVISION_PORT": str(PORT),
        "BILIVISION_PUBLIC_URL": BASE,
        "BILIVISION_ALLOWED_HOSTS": "",
        "BILIVISION_OAUTH_PASSWORD": PASSWORD,
        "BILIVISION_OAUTH_STATE_DIR": str(state_dir),
        "BILIVISION_MAX_VIDEO_SECONDS": "14400",
        "BILIVISION_MAX_VIDEO_BYTES": str(2 * 1024 ** 3),
        "BILIVISION_CACHE_LIMIT_BYTES": str(8 * 1024 ** 3),
    })
    env.pop("BILIVISION_ACCESS_TOKEN", None)
    log_dir = state_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    process = subprocess.Popen(
        [sys.executable, "-m", "bili_vision.server"], cwd=str(cwd), env=env,
        stdout=open(log_dir / f"server-{int(time.time()*1000)}.out.log", "wb"),
        stderr=open(log_dir / f"server-{int(time.time()*1000)}.err.log", "wb"),
    )
    deadline = time.time() + 60
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{BASE}/healthz", timeout=2) as response:
                if response.status == 200:
                    return process
        except Exception:  # noqa: BLE001
            time.sleep(0.5)
    process.kill()
    details = []
    for log in sorted(log_dir.glob("*.log")):
        try:
            details.append(f"--- {log.name} ---\n{log.read_text(encoding='utf-8', errors='replace')[-3000:]}")
        except OSError:
            pass
    raise RuntimeError("OAuth restart test server did not become healthy\n" + "\n".join(details))


def stop_server(process: subprocess.Popen) -> None:
    subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                   capture_output=True, text=True)
    time.sleep(1)


def register(client: httpx.Client, redirect_uri: str) -> dict:
    response = client.post(
        f"{BASE}/register",
        json={
            "redirect_uris": [redirect_uri],
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "client_name": "ChatGPT restart test",
        },
    )
    response.raise_for_status()
    return response.json()


def authorize_and_token(client: httpx.Client, client_id: str, redirect_uri: str,
                        register_client: bool = False) -> dict:
    if register_client:
        info = register(client, redirect_uri)
        client_id = info["client_id"]
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()
    ).decode().rstrip("=")
    state = secrets.token_urlsafe(12)
    authorize = client.get(
        f"{BASE}/authorize?" + urlencode({
            "response_type": "code", "client_id": client_id,
            "redirect_uri": redirect_uri, "state": state,
            "code_challenge": challenge, "code_challenge_method": "S256",
            "resource": BASE,
        }),
    )
    if authorize.status_code != 302:
        return {"ok": False, "status": authorize.status_code,
                "body": authorize.text[:200], "client_id": client_id}
    login_url = authorize.headers.get("location", "")
    request_id = parse_qs(urlparse(login_url).query).get("rid", [""])[0]
    login = client.post(f"{BASE}/oauth/login",
                        data={"rid": request_id, "password": PASSWORD})
    location = login.headers.get("location", "")
    code = parse_qs(urlparse(location).query).get("code", [""])[0]
    token = client.post(
        f"{BASE}/token",
        data={
            "grant_type": "authorization_code", "code": code,
            "redirect_uri": redirect_uri, "client_id": client_id,
            "code_verifier": verifier, "resource": BASE,
        },
    )
    if token.status_code != 200:
        return {"ok": False, "status": token.status_code, "body": token.text[:200],
                "client_id": client_id}
    payload = token.json()
    payload.update({"ok": True, "client_id": client_id, "state": state})
    return payload


def refresh_token(client: httpx.Client, client_id: str, refresh: str) -> dict:
    response = client.post(
        f"{BASE}/token",
        data={
            "grant_type": "refresh_token", "refresh_token": refresh,
            "client_id": client_id, "resource": BASE,
        },
    )
    return {"status": response.status_code, "body": response.json()
            if response.headers.get("content-type", "").startswith("application/json") else {}}


async def mcp_ping(access_token: str) -> dict:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async with streamablehttp_client(
        f"{BASE}/mcp", headers={"Authorization": f"Bearer {access_token}"}
    ) as (read_stream, write_stream, _):
        async with ClientSession(read_stream, write_stream) as session:
            init = await session.initialize()
            tools = await session.list_tools()
            ping = await session.call_tool("ping", {})
            return {"protocol": init.protocolVersion, "tools": len(tools.tools),
                    "ping": ping.content[0].text if ping.content else ""}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(OUT))
    args = parser.parse_args()
    started = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    state_dir = Path(tempfile.mkdtemp(prefix="bili-oauth-state-"))
    cwd_one = Path(tempfile.mkdtemp(prefix="bili-oauth-cwd1-"))
    cwd_two = Path(tempfile.mkdtemp(prefix="bili-oauth-cwd2-"))
    redirect_uri = f"{BASE}/callback"
    evidence: dict = {
        "schema": 1, "phase": "V1.1.2-oauth-restart", "generated_at": started,
        "state_dir": str(state_dir), "port": PORT,
        "tokens": {}, "restarts": [], "checks": CHECKS,
    }
    try:
        process = start_server(state_dir, cwd_one)
        try:
            with httpx.Client(timeout=20, follow_redirects=False) as client:
                first = authorize_and_token(client, "", redirect_uri, register_client=True)
                check("initial.oauth_flow", first.get("ok") is True,
                      {"status": first.get("status"), "client": first.get("client_id", "")[:10]})
                client_id = first["client_id"]
                access = first["access_token"]
                refresh = first["refresh_token"]
                evidence["tokens"] = {"client_id_prefix": client_id[:10],
                                      "access_prefix": access[:6],
                                      "refresh_prefix": refresh[:6]}
                evidence["state_after_first"] = {
                    "state_exists": (state_dir / "oauth_state.json").exists(),
                    "key_exists": (state_dir / "signing.key").exists(),
                    "state_bytes": (state_dir / "oauth_state.json").stat().st_size
                    if (state_dir / "oauth_state.json").exists() else 0,
                }
                check("initial.state_files",
                      evidence["state_after_first"]["state_exists"]
                      and evidence["state_after_first"]["key_exists"],
                      evidence["state_after_first"])
                ping = asyncio.run(mcp_ping(access))
                check("initial.mcp_ping", ping.get("ping") == "BILIVISION_PROBE_OK" and ping.get("tools") == 7, ping)
        finally:
            stop_server(process)

        # Restart #1: new process, different CWD, same durable state.
        process = start_server(state_dir, cwd_two)
        try:
            with httpx.Client(timeout=20, follow_redirects=False) as client:
                ping = asyncio.run(mcp_ping(access))
                check("restart1.same_access_token", ping.get("ping") == "BILIVISION_PROBE_OK", ping)
                reauth = authorize_and_token(client, client_id, redirect_uri)
                check("restart1.client_known_without_register", reauth.get("ok") is True,
                      {"status": reauth.get("status"), "client": client_id[:10]})
                refreshed = refresh_token(client, client_id, refresh)
                check("restart1.refresh_grant", refreshed["status"] == 200,
                      {"status": refreshed["status"],
                       "fields": sorted((refreshed["body"] or {}).keys())})
                new_access = (refreshed["body"] or {}).get("access_token", "")
                if new_access:
                    ping2 = asyncio.run(mcp_ping(new_access))
                    check("restart1.refreshed_access_works",
                          ping2.get("ping") == "BILIVISION_PROBE_OK", ping2)
                    access = new_access
                    refresh = (refreshed["body"] or {}).get("refresh_token", refresh)
                evidence["restarts"].append({"name": "restart1", "cwd": str(cwd_two),
                                             "reauth_ok": reauth.get("ok"),
                                             "refresh_status": refreshed["status"]})
        finally:
            stop_server(process)

        # Restart #2: cold start from another CWD; use the refreshed access token.
        process = start_server(state_dir, cwd_one)
        try:
            ping = asyncio.run(mcp_ping(access))
            check("restart2.refreshed_token_survives",
                  ping.get("ping") == "BILIVISION_PROBE_OK", ping)
            with httpx.Client(timeout=20, follow_redirects=False) as client:
                again = refresh_token(client, client_id, refresh)
                check("restart2.second_refresh", again["status"] == 200,
                      {"status": again["status"]})
                access = (again["body"] or {}).get("access_token", access)
                refresh = (again["body"] or {}).get("refresh_token", refresh)
            evidence["restarts"].append({"name": "restart2", "cwd": str(cwd_one),
                                         "refresh_status": again["status"]})
        finally:
            stop_server(process)

        # Corrupt-state recovery: server starts, DCR works again (old tokens lost).
        (state_dir / "oauth_state.json").write_text("{corrupt", encoding="utf-8")
        process = start_server(state_dir, cwd_two)
        try:
            with httpx.Client(timeout=20, follow_redirects=False) as client:
                recovered = authorize_and_token(client, "", redirect_uri, register_client=True)
                check("corrupt_state.recovery_register", recovered.get("ok") is True,
                      {"status": recovered.get("status")})
        finally:
            stop_server(process)
        evidence["quarantined"] = sorted(
            path.name for path in state_dir.iterdir()
            if ".corrupt-" in path.name
        )
        check("corrupt_state.quarantined", bool(evidence["quarantined"]),
              evidence["quarantined"])
    finally:
        for path in (state_dir, cwd_one, cwd_two):
            subprocess.run(["cmd", "/c", "rmdir", "/s", "/q", str(path)],
                           capture_output=True, text=True)

    evidence["checks"] = CHECKS
    evidence["failures"] = FAILURES
    evidence["verdict"] = "PASS" if not FAILURES else "FAIL"
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"verdict: {evidence['verdict']} failures={FAILURES} -> {out_path}")
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    sys.exit(main())

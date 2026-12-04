"""Unit tests for durable OAuth state and restart-safe tokens.

    .venv\\Scripts\\python.exe tests/test_oauth_persistence.py

Writes reports/evidence/v1.1.2_oauth_unit.json.
"""
from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pydantic import AnyUrl

from bili_vision.oauth import SimpleOAuthProvider
from bili_vision.oauth_store import OAuthStateStore, default_state_dir

from mcp.server.auth.provider import AuthorizationParams
from mcp.shared.auth import OAuthClientInformationFull

OUT = ROOT / "reports" / "evidence" / "v1.1.2_oauth_unit.json"
RESULTS: dict[str, dict] = {}
FAILURES: list[str] = []


def check(name: str, condition: bool, detail) -> None:
    RESULTS[name] = {"pass": bool(condition), "detail": detail}
    if not condition:
        FAILURES.append(name)
    print(f"[{'PASS' if condition else 'FAIL'}] {name}: {json.dumps(detail, ensure_ascii=False)[:300]}")


def client_info(client_id: str = "chatgpt-client-1") -> OAuthClientInformationFull:
    return OAuthClientInformationFull(
        client_id=client_id,
        client_name="ChatGPT",
        redirect_uris=[AnyUrl("https://chatgpt.com/connector/oauth/cb")],
        token_endpoint_auth_method="none",
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
    )


def params() -> AuthorizationParams:
    return AuthorizationParams(
        state="state-1", scopes=["mcp"], code_challenge="challenge-1",
        code_challenge_method="S256",
        redirect_uri=AnyUrl("https://chatgpt.com/connector/oauth/cb"),
        redirect_uri_provided_explicitly=True, resource="https://example.test",
    )


async def issue_tokens(provider: SimpleOAuthProvider, client: OAuthClientInformationFull):
    url = await provider.authorize(client, params())
    request_id = url.split("rid=", 1)[1]
    redirect = provider.approve(request_id)
    code = redirect.split("code=", 1)[1].split("&", 1)[0]
    authorization = await provider.load_authorization_code(client, code)
    assert authorization is not None
    return await provider.exchange_authorization_code(client, authorization)


def test_state_dir_resolution() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        with mock.patch.dict(os.environ, {"BILIVISION_OAUTH_STATE_DIR": tmp}):
            resolved = default_state_dir()
        check("state_dir.env_override", resolved == Path(tmp).resolve(), str(resolved))
        check("state_dir.absolute", resolved.is_absolute(), str(resolved))


def test_store_roundtrip_permissions_and_concurrency() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        store = OAuthStateStore(tmp)
        payload = {"schema": 1, "clients": {"a": {"x": 1}}, "access": {},
                   "refresh": {}, "codes": {}, "saved_at": 1}
        store.save(payload)
        again = OAuthStateStore(tmp)
        check("store.roundtrip", again.load()["clients"] == {"a": {"x": 1}},
              again.describe())
        if os.name != "nt":
            mode = stat.S_IMODE(Path(tmp, "oauth_state.json").stat().st_mode)
            check("store.file_mode_0600", mode == 0o600, oct(mode))
            dir_mode = stat.S_IMODE(Path(tmp).stat().st_mode)
            check("store.dir_mode_0700", dir_mode == 0o700, oct(dir_mode))
        else:
            import subprocess
            out = subprocess.run(["icacls", str(Path(tmp, "oauth_state.json"))],
                                 capture_output=True, text=True).stdout
            check("store.windows_acl_owner_only",
                  "BUILTIN\\Users" not in out and "NT AUTHORITY\\SYSTEM" in out,
                  out.replace("\n", " ")[:200])

        errors = []

        def writer(index: int) -> None:
            try:
                store.save({"schema": 1, "clients": {f"c{index}": {}}, "access": {},
                            "refresh": {}, "codes": {}, "saved_at": index})
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc))

        threads = [threading.Thread(target=writer, args=(i,)) for i in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        final = json.loads(Path(tmp, "oauth_state.json").read_text(encoding="utf-8"))
        check("store.concurrent_writes_valid", not errors and final.get("schema") == 1,
              {"errors": errors, "client_keys": list(final.get("clients", {}))})


def test_corruption_recovery() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, "oauth_state.json").write_text("{not json", encoding="utf-8")
        Path(tmp, "signing.key").write_text("zzzz", encoding="utf-8")
        store = OAuthStateStore(tmp)
        check("store.corrupt_state_quarantined",
              store.load()["clients"] == {}
              and any(path.name.startswith("oauth_state.json.corrupt-")
                      for path in Path(tmp).iterdir()),
              sorted(path.name for path in Path(tmp).iterdir()))
        check("store.corrupt_key_rotated", len(store.signing_key) == 32,
              len(store.signing_key))


def test_provider_restart() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        client = client_info()
        provider = SimpleOAuthProvider("https://example.test", "https://example.test",
                                       "pw", state_dir=tmp)
        asyncio.run(provider.register_client(client))
        token = asyncio.run(issue_tokens(provider, client))

        restarted = SimpleOAuthProvider("https://example.test", "https://example.test",
                                        "pw", state_dir=tmp)
        check("restart.client_survives",
              asyncio.run(restarted.get_client(client.client_id)) is not None,
              restarted.describe())
        check("restart.access_token_survives",
              asyncio.run(restarted.load_access_token(token.access_token)) is not None,
              token.access_token[:6])
        refresh = asyncio.run(restarted.load_refresh_token(client, token.refresh_token))
        check("restart.refresh_token_survives", refresh is not None,
              token.refresh_token[:6])
        refreshed = asyncio.run(restarted.exchange_refresh_token(client, refresh, []))
        check("restart.refresh_exchange",
              asyncio.run(restarted.load_access_token(refreshed.access_token)) is not None,
              refreshed.access_token[:6])

        # Re-authorization with the same client_id, without a new /register.
        new_token = asyncio.run(issue_tokens(restarted, client))
        check("restart.reauthorize_same_client",
              asyncio.run(restarted.load_access_token(new_token.access_token)) is not None,
              new_token.access_token[:6])

        third = SimpleOAuthProvider("https://example.test", "https://example.test",
                                    "pw", state_dir=tmp)
        check("restart.third_process_access",
              asyncio.run(third.load_access_token(refreshed.access_token)) is not None,
              "third")
        check("restart.tampered_token_rejected",
              asyncio.run(third.load_access_token(refreshed.access_token[:-2] + "xx")) is None,
              "tamper")

        revoked = asyncio.run(third.load_access_token(new_token.access_token))
        asyncio.run(third.revoke_token(revoked))
        fourth = SimpleOAuthProvider("https://example.test", "https://example.test",
                                     "pw", state_dir=tmp)
        check("restart.revoke_persists",
              asyncio.run(fourth.load_access_token(new_token.access_token)) is None,
              "revoked")


def main() -> int:
    started = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    test_state_dir_resolution()
    test_store_roundtrip_permissions_and_concurrency()
    test_corruption_recovery()
    test_provider_restart()
    evidence = {
        "schema": 1, "phase": "V1.1.2-oauth-unit", "generated_at": started,
        "checks": RESULTS, "failures": FAILURES,
        "verdict": "PASS" if not FAILURES else "FAIL",
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"verdict: {evidence['verdict']} failures={FAILURES} -> {OUT}")
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Phase D OAuth 2.1 regression against an isolated server (:8767).

Starts a dev server in OAuth mode (no static token), runs the repository's
tests/oauth_flow.py against it, and records the report. Production :8765 is not
touched.

    .venv\\Scripts\\python.exe tests/v11_phase_d_oauth.py
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
PORT = 8767
PASSWORD = "phase-d-oauth-password"
BASE = f"http://127.0.0.1:{PORT}"
OUT = ROOT / "reports" / "evidence" / "v1.1_phase_d_oauth.json"
OAUTH_REPORT = ROOT / "reports" / "evidence" / "v1.1_oauth_flow_local.json"


def start_server() -> subprocess.Popen:
    env = os.environ.copy()
    env.update({
        "BILIVISION_HOST": "127.0.0.1", "BILIVISION_PORT": str(PORT),
        "BILIVISION_PUBLIC_URL": BASE, "BILIVISION_ALLOWED_HOSTS": "",
        "BILIVISION_OAUTH_PASSWORD": PASSWORD,
        "BILIVISION_MAX_VIDEO_SECONDS": "14400",
        "BILIVISION_MAX_VIDEO_BYTES": str(2 * 1024 ** 3),
        "BILIVISION_CACHE_LIMIT_BYTES": str(8 * 1024 ** 3),
    })
    env.pop("BILIVISION_ACCESS_TOKEN", None)
    (ROOT / "logs").mkdir(parents=True, exist_ok=True)
    process = subprocess.Popen(
        [sys.executable, "-m", "bili_vision.server"], cwd=str(ROOT), env=env,
        stdout=open(ROOT / "logs" / "v11_phase_d_oauth.out.log", "wb"),
        stderr=open(ROOT / "logs" / "v11_phase_d_oauth.err.log", "wb"),
    )
    deadline = time.time() + 60
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{BASE}/healthz", timeout=2) as response:
                if response.status == 200:
                    return process
        except Exception:  # noqa: BLE001
            time.sleep(1)
    raise RuntimeError("OAuth test server did not become healthy")


def stop_server(process: subprocess.Popen) -> None:
    subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True, text=True)
    time.sleep(1)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(OUT))
    args = parser.parse_args()
    started = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    process = start_server()
    env = os.environ.copy()
    env["BILIVISION_OAUTH_PASSWORD"] = PASSWORD
    try:
        completed = subprocess.run(
            [sys.executable, str(ROOT / "tests" / "oauth_flow.py"),
             "--base", BASE, "--out", str(OAUTH_REPORT)],
            cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=300,
        )
    finally:
        stop_server(process)
    report = {}
    if OAUTH_REPORT.exists():
        report = json.loads(OAUTH_REPORT.read_text(encoding="utf-8"))
    evidence = {
        "schema": 1, "phase": "V1.1-D-oauth", "generated_at": started,
        "base": BASE, "production_touched": False,
        "exit_code": completed.returncode,
        "stdout_tail": (completed.stdout or "")[-800:],
        "stderr_tail": (completed.stderr or "")[-800:],
        "verdict": report.get("verdict", "FAIL"),
        "checks": report.get("checks"),
        "oauth_report": str(OAUTH_REPORT),
    }
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"verdict": evidence["verdict"], "exit": completed.returncode,
                      "checks": evidence["checks"]}, ensure_ascii=False, indent=2))
    return 0 if evidence["verdict"] == "PASS" and completed.returncode == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

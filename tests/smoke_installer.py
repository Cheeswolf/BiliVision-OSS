"""Run only on a disposable Windows CI runner with an unused port."""
import http.client
import os
from pathlib import Path
import subprocess
import time


def main():
    if os.name != "nt" or os.getenv("GITHUB_ACTIONS") != "true":
        raise SystemExit("Requires a Windows GitHub Actions runner")
    assert not Path(".venv").exists()
    proc = subprocess.Popen(["cmd.exe", "/d", "/c", "BiliVision.cmd"],
                            stdin=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 540
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"Launcher exited early ({proc.returncode})")
            if Path(".venv/bilivision.ready").exists():
                conn = http.client.HTTPConnection("127.0.0.1", 8765, timeout=2)
                try:
                    conn.request("GET", "/healthz")
                    if conn.getresponse().status == 200:
                        print("PASS: fresh Windows installation and service startup")
                        return
                except OSError:
                    pass
                finally:
                    conn.close()
            time.sleep(2)
        raise TimeoutError("Installer did not start a healthy service")
    finally:
        if proc.poll() is None:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], check=True)


if __name__ == "__main__":
    main()

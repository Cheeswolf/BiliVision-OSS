"""Smoke-test the actual Tk panel on a clean Windows runner."""
import os
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import desktop


def fail(title, message):
    raise RuntimeError(message)


def main():
    with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
        "BILIVISION_OAUTH_STATE_DIR": tmp,
    }), patch.object(desktop.messagebox, "showerror", fail):
        root = desktop.tk.Tk()
        panel = desktop.Panel(root)
        try:
            for attempt in range(2):
                if attempt:
                    panel.run.invoke()
                deadline = time.monotonic() + 45
                while time.monotonic() < deadline:
                    root.update()
                    if panel.process and panel.process.poll() is None and desktop.healthy():
                        break
                    time.sleep(0.15)
                else:
                    raise RuntimeError("Service did not become healthy")
                assert panel.address.get() == "http://127.0.0.1:8765/mcp"
                panel.halt.invoke()
                assert not desktop.healthy()
        finally:
            panel.close()


if __name__ == "__main__":
    main()

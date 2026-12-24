"""Shared OAuth configuration for the desktop and container launchers."""
import os
from pathlib import Path
import re
import secrets

LOCAL = "http://127.0.0.1:8765"


def configure(directory, domain="", *, container=False):
    domain = domain.strip().lower()
    if domain and (len(domain) > 253 or "." not in domain or any(
        not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
        for label in domain.split(".")
    )):
        raise ValueError("Enter a hostname only, e.g. mcp.example.com")
    path = Path(directory) / "oauth_password.txt"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.exists():
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, "w", encoding="ascii") as stream:
                stream.write(secrets.token_urlsafe(32))
    password = path.read_text(encoding="utf-8-sig").strip()
    if not password:
        raise ValueError("Empty OAuth password file")
    env = os.environ.copy()
    for key in ("BILIVISION_ACCESS_TOKEN", "BILIVISION_ALLOW_ANONYMOUS"):
        env.pop(key, None)
    env.update(
        BILIVISION_HOST="0.0.0.0" if container else "127.0.0.1",
        BILIVISION_PORT="8765",
        BILIVISION_PUBLIC_URL="https://" + domain if domain else LOCAL,
        BILIVISION_ALLOWED_HOSTS=domain,
        BILIVISION_OAUTH_PASSWORD=password,
    )
    return env


if __name__ == "__main__":
    import sys
    os.umask(0o077)
    env = configure("/app/secrets", os.getenv("BILIVISION_DOMAIN", ""), container=True)
    os.execve(sys.executable, [sys.executable, "-m", "bili_vision.server"], env)

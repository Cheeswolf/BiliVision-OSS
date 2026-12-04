"""Durable OAuth state for the BiliVision authorization server.

The MCP Python SDK (1.30.0) provides the OAuth routes and the
``OAuthAuthorizationServerProvider`` interface, but no server-side persistence:
all provider implementations shipped with the SDK keep state in memory.  This
module adds the smallest durable store the provider needs, modelled on the
upstream ha-mcp fix for ChatGPT's cached DCR client_id
(``homeassistant-ai/ha-mcp#1265``):

* one JSON document holds DCR clients, access tokens, refresh tokens and
  short-lived authorization codes;
* the HMAC signing key is a separate owner-only file and is never regenerated
  silently while it is valid;
* writes go through a temp file + fsync + atomic replace;
* the directory is absolute (``BILIVISION_OAUTH_STATE_DIR``), independent of
  the working directory and of the code checkout, so a service restart, a
  ``git checkout`` or a machine reboot does not lose registrations.

The store is intentionally only a file layer.  Validation, PKCE and redirect
URI checks stay in the MCP SDK routes and in ``SimpleOAuthProvider``.
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger("bili_vision.oauth")

SCHEMA = 1


def default_state_dir() -> Path:
    """Return the durable OAuth state directory.

    ``BILIVISION_OAUTH_STATE_DIR`` wins.  Otherwise use a machine-wide path
    (``%PROGRAMDATA%\\BiliVision\\oauth``) on Windows, or the user state dir on
    Unix.  The path is always absolute and never derived from the CWD.
    """
    configured = os.environ.get("BILIVISION_OAUTH_STATE_DIR", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    if os.name == "nt":
        base = os.environ.get("PROGRAMDATA") or r"C:\ProgramData"
        return (Path(base) / "BiliVision" / "oauth").resolve()
    return (Path.home() / ".local" / "state" / "bilivision" / "oauth").resolve()


def _fallback_state_dir() -> Path:
    """Per-user fallback used only when the machine-wide default is unwritable."""
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return (Path(base) / "BiliVision" / "oauth").resolve()
    return (Path.home() / ".local" / "state" / "bilivision" / "oauth").resolve()


class OAuthStateStore:
    """Atomic, permission-restricted JSON store for OAuth provider state."""

    def __init__(self, directory: str | Path | None = None) -> None:
        explicit = directory is not None or bool(
            os.environ.get("BILIVISION_OAUTH_STATE_DIR", "").strip()
        )
        self.directory = (
            Path(directory).expanduser().resolve() if directory else default_state_dir()
        )
        self._lock = threading.RLock()
        try:
            self._ensure_directory()
        except PermissionError:
            if explicit:
                raise
            fallback = _fallback_state_dir()
            logger.warning(
                "OAuth state directory %s is not writable; falling back to %s. "
                "Set BILIVISION_OAUTH_STATE_DIR to a fixed path to silence this.",
                self.directory, fallback,
            )
            self.directory = fallback
            self._ensure_directory()
        self.state_path = self.directory / "oauth_state.json"
        self.key_path = self.directory / "signing.key"
        self.state = self._load_state()
        self.signing_key = self._load_or_create_key()
        if os.name == "nt":
            # Existing files may predate the directory ACL; harden them once.
            for existing in (self.state_path, self.key_path):
                if existing.exists():
                    self._restrict_windows(existing)
        logger.info(
            "OAuth state directory %s (schema=%s, clients=%d, access=%d, refresh=%d)",
            self.directory,
            self.state.get("schema"),
            len(self.state.get("clients") or {}),
            len(self.state.get("access") or {}),
            len(self.state.get("refresh") or {}),
        )

    # ---- public API -----------------------------------------------------
    def load(self) -> dict[str, Any]:
        """Return the current in-memory state (the store owns the lock)."""
        with self._lock:
            return self.state

    def save(self, state: dict[str, Any]) -> None:
        """Persist *state* atomically.  Raises OSError on unrecoverable writes."""
        payload = json.dumps(state, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        with self._lock:
            self._write_atomic(self.state_path, payload)
            self.state = state

    def describe(self) -> dict[str, Any]:
        with self._lock:
            return {
                "state_dir": str(self.directory),
                "state_file": str(self.state_path),
                "state_exists": self.state_path.exists(),
                "clients": len(self.state.get("clients") or {}),
                "access_tokens": len(self.state.get("access") or {}),
                "refresh_tokens": len(self.state.get("refresh") or {}),
                "authorization_codes": len(self.state.get("codes") or {}),
            }

    # ---- loading --------------------------------------------------------
    def _load_state(self) -> dict[str, Any]:
        empty = {"schema": SCHEMA, "clients": {}, "access": {}, "refresh": {},
                 "codes": {}, "saved_at": 0}
        if not self.state_path.exists():
            return empty
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning(
                "Could not read OAuth state %s (%s); starting empty",
                self.state_path, type(exc).__name__,
            )
            self._quarantine(self.state_path)
            return empty
        if not isinstance(data, dict) or data.get("schema") != SCHEMA:
            logger.warning("OAuth state %s has an unsupported schema; starting empty",
                           self.state_path)
            self._quarantine(self.state_path)
            return empty
        for key in ("clients", "access", "refresh", "codes"):
            if not isinstance(data.get(key), dict):
                logger.warning("OAuth state %s field %s is invalid; starting empty",
                               self.state_path, key)
                self._quarantine(self.state_path)
                return empty
        return data

    def _load_or_create_key(self) -> bytes:
        if self.key_path.exists():
            try:
                value = bytes.fromhex(self.key_path.read_text(encoding="ascii").strip())
                if len(value) == 32:
                    return value
                raise ValueError(f"expected 32 bytes, got {len(value)}")
            except (OSError, ValueError) as exc:
                logger.error(
                    "OAuth signing key %s is unreadable (%s); rotating it. "
                    "Existing tokens will be rejected, client registrations are kept.",
                    self.key_path, type(exc).__name__,
                )
                self._quarantine(self.key_path)
        key = secrets.token_bytes(32)
        self._write_atomic(self.key_path, key.hex().encode("ascii"))
        logger.info("Created new OAuth signing key at %s", self.key_path)
        return key

    # ---- filesystem -----------------------------------------------------
    def _ensure_directory(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            self._restrict_windows(self.directory)
        else:
            os.chmod(self.directory, 0o700)

    def _write_atomic(self, path: Path, payload: bytes) -> None:
        fd, temp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp",
                                         dir=str(path.parent))
        temp_path = Path(temp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            if os.name != "nt":
                os.chmod(temp_path, 0o600)
            last_error: OSError | None = None
            for attempt in range(4):
                try:
                    os.replace(temp_path, path)
                    last_error = None
                    break
                except PermissionError as exc:  # antivirus/file lock on Windows
                    last_error = exc
                    time.sleep(0.05 * (attempt + 1))
            if last_error is not None:
                raise last_error
            if os.name != "nt":
                try:
                    dir_fd = os.open(self.directory, os.O_RDONLY)
                    try:
                        os.fsync(dir_fd)
                    finally:
                        os.close(dir_fd)
                except OSError:
                    pass
        finally:
            if temp_path.exists():
                try:
                    temp_path.unlink()
                except OSError:
                    pass

    def _quarantine(self, path: Path) -> None:
        if not path.exists():
            return
        target = path.with_name(f"{path.name}.corrupt-{int(time.time())}")
        try:
            os.replace(path, target)
            logger.warning("Quarantined unreadable OAuth state file as %s", target.name)
        except OSError as exc:
            logger.error("Could not quarantine %s (%s: %s)", path,
                         type(exc).__name__, exc)

    @staticmethod
    def _current_windows_sid() -> str | None:
        try:
            completed = subprocess.run(
                ["whoami", "/user", "/fo", "csv", "/nh"],
                capture_output=True, text=True, timeout=10, check=False,
            )
            fields = [part.strip().strip('"') for part in completed.stdout.strip().split(",")]
            return fields[-1] if fields and fields[-1].startswith("S-1-") else None
        except (OSError, subprocess.SubprocessError):
            return None

    def _restrict_windows(self, path: Path) -> None:
        """Best-effort owner-only ACL; never fail startup if icacls is missing."""
        sid = self._current_windows_sid()
        inheritance = "(OI)(CI)" if path.is_dir() else ""
        grants = [f"*S-1-5-18:{inheritance}F", f"*S-1-5-32-544:{inheritance}F"]
        if sid and sid not in {"S-1-5-18"}:
            grants.append(f"*{sid}:{inheritance}F")
        command = ["icacls", str(path), "/inheritance:r"]
        for grant in grants:
            command.extend(["/grant:r", grant])
        try:
            completed = subprocess.run(command, capture_output=True, text=True,
                                       timeout=15, check=False)
            if completed.returncode != 0:
                logger.warning(
                    "Could not restrict ACL on %s (icacls exit %s); relying on the "
                    "parent directory ACL", path, completed.returncode,
                )
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("Could not restrict ACL on %s (%s)", path, type(exc).__name__)

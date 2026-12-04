"""OAuth 2.1 authorization server for the MCP endpoint, with durable state.

Uses the MCP Python SDK's OAuth routes and provider interface instead of a
custom protocol. Supports authorization-code + PKCE (S256), dynamic client
registration (public clients, token_endpoint_auth_method=none), opaque access
tokens with audience (resource) binding, refresh tokens and revocation.

DCR client registrations, access/refresh tokens and authorization codes are
persisted through :class:`bili_vision.oauth_store.OAuthStateStore`.  Tokens are
HMAC-signed with a persisted key, so a process restart, a Windows service
restart, a machine reboot or a code update keeps an already-authorized ChatGPT
connector working.  The store path is absolute and comes from
``BILIVISION_OAUTH_STATE_DIR`` (default ``%PROGRAMDATA%\\BiliVision\\oauth``).

A single shared login password (BILIVISION_OAUTH_PASSWORD) gates the consent
page. This is intentionally simple: one operator, one password, no user
database. ChatGPT performs the OAuth flow and then sends
``Authorization: Bearer <access token>`` on MCP requests.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import time
from pathlib import Path
from urllib.parse import urlencode

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    OAuthAuthorizationServerProvider,
    RefreshToken,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from .oauth_store import SCHEMA, OAuthStateStore

logger = logging.getLogger("bili_vision.oauth")

ACCESS_TOKEN_TTL = 3600
REFRESH_TOKEN_TTL = 30 * 24 * 3600
AUTH_CODE_TTL = 300


class SimpleOAuthProvider(OAuthAuthorizationServerProvider):
    def __init__(
        self,
        issuer_url: str,
        resource_url: str,
        password: str,
        state_dir: str | Path | None = None,
        store: OAuthStateStore | None = None,
    ) -> None:
        self.issuer_url = issuer_url.rstrip("/")
        self.resource_url = resource_url.rstrip("/")
        self.password = password
        self._store = store or OAuthStateStore(state_dir)
        self._signing_key = self._store.signing_key
        self.pending: dict[str, tuple[OAuthClientInformationFull, AuthorizationParams, float]] = {}

        state = self._store.load()
        self.clients = self._load_models(OAuthClientInformationFull, state.get("clients"))
        self.access = self._load_models(AccessToken, state.get("access"))
        self.refresh = self._load_models(RefreshToken, state.get("refresh"))
        self.codes = self._load_models(AuthorizationCode, state.get("codes"))
        if self._prune_expired():
            self._persist()
        logger.info(
            "OAuth provider ready: state=%s clients=%d access=%d refresh=%d codes=%d",
            self._store.directory, len(self.clients), len(self.access),
            len(self.refresh), len(self.codes),
        )

    # ---- persistence ----------------------------------------------------
    @staticmethod
    def _load_models(model, raw: object) -> dict:
        loaded: dict = {}
        if not isinstance(raw, dict):
            return loaded
        for key, value in raw.items():
            try:
                loaded[str(key)] = model.model_validate(value)
            except Exception as exc:  # noqa: BLE001 - one corrupt record must not kill auth
                logger.warning("Dropping invalid persisted %s record (%s)",
                               model.__name__, type(exc).__name__)
        return loaded

    def _payload(self) -> dict:
        return {
            "schema": SCHEMA,
            "clients": {key: value.model_dump(mode="json")
                        for key, value in self.clients.items()},
            "access": {key: value.model_dump(mode="json")
                       for key, value in self.access.items()},
            "refresh": {key: value.model_dump(mode="json")
                        for key, value in self.refresh.items()},
            "codes": {key: value.model_dump(mode="json")
                      for key, value in self.codes.items()},
            "saved_at": int(time.time()),
        }

    def _persist(self) -> None:
        try:
            self._store.save(self._payload())
        except (OSError, TypeError, ValueError) as exc:
            # Keep serving from memory; the next successful write catches up.
            logger.error(
                "Could not persist OAuth state to %s (%s: %s). Existing sessions "
                "continue, but a restart would lose the latest registrations.",
                self._store.state_path, type(exc).__name__, exc,
            )

    def describe(self) -> dict:
        return self._store.describe()

    def _prune_expired(self) -> bool:
        now = time.time()
        changed = False
        for name, mapping in (("access", self.access), ("refresh", self.refresh),
                              ("codes", self.codes)):
            for key, record in list(mapping.items()):
                expires = getattr(record, "expires_at", None)
                if expires is not None and float(expires) < now:
                    mapping.pop(key, None)
                    changed = True
        return changed

    # ---- signed opaque tokens ------------------------------------------
    def _sign(self, value: str) -> str:
        return hmac.new(self._signing_key, value.encode("utf-8"), hashlib.sha256).hexdigest()

    def _new_token(self, prefix: str) -> str:
        raw = prefix + secrets.token_urlsafe(32)
        return f"{raw}.{self._sign(raw)}"

    def _valid_signature(self, token: str | None, prefix: str) -> bool:
        if not isinstance(token, str) or not token.startswith(prefix):
            return False
        raw, separator, signature = token.rpartition(".")
        if not separator:
            return False
        return hmac.compare_digest(self._sign(raw), signature)

    # ---- client registration (DCR) -------------------------------------
    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        return self.clients.get(client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        if not client_info.client_id:
            client_info.client_id = "client_" + secrets.token_hex(8)
        self.clients[client_info.client_id] = client_info
        self._persist()

    # ---- authorization --------------------------------------------------
    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        request_id = secrets.token_urlsafe(18)
        self.pending[request_id] = (client, params, time.time())
        return f"{self.issuer_url}/oauth/login?rid={request_id}"

    def pending_request(self, request_id: str) -> tuple | None:
        item = self.pending.get(request_id)
        if not item or time.time() - item[2] > AUTH_CODE_TTL:
            self.pending.pop(request_id, None)
            return None
        return item

    def approve(self, request_id: str) -> str | None:
        """Called by the login page after the password check succeeds."""
        item = self.pending.pop(request_id, None)
        if not item:
            return None
        client, params, _ = item
        code = self._new_token("ac_")
        self.codes[code] = AuthorizationCode(
            code=code,
            scopes=list(params.scopes or []),
            expires_at=int(time.time()) + AUTH_CODE_TTL,
            client_id=client.client_id,
            code_challenge=params.code_challenge,
            redirect_uri=str(params.redirect_uri),
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=params.resource or self.resource_url,
            subject="bili-user",
        )
        self._persist()
        query = {"code": code, "iss": self.issuer_url}
        if params.state:
            query["state"] = params.state
        separator = "&" if "?" in str(params.redirect_uri) else "?"
        return f"{params.redirect_uri}{separator}{urlencode(query)}"

    def check_password(self, supplied: str) -> bool:
        if not supplied:
            return False
        return hmac.compare_digest(
            hashlib.sha256(supplied.encode()).digest(),
            hashlib.sha256(self.password.encode()).digest(),
        )

    # ---- codes and tokens ----------------------------------------------
    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        if not self._valid_signature(authorization_code, "ac_"):
            return None
        code = self.codes.get(authorization_code)
        if not code or code.client_id != client.client_id:
            return None
        if code.expires_at < time.time():
            self.codes.pop(authorization_code, None)
            self._persist()
            return None
        return code

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        self.codes.pop(authorization_code.code, None)
        return self._issue_tokens(
            client.client_id, authorization_code.scopes,
            authorization_code.resource or self.resource_url, authorization_code.subject,
        )

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        if not self._valid_signature(refresh_token, "rt_"):
            return None
        token = self.refresh.get(refresh_token)
        if not token or token.client_id != client.client_id:
            return None
        if token.expires_at is not None and token.expires_at < time.time():
            self.refresh.pop(refresh_token, None)
            self._persist()
            return None
        return token

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]
    ) -> OAuthToken:
        self.refresh.pop(refresh_token.token, None)
        return self._issue_tokens(
            client.client_id, scopes or refresh_token.scopes,
            refresh_token.resource or self.resource_url, refresh_token.subject,
        )

    def _issue_tokens(
        self, client_id: str, scopes: list[str], resource: str, subject: str | None
    ) -> OAuthToken:
        now = time.time()
        access = self._new_token("at_")
        refresh = self._new_token("rt_")
        self.access[access] = AccessToken(
            token=access, client_id=client_id, scopes=list(scopes),
            expires_at=int(now) + ACCESS_TOKEN_TTL, resource=resource, subject=subject,
        )
        self.refresh[refresh] = RefreshToken(
            token=refresh, client_id=client_id, scopes=list(scopes),
            expires_at=int(now) + REFRESH_TOKEN_TTL, resource=resource, subject=subject,
        )
        self._persist()
        return OAuthToken(
            access_token=access, token_type="Bearer", expires_in=ACCESS_TOKEN_TTL,
            scope=" ".join(scopes), refresh_token=refresh,
        )

    async def load_access_token(self, token: str) -> AccessToken | None:
        if not self._valid_signature(token, "at_"):
            return None
        record = self.access.get(token)
        if not record:
            return None
        if record.expires_at is not None and record.expires_at < time.time():
            self.access.pop(token, None)
            self._persist()
            return None
        return record

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        self.access.pop(token.token, None)
        self.refresh.pop(token.token, None)
        self._persist()

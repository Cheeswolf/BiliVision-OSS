"""Bearer-token authentication for the public MCP endpoint.

The probe must not be exposed without authentication. Clients send either
``Authorization: Bearer <token>`` or ``X-API-Key: <token>``. ``/healthz`` is
the only unauthenticated path, for local supervision.
"""
from __future__ import annotations

import hmac

from starlette.datastructures import Headers
from starlette.responses import JSONResponse

HEALTH_PATH = "/healthz"


class BearerAuthMiddleware:
    def __init__(self, app, token: str) -> None:
        self.app = app
        self._token = token

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":  # lifespan/websocket pass through
            return await self.app(scope, receive, send)

        if scope.get("path") == HEALTH_PATH:
            response = JSONResponse({"status": "ok"})
            return await response(scope, receive, send)

        headers = Headers(scope=scope)
        supplied = headers.get("authorization", "")
        if supplied.lower().startswith("bearer "):
            supplied = supplied[7:].strip()
        if not supplied:
            supplied = headers.get("x-api-key", "").strip()

        if not supplied or not hmac.compare_digest(supplied, self._token):
            response = JSONResponse(
                {"error": "unauthorized"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            return await response(scope, receive, send)

        return await self.app(scope, receive, send)

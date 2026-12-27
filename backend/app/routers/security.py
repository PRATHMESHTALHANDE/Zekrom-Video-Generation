"""Shared FastAPI dependencies: session-token CSRF guard, strict WS Origin check."""

from __future__ import annotations

import hmac
from fastapi import Header, HTTPException, Request, WebSocket, status

SESSION_COOKIE = "zekrom_session"
ALLOWED_ORIGINS = {
    "http://127.0.0.1:8000",
    "http://localhost:8000",
    "http://127.0.0.1:5173",
    "http://localhost:5173",
}


def allowed_origins_for_port(port: int) -> set[str]:
    return {
        *ALLOWED_ORIGINS,
        f"http://127.0.0.1:{port}",
        f"http://localhost:{port}",
    }


def verify_session_token(
    request: Request,
    x_zekrom_token: str | None = Header(default=None),
) -> None:
    expected = request.app.state.settings.session_token
    if not expected:
        return  # Unset only in direct dev/test mode
    provided = x_zekrom_token or request.cookies.get(SESSION_COOKIE, "")
    if not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "INVALID_SESSION_TOKEN", "message": "Missing or invalid session token."},
        )


def verify_ws_security(ws: WebSocket) -> bool:
    origin = ws.headers.get("origin")
    port = int(ws.app.state.settings.port)
    if origin and origin not in allowed_origins_for_port(port):
        return False
    expected = ws.app.state.settings.session_token
    if not expected:
        return True
    provided = ws.query_params.get("token") or ws.cookies.get(SESSION_COOKIE, "")
    return bool(provided) and hmac.compare_digest(provided, expected)

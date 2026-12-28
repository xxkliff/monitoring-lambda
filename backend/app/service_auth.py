"""Credentials for the two machine endpoints. Never use browser or employee tokens."""
import os
import secrets
from pathlib import Path

from starlette.responses import Response

# The single backend process creates a fresh credential for its local ACP children.
MCP_TOKEN = secrets.token_urlsafe(32)


def metrics_token() -> str:
    path = os.getenv("METRICS_TOKEN_FILE")
    try:
        token = Path(path).read_text(encoding="ascii").strip() if path else os.getenv("METRICS_TOKEN", "")
    except (OSError, UnicodeError):
        return ""
    return token if token.isascii() and len(token) >= 32 and not any(c.isspace() for c in token) else ""


def authorized(scope, token):
    values = [v for k, v in scope["headers"] if k.lower() == b"authorization"]
    return bool(token and len(values) == 1 and secrets.compare_digest(values[0], b"Bearer " + token.encode()))


class InternalMCP:
    """Enforce on the mounted ASGI application, including alternate MCP paths."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and not authorized(scope, MCP_TOKEN):
            return await Response(status_code=404)(scope, receive, send)
        if scope["type"] == "websocket":
            return await send({"type":"websocket.close", "code":1008})
        await self.app(scope, receive, send)

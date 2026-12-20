"""Shared-secret access control for the HTTP transport.

The shared token remains independent of the optional Google OAuth provider.
"""

from __future__ import annotations

import hmac
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

# Declared here rather than imported from an ASGI framework, so this module
# needs nothing beyond the standard library.
Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

_UNAUTHORIZED_BODY = b"Unauthorized"


def normalize_token(raw: str | None) -> str | None:
    """Clean up a token read from configuration.

    Surrounding whitespace is removed, because a secret piped in from a file or
    a shell usually arrives with a trailing newline that no client will send.

    Args:
        raw: The configured value, or None when nothing is configured.

    Returns:
        The usable token, or None when the value is missing or blank.

    Raises:
        ValueError: The token holds characters a client cannot send in an
            ``Authorization`` header (whitespace, control or non-ASCII
            characters). The message does not include the token.
    """
    if raw is None:
        return None
    token = raw.strip()
    if not token:
        return None
    if not token.isascii() or not token.isprintable() or " " in token:
        raise ValueError(
            "the access token must be printable ASCII with no spaces "
            "(for example the output of `openssl rand -hex 32`)"
        )
    return token


class BearerTokenMiddleware:
    """ASGI middleware that lets a request through only with the right bearer token.

    Requests without the shared token receive a plain 401 unless a separate
    OAuth application handles them. Duplicate credentials are always refused.
    Lifespan events pass through, since they come from the server rather than a
    client. Any other connection type (WebSocket) is refused.

    Neither the expected token nor the header a client presented is ever logged
    or echoed back.
    """

    def __init__(self, app: ASGIApp, token: str, *, oauth: ASGIApp | None = None) -> None:
        """Wrap ``app`` so that it requires ``token``.

        Args:
            app: The ASGI application to protect.
            token: The shared secret clients must present.
            oauth: Independently protected OAuth routes for other HTTP requests.

        Raises:
            ValueError: ``token`` is blank or cannot be sent in a header; see
                `normalize_token`.
        """
        normalized = normalize_token(token)
        if normalized is None:
            # An empty expected value would match `Authorization: Bearer `.
            raise ValueError("the access token must not be empty")
        self._app = app
        self._oauth = oauth
        self._token = normalized.encode("ascii")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Handle one ASGI connection."""
        kind = scope["type"]
        if kind == "lifespan":
            await self._app(scope, receive, send)
        elif kind != "http":
            # Closing before accepting makes the server answer the handshake with 403.
            await send({"type": "websocket.close", "code": 1008})
        else:
            values = [v for k, v in scope.get("headers", ()) if k.lower() == b"authorization"]
            # A proxy and the app could disagree on which header to use.
            if len(values) > 1:
                await _send_unauthorized(send)
            elif values and self._authorized(values[0]):
                await self._app(scope, receive, send)
            elif self._oauth is not None:
                await self._oauth(scope, receive, send)
            else:
                await _send_unauthorized(send)

    def _authorized(self, value: bytes) -> bool:
        scheme, _, credentials = value.strip().partition(b" ")
        if scheme.lower() != b"bearer":
            return False
        # Compared as bytes: compare_digest raises on non-ASCII str, and a header
        # can carry any byte.
        return hmac.compare_digest(credentials.strip(), self._token)


async def _send_unauthorized(send: Send) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": 401,
            "headers": [
                (b"content-type", b"text/plain; charset=utf-8"),
                (b"content-length", str(len(_UNAUTHORIZED_BODY)).encode("ascii")),
                (b"www-authenticate", b"Bearer"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": _UNAUTHORIZED_BODY})

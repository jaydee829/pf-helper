"""Validate OAuth access tokens for the hosted rules server."""

import asyncio
import time
from typing import Any

import jwt

SCOPE = "pf:read"


class _KeyClient(jwt.PyJWKClient):
    _retry_after: float = 0

    def fetch_data(self) -> Any:
        """Rate-limit failed fetches too, under PyJWT's signing-key lookup lock."""
        now = time.monotonic()
        if now < self._retry_after:
            raise jwt.PyJWKClientError("Key refresh temporarily unavailable")
        self._retry_after = now + 30
        return super().fetch_data()


class OAuthVerifier:
    """Verify RS256 tokens from one issuer for a fixed set of subjects."""

    def __init__(
        self, *, issuer: str, resource: str, jwks_url: str, subjects: frozenset[str]
    ) -> None:
        """Bind the verifier to the configured issuer, key source and MCP resource."""
        self._issuer = issuer
        self._resource = resource
        self._subjects = subjects
        self._keys = _KeyClient(jwks_url, timeout=3)

    async def verify(self, token: str) -> bool:
        """Check a bearer token without blocking the event loop on JWKS requests."""
        return await asyncio.to_thread(self._verify, token)

    def _verify(self, token: str) -> bool:
        try:
            header = jwt.get_unverified_header(token)
            kid = header.get("kid")
            if header.get("alg") != "RS256" or not isinstance(kid, str) or not kid:
                return False
            key = self._keys.get_signing_key(kid)
            if key.algorithm_name != "RS256":
                return False
            claims = jwt.decode(
                token,
                key,
                algorithms=["RS256"],
                issuer=self._issuer,
                audience=self._resource,
                options={"require": ["exp", "iss", "aud", "sub", "scope"]},
            )
            scope = claims["scope"]
            return (
                claims["sub"] in self._subjects
                and isinstance(scope, str)
                and SCOPE in scope.split(" ")
            )
        except (jwt.PyJWTError, ValueError, TypeError, OverflowError, RecursionError, OSError):
            return False

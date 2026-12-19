"""Verify access tokens against an offline signing key set."""

import asyncio
import json
import threading
import time
from collections.abc import Iterator
from io import BytesIO
from unittest.mock import MagicMock, patch

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm
from starlette.testclient import TestClient

from pf_helper.oauth import OAuthConfig
from pf_helper.oauth_tokens import OAuthVerifier
from pf_helper.server import build_http_app

ISSUER = "https://issuer.example/"
RESOURCE = "https://rules.example/mcp"


@pytest.fixture(scope="module")
def signer() -> rsa.RSAPrivateKey:
    """Generate an ephemeral issuer key."""
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def verifier() -> OAuthVerifier:
    """Restrict access to one owner."""
    return OAuthVerifier(
        issuer=ISSUER, resource=RESOURCE, jwks_url=ISSUER + "keys", subjects=frozenset({"owner"})
    )


@pytest.fixture
def endpoint(signer: rsa.RSAPrivateKey) -> Iterator[MagicMock]:
    """Return a real JWKS payload without network traffic."""
    key = json.loads(RSAAlgorithm.to_jwk(signer.public_key()))
    payload = json.dumps({"keys": [dict(key, kid="current")]}).encode()
    with patch("urllib.request.build_opener") as build:
        fetch = build.return_value.open
        fetch.return_value = BytesIO(payload)
        yield fetch


def _sign(signer: rsa.RSAPrivateKey, kid: str = "current", /, **changes: object) -> str:
    claims: dict[str, object] = dict(
        iss=ISSUER, sub="owner", aud=RESOURCE, scope="openid pf:read", exp=int(time.time()) + 600
    )
    claims.update(changes)
    return jwt.encode(
        {k: v for k, v in claims.items() if v is not None},
        signer,
        algorithm="RS256",
        headers={"kid": kid},
    )


def test_signed_access_token_reaches_mcp(signer: rsa.RSAPrivateKey, endpoint: MagicMock) -> None:
    oauth = OAuthConfig.from_env(
        {
            "PF_HELPER_OAUTH_ISSUER": ISSUER,
            "PF_HELPER_OAUTH_RESOURCE": RESOURCE,
            "PF_HELPER_OAUTH_JWKS_URL": ISSUER + "keys",
            "PF_HELPER_OAUTH_SUBJECTS": "other, owner",
        }
    )
    app = build_http_app(token="shared", oauth=oauth)
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "dc_by_level", "arguments": {"level": 1}},
    }
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        client.headers["Accept"] = "application/json, text/event-stream"
        client.headers["Authorization"] = "Bearer " + _sign(signer)
        response = client.post("/mcp", json=request)
        assert response.status_code == 200
        assert response.json()["result"]["isError"] is False
        client.headers["Authorization"] = "Bearer " + _sign(signer, sub="guest")
        assert client.post("/mcp", json=request).status_code == 401
    endpoint.assert_called_once()


async def test_verifies_off_thread_and_limits_unknown_keys(
    verifier: OAuthVerifier, signer: rsa.RSAPrivateKey, endpoint: MagicMock
) -> None:
    loop_thread = threading.get_ident()

    def check_thread(*args: object, **kwargs: object) -> BytesIO:
        assert threading.get_ident() != loop_thread
        return endpoint.return_value

    endpoint.side_effect = check_thread
    assert await verifier.verify(_sign(signer))
    assert not any(
        await asyncio.gather(*(verifier.verify(_sign(signer, str(i))) for i in range(6)))
    )
    endpoint.assert_called_once()
    assert 0 < endpoint.call_args.kwargs["timeout"] <= 5


@pytest.mark.parametrize(
    "change",
    [
        {"iss": ISSUER.rstrip("/")},
        {"aud": "other"},
        {"sub": "guest"},
        {"scope": "pf:readmore"},
        {"scope": ["pf:read"]},
        {"exp": 0},
        {"exp": None},
        {"exp": []},
        {"scope": None},
        {"nbf": 4102444800},
    ],
)
async def test_rejects_signed_but_unauthorized(
    verifier: OAuthVerifier,
    signer: rsa.RSAPrivateKey,
    endpoint: MagicMock,
    change: dict[str, object],
) -> None:
    assert not await verifier.verify(_sign(signer, **change))


async def test_wrong_signature_and_algorithm(
    verifier: OAuthVerifier, signer: rsa.RSAPrivateKey, endpoint: MagicMock
) -> None:
    assert not await verifier.verify("malformed")
    assert not await verifier.verify(
        jwt.encode({}, "x" * 32, algorithm="HS256", headers={"kid": "current"})
    )
    endpoint.assert_not_called()
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    assert not await verifier.verify(_sign(other))


async def test_outage_does_not_trigger_repeated_fetches(
    verifier: OAuthVerifier, signer: rsa.RSAPrivateKey, endpoint: MagicMock
) -> None:
    endpoint.side_effect = TimeoutError
    for kid in ("first", "second"):
        assert not await verifier.verify(_sign(signer, kid))
    endpoint.assert_called_once()


async def test_malformed_key_set_fails_closed(
    verifier: OAuthVerifier, signer: rsa.RSAPrivateKey, endpoint: MagicMock
) -> None:
    endpoint.return_value = BytesIO(b'{"keys":[null]}')
    assert not await verifier.verify(_sign(signer))

"""Run a real MCP login and refresh with Google and persistent storage offline."""

import base64
import hashlib
import json
import secrets
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from bs4 import BeautifulSoup
from cryptography.fernet import Fernet
from fastmcp.server.auth.oauth_proxy.upstream import AsyncOAuth2Client
from key_value.aio.stores.memory import MemoryStore
from starlette.testclient import TestClient

from pf_helper import server

BASE = "https://rules.example.org"
CB = "https://chatgpt.com/connector_platform_oauth_redirect"
SCOPE = "openid https://www.googleapis.com/auth/userinfo.email"
ACCEPT = {"Accept": "application/json, text/event-stream"}
RPC = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/call",
    "params": {"name": "dc_by_level", "arguments": {"level": 1}},
}


def _settings() -> str:
    return json.dumps(
        {
            "base_url": BASE,
            "client_id": "local-google",
            "client_secret": "private-test-secret",
            "owner_email": "owner@example.org",
            "project": "test-project",
            "signing_key": secrets.token_urlsafe(32),
            "encryption_key": Fernet.generate_key().decode(),
        }
    )


def _client(config: str) -> TestClient:
    app = server.build_http_app(
        token="static", allowed_hosts=["rules.example.org"], google_oauth=config
    )
    return TestClient(app, base_url=BASE, follow_redirects=False)


def test_google_requires_existing_bearer_and_complete_settings() -> None:
    with pytest.raises(ValueError):
        server.build_http_app(token=None, google_oauth=_settings())
    for raw in (
        "",
        "{}",
        "invalid",
        _settings().replace("https:", "http:"),
        _settings().replace("owner@example.org", "*"),
    ):
        with pytest.raises(ValueError) as error:
            server.build_http_app(token="static", google_oauth=raw)
        assert "private-test-secret" not in str(error.value)


def test_shared_token_does_not_need_the_provider() -> None:
    with (
        patch("pf_helper.google_oauth.FirestoreStore", return_value=MemoryStore()),
        _client(_settings()) as c,
    ):
        assert c.post("/mcp", json=RPC, headers=ACCEPT).status_code == 401
        auth = ("Authorization", "Bearer static")
        assert c.post("/mcp", json=RPC, headers=[*ACCEPT.items(), auth, auth]).status_code == 401
        result = c.post("/mcp", json=RPC, headers=[*ACCEPT.items(), auth])
        assert result.json()["result"]["structuredContent"]["dc"] == 15


def _login(c: TestClient) -> tuple[str, str, str]:
    meta = c.get("/.well-known/oauth-protected-resource/mcp").json()
    assert meta["resource"] == BASE + "/mcp"
    auth = c.get("/.well-known/oauth-authorization-server").json()
    assert "S256" in auth["code_challenge_methods_supported"]
    reg = c.post(
        auth["registration_endpoint"],
        json={
            "redirect_uris": [CB],
            "client_name": "Local test",
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "scope": SCOPE,
        },
    )
    assert reg.status_code == 201, reg.text[:300]
    cid = reg.json()["client_id"]
    verifier = secrets.token_urlsafe(48)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    )
    params = {"client_id": cid, "resource": BASE + "/mcp", "redirect_uri": CB}
    a = c.get(
        auth["authorization_endpoint"],
        params=dict(
            params,
            response_type="code",
            scope=SCOPE,
            state="test-state",
            code_challenge=challenge,
            code_challenge_method="S256",
        ),
    )
    assert a.status_code in (302, 303), a.text[:200]
    page = c.get(a.headers["location"])
    fields = {
        str(i["name"]): str(i["value"])
        for i in BeautifulSoup(page.text, "html.parser").select("input[name][value]")
    }
    consent = c.post("/consent", data=dict(fields, action="approve"))
    assert consent.status_code in (302, 303), consent.text[:200]
    upstream = urlsplit(consent.headers["location"])
    assert upstream.hostname == "accounts.google.com"
    query = parse_qs(upstream.query)
    assert "resource" not in query
    fake = {
        "access_token": "fake-access",
        "refresh_token": "fake-refresh",
        "expires_in": 3600,
        "token_type": "Bearer",
        "scope": SCOPE,
    }
    with patch.object(AsyncOAuth2Client, "fetch_token", return_value=fake):
        back = c.get(
            query["redirect_uri"][0],
            params={"code": "demo", "state": query["state"][0]},
        )
    assert back.status_code in (302, 303), back.text[:250]
    assert back.headers["location"].startswith(CB + "?")
    code = parse_qs(urlsplit(back.headers["location"]).query)["code"][0]
    r = c.post(
        auth["token_endpoint"],
        data=dict(
            params,
            grant_type="authorization_code",
            code=code,
            code_verifier=verifier,
        ),
    )
    assert r.status_code == 200, r.text[:220]
    issued = r.json()
    assert issued["access_token"] != "fake-access"

    return cid, issued["access_token"], issued["refresh_token"]


@pytest.mark.parametrize(
    ("owner", "verified", "status"),
    [
        ("owner@example.org", True, 200),
        ("other@example.org", True, 403),
        ("owner@example.org", False, 403),
    ],
)
def test_access_after_restart(owner: str, verified: bool, status: int) -> None:
    config = _settings()
    info = httpx2.Response(
        200,
        json={
            "sub": "demo-user",
            "aud": "local-google",
            "email": owner,
            "email_verified": verified,
            "scope": SCOPE,
            "expires_in": 3600,
        },
    )
    with (
        patch("pf_helper.google_oauth.FirestoreStore", return_value=MemoryStore()),
        patch.object(httpx2.AsyncClient, "get", return_value=info),
    ):
        with _client(config) as first:
            cid, token, refresh = _login(first)
        with _client(config) as c:
            headers = {**ACCEPT, "Authorization": "Bearer " + token}
            resp = c.post("/mcp", json=RPC, headers=headers)
            assert resp.status_code == status
            if status == 200:
                assert resp.json()["result"]["structuredContent"]["dc"] == 15
                tools = c.post(
                    "/mcp",
                    json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                    headers=headers,
                ).json()["result"]["tools"]
                assert len(tools) == 8
                assert all(t["_meta"]["securitySchemes"][0]["type"] == "oauth2" for t in tools)
                with patch.object(
                    AsyncOAuth2Client,
                    "refresh_token",
                    return_value={
                        "access_token": "next-google-token",
                        "expires_in": 3600,
                        "token_type": "Bearer",
                        "scope": SCOPE,
                    },
                ):
                    renewed = c.post(
                        "/token",
                        data={
                            "client_id": cid,
                            "grant_type": "refresh_token",
                            "refresh_token": refresh,
                            "resource": BASE + "/mcp",
                        },
                    )
                assert renewed.status_code == 200
                headers["Authorization"] = "Bearer " + renewed.json()["access_token"]
                assert c.post("/mcp", json=RPC, headers=headers).status_code == 200

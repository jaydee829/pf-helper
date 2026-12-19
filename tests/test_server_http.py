"""HTTP mode: the real streamable-HTTP app driven in-process, and how it starts."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from starlette.testclient import TestClient

from pf_helper import server as srv
from pf_helper.config import Config
from pf_helper.ingest.build import build_index
from pf_helper.ingest.sources import FoundrySource

FIXTURE_PACKS = Path(__file__).parent / "fixtures" / "foundry"
TOKEN = "test-token-0123456789abcdef0123456789"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
OAUTH = {
    "PF_HELPER_OAUTH_ISSUER": "https://id.example.org",
    "PF_HELPER_OAUTH_RESOURCE": "https://pf.example.org/mcp",
    "PF_HELPER_OAUTH_JWKS_URL": "https://id.example.org/keys",
    "PF_HELPER_OAUTH_SUBJECTS": "owner, second",
}
# What a streamable-HTTP client sends; the SDK answers 406 without it.
ACCEPT = {"Accept": "application/json, text/event-stream"}


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch) -> Iterator[None]:
    for var in (srv.TOKEN_ENV, srv.ALLOWED_HOSTS_ENV, srv.PORT_ENV, *OAUTH):
        monkeypatch.delenv(var, raising=False)
    yield
    # Close the module-level retriever so no test leaves a temp index locked.
    srv.configure(Config.from_env())


@pytest.fixture
def index(tmp_path) -> Config:
    cfg = Config(data_dir=tmp_path)
    build_index(cfg, [FoundrySource(FIXTURE_PACKS)])
    srv.configure(cfg)
    return cfg


def _rpc(method: str, params: dict[str, Any] | None = None, *, id: int = 1) -> dict[str, Any]:
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": id, "method": method}
    if params is not None:
        body["params"] = params
    return body


def _call(name: str, arguments: dict[str, Any], *, id: int = 1) -> dict[str, Any]:
    return _rpc("tools/call", {"name": name, "arguments": arguments}, id=id)


_INITIALIZE = _rpc(
    "initialize",
    {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "pytest", "version": "0"},
    },
)


def _client(app, **kwargs: Any) -> TestClient:
    return TestClient(app, base_url="http://127.0.0.1:8000", **kwargs)


def test_initialize_list_and_search_end_to_end(index):
    app = srv.build_http_app(token=TOKEN)
    with _client(app, headers={**AUTH, **ACCEPT}) as client:
        init = client.post("/mcp", json=_INITIALIZE)
        assert init.status_code == 200
        assert init.headers["content-type"].startswith("application/json")
        assert init.json()["result"]["serverInfo"]["name"] == "PF_Helper"
        # Stateless: no session is created, so any instance can take the next request.
        assert "mcp-session-id" not in init.headers

        note = client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
        assert note.status_code == 202

        tools = client.post("/mcp", json=_rpc("tools/list", id=2)).json()["result"]["tools"]
        assert {t["name"] for t in tools} == {
            "search",
            "get_entry",
            "list_entries",
            "dc_by_level",
            "encounter_budget",
            "treasure_by_level",
            "earn_income",
            "roll",
        }

        found = client.post(
            "/mcp",
            json=_call("search", {"query": "status penalty", "category": "condition"}, id=3),
        )
        assert found.status_code == 200
        result = found.json()["result"]
        assert result["isError"] is False
        assert any(hit["name"] == "Frightened" for hit in result["structuredContent"]["result"])

        entry = client.post("/mcp", json=_call("get_entry", {"name": "Frightened"}, id=4))
        assert "status penalty" in entry.json()["result"]["structuredContent"]["result"]["text"]


@pytest.mark.parametrize(
    "path",
    [
        "/.well-known/oauth-protected-resource",
        "/.well-known/oauth-protected-resource/mcp",
        "/.well-known/oauth-authorization-server",
        "/.well-known/openid-configuration",
    ],
)
def test_oauth_discovery_is_answered_not_found_without_a_token(index, path):
    # Seen in the deployed server's log: a hosted client that is refused looks for
    # OAuth sign-in details at these paths. 401 there says "sign in to find out how
    # to sign in"; 404 says what is true, that this server has no OAuth.
    app = srv.build_http_app(token=TOKEN)
    with _client(app, headers=ACCEPT) as client:
        for headers in ({}, AUTH):
            response = client.get(path, headers=headers)
            assert response.status_code == 404
            assert "www-authenticate" not in response.headers
        # Nothing else is let through without the token.
        assert client.get("/.well-known", headers={}).status_code == 401
        assert client.post("/mcp", json=_rpc("tools/list")).status_code == 401
        assert client.post(path, json=_rpc("tools/list")).status_code == 404


def test_requests_without_the_right_token_never_reach_the_server(index):
    app = srv.build_http_app(token=TOKEN)
    with _client(app, headers=ACCEPT) as client:
        for headers in ({}, {"Authorization": "Bearer nope"}, {"Authorization": TOKEN}):
            for response in (
                client.post("/mcp", json=_rpc("tools/list"), headers=headers),
                client.get("/mcp", headers=headers),
                client.get("/", headers=headers),
            ):
                assert response.status_code == 401
                assert response.text == "Unauthorized"
                assert response.headers["www-authenticate"] == "Bearer"
        assert client.post("/mcp", json=_rpc("tools/list"), headers=AUTH).status_code == 200


async def test_get_is_answered_405_at_once_instead_of_opening_a_stream(index):
    # The SDK would answer this GET with an event stream that never ends. On a
    # host that bills while a request is open, a client holding it would keep an
    # instance running for nothing: the server has no messages to push.
    app = srv.build_http_app(token=TOKEN)
    transport = httpx2.ASGITransport(app=app)
    async with (
        srv.mcp.session_manager.run(),
        httpx2.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8000", headers=AUTH
        ) as client,
    ):
        # The timeout is the assertion that nothing is held open.
        async with asyncio.timeout(5):
            response = await client.get("/mcp", headers={"Accept": "text/event-stream"})
            head = await client.head("/mcp")
    assert response.status_code == 405
    assert response.headers["allow"] == "POST"
    assert not response.headers["content-type"].startswith("text/event-stream")
    assert response.json()["error"]["message"].startswith("Method Not Allowed")
    assert (head.status_code, head.headers["allow"]) == (405, "POST")


_MODERN_META = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientInfo": {"name": "pytest", "version": "0"},
    "io.modelcontextprotocol/clientCapabilities": {},
}


def _modern_headers(method: str) -> dict[str, str]:
    # Without these the SDK does not treat the request as 2026-07-28 at all.
    return {"MCP-Protocol-Version": "2026-07-28", "MCP-Method": method}


async def test_listen_is_refused_at_once_instead_of_opening_a_stream(index):
    # Clients on the 2026-07-28 protocol POST `subscriptions/listen` right after
    # connecting, and the SDK answers with an event stream it holds open: the
    # same idle, billed request as the GET stream, by another door. The index
    # never changes while the server runs, so there is nothing to listen for.
    app = srv.build_http_app(token=TOKEN)
    transport = httpx2.ASGITransport(app=app)
    async with (
        srv.mcp.session_manager.run(),
        httpx2.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8000", headers={**AUTH, **ACCEPT}
        ) as client,
    ):
        # The timeout is the assertion that nothing is held open.
        async with asyncio.timeout(5):
            listen = await client.post(
                "/mcp",
                json=_rpc(
                    "subscriptions/listen",
                    {"_meta": _MODERN_META, "notifications": {"toolsListChanged": True}},
                ),
                headers=_modern_headers("subscriptions/listen"),
            )
            discover = await client.post(
                "/mcp",
                json=_rpc("server/discover", {"_meta": _MODERN_META}, id=2),
                headers=_modern_headers("server/discover"),
            )
    assert listen.headers["content-type"].startswith("application/json")
    assert listen.json()["error"]["code"] == -32601
    # Advertising change notifications is what invites the listen in the first place.
    capabilities = discover.json()["result"]["capabilities"]
    assert capabilities["tools"]["listChanged"] is False
    assert not capabilities.get("resources", {}).get("subscribe")


def test_get_without_auth_is_405_only_when_auth_is_off(index):
    with _client(srv.build_http_app(token=None)) as client:
        assert client.get("/mcp").status_code == 405
    with _client(srv.build_http_app(token=TOKEN)) as client:
        # 401, not 405: a stranger is told nothing about the endpoint.
        assert client.get("/mcp").status_code == 401


def test_other_methods_and_paths_are_left_to_the_sdk(index):
    app = srv.build_http_app(token=TOKEN)
    with _client(app, headers={**AUTH, **ACCEPT}) as client:
        # Stateless: there is no session to end, and the SDK says so itself.
        delete = client.delete("/mcp")
        assert delete.status_code == 405
        assert "Session termination" in delete.text
        assert client.get("/elsewhere").status_code == 404
        assert client.post("/mcp", json=_rpc("tools/list")).status_code == 200


def test_no_auth_app_answers_without_a_token(index):
    with _client(srv.build_http_app(token=None), headers=ACCEPT) as client:
        response = client.post("/mcp", json=_rpc("tools/list"))
    assert response.status_code == 200


def test_build_http_app_refuses_a_blank_token():
    with pytest.raises(ValueError):
        srv.build_http_app(token="  ")


def test_unusable_index_is_a_tool_error_over_http_and_unknown_entry_is_not(tmp_path):
    cfg = Config(data_dir=tmp_path)
    srv.configure(cfg)  # no index yet
    app = srv.build_http_app(token=TOKEN)
    with _client(app, headers={**AUTH, **ACCEPT}) as client:
        for request in (
            _call("search", {"query": "frightened"}),
            _call("get_entry", {"name": "Frightened"}),
        ):
            response = client.post("/mcp", json=request)
            # A tool error is a normal answer the model reads, not a transport failure.
            assert response.status_code == 200
            result = response.json()["result"]
            assert result["isError"] is True
            assert "pf-helper setup" in result["content"][0]["text"]
            assert "structuredContent" not in result

        build_index(cfg, [FoundrySource(FIXTURE_PACKS)])
        miss = client.post("/mcp", json=_call("get_entry", {"name": "Does Not Exist"}))
        result = miss.json()["result"]
        assert result["isError"] is False
        assert result["structuredContent"] == {"result": None}


def test_loopback_binding_rejects_a_foreign_host_header(index):
    # The SDK's DNS-rebinding guard, armed because the app is bound to loopback.
    app = srv.build_http_app(token=TOKEN, host="127.0.0.1")
    with _client(app, headers={**AUTH, **ACCEPT}) as client:
        ok = client.post("/mcp", json=_rpc("tools/list"))
        foreign = client.post("/mcp", json=_rpc("tools/list"), headers={"Host": "evil.example"})
    assert ok.status_code == 200
    assert foreign.status_code == 421


def test_allowed_hosts_apply_on_any_binding(index):
    app = srv.build_http_app(
        token=TOKEN, host="0.0.0.0", allowed_hosts=["rules.example.com", "rules.example.com:*"]
    )

    def post(host: str, **extra: str):
        return client.post("/mcp", json=_rpc("tools/list"), headers={"Host": host, **extra})

    with _client(app, headers={**AUTH, **ACCEPT}) as client:
        assert post("rules.example.com").status_code == 200
        assert post("rules.example.com:8443").status_code == 200
        assert post("evil.example").status_code == 421
        assert post("127.0.0.1:8000").status_code == 421
        assert post("rules.example.com", Origin="https://rules.example.com").status_code == 200
        assert post("rules.example.com", Origin="https://evil.example").status_code == 403
        # The token is checked first: a stranger learns nothing about host names.
        stranger = client.post(
            "/mcp", json=_rpc("tools/list"), headers={"Host": "evil.example", "Authorization": ""}
        )
        assert stranger.status_code == 401


def test_any_host_is_accepted_on_a_public_binding_without_an_allow_list(index):
    # The SDK arms its Host check only for loopback bindings; behind a public
    # address the token is the gate unless an allow-list is configured.
    app = srv.build_http_app(token=TOKEN, host="0.0.0.0")
    with _client(app, headers={**AUTH, **ACCEPT}) as client:
        response = client.post(
            "/mcp", json=_rpc("tools/list"), headers={"Host": "whatever.example"}
        )
    assert response.status_code == 200


async def test_overlapping_tool_calls_share_one_index_safely(index):
    # The SDK runs each sync tool on a worker thread, so these overlap for real
    # on the single SQLite connection behind the retriever.
    app = srv.build_http_app(token=TOKEN)

    async def call(client: httpx2.AsyncClient, i: int) -> dict[str, Any]:
        request = (
            _call("search", {"query": "status penalty"}, id=i)
            if i % 2
            else _call("get_entry", {"name": "Frightened"}, id=i)
        )
        response = await client.post("/mcp", json=request)
        assert response.status_code == 200
        return response.json()

    transport = httpx2.ASGITransport(app=app)
    async with (
        srv.mcp.session_manager.run(),
        httpx2.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8000", headers={**AUTH, **ACCEPT}
        ) as client,
    ):
        answers = await asyncio.gather(*(call(client, i) for i in range(1, 41)))

    for i, answer in enumerate(answers, start=1):
        assert answer["id"] == i
        result = answer["result"]
        assert result["isError"] is False, json.dumps(result)[:300]
        payload = result["structuredContent"]["result"]
        if i % 2:
            assert any(hit["name"] == "Frightened" for hit in payload)
        else:
            assert payload["name"] == "Frightened"


# --- starting up ---------------------------------------------------------------


@pytest.fixture
def served(monkeypatch, index) -> dict[str, Any]:
    """Stand in for uvicorn, recording what `main` would have served."""
    import uvicorn

    seen: dict[str, Any] = {}

    def fake_run(app, **kwargs: Any) -> None:
        seen.update(app=app, **kwargs)

    monkeypatch.setattr(uvicorn, "run", fake_run)
    monkeypatch.setenv("PF_HELPER_DATA_DIR", str(index.data_dir))
    return seen


def test_oauth_discovery_and_access(
    served: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, value in OAUTH.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv(srv.TOKEN_ENV, TOKEN)
    srv.main("http")
    path = "/.well-known/oauth-protected-resource/mcp"
    with _client(served["app"], headers=ACCEPT) as client:
        request = _rpc("tools/list")
        denied = client.post("/mcp", json=request)
        assert denied.status_code == 401
        challenge = denied.headers["www-authenticate"]
        assert f'resource_metadata="https://pf.example.org{path}"' in challenge
        assert 'scope="pf:read"' in challenge
        metadata = client.get(path).json()
        assert metadata["resource"] == OAUTH["PF_HELPER_OAUTH_RESOURCE"]
        assert metadata["authorization_servers"] == [OAUTH["PF_HELPER_OAUTH_ISSUER"]]
        assert metadata["scopes_supported"] == ["pf:read"]
        assert client.get("/.well-known/openid-configuration").status_code == 404
        response = client.post("/mcp", json=request, headers=AUTH)
        assert response.status_code == 200
        tools = response.json()["result"]["tools"]
        assert len(tools) == 8
        for tool in tools:
            assert tool["_meta"]["securitySchemes"] == [{"type": "oauth2", "scopes": ["pf:read"]}]
        header = ("Authorization", f"Bearer {TOKEN}")
        assert client.post("/mcp", json=request, headers=[header, header]).status_code == 401
        assert (
            client.post("/mcp", json=request, headers={"Authorization": "Bearer bad"}).status_code
            == 401
        )


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("ISSUER", None),
        ("ISSUER", "https://id.example.org?query"),
        ("JWKS_URL", "http://id.example.org/keys"),
        ("RESOURCE", "https://pf.example.org/"),
        ("RESOURCE", "https://user:pass@pf.example.org/mcp"),
        ("SUBJECTS", " , "),
        ("SUBJECTS", "owner,"),
        ("SUBJECTS", "*"),
    ],
)
def test_invalid_oauth_config_stops_startup(
    served: dict[str, Any], monkeypatch: pytest.MonkeyPatch, setting: str, value: str | None
) -> None:
    for name, original in OAUTH.items():
        candidate = value if name == f"PF_HELPER_OAUTH_{setting}" else original
        if candidate is not None:
            monkeypatch.setenv(name, candidate)
    monkeypatch.setenv(srv.TOKEN_ENV, TOKEN)
    with pytest.raises(SystemExit):
        srv.main("http")
    assert not served


def test_oauth_rejects_no_auth(served: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in OAUTH.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit):
        srv.main("http", no_auth=True)
    assert not served


def test_http_refuses_to_start_without_a_token(served, capsys):
    with pytest.raises(SystemExit) as ei:
        srv.main("http")
    assert ei.value.code == 2
    assert served == {}
    err = capsys.readouterr().err
    assert "PF_HELPER_MCP_TOKEN" in err and "--no-auth" in err


@pytest.mark.parametrize("blank", ["", "   ", "\n"])
def test_http_treats_a_blank_token_as_no_token(served, monkeypatch, blank):
    monkeypatch.setenv(srv.TOKEN_ENV, blank)
    with pytest.raises(SystemExit):
        srv.main("http")
    assert served == {}


def test_http_refuses_a_token_no_client_could_send(served, monkeypatch, capsys):
    monkeypatch.setenv(srv.TOKEN_ENV, "two words")
    with pytest.raises(SystemExit) as ei:
        srv.main("http")
    assert ei.value.code == 2
    assert served == {}
    assert "two words" not in capsys.readouterr().err


def test_http_serves_behind_the_token_from_the_environment(served, monkeypatch, capsys, caplog):
    monkeypatch.setenv(srv.TOKEN_ENV, f"{TOKEN}\n")
    monkeypatch.setenv(srv.PORT_ENV, "8123")
    with caplog.at_level(logging.DEBUG):
        srv.main("http")
    assert (served["host"], served["port"]) == ("127.0.0.1", 8123)
    with _client(served["app"], headers=ACCEPT) as client:
        assert client.post("/mcp", json=_rpc("tools/list")).status_code == 401
        assert client.post("/mcp", json=_rpc("tools/list"), headers=AUTH).status_code == 200
    captured = capsys.readouterr()
    assert TOKEN not in captured.out + captured.err + caplog.text


def test_port_and_host_arguments_win_over_the_environment(served, monkeypatch):
    monkeypatch.setenv(srv.TOKEN_ENV, TOKEN)
    monkeypatch.setenv(srv.PORT_ENV, "8123")
    srv.main("http", host="0.0.0.0", port=9001)
    assert (served["host"], served["port"]) == ("0.0.0.0", 9001)


def test_port_falls_back_when_the_environment_has_none(served, monkeypatch):
    monkeypatch.setenv(srv.TOKEN_ENV, TOKEN)
    srv.main("http")
    assert served["port"] == srv.DEFAULT_HTTP_PORT


@pytest.mark.parametrize("bad", ["http", "0", "70000", "-1"])
def test_a_bad_port_in_the_environment_stops_startup(served, monkeypatch, capsys, bad):
    monkeypatch.setenv(srv.TOKEN_ENV, TOKEN)
    monkeypatch.setenv(srv.PORT_ENV, bad)
    with pytest.raises(SystemExit) as ei:
        srv.main("http")
    assert ei.value.code == 2
    assert served == {}


def test_no_auth_serves_openly_and_warns_on_a_public_binding(served, caplog):
    with caplog.at_level(logging.WARNING, logger="pf_helper.server"):
        srv.main("http", host="0.0.0.0", no_auth=True)
    assert "no access control" in caplog.text
    with _client(served["app"], headers=ACCEPT) as client:
        assert client.post("/mcp", json=_rpc("tools/list")).status_code == 200


def test_no_auth_with_a_token_set_is_refused_as_ambiguous(served, monkeypatch, capsys):
    monkeypatch.setenv(srv.TOKEN_ENV, TOKEN)
    with pytest.raises(SystemExit) as ei:
        srv.main("http", no_auth=True)
    assert ei.value.code == 2
    assert served == {}
    assert TOKEN not in capsys.readouterr().err


def test_allowed_hosts_come_from_the_environment(served, monkeypatch):
    monkeypatch.setenv(srv.TOKEN_ENV, TOKEN)
    monkeypatch.setenv(srv.ALLOWED_HOSTS_ENV, " rules.example.com , rules.example.com:* ,")
    srv.main("http", host="0.0.0.0")
    with _client(served["app"], headers={**AUTH, **ACCEPT}) as client:
        ok = client.post("/mcp", json=_rpc("tools/list"), headers={"Host": "rules.example.com"})
        bad = client.post("/mcp", json=_rpc("tools/list"), headers={"Host": "other.example"})
    assert (ok.status_code, bad.status_code) == (200, 421)


def test_a_url_in_allowed_hosts_stops_startup(served, monkeypatch, capsys):
    # It could never equal a Host header, so it would lock every client out.
    monkeypatch.setenv(srv.TOKEN_ENV, TOKEN)
    monkeypatch.setenv(srv.ALLOWED_HOSTS_ENV, "https://rules.example.com/mcp")
    with pytest.raises(SystemExit) as ei:
        srv.main("http")
    assert ei.value.code == 2
    assert served == {}


def test_http_exits_when_the_index_is_missing(monkeypatch, tmp_path, capsys):
    import uvicorn

    monkeypatch.setattr(uvicorn, "run", lambda *a, **kw: pytest.fail("must not serve"))
    monkeypatch.setenv("PF_HELPER_DATA_DIR", str(tmp_path))
    monkeypatch.setenv(srv.TOKEN_ENV, TOKEN)
    with pytest.raises(SystemExit) as ei:
        srv.main("http")
    assert ei.value.code == 1
    assert "pf-helper setup" in capsys.readouterr().err


# --- stdio stays as it was ------------------------------------------------------


def test_stdio_is_the_default_and_needs_no_token(monkeypatch, index):
    ran: list[tuple] = []
    monkeypatch.setattr(srv.mcp, "run", lambda *a, **kw: ran.append((a, kw)))
    monkeypatch.setenv("PF_HELPER_DATA_DIR", str(index.data_dir))
    srv.main()
    assert ran == [((), {})]


@pytest.mark.parametrize("kwargs", [{"host": "0.0.0.0"}, {"port": 9000}, {"no_auth": True}])
def test_http_only_options_are_refused_on_stdio(monkeypatch, index, capsys, kwargs):
    # Otherwise `serve --port 9000` would sit on stdio looking as if it were listening.
    monkeypatch.setattr(srv.mcp, "run", lambda *a, **kw: pytest.fail("must not serve"))
    with pytest.raises(SystemExit) as ei:
        srv.main("stdio", **kwargs)
    assert ei.value.code == 2
    assert "--transport http" in capsys.readouterr().err

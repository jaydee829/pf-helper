"""The bearer-token gate in front of the HTTP transport, driven as raw ASGI."""

from __future__ import annotations

import logging

import pytest

from pf_helper.http_auth import BearerTokenMiddleware, normalize_token

TOKEN = "s3cret-token-for-tests-0123456789"


class _Inner:
    """Stands in for the MCP app: records what reached it and answers 200."""

    def __init__(self) -> None:
        self.scopes: list[dict] = []

    async def __call__(self, scope, receive, send) -> None:
        self.scopes.append(scope)
        if scope["type"] == "http":
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})


async def _request(
    headers: list[tuple[bytes, bytes]], *, scope_type: str = "http", token: str = TOKEN
) -> tuple[_Inner, list[dict]]:
    inner = _Inner()
    sent: list[dict] = []

    async def receive() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict) -> None:
        sent.append(message)

    scope = {"type": scope_type, "method": "POST", "path": "/mcp", "headers": headers}
    await BearerTokenMiddleware(inner, token)(scope, receive, send)
    return inner, sent


def _status(sent: list[dict]) -> int:
    return next(m["status"] for m in sent if m["type"] == "http.response.start")


async def test_correct_token_reaches_the_app():
    inner, sent = await _request([(b"authorization", f"Bearer {TOKEN}".encode())])
    assert len(inner.scopes) == 1
    assert _status(sent) == 200


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param([], id="no header"),
        pytest.param([(b"authorization", b"Bearer wrong")], id="wrong token"),
        pytest.param([(b"authorization", b"Bearer " + TOKEN.encode() + b"x")], id="token plus one"),
        pytest.param([(b"authorization", b"Bearer " + TOKEN.encode()[:-1])], id="token prefix"),
        pytest.param([(b"authorization", b"Bearer")], id="scheme only"),
        pytest.param([(b"authorization", b"Bearer ")], id="empty credentials"),
        pytest.param([(b"authorization", b"")], id="empty header"),
        pytest.param([(b"authorization", TOKEN.encode())], id="no scheme"),
        pytest.param([(b"authorization", b"Basic " + TOKEN.encode())], id="other scheme"),
        pytest.param([(b"authorization", b"Bearer\xff " + TOKEN.encode())], id="non-ascii scheme"),
        pytest.param([(b"authorization", b"Bearer caf\xc3\xa9\xff\xfe")], id="non-ascii token"),
        pytest.param([(b"x-authorization", f"Bearer {TOKEN}".encode())], id="other header name"),
        pytest.param(
            [
                (b"authorization", b"Bearer wrong"),
                (b"authorization", f"Bearer {TOKEN}".encode()),
            ],
            id="two headers, one right",
        ),
    ],
)
async def test_anything_else_gets_a_plain_401(headers):
    inner, sent = await _request(headers)
    assert inner.scopes == []
    assert _status(sent) == 401
    start = sent[0]
    assert dict(start["headers"])[b"www-authenticate"] == b"Bearer"
    assert dict(start["headers"])[b"content-type"].startswith(b"text/plain")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    assert body == b"Unauthorized"


@pytest.mark.parametrize("scheme", ["bearer", "BEARER", "bEaReR"])
async def test_scheme_is_case_insensitive(scheme):
    # RFC 9110: the auth scheme is case-insensitive, and some clients lower-case it.
    inner, sent = await _request([(b"authorization", f"{scheme} {TOKEN}".encode())])
    assert _status(sent) == 200


async def test_header_name_case_and_extra_spaces_are_tolerated():
    inner, sent = await _request([(b"Authorization", f"  Bearer   {TOKEN}  ".encode())])
    assert _status(sent) == 200


async def test_lifespan_passes_through_untouched():
    # The MCP app starts its session manager in the lifespan; swallowing it would
    # leave every later request failing.
    inner, sent = await _request([], scope_type="lifespan")
    assert [s["type"] for s in inner.scopes] == ["lifespan"]
    assert sent == []


async def test_websocket_is_refused_without_reaching_the_app():
    inner, sent = await _request([], scope_type="websocket")
    assert inner.scopes == []
    assert sent == [{"type": "websocket.close", "code": 1008}]


async def test_neither_the_token_nor_the_presented_header_is_logged(caplog):
    with caplog.at_level(logging.DEBUG):
        await _request([(b"authorization", b"Bearer presented-but-wrong")])
        await _request([(b"authorization", f"Bearer {TOKEN}".encode())])
    assert TOKEN not in caplog.text
    assert "presented-but-wrong" not in caplog.text


@pytest.mark.parametrize("bad", ["", "   ", "\n"])
def test_middleware_refuses_an_empty_token(bad):
    # An empty expected token would otherwise match `Authorization: Bearer `.
    with pytest.raises(ValueError):
        BearerTokenMiddleware(_Inner(), bad)


def test_normalize_token_strips_the_newline_a_secret_file_adds():
    assert normalize_token(f"{TOKEN}\n") == TOKEN
    assert normalize_token(f"  {TOKEN}\r\n") == TOKEN


@pytest.mark.parametrize("raw", [None, "", "  ", "\n"])
def test_normalize_token_treats_blank_as_unset(raw):
    assert normalize_token(raw) is None


@pytest.mark.parametrize("raw", ["two words", "café-token", "tab\tinside", "ctl\x00"])
def test_normalize_token_rejects_what_a_header_cannot_carry(raw):
    with pytest.raises(ValueError) as ei:
        normalize_token(raw)
    assert raw not in str(ei.value)

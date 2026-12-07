"""`deploy/gcp/entrypoint.py`, run against a fake metadata server and a fake secrets API.

Nothing here talks to Google Cloud. One local HTTP server plays both services; the
entrypoint is pointed at it by replacing its two root addresses. The process is never
really replaced: `os.execvpe` is swapped for a recorder.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType

import pytest

ENTRYPOINT = Path(__file__).resolve().parent.parent / "deploy" / "gcp" / "entrypoint.py"

PROJECT = "demo-project"
ACCESS_TOKEN = "ya29.SENTINEL-ACCESS-TOKEN-do-not-print"
DISCORD_VALUE = "SENTINEL-DISCORD-TOKEN-0123456789"
CLAUDE_VALUE = "sk-ant-oat01-SENTINEL-CLAUDE-TOKEN"
MAPPING = "DISCORD_BOT_TOKEN=discord-bot-token,CLAUDE_CODE_OAUTH_TOKEN=claude-oauth-token"


def _load() -> ModuleType:
    """Import the entrypoint from its file: `deploy/gcp/` is not a package."""
    spec = importlib.util.spec_from_file_location("pf_helper_gcp_entrypoint", ENTRYPOINT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeGoogle:
    """A metadata server and a Secret Manager API on one local port.

    Attributes:
        secrets: Secret name to the bytes its latest version holds.
        errors: Secret name to `(HTTP status, API status word)` to answer instead.
        requests: `(path, headers)` for every request received, in order.
        metadata_up: False makes every metadata path answer 503.
    """

    def __init__(self) -> None:
        """Start serving on a free loopback port."""
        self.secrets: dict[str, bytes] = {
            "discord-bot-token": DISCORD_VALUE.encode(),
            "claude-oauth-token": CLAUDE_VALUE.encode(),
        }
        self.errors: dict[str, tuple[int, str]] = {}
        self.requests: list[tuple[str, dict[str, str]]] = []
        self.metadata_up = True
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 - the name http.server calls
                fake.requests.append((self.path, dict(self.headers.items())))
                status, body = fake.answer(self.path, self.headers)
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                if status in (301, 302, 307, 308):
                    self.send_header("Location", f"{fake.root}/elsewhere")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: object) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        self.root = f"http://127.0.0.1:{self._server.server_address[1]}"

    def answer(self, path: str, headers) -> tuple[int, bytes]:
        """The status and body for one request."""
        if path.startswith("/computeMetadata/v1/"):
            # The real server refuses a request without this header.
            if headers.get("Metadata-Flavor") != "Google":
                return 403, b"Missing Metadata-Flavor:Google header."
            if not self.metadata_up:
                return 503, b"Service Unavailable"
            if path.endswith("/instance/service-accounts/default/token"):
                token = {"access_token": ACCESS_TOKEN, "expires_in": 3599, "token_type": "Bearer"}
                return 200, json.dumps(token).encode()
            if path.endswith("/project/project-id"):
                return 200, PROJECT.encode()
            return 404, b"Not Found"

        prefix = f"/v1/projects/{PROJECT}/secrets/"
        suffix = "/versions/latest:access"
        if path.startswith(prefix) and path.endswith(suffix):
            name = path[len(prefix) : -len(suffix)]
            if headers.get("Authorization") != f"Bearer {ACCESS_TOKEN}":
                return 401, self._error(401, "UNAUTHENTICATED", name)
            if name in self.errors:
                status, word = self.errors[name]
                return status, self._error(status, word, name)
            if name not in self.secrets:
                return 404, self._error(404, "NOT_FOUND", name)
            payload = {
                "name": f"projects/1234/secrets/{name}/versions/7",
                "payload": {"data": base64.b64encode(self.secrets[name]).decode()},
            }
            return 200, json.dumps(payload).encode()
        return 404, b"{}"

    def _error(self, status: int, word: str, name: str) -> bytes:
        # A hostile or buggy API echoing credentials back: nothing from an error body
        # except the status word may reach the log.
        message = f"Secret [{name}] failed for Bearer {ACCESS_TOKEN} {DISCORD_VALUE}"
        return json.dumps({"error": {"code": status, "message": message, "status": word}}).encode()

    def secret_requests(self) -> list[str]:
        """The secret names asked for, in order."""
        return [
            path.split("/secrets/")[1].split("/")[0]
            for path, _ in self.requests
            if "/secrets/" in path
        ]

    def close(self) -> None:
        """Stop the server."""
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def google() -> Iterator[FakeGoogle]:
    fake = FakeGoogle()
    yield fake
    fake.close()


class Harness:
    """The entrypoint module wired to the fake, with `exec` recorded instead of done."""

    def __init__(self, module: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
        """Replace `os.execvpe` inside `module`.

        Args:
            module: The loaded entrypoint.
            monkeypatch: Undoes the replacement after the test.
        """
        self.module = module
        self.execs: list[tuple[str, list[str], dict[str, str]]] = []
        self.exec_error: OSError | None = None
        monkeypatch.setattr(module.os, "execvpe", self._execvpe)

    def _execvpe(self, file: str, args: list[str], env: dict[str, str]) -> None:
        if self.exec_error is not None:
            raise self.exec_error
        self.execs.append((file, list(args), dict(env)))

    def run(self, *command: str) -> int:
        """Run `main` with `command`; the exit status, 0 when it reached `exec`."""
        try:
            self.module.main(["entrypoint.py", *command])
        except SystemExit as exc:
            return exc.code if isinstance(exc.code, int) else 1
        return 0


@pytest.fixture
def harness(google: FakeGoogle, monkeypatch: pytest.MonkeyPatch) -> Harness:
    module = _load()
    monkeypatch.setattr(module, "METADATA_ROOT", f"{google.root}/computeMetadata/v1")
    monkeypatch.setattr(module, "SECRET_MANAGER_ROOT", f"{google.root}/v1")
    for name in ("DISCORD_BOT_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "PF_HELPER_GCP_SECRETS"):
        monkeypatch.delenv(name, raising=False)
    return Harness(module, monkeypatch)


def _assert_no_secret(text: str) -> None:
    for value in (ACCESS_TOKEN, DISCORD_VALUE, CLAUDE_VALUE):
        assert value not in text
    assert base64.b64encode(DISCORD_VALUE.encode()).decode() not in text


# --- the real addresses --------------------------------------------------------------


def test_the_defaults_are_the_documented_google_addresses():
    module = _load()
    assert module.METADATA_ROOT == "http://metadata.google.internal/computeMetadata/v1"
    assert module.SECRET_MANAGER_ROOT == "https://secretmanager.googleapis.com/v1"


def test_the_entrypoint_uses_only_the_standard_library():
    # It runs in the generic bot image, which must not gain a dependency for one host.
    source = ENTRYPOINT.read_text(encoding="utf-8")
    imported = {
        line.split()[1].split(".")[0]
        for line in source.splitlines()
        if line.startswith(("import ", "from "))
    }
    assert imported <= {"__future__", "base64", "binascii", "collections", "json", "os", "sys"} | {
        "urllib",
        "typing",
    }


# --- the happy path ------------------------------------------------------------------


def test_secrets_are_fetched_and_the_command_is_execed_with_them(
    harness: Harness, google: FakeGoogle, monkeypatch, capsys
):
    monkeypatch.setenv("PF_HELPER_GCP_SECRETS", MAPPING)
    monkeypatch.setenv("PF_HELPER_STATE_DIR", "/state")

    assert harness.run("pf-helper", "bot") == 0

    ((file, argv, env),) = harness.execs
    # The process is replaced, not wrapped: the bot must receive the stop signal itself.
    assert file == "pf-helper"
    assert argv == ["pf-helper", "bot"]
    assert env["DISCORD_BOT_TOKEN"] == DISCORD_VALUE
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == CLAUDE_VALUE
    assert env["PF_HELPER_STATE_DIR"] == "/state"

    assert google.secret_requests() == ["discord-bot-token", "claude-oauth-token"]
    token_requests = [path for path, _ in google.requests if path.endswith("/token")]
    assert len(token_requests) == 1
    for path, headers in google.requests:
        if "/computeMetadata/" in path:
            assert headers.get("Metadata-Flavor") == "Google"
            # The access token is for the secrets API only.
            assert "Authorization" not in headers

    captured = capsys.readouterr()
    _assert_no_secret(captured.out + captured.err)
    # What it did is still said, by name.
    assert "DISCORD_BOT_TOKEN" in captured.err
    assert "discord-bot-token" in captured.err


def test_surrounding_whitespace_from_a_pasted_value_is_dropped(
    harness: Harness, google: FakeGoogle, monkeypatch
):
    # `Get-Clipboard | gcloud secrets versions add ...` stores a trailing CRLF.
    google.secrets["discord-bot-token"] = f"{DISCORD_VALUE}\r\n".encode()
    monkeypatch.setenv("PF_HELPER_GCP_SECRETS", "DISCORD_BOT_TOKEN=discord-bot-token")
    assert harness.run("pf-helper", "bot") == 0
    assert harness.execs[0][2]["DISCORD_BOT_TOKEN"] == DISCORD_VALUE


def test_a_variable_that_is_already_set_is_left_alone(
    harness: Harness, google: FakeGoogle, monkeypatch
):
    monkeypatch.setenv("PF_HELPER_GCP_SECRETS", MAPPING)
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "set-by-the-host")
    assert harness.run("pf-helper", "bot") == 0
    env = harness.execs[0][2]
    assert env["DISCORD_BOT_TOKEN"] == "set-by-the-host"
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == CLAUDE_VALUE
    assert google.secret_requests() == ["claude-oauth-token"]


@pytest.mark.parametrize("value", [None, "", "  "])
def test_without_a_mapping_the_command_runs_and_nothing_is_fetched(
    harness: Harness, google: FakeGoogle, monkeypatch, value
):
    if value is not None:
        monkeypatch.setenv("PF_HELPER_GCP_SECRETS", value)
    assert harness.run("pf-helper", "bot") == 0
    assert harness.execs[0][1] == ["pf-helper", "bot"]
    assert google.requests == []


def test_every_variable_already_set_means_no_request_at_all(
    harness: Harness, google: FakeGoogle, monkeypatch
):
    monkeypatch.setenv("PF_HELPER_GCP_SECRETS", MAPPING)
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "a")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "b")
    assert harness.run("pf-helper", "bot") == 0
    assert google.requests == []


# --- failures: loud, specific, and silent about values -------------------------------


def _failure(harness: Harness, capsys) -> str:
    """Run the bot command, expect a refusal, and return the one line it printed."""
    assert harness.run("pf-helper", "bot") == 1
    assert harness.execs == []
    captured = capsys.readouterr()
    assert captured.out == ""
    _assert_no_secret(captured.err)
    assert "Traceback" not in captured.err
    lines = captured.err.strip().splitlines()
    return lines[-1]


def test_a_missing_secret_stops_the_start_and_names_it(
    harness: Harness, google: FakeGoogle, monkeypatch, capsys
):
    del google.secrets["claude-oauth-token"]
    monkeypatch.setenv("PF_HELPER_GCP_SECRETS", MAPPING)
    line = _failure(harness, capsys)
    assert "claude-oauth-token" in line
    assert "CLAUDE_CODE_OAUTH_TOKEN" in line
    assert "NOT_FOUND" in line
    assert "gcloud secrets versions add claude-oauth-token" in line


def test_permission_denied_names_the_role_to_grant(
    harness: Harness, google: FakeGoogle, monkeypatch, capsys
):
    google.errors["discord-bot-token"] = (403, "PERMISSION_DENIED")
    monkeypatch.setenv("PF_HELPER_GCP_SECRETS", MAPPING)
    line = _failure(harness, capsys)
    assert "discord-bot-token" in line
    assert "PERMISSION_DENIED" in line
    assert "roles/secretmanager.secretAccessor" in line


def test_a_disabled_latest_version_is_explained(
    harness: Harness, google: FakeGoogle, monkeypatch, capsys
):
    google.errors["discord-bot-token"] = (400, "FAILED_PRECONDITION")
    monkeypatch.setenv("PF_HELPER_GCP_SECRETS", MAPPING)
    line = _failure(harness, capsys)
    assert "FAILED_PRECONDITION" in line
    assert "disabled or destroyed" in line


def test_a_server_error_reports_the_status_and_nothing_from_the_body(
    harness: Harness, google: FakeGoogle, monkeypatch, capsys
):
    # The fake's error body repeats the access token and a secret value.
    google.errors["discord-bot-token"] = (500, "INTERNAL")
    monkeypatch.setenv("PF_HELPER_GCP_SECRETS", MAPPING)
    line = _failure(harness, capsys)
    assert "500" in line
    assert "failed for" not in line


def test_a_failure_on_the_second_secret_does_not_print_the_first(
    harness: Harness, google: FakeGoogle, monkeypatch, capsys
):
    google.errors["claude-oauth-token"] = (403, "PERMISSION_DENIED")
    monkeypatch.setenv("PF_HELPER_GCP_SECRETS", MAPPING)
    _failure(harness, capsys)
    assert google.secret_requests() == ["discord-bot-token", "claude-oauth-token"]


@pytest.mark.parametrize(
    ("stored", "problem"),
    [
        (b"", "empty"),
        (b"  \n", "empty"),
        (f"{DISCORD_VALUE}\nsecond-line".encode(), "line break"),
        (DISCORD_VALUE.encode() + b"\x00tail", "NUL"),
        (DISCORD_VALUE.encode() + b"\xff\xfe", "UTF-8"),
    ],
)
def test_an_unusable_value_is_refused_without_being_shown(
    harness: Harness, google: FakeGoogle, monkeypatch, capsys, stored, problem
):
    google.secrets["discord-bot-token"] = stored
    monkeypatch.setenv("PF_HELPER_GCP_SECRETS", MAPPING)
    line = _failure(harness, capsys)
    assert "discord-bot-token" in line
    assert problem in line
    assert "second-line" not in line


def test_the_metadata_server_being_unavailable_is_said_plainly(
    harness: Harness, google: FakeGoogle, monkeypatch, capsys
):
    google.metadata_up = False
    monkeypatch.setenv("PF_HELPER_GCP_SECRETS", MAPPING)
    line = _failure(harness, capsys)
    assert "metadata server" in line
    assert "503" in line
    assert google.secret_requests() == []


def test_no_metadata_server_at_all_is_said_plainly(harness: Harness, monkeypatch, capsys):
    # A closed port: what the script meets when it is run somewhere other than the VM.
    monkeypatch.setattr(harness.module, "METADATA_ROOT", "http://127.0.0.1:9/computeMetadata/v1")
    monkeypatch.setenv("PF_HELPER_GCP_SECRETS", MAPPING)
    line = _failure(harness, capsys)
    assert "metadata server" in line


def test_a_redirect_is_refused_rather_than_followed_with_the_token(
    harness: Harness, google: FakeGoogle, monkeypatch, capsys
):
    # urllib would resend the Authorization header to wherever a redirect points.
    google.errors["discord-bot-token"] = (302, "FOUND")
    monkeypatch.setenv("PF_HELPER_GCP_SECRETS", MAPPING)
    line = _failure(harness, capsys)
    assert "302" in line
    assert not any(path == "/elsewhere" for path, _ in google.requests)


@pytest.mark.parametrize(
    "mapping",
    [
        "DISCORD_BOT_TOKEN",
        "DISCORD_BOT_TOKEN=",
        "=discord-bot-token",
        "DISCORD BOT=discord-bot-token",
        "DISCORD_BOT_TOKEN=projects/other/secrets/x",
        "DISCORD_BOT_TOKEN=discord-bot-token,DISCORD_BOT_TOKEN=other",
        "DISCORD_BOT_TOKEN=discord-bot-token,,",
    ],
)
def test_a_malformed_mapping_is_refused_before_any_request(
    harness: Harness, google: FakeGoogle, monkeypatch, capsys, mapping
):
    monkeypatch.setenv("PF_HELPER_GCP_SECRETS", mapping)
    line = _failure(harness, capsys)
    assert "PF_HELPER_GCP_SECRETS" in line
    assert google.requests == []


def test_no_command_is_an_error(harness: Harness, monkeypatch, capsys):
    monkeypatch.setenv("PF_HELPER_GCP_SECRETS", MAPPING)
    assert harness.run() == 1
    assert "no command" in capsys.readouterr().err
    assert harness.execs == []


def test_a_command_that_cannot_start_is_reported_without_the_environment(
    harness: Harness, monkeypatch, capsys
):
    monkeypatch.setenv("PF_HELPER_GCP_SECRETS", MAPPING)
    harness.exec_error = FileNotFoundError(2, "No such file or directory")
    assert harness.run("pf-helper", "bot") == 1
    captured = capsys.readouterr()
    _assert_no_secret(captured.err)
    assert "pf-helper" in captured.err
    assert "Traceback" not in captured.err


def test_errors_carry_no_secret_in_their_text_or_chain(
    harness: Harness, google: FakeGoogle, monkeypatch
):
    # An uncaught exception would be printed with its chain, so the chain must be clean
    # even though `main` catches this one.
    google.secrets["claude-oauth-token"] = f"{CLAUDE_VALUE}\nx".encode()
    module = harness.module
    with pytest.raises(module.EntrypointError) as caught:
        module.fetch_secrets(module.parse_mapping(MAPPING), {})
    exc: BaseException | None = caught.value
    while exc is not None:
        _assert_no_secret(f"{exc!r} {exc}")
        exc = exc.__cause__ or exc.__context__

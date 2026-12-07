"""Container entrypoint for the bot on Google Compute Engine: fetch secrets, then exec.

`deploy/gcp/Dockerfile` puts this in front of the generic bot image's command. It is not
part of the `pf_helper` package, which reads credentials from environment variables and
knows nothing about where they come from.

`PF_HELPER_GCP_SECRETS` maps environment variables to Secret Manager secrets::

    DISCORD_BOT_TOKEN=discord-bot-token,CLAUDE_CODE_OAUTH_TOKEN=claude-oauth-token

For each variable that is not already set, the latest version of the secret is read with
the VM's own service account (a token from the metadata server, then the Secret Manager
REST API) and placed in the environment. The process then replaces itself with the
command it was given, so the bot is the process that receives the container's stop
signal. Nothing is written to disk, and a value never appears in instance metadata, in
`docker inspect` or in anything this script prints.

Standard library only, on purpose: the image must not gain a dependency for one host.

Run on a real VM on 2026-12-07 (rollout Phase 5): from inside the container, on
Docker's bridge network, the metadata server answered, both secrets were read and the
bot started as the command. UNVERIFIED against the real services: the error answers,
which only the tests' stand-ins have produced. See README.md in this directory.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from typing import NoReturn

SECRETS_ENV = "PF_HELPER_GCP_SECRETS"
METADATA_ROOT = "http://metadata.google.internal/computeMetadata/v1"
SECRET_MANAGER_ROOT = "https://secretmanager.googleapis.com/v1"

# The container is restarted by the host when this script fails, so a slow answer is
# better cut short than waited on.
_TIMEOUT_SECONDS = 15

_NAME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")
_SECRET_CHARS = _NAME_CHARS | {"-"}


class EntrypointError(Exception):
    """A reason the command cannot be started. Its text never holds a secret value."""


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """Turn a redirect into an error.

    urllib repeats request headers at the address a redirect names, which would hand the
    access token to whatever that address is. Neither endpoint redirects in normal use.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# ProxyHandler({}): proxy settings in the environment must not route the metadata
# request, or the token, through another host.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirects())


def parse_mapping(raw: str) -> dict[str, str]:
    """Parse `VARIABLE=secret-name,...` into a dictionary, in the order given.

    Args:
        raw: The value of `PF_HELPER_GCP_SECRETS`. Blank means no secrets.

    Returns:
        Environment variable name to secret name.

    Raises:
        EntrypointError: An entry is malformed, or a variable is named twice.
    """
    mapping: dict[str, str] = {}
    if not raw.strip():
        return mapping
    for entry in raw.split(","):
        variable, separator, secret = (part.strip() for part in entry.partition("="))
        if (
            not separator
            or not variable
            or not secret
            or not set(variable) <= _NAME_CHARS
            or not set(secret) <= _SECRET_CHARS
        ):
            raise EntrypointError(
                f"{SECRETS_ENV} must look like VARIABLE=secret-name,VARIABLE=secret-name "
                f"(letters, digits, '_' and, in secret names, '-'); cannot read {entry.strip()!r}"
            )
        if variable in mapping:
            raise EntrypointError(f"{SECRETS_ENV} names the variable {variable} twice")
        mapping[variable] = secret
    return mapping


def _get(url: str, headers: Mapping[str, str]) -> tuple[int, bytes]:
    """GET `url` and return the status and body, for any HTTP status.

    Returns:
        `(status, body)`. A status of 0 means no HTTP answer arrived, and the body is
        then a short reason that holds nothing from the request.
    """
    request = urllib.request.Request(url, headers=dict(headers), method="GET")
    try:
        with _OPENER.open(request, timeout=_TIMEOUT_SECONDS) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        with error:
            return error.code, error.read()
    except (urllib.error.URLError, OSError) as error:
        reason = getattr(error, "reason", error)
        return 0, type(reason).__name__.encode()


def _metadata(path: str) -> str:
    """Read one value from the metadata server.

    Raises:
        EntrypointError: The server did not answer with 200.
    """
    status, body = _get(f"{METADATA_ROOT}/{path}", {"Metadata-Flavor": "Google"})
    if status != 200:
        detail = f"HTTP {status}" if status else f"no answer ({body.decode(errors='replace')})"
        raise EntrypointError(
            f"the metadata server did not answer for {path}: {detail}. This entrypoint only "
            f"works on a Compute Engine VM with a service account; unset {SECRETS_ENV} to "
            "pass the variables yourself"
        )
    return body.decode("utf-8", errors="replace").strip()


def _access_token() -> str:
    """An access token for the VM's service account.

    Raises:
        EntrypointError: The metadata server gave no usable token.
    """
    raw = _metadata("instance/service-accounts/default/token")
    token: object = None
    try:
        token = json.loads(raw).get("access_token")
    except (ValueError, AttributeError):
        pass
    if not isinstance(token, str) or not token:
        raise EntrypointError(
            "the metadata server returned no access token: check that the VM has a "
            "service account and the cloud-platform access scope"
        )
    return token


def _api_status(body: bytes) -> str:
    """The status word of a Google API error body, such as `NOT_FOUND`, or an empty string.

    Only this one word is taken from an error body: the rest is free text that this
    script has no reason to trust or to print.
    """
    try:
        word = json.loads(body)["error"]["status"]
    except (ValueError, KeyError, TypeError):
        return ""
    if isinstance(word, str) and word and set(word) <= _NAME_CHARS:
        return word
    return ""


def _decode_payload(body: bytes) -> tuple[str | None, str]:
    """Turn an `access` response into the secret's text.

    Returns:
        `(value, "")` on success, or `(None, problem)` where `problem` describes what is
        wrong without quoting any of the value.
    """
    try:
        data = json.loads(body)["payload"]["data"]
        raw = base64.b64decode(data, validate=True)
    except (ValueError, KeyError, TypeError, binascii.Error):
        return None, "the API's answer had no readable payload"
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None, "the value is not UTF-8 text"
    # A value piped in from a clipboard or `echo` usually ends in a line break, and no
    # token has one, so the ends are trimmed rather than making the owner re-enter it.
    text = text.strip()
    if not text:
        return None, "the value is empty"
    if "\x00" in text:
        return None, "the value contains a NUL character, which an environment variable cannot"
    if "\n" in text or "\r" in text:
        return None, "the value contains a line break in the middle; a token is one line"
    return text, ""


def _access_secret(project: str, secret: str, variable: str, token: str) -> str:
    """Read the latest version of one secret.

    Raises:
        EntrypointError: The secret could not be read or holds an unusable value.
    """
    quoted = urllib.parse.quote(secret, safe="")
    url = f"{SECRET_MANAGER_ROOT}/projects/{project}/secrets/{quoted}/versions/latest:access"
    status, body = _get(url, {"Authorization": f"Bearer {token}"})
    where = f"secret '{secret}' (for {variable})"
    if status == 200:
        value, problem = _decode_payload(body)
        if value is None:
            raise EntrypointError(f"{where} cannot be used: {problem}")
        return value

    word = _api_status(body) if status else ""
    label = f"HTTP {status} {word}".strip() if status else "no answer from the Secret Manager API"
    if status == 404:
        hint = (
            "it does not exist in this project or has no version yet. Add one with: "
            f"gcloud secrets versions add {secret} --data-file=- --project={project}"
        )
    elif status == 403:
        hint = (
            "the VM's service account may not read it. Grant it "
            "roles/secretmanager.secretAccessor on this secret, and check that the Secret "
            "Manager API is enabled"
        )
    elif word == "FAILED_PRECONDITION":
        hint = (
            "its latest version is disabled or destroyed. Add a new version, or enable "
            "the latest one"
        )
    elif status == 401:
        hint = "the VM's access token was refused: check the VM's cloud-platform access scope"
    else:
        hint = "the host will try again when it restarts the container"
    raise EntrypointError(f"could not read {where}: {label}: {hint}")


def fetch_secrets(mapping: Mapping[str, str], environ: Mapping[str, str]) -> dict[str, str]:
    """Read the secrets for every mapped variable that `environ` does not already set.

    Args:
        mapping: Environment variable name to secret name.
        environ: The current environment. A variable set to a non-empty value here is
            left alone, so a host can still pass one in directly.

    Returns:
        The variables to add to the environment. Empty when nothing was needed, in which
        case no request was made.

    Raises:
        EntrypointError: The metadata server or a secret could not be read.
    """
    wanted = {variable: secret for variable, secret in mapping.items() if not environ.get(variable)}
    if not wanted:
        return {}
    project = _metadata("project/project-id")
    if not project:
        raise EntrypointError("the metadata server returned an empty project ID")
    token = _access_token()
    fetched: dict[str, str] = {}
    for variable, secret in wanted.items():
        fetched[variable] = _access_secret(project, secret, variable, token)
        _say(f"{variable} set from secret '{secret}'")
    return fetched


def _say(message: str) -> None:
    print(f"pf-helper gcp entrypoint: {message}", file=sys.stderr, flush=True)


def main(argv: Sequence[str] | None = None) -> NoReturn:
    """Fetch the mapped secrets, then replace this process with the command in `argv`.

    Args:
        argv: The script name followed by the command to run. Defaults to `sys.argv`.

    Raises:
        SystemExit: With status 1, after one line on standard error, when the secrets
            cannot be fetched or the command cannot be started.
    """
    command = list(sys.argv if argv is None else argv)[1:]
    try:
        if not command:
            raise EntrypointError("no command to run was given")
        environment = dict(os.environ)
        mapping = parse_mapping(environment.get(SECRETS_ENV, ""))
        environment.update(fetch_secrets(mapping, environment))
    except EntrypointError as error:
        _say(f"error: {error}")
        raise SystemExit(1) from None

    failure = ""
    try:
        os.execvpe(command[0], command, environment)
    except OSError as error:
        failure = error.strerror or type(error).__name__
    if failure:
        _say(f"error: could not start '{command[0]}': {failure}")
        raise SystemExit(1)
    # Only reachable when `execvpe` has been replaced by a test.
    raise SystemExit(0)


if __name__ == "__main__":
    main()

"""Google sign-in for ChatGPT using FastMCP and encrypted Firestore storage."""

from urllib.parse import urlsplit

from cryptography.fernet import Fernet
from fastmcp.server.auth.providers.google import GoogleProvider
from key_value.aio.stores.firestore import FirestoreStore
from key_value.aio.wrappers.encryption import FernetEncryptionWrapper
from mcp.server.auth.middleware.bearer_auth import RequireAuthMiddleware
from mcp.server.auth.routes import build_resource_metadata_url
from pydantic import AnyHttpUrl, BaseModel, ConfigDict, SecretStr
from starlette.applications import Starlette
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import Response
from starlette.routing import Route

from pf_helper.http_auth import ASGIApp, Receive, Scope, Send

SCOPES = ["openid", "https://www.googleapis.com/auth/userinfo.email"]


class _Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", str_min_length=1, hide_input_in_errors=True)
    base_url: AnyHttpUrl
    client_id: str
    client_secret: SecretStr
    owner_email: str
    project: str
    signing_key: SecretStr
    encryption_key: SecretStr


def google_app(backend: ASGIApp, raw: str) -> ASGIApp:
    """Expose discovery and sign-in, protecting MCP calls with a verified Google identity.

    Args:
        backend: The same stateless MCP transport used by the shared-token path.
        raw: Secret Manager JSON passed to the HTTP process.

    Returns:
        The OAuth routes and protected MCP endpoint.

    Raises:
        ValueError: A required setting is missing or invalid.
    """
    try:
        cfg = _Settings.model_validate_json(raw)
        base = str(cfg.base_url).removesuffix("/")
        host = urlsplit(base).hostname
        owner = cfg.owner_email
        secret = cfg.client_secret.get_secret_value()
        signing = cfg.signing_key.get_secret_value()
        encryption = cfg.encryption_key.get_secret_value()
        if (
            not host
            or base != "https://" + host
            or owner.count("@") != 1
            or not secret.strip()
            or not signing.isascii()
            or len(signing.strip()) < 32
            or signing == encryption
        ):
            raise ValueError
        fernet = Fernet(encryption)
    except (ValueError, TypeError):
        raise ValueError("Invalid PF_HELPER_GOOGLE_OAUTH configuration") from None

    # Cloud Run can replace the instance between authorization and callback.
    storage = FernetEncryptionWrapper(FirestoreStore(project=cfg.project), fernet=fernet)
    provider = GoogleProvider(
        client_id=cfg.client_id,
        client_secret=secret,
        base_url=base,
        required_scopes=SCOPES,
        client_storage=storage,
        jwt_signing_key=signing.encode("ascii"),
        allowed_client_redirect_uris=[
            "https://chatgpt.com/connector_platform_oauth_redirect",
            "https://chatgpt.com/connector/oauth/*",
        ],
        enable_cimd=False,
        forward_resource=False,
        client_registration_ttl_seconds=30 * 86400,
    )
    routes = provider.get_routes("/mcp")

    async def allowed(scope: Scope, receive: Receive, send: Send) -> None:
        claims = scope["user"].access_token.claims
        if (
            claims.get("email") != owner
            or claims.get("email_verified") not in (True, "true")
            or not claims.get("sub")
        ):
            await Response(status_code=403)(scope, receive, send)
            return
        await backend(scope, receive, send)

    guarded = RequireAuthMiddleware(
        allowed, SCOPES, build_resource_metadata_url(AnyHttpUrl(base + "/mcp"))
    )
    routes.append(Route("/mcp", endpoint=guarded, methods=["GET", "POST", "DELETE"]))
    return TrustedHostMiddleware(
        Starlette(routes=routes, middleware=provider.get_middleware()),
        allowed_hosts=[host],
    )

"""Configuration and protected resource discovery for an external OAuth issuer."""

from collections.abc import Mapping
from typing import Self

from mcp.server.auth.routes import build_resource_metadata_url, create_protected_resource_routes
from pydantic import AnyHttpUrl, BaseModel, ConfigDict, field_validator

from pf_helper.http_auth import ASGIApp, BearerTokenMiddleware, Receive, Scope, Send
from pf_helper.oauth_tokens import SCOPE, OAuthVerifier


class OAuthConfig(BaseModel):
    """Public service identifiers and the subjects allowed to use the tools."""

    model_config = ConfigDict(frozen=True, url_preserve_empty_path=True)
    issuer: AnyHttpUrl
    resource: AnyHttpUrl
    jwks_url: AnyHttpUrl
    subjects: frozenset[str]

    @field_validator("issuer", "resource", "jwks_url")
    @classmethod
    def _https(cls, url: AnyHttpUrl) -> AnyHttpUrl:
        if url.scheme != "https" or any(
            part is not None for part in (url.username, url.password, url.query, url.fragment)
        ):
            raise ValueError("Expected a public HTTPS URL without credentials, query or fragment")
        return url

    @field_validator("resource")
    @classmethod
    def _endpoint(cls, url: AnyHttpUrl) -> AnyHttpUrl:
        if url.path != "/mcp":
            raise ValueError("The resource must identify the /mcp endpoint")
        return url

    @field_validator("subjects")
    @classmethod
    def _allowlist(cls, subjects: frozenset[str]) -> frozenset[str]:
        if not subjects or subjects.intersection({"", "*"}):
            raise ValueError("Expected explicit OAuth subjects")
        return subjects

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> Self | None:
        """Enable OAuth only with all four settings, rejecting partial configuration."""
        fields = ("ISSUER", "RESOURCE", "JWKS_URL", "SUBJECTS")
        names = [f"PF_HELPER_OAUTH_{field}" for field in fields]
        if not any(name in environ for name in names):
            return None
        try:
            issuer, resource, jwks, subjects = (environ[name] for name in names)
            return cls.model_validate(
                {
                    "issuer": issuer,
                    "resource": resource,
                    "jwks_url": jwks,
                    "subjects": [subject.strip() for subject in subjects.split(",")],
                }
            )
        except (KeyError, ValueError):
            # Validation errors can include the operator's original input.
            raise ValueError(
                "Invalid OAuth settings. Check "
                + ", ".join(names)
                + " (HTTPS URLs, /mcp resource and explicit subject IDs)."
            ) from None

    def protect(self, app: ASGIApp, token: str) -> ASGIApp:
        """Keep the static credential usable independently of the identity provider."""
        verifier = OAuthVerifier(
            issuer=str(self.issuer),
            resource=str(self.resource),
            jwks_url=str(self.jwks_url),
            subjects=self.subjects,
        )
        url = build_resource_metadata_url(self.resource)
        challenge = f'Bearer resource_metadata="{url}", scope="{SCOPE}"'
        return BearerTokenMiddleware(
            app, token, verify=verifier.verify, challenge=challenge.encode("ascii")
        )

    def with_discovery(self, app: ASGIApp) -> ASGIApp:
        """Expose only the SDK's public metadata endpoint outside authentication."""
        (route,) = create_protected_resource_routes(self.resource, [self.issuer], [SCOPE])

        async def dispatch(scope: Scope, receive: Receive, send: Send) -> None:
            if scope["type"] == "http" and scope["path"] == route.path:
                await route(scope, receive, send)
            else:
                await app(scope, receive, send)

        return dispatch

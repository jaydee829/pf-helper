# Connect ChatGPT to a private PF Helper server

OAuth is optional for [HTTP hosting](../README.md#serve-over-http-remote-clients).
PF Helper verifies access tokens issued by an external identity provider.
The owner chooses and configures that provider. This setup has not been
verified end to end with a live provider and ChatGPT.

**Keep `PF_HELPER_MCP_TOKEN` set.** Existing clients can still use that
shared secret, independently of the OAuth subject allowlist. Removing someone
from the allowlist only revokes their OAuth access. Rotate the shared token
too if they know it. Leave all four OAuth variables unset for shared-token
access alone. Never use `--no-auth` for this setup.

## Check the provider first

1. Choose one public HTTPS URL with the exact path `/mcp`. Use that URL as
   the API identifier at the provider and the server URL in ChatGPT.
   Route both `/mcp` and `/.well-known/oauth-protected-resource/mcp` to
   PF Helper. Include the hostname in `PF_HELPER_MCP_ALLOWED_HOSTS`.
2. Check the provider's OAuth authorization server or OpenID Connect discovery
   document. It must advertise the issuer, authorization and token endpoints,
   supported token authentication methods and `S256` in
   `code_challenge_methods_supported`. Register an OAuth client for ChatGPT
   with authorization code and PKCE. Enable `pf:read` and any advertised
   OpenID Connect scopes that ChatGPT requests.
3. Confirm the provider accepts the OAuth `resource` parameter on both the
   authorization and token requests. It must issue an **RS256-signed JWT
   access token** with a key ID (`kid`) matching a public signing key,
   an expiry (`exp`), the exact issuer (`iss`), the MCP
   URL as an audience (`aud`), a stable user identifier (`sub`) and
   `pf:read` in the space-separated `scope` claim. Opaque tokens and ID
   tokens are unsuitable. Get the permitted subject IDs from the provider
   for this client. They may differ from email addresses or login names.
   Use a direct HTTPS signing key endpoint that returns the key set without
   redirects. PF Helper caches keys and limits refreshes to once every
   30 seconds per process, so a new key can take time to become available.

See [OpenAI's authentication requirements](https://developers.openai.com/plugins/build/auth)
for discovery, resource binding and callback rules.

## Configure the HTTP service

Set all four variables together and restart the service. Replace these
examples with values from your own deployment and trusted provider metadata.

| Variable | Example | Source |
|---|---|---|
| `PF_HELPER_OAUTH_ISSUER` | `https://id.example.org/` | Exact HTTPS issuer, including any trailing slash |
| `PF_HELPER_OAUTH_RESOURCE` | `https://rules.example.org/mcp` | Canonical public HTTPS MCP URL |
| `PF_HELPER_OAUTH_JWKS_URL` | `https://id.example.org/keys` | Provider's HTTPS `jwks_uri` for public signing keys |
| `PF_HELPER_OAUTH_SUBJECTS` | `user-123,user-456` | Comma-separated exact allowed `sub` values |

### Cloud Run owners

After deploying an OAuth-capable image, the service owner can make this
one-time update in Bash. Set `PROJECT_ID` and `REGION` first. The
[custom delimiter](https://cloud.google.com/run/docs/configuring/services/environment-variables)
`@` keeps the comma in the subject list. Choose another delimiter if any
value contains `@`. The existing [deploy script](../deploy/gcp/deploy-mcp.sh)
uses `--update-env-vars`, so subsequent deploys preserve these settings.

```bash
gcloud run services update pf-helper-mcp --project="$PROJECT_ID" --region="$REGION" \
  --update-env-vars='^@^PF_HELPER_OAUTH_ISSUER=https://id.example.org/@PF_HELPER_OAUTH_RESOURCE=https://rules.example.org/mcp@PF_HELPER_OAUTH_JWKS_URL=https://id.example.org/keys@PF_HELPER_OAUTH_SUBJECTS=user-123,user-456'
```

To return to shared-token access alone, remove just these four variables.

```bash
gcloud run services update pf-helper-mcp --project="$PROJECT_ID" --region="$REGION" \
  --remove-env-vars='PF_HELPER_OAUTH_ISSUER,PF_HELPER_OAUTH_RESOURCE,PF_HELPER_OAUTH_JWKS_URL,PF_HELPER_OAUTH_SUBJECTS'
```

## Verify discovery and connect

These probes send no credentials. Substitute your public hostname.

```bash
base=https://rules.example.org
curl -fsS "$base/.well-known/oauth-protected-resource/mcp"
curl -si -X POST "$base/mcp"
```

Expect public JSON naming your resource, issuer and `pf:read`. The POST
should return `401` with a `WWW-Authenticate` challenge pointing to that
metadata. Stop if the POST succeeds without authentication.

In [ChatGPT developer mode](https://developers.openai.com/api/docs/guides/custom-mcp-server),
add the MCP URL and select **OAuth**. Enter the registered OAuth client ID
and secret in ChatGPT. Keep the PF Helper shared token out of ChatGPT and
the OAuth client secret off the MCP server. Allowlist the exact redirect
URI shown by ChatGPT at the provider. It can vary by connection.

Sign in with an allowed account and call `dc_by_level` for level 1. Repeat
the call from an existing shared-token client. If you have a separate test
account outside the allowlist, confirm it cannot call the tool. Keep tokens
out of logs and screenshots. After disabling OAuth, expect discovery to
return `404` and unauthenticated MCP requests to continue returning `401`.

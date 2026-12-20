# Connect ChatGPT to PF Helper with Google

The HTTP server can accept Google sign-in alongside the existing shared token.
All eight tools use the same rules index and GM functions. Leave
`PF_HELPER_GOOGLE_OAUTH` unset for the original bearer-only behavior. The
stdio server and Discord bot do not use this setting.

## Before enabling access

1. Deploy an MCP image with the `google-oauth` extra. The Dockerfile includes
   it. For a local install use `uv sync --extra google-oauth`.
2. Choose the canonical HTTPS origin, for example `https://rules.example.org`.
   Include its hostname in `PF_HELPER_MCP_ALLOWED_HOSTS`. Forward the whole
   origin, including discovery, registration, consent, callback and token
   routes. Keep `PF_HELPER_MCP_TOKEN` set. Anyone with that credential can
   access the tools independently of the Google account check.
3. In [Google Auth Platform](https://console.cloud.google.com/auth/clients),
   create a web application client for this deployment. Register the exact
   origin followed by `/auth/callback`. Keep the app in testing with the
   owner's Google account as a test user. Use a dedicated client and a
   verified owner email. The server requests OpenID and email only.
4. Use a Firestore Native default database dedicated to this service.
   Grant the MCP runtime identity `roles/datastore.user` scoped to that
   database with an [IAM condition](https://cloud.google.com/firestore/docs/manage-databases#configure_access_permissions).
   This role permits reading and writing documents throughout that database.
   Use Application Default Credentials. No service account key file is needed.
   Keep direct client access to Firestore disabled.

## Configure the secret

Store one JSON object as a new Secret Manager secret. Replace every example
value. Keep the JSON out of Git, build arguments, shell history and chat.

| Field | Value |
|---|---|
| `project` | Google Cloud project ID containing the database |
| `base_url` | `https://rules.example.org` with no path |
| `client_id` | Web client ID from Google |
| `client_secret` | Matching web client secret |
| `owner_email` | Exact verified email of the authorized Google account |
| `signing_key` | Independent random ASCII secret, e.g. Python `secrets.token_urlsafe(32)` |
| `encryption_key` | Independent Fernet key, e.g. `Fernet.generate_key().decode()` |

Grant the runtime identity Secret Accessor on this secret only. Pin a specific
version in Cloud Run. The existing deploy script preserves additional secret
bindings. This example assumes the secret is named `pf-google-oauth`.

```bash
gcloud run services update pf-helper-mcp --project="$PROJECT_ID" --region="$REGION" \
  --update-secrets=PF_HELPER_GOOGLE_OAUTH=pf-google-oauth:1
```

Google sign-in uses [FastMCP's OAuth proxy](https://gofastmcp.com/servers/auth/oauth-proxy).
It issues resource-bound credentials and stores encrypted values in Firestore.
Keep both keys stable across revisions. A key change can require reconnecting
ChatGPT. Database document IDs and expiry metadata may remain visible.
Restrict request-log access because proxies can log callback query strings.
The Firestore adapter marks its API unstable. Retest registration, refresh
and cold starts before upgrading it. Expired records may remain in Firestore.
Monitor storage and usage, including public registration traffic.
[Firestore managed TTL deletes incur charges](https://cloud.google.com/firestore/pricing).

## Verify and roll back

- Confirm `GET /.well-known/oauth-protected-resource/mcp` names the expected
  resource and unauthenticated `POST /mcp` returns 401.
- In [ChatGPT](https://developers.openai.com/plugins/deploy/connect-chatgpt),
  add the origin followed by `/mcp` with OAuth and dynamic client registration.
  Leave the client ID and secret blank. The Google credentials belong only
  on the server. Sign in as the owner and verify all eight tools appear.
- Ask for the level 1 DC (15) and look up a rule. Repeat after an instance
  replacement without signing in again. Check a shared-token client as well.
- To disable Google access, remove the binding with the same update command
  using `--remove-secrets=PF_HELPER_GOOGLE_OAUTH` instead of `--update-secrets`.
  Verify discovery returns 404 and shared access still works. Removing the
  binding does not revoke Google grants or delete Firestore records.

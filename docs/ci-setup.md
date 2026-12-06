# CI runbook

Two workflows run on every pull request:

| Workflow | File | What it does |
| --- | --- | --- |
| CI | `.github/workflows/ci.yml` | `ruff check`, `ruff format --check`, and `pytest` on Linux and Windows, against `uv.lock`. Also runs on pushes to `main`. |
| Claude review | `.github/workflows/claude-review.yml` | Claude reviews the diff and posts inline comments plus a summary. |

CI needs no setup. Claude review needs one secret.

## One-time setup: enable Claude review

Needs a computer with the Claude Code CLI; the token cannot be generated on a phone.

1. In a terminal, run `claude setup-token` and sign in when the browser opens.
2. Copy the token it prints.
3. Open <https://github.com/jaydee829/pf-helper/settings/secrets/actions>
   (repo **Settings → Secrets and variables → Actions**).
4. Click **New repository secret**.
   - Name: `CLAUDE_CODE_OAUTH_TOKEN`
   - Secret: the token from step 2
5. Check it works: open any PR, go to **Checks → Claude review → Re-run failed jobs**
   (or push a commit). The job should go green and comment on the PR.

Until the secret exists, the `Claude review` check fails with
`Environment variable validation failed`. That is the only thing wrong; `ruff`
and `pytest` are unaffected.

## If Claude review starts failing later

- **Authentication error in the job log:** the token expired or was revoked.
  Repeat steps 1–4 and overwrite the secret.
- **No review on a PR:** drafts and PRs from forks are skipped on purpose. Mark
  the PR ready for review; fork PRs never get repository secrets.
- **Fails at "Post review summary":** Claude ended without handing back a
  summary, so there was nothing to post. Re-run the job.
- **Usage limit reached:** reviews count against the Claude subscription that
  issued the token. Re-run the job once the limit resets.

## Using an API key instead

To bill reviews to API credits instead of the subscription, add a secret named
`ANTHROPIC_API_KEY` and, in `claude-review.yml`, replace the
`claude_code_oauth_token` line with:

```yaml
          anthropic_api_key: ${{ secrets.ANTHROPIC_API_KEY }}
```

## Run the CI checks locally

```sh
uv sync --locked
uv run ruff check .
uv run ruff format --check .   # drop --check to fix
uv run pytest
```

## Notes

- Review comments are posted as `github-actions[bot]`, using the workflow's own
  token, so the Claude GitHub App does not need to be installed.
- The workflow saves the pull request's diff to `.review/pr.diff` and tells
  Claude to report only on that. The checkout is shallow, so without it git
  would show every file as new and the review would cover the whole repo.
- Claude posts inline comments itself; the summary comment is posted by the
  workflow's last step. A green check means a summary exists, and each run adds
  one, marked with the commit it reviewed.
- Pushing again to a PR cancels the review in progress and starts a new one.
- To change what the review looks for, edit the `prompt` in `claude-review.yml`.

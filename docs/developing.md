# Developing

text-wall-breaker is an MCP server that asks the user a question, shows them a result,
or has them review a diff, in a browser page. The `text-wall-breaker` command (`cli.py`)
does the same without MCP. This document is for the people who work
on it.

From the repository root:

```bash
uv sync
git config core.hooksPath .githooks   # the pre-push hook runs ./check
./check                               # format, lint, types, tests, extra checks
```

`./check --fast` skips tests marked `slow` and the CVE scan. `./check` needs `gitleaks` and
`osv-scanner` for the secrets and CVE scans; without them it warns and skips locally
(CI installs both and fails without them).

Test approach and seams: [testing.md](testing.md). The coding standard and commit scopes
agents and contributors follow: [agents/coding-standard.md](agents/coding-standard.md),
[agents/scopes.md](agents/scopes.md).

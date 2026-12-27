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

`./check --fast` skips tests marked `slow` and the CVE scan. `./check` needs `gitleaks`,
`osv-scanner` and `shellcheck` for the secrets, CVE and shell scans, or Docker, which then runs
them from pinned images. Without either it warns and skips the scan; in CI it fails.

`./check` also proves what the docs say: each `<doc>.md.facts` file pairs quotes of its doc
with checks against the repository. After a `FAIL` in the `doc facts` group, fix the side that
is wrong. `python3 scripts/check-facts.py --require-facts` runs only that group.

Test approach and seams: [testing.md](testing.md). The coding standard and commit scopes
agents and contributors follow: [agents/coding-standard.md](agents/coding-standard.md),
[agents/scopes.md](agents/scopes.md).

## Reporting a bug

Bug reports and ideas are welcome as
[issues](https://github.com/leon-becker-secforge/text-wall-breaker/issues). A report should name
the text-wall-breaker version, the operating system and the browser. The repository has pull
requests turned off. Report a security issue privately, as described in
[SECURITY.md](../SECURITY.md).

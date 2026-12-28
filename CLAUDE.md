# text-wall-breaker

An MCP server, and a command, that show the user a question, a result or a diff in a
browser page.
Human docs: [README.md](README.md), [docs/developing.md](docs/developing.md).

## Index

- Coding standard, commit rules, what "done" means: `docs/agents/coding-standard.md`
- Commit scopes: `docs/agents/scopes.md`
- Issue tracker and triage labels: `docs/agents/issue-tracker.md`, `docs/agents/triage-labels.md`
- Domain terms: `GLOSSARY.md`; domain docs rules: `docs/agents/domain.md`; decisions: `docs/adr/`
- Tests and how to run them: `docs/testing.md`
- Check command: `./check` (`./check --fast` for the edit loop)
- Checking an edit without reloading the running MCP server: `docs/agents/local-mcp-testing.md`
- Visual changes are prototyped first: `docs/agents/styling.md`
- Known traps, read before building: `docs/agents/pitfalls.md`

## Deviations from the standard

- Python floor: `requires-python = ">=3.13.6"` (the first release with the CVE-2025-6069 fix
  for `html.parser`) and `.python-version` 3.15, so CI tests 3.13 and 3.15. Reason: the
  package is a wheel run by `uv`, no container image is built here that would set a floor.
- No Docker image, compose file or `docs/operations.md`. Reason: a local MCP server started
  by the user's agent client has nothing to deploy or back up.
- No `pytest-xdist`. Reason: not yet adopted, adding a dependency needs the maintainer's
  decision; `./check` runs the browser tests beside the others instead, 108 s in all.
- File size: `page.py`, `ask.py`, `listener.py` and `markdown.py` stay past the ~600 line
  signal (`./check` prints their sizes). Reason: each is one cohesive concern (page building, the HTTP listener, the ask flow, the Markdown subset), and a split
  would be a refactor beyond conformance.

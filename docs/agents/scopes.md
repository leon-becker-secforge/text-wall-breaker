# Commit scopes

| Scope | Covers |
|---|---|
| `ask` | the `ask` tool: `ask.py`, `live_ask.py`, `glossary.py`, ranking and question kinds |
| `show` | the `show` tool: `show.py` |
| `review` | the `review` tool: `review.py`, `diff.py`, `intraline.py`, `gitdiff.py`, `live.py`, `render.py` |
| `cli` | the `text-wall-breaker` command: `cli.py` |
| `history` | the question history: `history.py`, `history_import.py`, `history_page.py` |
| `page` | page building, assets, styling: `page.py`, `origin.py`, `highlight.py`, `markdown.py`, `src/text_wall_breaker/assets/` |
| `server` | MCP wiring and tool descriptions: `server.py`, `descriptions.py`, `config.py` |
| `listener` | the loopback HTTP listener and sessions: `listener.py`, `session.py`, `opener.py`, `results.py`, `live_common.py`, `share.py`, `advice.py`, `address.py` |
| `log` | logging: `log.py` |
| `docs` | README, `docs/`, ADRs, glossary |
| `build` | build files, CI, hooks, `check` scripts |
| `deps` | `pyproject.toml` dependencies and `uv.lock` |
| `release` | version bumps and the changelog entry for a release |

Commit prefixes in history (`feat(ask)`, `fix(ask)`, `chore: release`) follow Conventional
Commits. A change that fits no scope is committed without one.

# Testing

## Running

```sh
./check          # everything CI runs: format, lint, types, tests, extra checks
./check --fast   # same, minus tests tagged `slow`, and minus the CVE scan
```

A change is done when plain `./check` is green. A single test: `uv run pytest tests/test_ask.py -k name`.

## Approach

- Integration tests first: drive the real listener over loopback HTTP.
- Unit tests for pure logic (markdown, diff, intraline, highlight).
- Fakes only at true boundaries: the browser, the OS opener, `git`. No mocking frameworks.
- Test names read as behaviour sentences.
- Every bug fix brings a regression test that was red before the fix.
- Time and randomness are injected, so tests do not sleep or flake.

## Seams

- **Tool surface** (`server.py`, `show.py`, `ask.py`, `review.py`, `live.py`): a request goes in
  as the MCP tool would receive it, the result comes back as the agent sees it. Catches
  validation, result shape and wiring. Misses real MCP transport.
- **Command line** (`cli.py`): `main` with real arguments, and a script as `--opener` that
  reads the page and posts to it. Catches exit status, stdin and output. Misses the shell.
- **Question history** (`history.py`, `history_import.py`, `history_page.py`): a real `ask`
  against a fake browser, a transcript written by the test, and the page's own HTTP routes.
  Misses the page's script; check it in a browser.
- **Listener over loopback HTTP** (`listener.py`): a fake browser reads the generated page
  and posts back, so the port and token handshake and the page's own markup are covered
  without a display. Misses a real browser's JavaScript engine.
- **Share over loopback HTTP** (`share.py`): a fake operator page and a fake guest, on a
  loopback address. Catches the guest's routes, the secret and `Host` checks, the advice and
  chat flow, and when the port closes. Misses a real network and its firewall.
- **Pages in Firefox** (`test_browser.py`): each page opened in headless Firefox through
  Selenium and used like a person would (pick, type, send, Stop, reload); the call's result
  is checked. Tagged `slow`. Misses the look of a page and other browsers.
- **Pure functions** (`markdown.py`, `diff.py`, `intraline.py`, `highlight.py`,
  `glossary.py`): input text in, output out.

## Speed

`./check` prints the suite time and the 10 slowest tests; a test over 1 s says why in its
docstring.

Current numbers: 108 s (2026-12-28). `./check` runs `test_browser.py` beside all other tests,
each half taking about 100 s; within a half they run one after another, see `CLAUDE.md`,
Deviations. Where systemd can, each half is killed at 3 GB of memory.

## What it needs

- Firefox, for `test_browser.py`. Selenium fetches `geckodriver` on the first run unless it
  is on the `PATH`. Without Firefox these tests are skipped.
- Ruby with the `asciidoctor` gem, for four tests in `test_render.py`, skipped without it.

In CI (the variable `CI` is set) these are not skipped: a missing tool fails the run.

## Layout

Tests live in `tests/`, one file per source module. `tests/support.py` holds the fake
browser and request helpers, `tests/conftest.py` the shared fixtures. No test data is
committed beyond what a test writes into `tmp_path`. Every share a test starts listens on
loopback: `tests/conftest.py` replaces the machine's network with it.

## Tags

| Tag | Meaning | Runs in |
|---|---|---|
| `slow` | Slow or needs an external service | plain `./check`, before releases; skipped by `--fast` |

Mark a test with `@pytest.mark.slow`.

## Manual checks

A change to a page's look or behaviour in a real browser: build the page in a fresh
subprocess and open it, see `docs/agents/local-mcp-testing.md`.

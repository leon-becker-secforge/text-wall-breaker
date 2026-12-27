# Coding standard

The rules every contributor, human or agent, follows in this repository. A deviation is
listed in `CLAUDE.md` under "Deviations from the standard", with its reason.

## Language and shape

- English for identifiers, comments, docs and commits. UI strings use the audience's language.
- Strict typing. Immutable data by default: `@dataclass(frozen=True, slots=True, kw_only=True)`.
- Typed shapes (`TypedDict`, dataclass) cross module lines. Pydantic only at untrusted
  boundaries (config, external input, tool input models).
- Fixed value sets are enums shared between components.
- Flat modules, one concern per file. About 600 lines is the signal to consider a split.
- Inject time and randomness.
- Every escape hatch carries its reason on its line or the line above: `Any`, `cast(`,
  `# type: ignore`, `# ty: ignore`, `# noqa`. Formats are in the header of
  `scripts/check-common.sh`. Python `Any` may be justified once per file with a
  `# Any: <reason>` comment in the first 15 lines.

## Errors and logging

- Custom exception classes per domain, raised with `from exc` or `from None`.
- Catch narrowly. One broad catch per top boundary (request handler, `main`) that logs and
  answers. Every caught error is handled, re-raised or logged.
- Error messages tell the reader what to do. Invalid input fails at the boundary, invalid
  config at startup.
- `logging.getLogger("text_wall_breaker")`, configured once at the entry point. Output goes
  to stderr or a file: stdout carries the MCP protocol. Tokens are redacted.

## Tooling

- uv, `src/` layout, `uv.lock` committed, `UV_LOCKED=1` in `./check`.
- Ruff, line length 100, rules `E F I UP B SIM RUF ARG PTH S D BLE T20`. Public class, method
  and function docstrings are not required, module and package docstrings are.
- Type checker `ty`. Ruff and ty are pinned exactly while pre-1.0. Suppress with
  `# ty: ignore[rule] - reason`.
- Stdlib first. Each runtime dependency gets a why-comment in `pyproject.toml`.
- Adding or upgrading a dependency, changing a public interface, data format or config key,
  deleting files or large blocks, and refactoring beyond the task need the maintainer's yes.

## Comments

Keep a comment or docstring statement only if it is one of:

- a **gotcha**: a constraint from outside the code, or an order, timing or invariant the code
  relies on without checking;
- a **rejected alternative** that someone editing today might plausibly take, or a pointer to
  the ADR that gives the reason;
- a **contract** the code beside it does not show;
- a module's **purpose**, in one or two sentences;
- a comment another rule demands (a dependency's why, an escape hatch's reason).

Do not restate the signature, the code beside it, the glossary, history (`git blame` holds
it), a cache of facts kept elsewhere, or architecture the docs already state. With no
survivors, delete the comment. A module docstring keeps at least its purpose.

## Tests

See `docs/testing.md`. In short: integration first, no mocking of our own code, names that read
as behaviour sentences, a regression test for every bug fix, expected values from literals.

## Docs

- README, `docs/`, `CHANGELOG.md` (Keep a Changelog), ADRs in `docs/adr/NNNN-decision.md`,
  `GLOSSARY.md` with `_Avoid_:` synonyms.
- Plain text everywhere avoids the em dash.
- A claim a doc makes about the repository is proved by a facts file next to it,
  `<doc>.md.facts`, which `./check` verifies (`scripts/check-facts.py`). Every code span has a
  fact, or an exempt entry with a reason. ADRs, the changelog and the glossary need none. A
  change to a flag, tool argument, result key, limit or step updates its doc and the facts in
  the same commit.
- Agent docs: `CLAUDE.md` is a short index into `docs/agents/`.

## Git

- Conventional Commits. Scopes are in `docs/agents/scopes.md`; a change that fits none is
  committed without a scope.
- The body says why. Trunk-based on `main`; `prototype/<name>` for throwaway spikes.
- A commit made by an agent ends with a `Co-Authored-By:` trailer naming the agent.
- Push, tag and release wait for the maintainer's request.

## Done

A task is done when `./check` is green, a user-visible change was run and looked at, and a
non-trivial change was reviewed against this document. A report names any step that could not run.

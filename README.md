# text-wall-breaker

An MCP server that asks the user a question, shows them a result, or has them review a diff,
in a browser page instead of the terminal. It is for people who work with an agent such as
Claude Code: a question can carry any number of options, each with a Markdown body and images,
and a long report or a diff is readable, without the agent writing HTML each time. A
[command](docs/command-line.md) does the same without MCP.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/ask-dark.png">
  <img alt="An ask page with four options, the recommended one expanded" src="docs/images/ask-light.png" width="720">
</picture>

## Requirements

- [uv](https://docs.astral.sh/uv/), which also fetches a fitting Python: 3.13.6 or newer, since
  older releases have CVE-2025-6069 (a slowdown in the HTML parser that renders `review`'s
  AsciiDoc view). A checkout runs on the version in `.python-version`, the newest stable one.
- A desktop with a browser: Linux, WSL, macOS or Windows. What each needs is in the
  [reference](docs/reference.md#platforms).
- git, to install from the repository; the [reference](docs/reference.md#installing) has a
  package that needs none. `review` with `repo` needs git 2.40 or newer.
- Claude Code or another MCP client. The command works without one.
- Optional: Ruby with the `asciidoctor` gem, for `review`'s rendered view of AsciiDoc files.

## Quickstart

Register the server with Claude Code, here the newest release:

```bash
claude mcp add text-wall-breaker \
  -- uvx --from git+https://github.com/leon-becker-secforge/text-wall-breaker.git@v0.27.0 text-wall-breaker-mcp
```

Then ask the agent to put its next question on a page. The [reference](docs/reference.md) has
the other ways to install it and the server's options.

The command needs no MCP client. Install it from a checkout:

```bash
git clone https://github.com/leon-becker-secforge/text-wall-breaker.git
uv tool install ./text-wall-breaker
text-wall-breaker ask --question "Deploy now?" --option Yes --option No
text-wall-breaker show report.md
text-wall-breaker review --range main..HEAD
text-wall-breaker history
```

This README describes the checkout it is in. What the newest release does not have yet, for
example the command, is under "Unreleased" in the [changelog](CHANGELOG.md).

To work on the project, in the checkout:

```bash
uv sync
git config core.hooksPath .githooks   # the pre-push hook runs ./check
./check                               # all checks and tests
```

## Documentation

The server provides these tools:

| Tool | Waits for | Use it for |
| --- | --- | --- |
| [`ask`](docs/ask-tool.md) | the user's answer | a question with options, free text, rankings or several steps |
| [`show`](docs/show-tool.md) (prototype) | nothing, or an Acknowledge click | a report or comparison the user only reads |
| [`show_status`](docs/show-tool.md#show_status) | nothing | checking whether the last `show` was acknowledged |
| [`review`](docs/review-tool.md) | the user's comments | line-anchored comments on a diff |
| [`live`](docs/live-tool.md) | the user's next message | a live session that a `review` or an `ask` started |

For users:

- [Reference](docs/reference.md): installing, platforms, the server's options, the log file and
  the question history.
- [The command line](docs/command-line.md): `ask`, `show` and `review` from a shell, without MCP.
- [Markdown subset](docs/markdown-subset.md): what a page renders and how images and links resolve.
- [How a call works](docs/how-a-call-works.md): the loopback listener, the shared tab and timeouts.
- [Reporting a bug](docs/developing.md#reporting-a-bug).
- [Changelog](CHANGELOG.md) and [security policy](SECURITY.md).

For contributors:

- [Developing](docs/developing.md): setting up a checkout, running the checks.
- [Testing](docs/testing.md): how the tests are built.
- [Glossary](GLOSSARY.md) and [design decisions](docs/adr/).

## Licenses and credits

[MIT](LICENSE). Third-party material and its licenses are listed in [NOTICE](NOTICE).

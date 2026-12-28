# Server reference

How to install the text-wall-breaker MCP server, what each platform needs, the server's
options, and the files it keeps. The tools it provides have documents of their own, listed in
the [README](../README.md#documentation).

This reference describes the checkout it is in. Anything the newest release does not have yet
is under "Unreleased" in the [changelog](../CHANGELOG.md).

## Installing

Register the server with Claude Code, from a checkout of this repository:

```bash
claude mcp add text-wall-breaker -- uv run --project /path/to/text-wall-breaker text-wall-breaker-mcp
```

Use `--project`, not `--directory`: `--directory` moves the server into the checkout, so every
page's origin line and the glossary lookup see this repository instead of the session's.

Or straight from the Git repository, with no checkout (a tag pins a release):

```bash
claude mcp add text-wall-breaker \
  -- uvx --from git+https://github.com/leon-becker-secforge/text-wall-breaker.git@v0.29.0 text-wall-breaker-mcp
```

Or from the wheel attached to the
[release](https://github.com/leon-becker-secforge/text-wall-breaker/releases/tag/v0.29.0),
which installs the build CI made and needs no git:

```bash
claude mcp add text-wall-breaker \
  -- uvx --from https://github.com/leon-becker-secforge/text-wall-breaker/releases/download/v0.29.0/text_wall_breaker-0.29.0-py3-none-any.whl text-wall-breaker-mcp
```

With an SSH key registered on GitHub,
`git+ssh://git@github.com/leon-becker-secforge/text-wall-breaker.git` works in
place of the `git+https` address.

It is not published to PyPI: the name `text-wall-breaker` is not reserved there for this
project.

## Platforms

The server refuses to start on a host it cannot show a page on, and exits with status 2
and a message on stderr instead. That surfaces as a connection error in the client
rather than as a failure inside the first question asked. What it opens pages with, and
so what it checks for at launch, depends on the platform:

| Platform | Opener | Refuses to start when |
| --- | --- | --- |
| Linux desktop | `webbrowser`, then `xdg-open` | `xdg-open` is missing, or neither `DISPLAY` nor `WAYLAND_DISPLAY` is set |
| WSL | `wslview` if installed, else `explorer.exe` | `wslview` is missing, and `explorer.exe` is neither on `PATH` nor at `/mnt/c/Windows/explorer.exe` (Windows interop off) |
| macOS | `open` | `open` is missing |
| Windows | `os.startfile` | never |

Under WSL, pages open in the Windows browser, not a Linux one inside WSLg, and no
display variable is needed. With the `explorer.exe` fallback, a one-shot page's file is
first translated to its `\\wsl.localhost\...` path with `wslpath -w`; explorer.exe's exit
status is ignored, since it reports 1 even on success, so a page that never opened
shows up as `not_delivered` instead. Any other status, or any output on stderr, is
written to the server's stderr, which the client keeps in its MCP log. With
`appendWindowsPath = false` in `/etc/wsl.conf` the Windows directories are not on `PATH`
although interop works; the server then looks for `/mnt/c/Windows/explorer.exe` itself.
`file://` images on such a one-shot page still point at Linux paths the Windows browser
can't read; pages on the shared tab load images over the loopback listener and are
unaffected.

## Options

Options are command-line arguments to `text-wall-breaker-mcp`, placed after it in the
registration. All are optional. An unknown option, or a value that can't be used, makes
the server refuse to start with status 2 and a message on stderr, the same way the host
checks above do. `text-wall-breaker-mcp --help` lists them.

| Option | Effect | Default |
| --- | --- | --- |
| `--opener COMMAND` | Open pages with `COMMAND` instead of the platform's opener. See [Opener override](#opener-override). | the table above |
| `--accent #RRGGBB` | The pages' accent colour. See [Accent colour](#accent-colour). | green |
| `--log-level LEVEL` | `debug`, `info`, `warning`, `error`, `critical`, or `off` for no log file. See [Log file](#log-file). | `info` |
| `--no-glossary` | Don't define the project's glossary terms on `ask` pages. See [Glossary hints](ask-tool.md#glossary-hints). | glossary on |
| `--no-history` | Don't record `ask` questions and answers. See [Question history](#question-history). | recorded |
| `--no-share` | No `ask` page offers to share it. See [Sharing](#sharing). | sharing offered |
| `--share-port PORT[-PORT]` | Port, or range of ports, a share listens on. See [Sharing](#sharing). | `18650-18659` |
| `--no-mermaid` | Don't draw mermaid diagrams: a mermaid fence shows as a code block, and no page loads the renderer from jsDelivr. See [Markdown subset](markdown-subset.md). | diagrams on, loaded from jsDelivr |

With `claude mcp add`, everything after `--` is the server's command line:

```bash
claude mcp add text-wall-breaker -- uv run --project /path/to/text-wall-breaker text-wall-breaker-mcp --accent '#2563eb' --no-glossary
```

In an `.mcp.json`, the options go in `args`:

```json
{
  "mcpServers": {
    "text-wall-breaker": {
      "command": "uv",
      "args": [
        "run", "--project", "/path/to/text-wall-breaker", "text-wall-breaker-mcp",
        "--opener", "firefox --new-tab",
        "--accent", "#2563eb"
      ]
    }
  }
}
```

### Opener override

`--opener` takes a command line to open pages with, for a setup the table above gets
wrong. The page's path or URL is appended as the last argument. The command is split
shell-style but not run through a shell, so it is one argument: quote it on a shell
command line, and give it as a single string in `args`. An override also skips the
display check. At launch, the first word must resolve on `PATH` (or be a path to an
executable), otherwise the server refuses to start.

An override gets a one-shot page (used when the shared tab is busy) as a plain file path,
without the `wslpath -w` translation the built-in WSL opener applies. Under WSL, an override
that hands the target to a Windows program therefore opens such a page only if the program
understands Linux paths. Pages on the shared tab are loopback URLs and are unaffected.

```bash
claude mcp add text-wall-breaker -- uv run --project /path/to/text-wall-breaker text-wall-breaker-mcp --opener "firefox --new-tab"
```

### Accent colour

The page's accent (the selected-option border and tint, the submit/Acknowledge button,
focus rings) defaults to green, for `ask`, `show`, and `review` alike. `--accent` takes a
`#rrggbb` hex colour to use instead, in both light and dark theme. Quote it on a shell
command line, where an unquoted `#` can start a comment:

```bash
claude mcp add text-wall-breaker -- uv run --project /path/to/text-wall-breaker text-wall-breaker-mcp --accent '#2563eb'
```

The text colour on top of the accent (e.g. the submit button's label) and the tint
behind a selected option are derived from the colour given, not configured separately.
A value that isn't a hex colour makes the server refuse to start, rather than open
pages that silently ignore it.

### Sharing

The user can open an `ask` page to one guest on the local network, see
[Sharing an ask](ask-tool.md#sharing-an-ask). Such a share listens only while it is open, on
the one address the user chose. Offered are the machine's IPv4 addresses in 10.0.0.0/8,
172.16.0.0/12, 192.168.0.0/16 or 100.64.0.0/10, of interfaces that are up and have a link (on Windows, of all interfaces).
The address of the default route is preselected, if it is one of them. Windows shows no
interface names. Where the addresses cannot be listed, only that of the default route is
offered. It takes the first free port of 18650 to 18659.
`--share-port` takes one port (`18650`) or another range (`18700-18709`) within 1 to 65535,
low end first. A guest's name holds at most 40 characters, and their text at most 10000
characters per question and per chat message. At most 20 chat messages of guests wait for the
user at once. It is plain HTTP: whoever can intercept the network's traffic can read the
shared ask. `--no-share` switches sharing off.

Under WSL, the address offered is usually one that only the Windows host reaches, so a
coworker cannot open the link.

A firewall that blocks incoming connections has to let the range through. With `ufw`, for a
network in 192.168.0.0/16:

```bash
sudo ufw allow from 192.168.0.0/16 to any port 18650:18659 proto tcp
```

### Log file

The server and the command write `text-wall-breaker.log` under `$XDG_STATE_HOME/text-wall-breaker/`
(default `~/.local/state/text-wall-breaker/`), readable only by the user. It records
the opener's command and exit status, each page's delivery and each timeout, and a
`not_delivered` result names it. It is rotated at start once past 1 MB, keeping two backups.
`--log-level` sets how much it records; `--log-level off` keeps no log.

### Question history

Every `ask` and its answer is kept in `history.db`, in the same folder as the log file,
readable only by the user and not encrypted, until the user deletes it.
`text-wall-breaker history` opens a page to search it. No tool gives agents access to it.
`--no-history` records nothing. See [the command line](command-line.md#history).

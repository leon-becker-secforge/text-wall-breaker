# The command line

`text-wall-breaker` opens the same pages as the MCP server, from a shell, a script or an
agent without MCP. It also opens the [question history](#history), which has no MCP tool. One
run is one call: it opens a page, waits if the call waits, and
prints the result as JSON on stdout. Errors go to stderr.

This document covers the command. What a question, a report or a review can contain, and
what each result field means, is described with the tools:
[`ask`](ask-tool.md), [`show`](show-tool.md), [`review`](review-tool.md).

## Installing

From a checkout, or straight from the Git repository:

```bash
uv tool install /path/to/text-wall-breaker
uv tool install git+https://github.com/leon-becker-secforge/text-wall-breaker.git
```

To run it once without installing it:

```bash
uv run --project /path/to/text-wall-breaker text-wall-breaker ask --question "Deploy now?"
```

What a host needs to open a page is the same as for the server, see
[Platforms](reference.md#platforms).

## `ask`

A simple question needs no JSON. The result names each option by its label:

```console
$ text-wall-breaker ask --question "Deploy now?" --option Yes --option No
{
  "selected": [
    "Yes"
  ],
  "free_text": "",
  "expanded": [],
  "changed_from": []
}
```

`--multi-select` allows several options. For everything else, pass a file with the
arguments of the [`ask` tool](ask-tool.md) as a JSON object, or `-` to read it from stdin:

```bash
text-wall-breaker ask question.json
text-wall-breaker ask - <<'JSON'
{"question": "Which fix?", "options": [
  {"id": "early", "label": "Early return", "sample": "```python\nreturn None\n```"},
  {"id": "raise", "label": "Raise", "caveat": "The CLI has to catch it."}
]}
JSON
```

`text-wall-breaker ask --schema` prints the JSON Schema of that object, for an agent or an
editor. An unknown key is an error, so a typo does not go unnoticed. `live` and `resume`
work only in the MCP server. `--agent` replaces an `agent` in the file.

The page of a command's `ask` can be shared with a guest like the server's, see
[Sharing an ask](ask-tool.md#sharing-an-ask). `--share-port` and `--no-share` work here too.

## `show`

```bash
text-wall-breaker show report.md
make-report | text-wall-breaker show - --title "Nightly report" --wait
```

Without `--wait` the command returns at once and prints the page's `path`; the page has no
Acknowledge button. With it, the command waits for the click. A page shown without `--wait`
stays in the system's temporary folder; a later `show` removes it once it is a day old.

## `review`

```bash
text-wall-breaker review                                # uncommitted changes
text-wall-breaker review --range main..HEAD src docs    # a range, limited to two folders
```

| Option | Effect | Default |
| --- | --- | --- |
| `--repo DIR` | The git repository | `.` |
| `--range RANGE` | What to diff, as `git diff` takes it | `HEAD` |
| `--context N` | Unchanged lines around each change, 0 or more | `3` |
| `--notes FILE` | JSON list of [notes](review-tool.md) to show on lines, or `-` for stdin | none |
| `--header TEXT` | Markdown for the top of the page | none |

A finished review exits with 0 whether or not it has comments. Read `outcome` to tell
`approved` from `submitted`.

## `history`

```bash
text-wall-breaker history                 # open the page
text-wall-breaker history import          # add past asks from Claude Code's transcripts
text-wall-breaker history clear --yes     # delete everything
```

The page lists every question any agent asked with `ask`, through the MCP server or this
command, newest first: the question, your answer, the project and the date. Search covers
questions, options, answers and the agent's label. A click opens a question with all its
options; from there you can show the whole call it belonged to, or delete that call. The
command ends about 12 seconds after you close the tab, or with Ctrl-C, and exits with 0
either way.

**What is recorded.** The questions with their options, the context above them, your answer,
how the ask ended, the project, branch, agent label and time. An ask you stopped or closed
keeps what you had entered, as does one the agent gave up; that one reads "no answer". An
ask whose page never loaded is not recorded, and neither is the chat of a live session. Images show as their description. `show` and `review`
are not recorded.

**Where.** In `history.db` beside the [log file](reference.md#log-file), a SQLite file only
your user account can read. It is not encrypted, so any program you run, an agent with a
shell included, can read it. Entries stay until you delete them. After a deletion only
an id, the time of the ask and a hash of its questions remain, so that an import does not
bring it back.

**Switching it off.** `--no-history`, on the server or on `ask`, records nothing.

**Importing.** `history import` reads the transcripts below `~/.claude/projects`, or
`$CLAUDE_CONFIG_DIR/projects` if that is set, or the folder given with `--from DIR`. It finds
the server under the name `text-wall-breaker` or `pretty-prompt`. Running it again adds only
what is new. It prints `imported`, `already_known` and `skipped`; skipped calls showed no
page or were not understood. Deleting an entry does not change the transcripts.

## Options of every command

Except on `history`, `--agent NAME` says who is asking, in the [origin line](how-a-call-works.md#the-origin-line).
`show` and `review` take `--title TEXT` for the browser tab (default: `text-wall-breaker`). The server's
[options](reference.md#options) (`--opener`, `--accent`, `--log-level`, `--no-glossary`,
`--no-mermaid`, `--no-history`, `--no-share`, `--share-port`) go after the command's name. The command writes to the same [log file](reference.md#log-file)
as the server.

## Waiting

A call that waits has no deadline: it ends when the user answers or the page goes silent for
3 minutes, for example because the tab was closed. Give it a long timeout if your shell or
agent stops slow commands. If no browser loads the page within 30 seconds, the call ends as
`not_delivered`. See [How a call works](how-a-call-works.md).

## Exit status

| Status | Meaning | Output |
| --- | --- | --- |
| 0 | Answered, shown, acknowledged or reviewed; `history` done | the result |
| 1 | The user pressed Stop or closed the page | the result |
| 2 | Bad input, no way to open a page on this host, or another failure | a message on stderr |
| 3 | The page never loaded (`not_delivered`) | the result, with `reason` |
| 130 | Ended with Ctrl-C; not `history`, which ends with 0 | none |

A stopped `ask` returns the answers entered so far, with `stopped`. An abandoned one returns
none; what was entered is only in the [question history](#history).

An answer of only free text also exits with 0 and leaves `selected` empty. A script that
needs a pick checks for one; here `jq -e` fails without it:

```bash
if answer=$(text-wall-breaker ask --question "Which environment?" --option staging --option live) &&
  target=$(jq -er '.selected[0]' <<<"$answer"); then
  deploy "$target"
fi
```

A JSON file with `"allow_free_text": false` shows no text box at all.

## Differences from the MCP server

- Every run opens a tab of its own; the server reuses one.
- Only the command shows the question history. Both record to it.
- There is no live session and no `resume`, since both need a process that keeps running.
  See [ADR 0008](adr/0008-the-command-line-runs-one-call-in-its-own-tab.md).

# The `ask` tool

`ask` is the text-wall-breaker tool that puts a question to the user on a browser page
and waits for the answer. This document specifies its arguments, how the page behaves,
and the result it returns.

It does not cover installing the server or the page's accent colour and opener
settings. Those are given in the [server reference](reference.md). The live discussion that can
run beside an `ask` is described in [The `live` tool](live-tool.md).

```json
{
  "question": "Which backend?\n\n![diagram](file:///tmp/arch.png)",
  "options": [
    {"id": "pg", "label": "PostgreSQL", "caveat": "Needs the `pg` operator installed.",
     "body": "Ships with the **operator**, so no extra service."},
    {"id": "sqlite", "label": "SQLite"}
  ],
  "multi_select": false,
  "allow_free_text": true
}
```

`question` and each option's `body` and `sample` are Markdown. `label` is short text with inline
Markdown only (bold, code, links), in a pick question and in a ranking alike. `id` is what
comes back in the answer, so an answer stays stable when a label is reworded. It is
optional: an option without one gets its 1-based position as a string (`"1"`, `"2"`).

`agent` (optional, one line of at most 80 characters) says which agent is asking; see
[The origin line](how-a-call-works.md#the-origin-line).

`options` may be empty only when `allow_free_text` is true; otherwise the page would
have no way to answer and the call is rejected before anything opens.

Selecting an option and writing free text are additive, never exclusive. The send button
enables once at least one option is selected **or** the free-text box is non-empty, and
an answer may carry both.

An option's body over ~400 characters, or one carrying an image or a fenced code block,
collapses behind a click-to-open row instead of always being shown. `recommended: true`
marks the option you lean towards with a Recommended badge and pre-expands its row if it
has one, without pre-selecting it. At most one option per question may be recommended
unless `multi_select` is set. Two or more image-bearing options switch the whole page to a
widened, grid gallery instead (comparing screenshots side by side beats one at a time
behind a drawer), and never collapse behind one. Both rules change when an option has a
`sample`, see below. Every image, gallery or not, is click-to-zoom: it expands
full-size in a lightbox, dismissed by clicking again or Escape.

An option's `caveat` is one line of inline Markdown (code, bold, links; at most 160
characters) that is always visible under the label, as a tinted strip, even while a long
body is collapsed. It is for whatever could flip the choice: a precondition, a cost, a
conflict with an earlier answer. Users often pick an option without opening its body, so
that sentence must not live there. Most options need no caveat; a longer or multi-line
caveat is rejected before anything opens.

An option's `sample` is Markdown showing what the option would produce: code, wording,
JSON, command output or an image. It is always visible between the label and the body, and
the page widens to put the samples side by side.

```json
{"label": "Early return", "sample": "```python\nif not user:\n    return None\n```"}
```

- **Columns**: the page shows as many as fit without cutting a line of any sample, three at
  most and never more than there are samples. In a narrow window, or with long lines, the
  options are stacked.
- **Long samples**: a tall code block scrolls inside its card, and so does a line wider than
  the whole page. Nothing is rejected for its length.
- **Mixed options**: an option without a sample is shown in the same grid.
- **`body`**: a long one collapses, below the sample. It starts closed even on the
  recommended option, so the cards in a row stay short. This includes bodies with images,
  so a question with samples never becomes the image gallery. Put an image to compare in
  `sample`.
- **Ranking questions** reject `sample`.

`header` (prototype) is Markdown shown above the progress bar, so on
every step: typically what earlier rounds already settled, so each answer is given with
it in view. A long header collapses behind a "Context" toggle, which also says how many
items it holds when it is one list. On a single `question` it is appended to the question
as a further paragraph.

The `live` parameter opens the ask as a live session right away; the user can also start
one from an option. The session is described in [Live ask](live-tool.md#live-ask).

A question longer than 400 characters (`WIDE_QUESTION_CHARS`) widens the page to the
wide column. The limit is soft: nothing is rejected.

## Unknown fields

A field that the tool, a question or an option does not know is an error, so that a misspelt
one does not go unnoticed. `rank` outside `questions` is one, too.

## Several questions on one page

`questions` (prototype) replaces `question`/`options`/`multi_select`/`allow_free_text`
(set one or the other, never both) to ask several questions on a single page, presented
as a wizard: one question per screen, a progress bar, Back/Next.

```json
{
  "questions": [
    {"question": "Which backend?", "options": [{"id": "pg", "label": "PostgreSQL"}]},
    {"question": "Which region?", "allow_free_text": true}
  ]
}
```

Each entry takes the same keys `question`/`options`/`multi_select`/`allow_free_text`
takes for one question. The result carries one answer per question, in order, under
`answers` instead of at the top level; see Result below.

### Ranking questions

A ranking question is a `questions` entry whose options the user orders instead of
picking. `rank` turns it on and selects the widget:

- `"rank": true` shows one ordered list ending in a cut line. The user drags rows or
  uses the arrow buttons, and moves the cut line the same way. The answer carries
  `order`, the option ids above the cut line, most important first, and `excluded`,
  the ids below it. The cut line starts last, so `excluded` is empty until the user
  moves it.
- `"rank": ["Now", "Next", "Later"]` shows one row per tier plus an Unsorted row. The
  answer carries `tiers`, a map of tier name to option ids, and `unsorted`.

```json
{
  "questions": [
    {"question": "Which approach?", "options": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}]},
    {"question": "Sort the follow-ups.", "rank": ["Now", "Later"],
     "options": [{"id": "tests", "label": "Tests"}, {"id": "docs", "label": "Docs"}]}
  ]
}
```

In this example, the second answer can be
`{"tiers": {"Now": ["tests"], "Later": []}, "unsorted": ["docs"], "free_text": "", ...}`.

A ranking answer has no `selected` and no `changed_from`. An ordered list sent
unchanged is a valid answer. A tiers question needs one option in a tier, or free text.
The ordered list shows each option's `body` and `caveat`; a tier chip shows the label
only. `rank` needs at least two options and must not be combined with `multi_select`,
`selected`, `recommended` or an option's `sample`. The top-level single question does not take `rank`.

## Glossary hints

If the server's working directory, or a folder above it up to the git root, holds a
`GLOSSARY.md` (else a `CONTEXT.md`), the page underlines the first occurrence of each
term per question and defines it in a popover on hover or keyboard focus. The nearest
file wins, so a library folder's own glossary beats the repo root's. Terms are matched as
whole words, case-insensitive, outside code and an option's `sample`. The file format is the one the
`domain-modeling` skill writes: `**Term**:`, then the definition.

`ask` takes `project`, a folder to look in instead of the working directory, for a git
worktree or a session started elsewhere. Start the server with `--no-glossary` to turn the
hints off (see [Options](reference.md#options)).

The page of a guest (see [Sharing an ask](#sharing-an-ask)) holds only the terms that the
`ask` itself uses, not the rest of the glossary.

## Result

Exactly one of:

```json
{"selected": ["pg"], "free_text": "", "expanded": []}
{"answers": [{"selected": ["pg"], "free_text": "", "expanded": []}, ...]}
{"abandoned": true}
{"not_delivered": true, "reason": "..."}
```

The first shape answers `question`; the second, one entry per question in order,
answers `questions`.

**Stop** ends the ask early. The first press asks why, in the question's text box, and the
second sends; the reason is optional, and "never mind" goes back. The result has the usual
shape with the answers entered so far. The question the user stopped at has
`stopped` set to `true` and the reason, if any, in `free_text`:

```json
{"selected": ["pg"], "free_text": "Wrong plan, we keep SQLite.", "expanded": [], "stopped": true, "resume": "..."}
{"answers": [{"selected": ["pg"], ...}, {"selected": [], "free_text": "", "stopped": true, ...}], "resume": "..."}
```

`answers` ends at the question stopped at, or at the last one answered after it. With a
reason, the agent does what it says. Without one, the tool's description tells the agent not
to act on the answers and to ask in the chat how to go on.

A stopped or abandoned `ask` returns `resume` if anything was entered. Passing it to a new
`ask` reopens the page with those answers filled in. The server keeps them for an hour, for
the last 20 such asks, and only while it runs. Each `resume` works once, unless its page never reached a browser.
The reopened page still shows the advice a guest had sent; the result that offers `resume`
does not say so.

More keys can appear. In `answers`, an entry the user moved past without entering anything has
`"skipped": true`. `id` is in an answer whose question was given an `id`. `hint`
asks the agent to open its next question with a shorter first paragraph, when this one's was
over 240 characters. `live` and `instruction` come instead of an answer when a
[live session](live-tool.md#live-ask) started.

There is no deadline for an answer. An open page sends a heartbeat every 15 seconds,
hidden or not, and the call waits as long as it keeps coming. `abandoned` means the
page went silent for 3 minutes: the tab was closed, the browser quit or the machine
slept. Browsers slow a background tab's timers to about once a minute, which is why the
window is that long.

## Exporting an answer by hand

Every `ask` and `review` page has a download icon beside the theme toggle. It opens a
panel with the answer entered so far as the same JSON the page shows when Claude Code
stops waiting, and a Copy button. The user can paste that to Claude Code at any time,
for example before a long wait could end the call. The page stays open and usable, and
nothing is sent. The Copy button writes to the clipboard on the user's click; the page
never copies anything on its own. `show` has no icon: the user enters nothing there.

## Sharing an ask

Every `ask` page has a share icon beside the download icon; `show` and `review` pages have
none. It opens a panel that offers the machine's private addresses, each with its interface
name, so that a guest on a VPN can be reached too. The address of the default route is
preselected. Without any private address the panel says that sharing is not possible, and
why. The panel also says that the connection is not encrypted. Nothing listens on the
network until the user presses Share. The panel then shows the link, with a Copy button.
While the share is open, the panel shows the link and Stop sharing, also after a reload.

The person who opens the link, the guest, reads the whole `ask` with its header and origin
line, opened at the question the user was on. The guest's page starts with nothing picked
or typed, and has no Stop, share or download control. The guest sends advice, never an
answer: they enter a name, answer what they can and press Send advice. It takes a name and
a pick, a moved ranking or a text on at least one question.

Beside those empty controls, the page shows what the user had entered when the share
started: "their pick" on a picked option, "theirs: 1" on a ranked one (or the tier's name),
and the user's text above the text box, after "They wrote:". A ranking the user left in the
agent's order is not marked. What the user enters later does not reach the guest; stopping
the share and starting a new one takes the entries of that moment.

Local images the `ask` shows load on the guest's page under numbered URLs of the share,
which serves no other file. A link to a local file is left as its text there, also where it is
no valid link, so no link or image on the page names a path on the user's machine. A path that
the `ask` shows as text, such as in a code block, is shown to the guest too.

The advice appears on the user's page without a reload, beside their own answer: the
guest's name on each option they chose, and their text below the free-text box, as plain
text. Its arrival changes nothing the user entered. The tab's icon and title change until
the user returns to the page. The result does not mention the guest or the advice, and the
question history does not record it.

Each row of advice has a Take over button for its question. It sets the user's picks or
ranking to the guest's, where the guest gave one, and adds the guest's text to the user's as
a new paragraph, without the guest's name. "taken over" then stands in the button's place,
also after a reload and on a resumed `ask`, so one piece of advice is taken over once per
question. What was taken over counts as the user's own answer.

In a [live session](live-tool.md#a-guest-in-a-live-ask), the guest also follows the chat and
writes in it, and the user decides which of those messages reach the agent.

The guest's name, text and chat messages arrive as plain text. Control characters and
characters that do not show are removed, so that the user sees all of what Take over or Pass on
hands to the agent. Emoji and scripts that need a joiner keep it. The flags of England,
Scotland and Wales are built from such characters and arrive as a black flag. A name that
could be taken for the page's or the agent's own words, such as Agent or Recommended, is
refused.

The first advice closes the share, and the guest's page says that it arrived. Another page
with the link open says that the share has closed. The share also closes on Stop sharing
and when the `ask` is answered, stopped or abandoned. An `ask` has at most one open share,
and a closed link never opens again. Shared once more, it gets a new link, and earlier
advice stays on the page. Only the user can
start a share: no tool argument does. [`--no-share`](reference.md#sharing) removes the
icon.

Closing the user's tab closes the share a few seconds later; reloading it does not. The
`ask` itself goes on waiting. A browser that crashes says nothing, and now and then one that
closes a tab does not either: the share then closes when the `ask` is abandoned, after 3
minutes.

The guest's page notices that the share closed, without a reload. It says "The question is
settled" after the user sent or stopped the `ask`, and "This share has closed" otherwise. In
place of the questions it keeps the text the guest typed, with a Copy button. A guest page
that loses the connection also says that the share has closed, and shows the questions again
once the share answers.

## Long waits and background tasks

Claude Code moves an MCP call still running after 120 s to a background task. The
answer then arrives as a task notification marked "NOT USER INPUT", which an agent must
not treat as the user's answer or approval, so it asks the user to repeat it in chat.
The limit belongs to Claude Code, not to text-wall-breaker. Per the
[Claude Code MCP docs](https://code.claude.com/docs/en/mcp.md):

- `CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS` sets the threshold (default `120000`) for all
  servers; `0` disables backgrounding. Set it in the environment of `claude`, or under
  `env` in `settings.json`.
- Calls from subagents, in non-interactive mode, and while an MCP elicitation dialog is
  open are never backgrounded.
- `MCP_TOOL_TIMEOUT` (wall clock) and the `.mcp.json` `timeout` field (per server) are
  separate. `CLAUDE_CODE_MCP_TOOL_IDLE_TIMEOUT` defaults to 30 minutes for stdio servers.
- Not documented: the notification's exact wording, and elicitation in print mode or
  the Agent SDK.

Claude Code also aborts a call whose server sends no response and no progress
notification for an idle window: 30 minutes for a stdio server like this one
(`CLAUDE_CODE_MCP_TOOL_IDLE_TIMEOUT`, in milliseconds). While a call waits on the user,
text-wall-breaker therefore sends a progress notification every 60 seconds, so the idle
window never ends a call to `ask`, `review` or `show` with `wait_for_acknowledge`, even
when the page stays open for hours. A progress notification does not extend a
wall-clock limit: `MCP_TOOL_TIMEOUT` (default about 28 hours) or a per-server `timeout`
in `.mcp.json` ends the call when its time elapses.

`not_delivered` comes with a `reason` and means the page never loaded in a browser, so the user never saw the
question. It comes back within about 30 seconds of opening the tab, so the agent can
fall back to asking in the terminal. A page that loaded and was then closed ends in
`abandoned`.

`expanded` is the ids of options whose collapsed body was opened at any point before the
answer was sent. It stays set even if the drawer was closed again afterwards, so an id
can be expanded without being selected, or selected without ever being expanded (a short
option, or one never opened).

`changed_from` is the ids that were picked at some point but are not in `selected`, in
the order they were first picked: what the user considered and gave up. In the
`questions` shape each entry also carries `visits`, how often that question was shown;
1 means the user never came back to it, more means they returned via Back.

```json
{"answers": [{"selected": ["b"], "free_text": "", "expanded": [], "changed_from": ["a"], "visits": 2}]}
```

> [!IMPORTANT]
> `expanded`, `changed_from` and `visits` record how the user reached an answer, not just
> the answer, and all three are sent to the agent. Tell the people answering. To stop
> sending `changed_from` and `visits`, set `SHARE_INTERACTION_SIGNALS = False` in
> `src/text_wall_breaker/ask.py`; the tool description then stops mentioning them too.

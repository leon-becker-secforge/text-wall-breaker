# The `live` tool

`live` is the text-wall-breaker tool that the agent calls in a loop during a live
session. A live session is a `review` or an `ask` that the user and the agent work
through together on one page. This document specifies how a session starts, what each
call sends and returns, and how it ends.

It does not cover the tools that start a session. Those are
[The `review` tool](review-tool.md) and [The `ask` tool](ask-tool.md).

## Live session (`live`)

A live session is a `review` or an `ask` the user and the agent work through together. In
a review, the user asks about lines or requests changes while still reviewing, and the
agent answers and shows the changed diff on the same page (see [ADR 0004](adr/0004-live-review-is-a-multi-call-session-with-one-result.md)).
It needs the shared browser tab to start, so a `review` that had to open its own tab
cannot start one. Once started, the session owns its tab and leaves the shared one free,
so other calls open their own tab and several live sessions can run at once (see
[ADR 0005](adr/0005-a-live-session-owns-its-tab-and-ask-has-them-too.md)). `ask` has
live sessions too, described in [Live ask](#live-ask).

A session starts in one of two ways:

- The user presses "Start live session" in the card above the file list. The blocking
  `review` call then returns `{"live": {"session": "ls-..."}, "instruction": "..."}`.
- The agent passes `live: true` to `review`, which returns the same as soon as the page
  has loaded.

`session` is the id that every `live` call of the session passes. `instruction` tells the
agent to start calling `live`. The `review_live` tool of earlier versions is now `live`,
without an alias.

The agent then calls `live` in a loop. Each call posts the agent's `replies` and an
optional refresh, then blocks until the user sends something:

```json
{"session": "ls-1a2b3c4d", "replies": [{"to": "t1", "text": "Fixed.", "done": true}],
 "refresh": true}
```

In this example, `t1` is the thread the reply goes to (`"chat"` addresses the chat),
`done` asks the user to resolve the thread, and `refresh` diffs the repository again. A
session opened with `pages` sends replacement `pages` instead. `git_range` and `paths`
replace the ones the session was opened with, and `notes` the agent's notes on the pages they
name. Each of these four implies `refresh` and means what it means in
[`review`](review-tool.md). With `wait` set to `false` the call returns `posted` and any
`messages` at once, for acknowledging a request before long work.

A call returns what the user sent since the last one:

```json
{"messages": [
  {"thread": "t2", "path": "src/foo.py", "side": "new", "line": 2, "text": "why 2?", "context": "    return 2"},
  {"thread": "t1", "text": "Not quite."},
  {"chat": "Also rename foo to bar."},
  {"resolved": "t1"}]}
```

In this example, `t2` is a new thread with the same fields as a `review` comment. `t1`
gets a further message from the user. The `chat` entry is a request about the whole
change. `resolved` means the user resolved `t1`, and `reopened` that they opened it again.

A thread is a comment the user sent to the agent with "Ask the agent now" switched on in
the comment box; other comments are not sent to the agent and only reach the report.

On a refresh, the page reloads with the new diff. A comment moves with its lines; a
comment whose lines are gone is shown folded as outdated. A refresh that arrives while
the user's comment box is open waits until the box closes.

Only the user ends a session. The call that receives the end returns the `review` result
(`stopped` and `abandoned` as there), plus `threads`, one
`{"id", "path", "side", "line", "resolved", "last"}` per thread. Outdated comments come
back with `"outdated": true` and their old `context`. A refresh sent after the end is not
applied and the result contains `refresh_dropped`. If the user wrote something the
agent had not received yet, the result has it as `messages`, in the shape shown above.

If the user sends just as a refresh arrives, the page loads the new version with everything
they entered and asks them to send again.

## Live ask

A live `ask` lets the user question the agent before answering, with the page kept open.
Each option has a thought bubble, shown while the pointer is over the option or the option
has focus (always on a touch screen). So has each row of a ranking question's ordered list
and each of its tier chips; the question keeps its own bubble for the order as a whole. A
question without options has one beside the question. A press is the question: it opens a
side panel with the question's chat and sends `Tell me about “<label>”.` (or `Tell me about this
question.`) at once, so the agent answers without the user typing. What the user types
afterwards is a follow-up to the question on screen; it names no option. Enter sends it and
Shift+Enter starts a new line; neither moves the wizard on. The user still sends the answer
with the page's own buttons.

Each question has its own chat. The panel shows the chat of the question on screen, names
that question and its step in the header, and switches when the user changes step.

A session starts in one of two ways, as for a review:

- The user presses a bubble. The blocking `ask` call then returns
  `{"live": {"session": "la-..."}, "instruction": "..."}`.
- The agent passes `live: true` to `ask`, which returns the same as soon as the page has
  loaded.

The agent then calls `live` in a loop, with `replies` addressed to `"chat"`. With
`questions`, a reply goes `to` a question's `id`, or its position from 0 when it has none,
and `"chat"` is refused. A call returns what the user sent since the last one:

```json
{"messages": [{"chat": "Does B survive a crash?", "option": "b"}]}
```

In this example, `chat` is the user's message and `option` is the option it is about.
`option` is absent when the user writes to the chat without naming one. With `questions`,
every message has `question`: the question's `id`, or its position from 0 when it has none.

Only the user ends a session, by sending the answer, stopping or closing the tab. The
call that receives the end returns the `ask` result (`stopped` and `abandoned` as
there), plus `chat`: every message of the session, each
`{"from": "operator" | "agent", "text"}`. With `questions`, `chat` is a list of
`{"question", "messages"}`, one per question that has messages. A call that had to open its own tab cannot be
live: its page has no bubble, and `live: true` fails.

An ask with one question can change its options while the session runs. A `live` call
with `options` (all of them, replacing the old ones) and optionally a new `question`
reloads the page. The options take the same keys as in [`ask`](ask-tool.md). The user's pick and
typed text stay where the option id still exists. The
call returns `refreshed`. In `{"dropped_picks": ["a"]}`, for example, the option id `a`
was picked and no longer exists. The chat stays; a message about an option that no longer
exists shows it as quoted and struck through. `question` and `options` fail for an ask with
`questions`.

### A guest in a live ask

The user can [share a live `ask`](ask-tool.md#sharing-an-ask) with a guest on the local
network, and a session can start on an `ask` that is already shared. While it is shared, the
panel and each bubble's tooltip say that the guest will see the chat.

The guest's page shows the whole chat of the question on screen, also the messages from
before the share. The guest writes there under their name. Such a message does not reach the
agent: the user's panel holds it in a card, "Mira would like to ask", with Pass on and
Dismiss. A held message wakes no `live` call. The guest sees each of their messages as
waiting, passed on or not passed on. Another guest does not see it while it is held.

While a card is shown, the chat on the user's page does not scroll and nothing in it moves
as something arrives, so that Pass on stays the button of the message the user read. What
arrives goes below, and "New message below" says so while it is out of view.

Pass on puts the text into the chat as a message of the user. The agent gets it as any other
`chat` message, without the guest's name. A message the user dismisses, or has not passed on
when the session ends, never reaches the agent and is not in `chat`. A message still held
when the share closes stays on the user's page, with Pass on and Dismiss. The guest's page then hides
the chat, and keeps what they typed there and had not sent with their other text, to copy.

At most 20 messages wait at once, and one holds at most 10000 characters of plain text.

The panel uses the page's text size. On a viewport 1672 px wide or more, it sits in the
gutter beside the question and the question stays centered. On a narrower one, it sits
under the form. A page whose options have a `sample` is wider, so there the limit is 1952 px.

When a call replaces the options, the user's pick stays on the option with the same `id`.
An option without an `id` of its own counts as the same only if its label is unchanged. A
pick that did not survive is listed in `refreshed.dropped_picks`. If the user answered
before the new options were shown, the result has `refresh_dropped`, and the answer
is to the question as it was.

A guest of a shared `ask` follows too: their page loads the new version and keeps their name,
their picks by the same rule, their text and what they typed in the chat and had not sent.
What it shows of the user's own picks follows that rule as well, and stays as it was when
the share started. Advice sent from a page that has not followed yet is refused: the page
loads the new version and asks the guest to check it and send again. On the user's page,
advice that arrived earlier keeps only the picks whose options still exist, by the same rule.
Its row says "No longer offered" with the labels, and Take over skips those. Where none of a
guest's picks is left, Take over leaves the user's picks as they are.

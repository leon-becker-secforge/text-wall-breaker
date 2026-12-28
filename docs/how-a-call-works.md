# How a call works

A call is one invocation of `ask`, `show` or `review`. This document describes how
the server opens a page, reuses the shared browser tab, and waits for the answer.

It does not cover the arguments or results of each tool. Those are given in
[The `ask` tool](ask-tool.md), [The `show` tool](show-tool.md) and
[The `review` tool](review-tool.md).

Every process keeps one shared browser tab (prototype), used by `ask`, `show`, and
`review` alike, an `ask` followed by a `show` followed by a `review` (in any order)
lands in the same tab, not three. A call tries to reuse it first, and the already-open
tab notices the new content and reloads in place, so a sequence of calls doesn't open a
new tab each time. A call that finds the shared tab already busy with another call falls
back to its own one-off tab instead of waiting for it, so two overlapping calls stay
safe. The one-off path is the original, always-safe behaviour:

A `show` page on the shared tab polls for updates from the moment it loads (`ask` and
`review`'s only start once their one answer is in, so a reload can't sweep away an
answer mid-composition, `show` has no answer to protect). That makes a later `show`
call reusing the same session a live update of the open tab: republish new content, a
progress readout, say, and the page picks it up within about 1.5 seconds, no new tab, no
action from the user.

The [command line](command-line.md) always takes the one-off path.

1. A loopback socket binds an OS-chosen port on `127.0.0.1`, and a fresh
   `secrets.token_hex(16)` token is generated, both **before** the page is written, so
   they can be baked into its submit URL.
2. The page is written to a per-call temp directory and handed to the platform's opener
   (see [Platforms](reference.md#platforms)).
3. The call blocks on that socket until the token-matched POST arrives, or the page goes
   silent (abandoned). The temp directory is removed on every exit path.

A one-off `show` call that isn't waiting for Acknowledge skips step 1 and 3 entirely: no
socket, no token, nothing to block on, just a static page, written and opened. Its
Acknowledge button still shows, but with no listener behind it, a click is a local-only
mark rather than something sent anywhere.

Reusing the tab is checked, not assumed: an open tab reloads for a new page within about
1.5 seconds, and if none has after 4 seconds, the tab was closed, so a new one opens.
Every call then waits for some tab to load its page; if none does within 30 seconds, it
returns `not_delivered`. A tab the browser throttles hard in the background can miss the
4 seconds and end up with a second tab beside it, which is the cheaper mistake.

Each answer the page sends carries its page's generation. The reused tab's listener takes
an answer only from the page currently published, and only while a call still waits on
it; anything else (a second tab, a page loaded after its call returned `not_delivered`)
gets HTTP 409, and the page offers the answer for copying instead.

The page reports the answers entered so far back with a `progress` message that never
counts as the answer, so an abandoned ask can be resumed with them prefilled.

Reloading an `ask` or `review` page keeps the answers and comments: the tab holds them in its
`sessionStorage` until they are sent. A message typed to the agent in a live session but not
sent is not kept.

The tab icon is a brick wall that shows where the page stands, so a tab is identifiable
without switching to it: a brick flying off (waiting for an answer), a check mark (sent), a
blocked wall (stopped), rubble (the call ended without an answer), a red dot (a guest's
advice has arrived and the user has not returned to the page), and a whole wall for a page
that waits for nothing.

The last chosen light/dark theme is remembered across processes and browser profiles (a
small state file, not just the browser's own `localStorage`) and baked into the very first
paint rather than corrected after the fact by script.

The token is the whole of the authentication: a `file://` page reports its origin as
`null`, so an `Origin` check cannot tell our page from any other local page that guessed
the port. This is the contract from the `no-text-wall` skill's `INTERACTIVE.md`, which
the page's submit script is adapted from; `assets/base.css` is vendored verbatim from the
same skill and kept byte-identical so it stays diffable against its source.

The blocking wait runs in a worker thread, off the server's event loop, so two
overlapping calls, `ask`, `show`, `review`, or a mix, open two tabs with their own
port and token. Nothing is serialised between them.

If an `ask` or `review` page cannot reach the listener, a stale token, or a call that
already timed out, it shows the answer (or the comments/overall note) in a selected,
read-only textarea rather than losing it. An `ask` page shows the same textarea, with
the answers so far, as soon as it notices its call timed out, without waiting for a
Send. It does not copy anything to the clipboard on
its own; copying is left to the user. `show`'s own fallback only reports the failure,
without a textarea, there is nothing to lose the way an unreachable answer would be,
since the report itself is still on screen either way.

## A shared ask

A share has a listener of its own, apart from the page's, on the machine's private address
and a secret in the link's path. It serves the guest's page and the local images that page
shows, each under a number below the link (`asset/0`), tells that page whether the share is
still open, and takes one piece of advice, which it checks as untrusted input. In a live
session it also serves the chat and takes the guest's messages, which the server keeps apart
from the chat the agent reads until the user passes one on. The guest's page asks for the
chat once a second. It takes no
answer, and the guest's requests do not count as the page's, so they keep no abandoned call
waiting. The user's page asks for new advice once a second while the share is open, and tells
the server which advice it took over on which question, so that a reload or a resumed `ask`
offers it no second time. A request
without the secret, or whose `Host` is not the share's address and port,
is refused. The user's page starts and stops the share through the same token-matched POST
it answers with.

The guest's page asks `open` again and again. The share holds each such request for two
seconds and answers 204. It answers `changed` once the agent has replaced the question or its
options, and the page then loads again; as it closes, it answers the held ones with `settled` or `closed`,
waiting up to a second for that before it frees the port. A guest page without a reply for ten
seconds counts the share as lost and tries again every two seconds. The user's page says
goodbye when it is closed or reloaded; the share then closes after five seconds unless the
page is heard from again. A browser can drop the goodbye, or crash; the share then closes when
the silent page counts as abandoned, after 3 minutes.

See [ADR 0011](adr/0011-a-share-serves-one-ask-on-the-network-and-returns-advice.md).

## The origin line

Every `ask`, `show` and `review` page opens with one muted line saying who is asking, so
the user can tell several callers apart:

```
webshop › fix_login · Reviewer subagent, login fix
```

- **Project and branch** come from the server, not the agent: the folder of the git
  repository the call works in (`ask`'s `project`, `review`'s `repo`, else the server's
  working directory) and its checked-out branch. In a worktree under
  `<project>/.claude/worktrees/<name>`, the project is the main repository's folder and the
  line says `(worktree)`, or `(worktree <name>)` if the branch is named differently. Outside git
  only the folder name shows. A detached HEAD shows no branch, only the worktree if it is in one.
- **The label** is the optional `agent` argument: one line of at most 80 characters, such
  as `Reviewer subagent, login fix`. A longer or multi-line value is rejected with a
  message saying so; an empty one counts as omitted. A resumed `ask` keeps its label.
- A line too long for the page ends in an ellipsis and stays clear of the buttons in the
  top-right corner; hovering it shows all of it.
- `live` takes no argument of its own: its pages keep the origin of the session's first call.

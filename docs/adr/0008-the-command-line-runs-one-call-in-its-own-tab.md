# The command line runs one call, in a tab of its own

`text-wall-breaker ask|show|review` makes the pages usable without MCP. Each run is one
call that ends with its process. It takes the one-off tab the server falls back to when
its shared tab is busy, and calls `run_ask`, `run_show` and `run_review` directly.

The shared tab polls the process that served it, a live session spans several calls, and
`resume` reads a draft from memory. All three need a process that outlives the call, so
the command offers none of them and rejects `live` and `resume` in its input.

The exit status says whether the user gave a full answer: 0 for one, 1 for cancelled,
closed or stopped. "Stop here" counts as 1 although it carries text, because that text
says not to go on as planned, and a script that only checks the status would go on.

Rejected:

- **A background process that the runs share.** It would allow tab reuse, live sessions
  and `resume`, but adds a lifecycle, a socket other local processes can reach, and stale
  versions after an update.
- **A generic MCP client as the documented way.** It needs a client on the host, and still
  starts and stops a server per call.
- **Flags for every `ask` argument.** Options with a body, a caveat and a sample do not fit
  in flags. The shorthand covers a question with plain labels; the rest is the tool's own
  JSON, so there is one format to document.

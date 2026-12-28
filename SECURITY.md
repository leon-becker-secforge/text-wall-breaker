# Security policy

text-wall-breaker is an MCP server that shows the user a question, a result or a
diff in a local browser page.

This policy says which versions receive security fixes and how to report a
vulnerability privately. It also lists the parts of the project that are in scope
and out of scope.

## Supported versions

Only the latest release receives security fixes. A fix ships as a new release;
older releases get no backports.

## Reporting a vulnerability

Report a vulnerability through GitHub's private advisory form: the "Report a
vulnerability" button on the repository's Security tab. Do not open a public issue
for it.

A report should name the affected version, the steps that reproduce the issue and
its effect. The project has a single maintainer, so replies are best effort, with
no fixed response time.

## Scope

The listener and the session token are described in
[How a call works](docs/how-a-call-works.md).

A report is in scope when it concerns one of these parts:

- the loopback listener and its check of the session token,
- the checks of the `Host` header that turn away DNS rebinding,
- the listener of a shared `ask`, which other machines on the local network can reach: its
  check of the link's secret, and anything it lets a guest do beyond reading that `ask`, the
  images it shows and the glossary terms it uses, following the chat of a live session, and sending one piece of advice
  and chat messages for the user to pass on,
- a guest's chat message reaching the agent without the user passing it on,
- what a guest's name or text can do on the user's page,
- the Content Security Policy of the generated pages,
- the rendering of untrusted Markdown, AsciiDoc and diffs, for example script
  injection into a page,
- the removal of the session token and of a share's secret from the log.

A report is out of scope when it concerns one of these:

- someone who can intercept the local network's traffic reading a shared `ask`: a share is
  plain HTTP, which the page says before it starts one,
- an attacker who already runs code on the machine as the user who runs the
  server,
- another user of the same machine reading the session token from the process list: the
  page's address, token included, is an argument of the browser that opens it. On a
  machine shared with people you do not trust, hide other users' processes (mount `/proc`
  with `hidepid=2`) or do not use this tool,
- what you typed but did not send being on disk: the tab's `sessionStorage` holds it so that a
  reload keeps it, and a browser that restores its session may write that to your profile,
- the mermaid renderer that pages load from jsDelivr. The `--no-mermaid` option
  turns that loading off.

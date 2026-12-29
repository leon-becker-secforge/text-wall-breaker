# Pitfalls

Costly traps met in this project. Subject first; read the lines that concern your work.

- **Browser tests and scripts**: `./check` caps their memory where systemd can; for one you
  start yourself, use
  `systemd-run --user --scope -q -p MemoryMax=3G -p MemorySwapMax=0`, because a page script in
  an endless loop froze the machine. (share-ask prototype)
- **Closing tab**: do not rely on its `sendBeacon`. Firefox drops it now and then, cause
  unknown, so a server needs a timeout as well, and a test dispatches `pagehide` itself.
  (share-ask 07)
- **Click on an option**: the option's handler stops the event, so a listener on the form needs
  the capture phase. (share-ask)
- **Anything rendered for a guest**: call it inside `sharing_images`, else a local path
  reaches the guest's page. Labels, captions and chat messages count too. (share-ask 03, 06)
- **Test of a share**: end the live session it starts, or its port stays taken for the next
  test. A fake `Network` without `interfaces=` lists the machine's real addresses.
  (share-ask 02, 06)
- **Test of a live page**: after the agent replaces the question, wait for the new option's
  text before answering. For a page that loads in a kept tab, pass `reused=True`. (share-ask 08)
- **`uv run`, `./check` and a push with the hook on**: where `.venv` is not on Python 3.15, set
  `UV_PYTHON=3.13`, else uv rebuilds it with 3.15, under the running MCP server too.
  (share-ask, style-match)
- **Pages opened from disk one after another**: clear `sessionStorage` in between. They share
  it, and a page that finds another one's draft stops with an error halfway. (style-match)
- **`./check` in the background**: end the command with the check's own exit code, not that of a
  `tail` after it. A failed check was taken for green and committed. (style-match) (until in the
  standard)

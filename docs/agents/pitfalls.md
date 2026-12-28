# Pitfalls

Costly traps met in this project. Subject first; read the lines that concern your work.

- **Browser tests and scripts**: cap their memory, on Linux with
  `systemd-run --user --scope -q -p MemoryMax=6G -p MemorySwapMax=0`, because a page script in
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
- **Ranking in a test**: put `rank` on a question in `questions`. On a single `question` it is
  dropped without an error. (share-ask 04)
- **`uv run` on a machine without Python 3.15**: set `UV_PYTHON=3.13`, else it rebuilds `.venv`
  with a downloaded 3.15. (share-ask)

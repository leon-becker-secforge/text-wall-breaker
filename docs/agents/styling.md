# Styling changes: prototype first

A new visual style (a new element's look, a layout choice, a color, a widget shape) is
shown as a local prototype for the maintainer to choose from, not shipped as a guess.
Build it as in `local-mcp-testing.md`. Every prototype shows both themes: the real theme
toggle from `page.py`, or two static renders (`data-theme="light"` and `"dark"`).

Open a prototype headless under a memory cap first, and only then in a visible browser: an
endless loop in its script freezes the machine. The Firefox MCP browser has no cap.

```bash
timeout 60 systemd-run --user --scope -q -p MemoryMax=3G -p MemorySwapMax=0 \
  firefox --headless --profile "$(mktemp -d)" --screenshot "$PWD/out.png" "file://$PWD/page.html"
```

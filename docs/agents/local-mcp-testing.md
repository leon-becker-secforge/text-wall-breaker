# Testing local MCP edits without a harness reload

The `text-wall-breaker` MCP server is a long-running process, connected once at session
start. Editing `src/text_wall_breaker/*.py` does **not** change its behavior: the process
already has the old module imported in memory, and Python does not hot-reload imports.
Calling `ask` or `show` again after an edit still exercises the stale code.

To check the *current* state of the code without restarting the MCP connection:

1. Run a **fresh subprocess** against the venv, not the running MCP server, from the
   repository root:
   ```bash
   .venv/bin/python -c "
   import sys; sys.path.insert(0, 'src')
   from text_wall_breaker.page import build_page, build_multi_page
   html = build_multi_page(questions=[...], submit_url='http://127.0.0.1:1/submit')
   open('check.html', 'w').write(html)
   "
   ```
   A fresh interpreter always re-reads the `.py` files from disk, so this reflects the
   real current state even while the MCP server is stale. Write the file outside the
   repository (for example under a temporary directory) and open it as a `file://` page.
2. For an actual interactive round trip (submit button, JS behavior, not just layout),
   run the entry points of `ask.py` or `show.py` the same way, in a throwaway script,
   rather than going through the live MCP tool.
3. Restart the MCP server only when the fix is confirmed and the live tool should reflect
   it from then on.

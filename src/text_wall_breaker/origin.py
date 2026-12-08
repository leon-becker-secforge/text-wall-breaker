"""The origin of a page: who is asking, as one muted line above everything else.

The server derives the project and branch itself; the agent may add a label saying which
agent it is and what it works on. Several agents can have a page open at once, and the
operator has no other way to tell whose page it is.
"""

from __future__ import annotations

import html
from pathlib import Path

from .gitdiff import describe_checkout

__all__ = ["AGENT_DESCRIPTION", "AGENT_MAX_CHARS", "render_origin", "validated_agent"]

# One line next to the project and branch: a longer label would be a second header.
AGENT_MAX_CHARS = 80

AGENT_DESCRIPTION = (
    "Who is asking, as one line of at most "
    f"{AGENT_MAX_CHARS} characters, shown above the page so the operator can tell "
    "callers apart, e.g. `Reviewer subagent, GT-507 reload fix`. The project and branch "
    "show without it."
)


def validated_agent(agent: str | None, error: type[ValueError] = ValueError) -> str | None:
    """`agent` trimmed, or None if it is empty; `error` if it is not one short line."""
    if agent is None or not agent.strip():
        return None
    agent = agent.strip()
    if len(agent.splitlines()) > 1:
        raise error("agent spans several lines; it is one line")
    if len(agent) > AGENT_MAX_CHARS:
        raise error(
            f"agent has {len(agent)} characters; the limit is {AGENT_MAX_CHARS}, so shorten it"
        )
    return agent


def render_origin(agent: str | None, directory: str | Path | None) -> str:
    """Return the origin's HTML for work in `directory` (default: the working directory)."""
    project, branch, worktree = describe_checkout(Path(directory) if directory else Path.cwd())
    segments = [("project", "", project)]
    if branch:
        where = branch
        if worktree:
            where += " (worktree)" if worktree == branch else f" (worktree {worktree})"
        segments.append(("where", "\u203a", where))
    elif worktree:
        segments.append(("where", "\u203a", f"worktree {worktree}"))
    if agent:
        segments.append(("agent", "\u00b7", agent))
    pieces = []
    for role, sep, text in segments:
        safe = html.escape(text)
        if role == "project":
            pieces.append(f"<b>{safe}</b>")
        elif role == "agent":
            pieces.append(f'<span class="sep">{sep}</span><span class="agent">{safe}</span>')
        else:
            pieces.append(f'<span class="sep">{sep}</span>{safe}')
    # The tooltip carries the text the line may clip.
    title = html.escape(
        " ".join(f"{sep} {text}" if sep else text for _, sep, text in segments), quote=True
    )
    return f'<div class="twb-origin" title="{title}">{"".join(pieces)}</div>'

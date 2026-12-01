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


def validated_agent(agent: str | None) -> str | None:
    """`agent` trimmed, or None if it is empty; ValueError if it is not one short line."""
    if agent is None or not agent.strip():
        return None
    agent = agent.strip()
    if "\n" in agent or "\r" in agent:
        raise ValueError("agent spans several lines; it is one line")
    if len(agent) > AGENT_MAX_CHARS:
        raise ValueError(
            f"agent has {len(agent)} characters; the limit is {AGENT_MAX_CHARS}, so shorten it"
        )
    return agent


def render_origin(agent: str | None, directory: str | Path | None) -> str:
    """The origin's HTML for work in `directory` (default: the working directory)."""
    project, branch, worktree = describe_checkout(Path(directory) if directory else Path.cwd())
    parts = [f"<b>{html.escape(project)}</b>"]
    plain = [project]
    if branch:
        where = branch
        if worktree:
            where += " (worktree)" if worktree == branch else f" (worktree {worktree})"
        parts.append(f'<span class="sep">\u203a</span>{html.escape(where)}')
        plain.append(f" \u203a {where}")
    elif worktree:
        parts.append(f'<span class="sep">\u203a</span>worktree {html.escape(worktree)}')
        plain.append(f" \u203a worktree {worktree}")
    if agent:
        parts.append(
            f'<span class="sep">\u00b7</span><span class="agent">{html.escape(agent)}</span>'
        )
        plain.append(f" \u00b7 {agent}")
    # The line is cut with an ellipsis when it does not fit; hovering shows all of it.
    title = html.escape("".join(plain), quote=True)
    return f'<div class="twb-origin" title="{title}">{"".join(parts)}</div>'

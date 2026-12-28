# Any: transcript lines are JSON whose shape Claude Code defines and may change.
"""Reads past `ask` calls and their answers from Claude Code's transcripts."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from functools import cache
from pathlib import Path
from typing import Any

from .ask import AskRequest, recorded_questions
from .gitdiff import project_and_branch
from .history import Entry, HistoryError, Outcome
from .log import logger

__all__ = ["Found", "read_transcripts", "transcripts_dir"]

# The server under its default name, its name before 0.21, or bundled in a plugin.
_TOOL = re.compile(r"^mcp__(?:\w+_)?(?:text-wall-breaker|pretty-prompt)__(ask|live)$")
# A call that outlasts the client's limit first returns this; the real result follows in
# a task notification.
_MOVED = re.compile(r"moved to the background as task (\w+)")
# On the answer an ask was stopped at; older transcripts have the second name.
_STOPPED = ("stopped", "interrupted")
# The user pressed Esc in Claude Code while the page was open.
_USER_INTERRUPT = "[Request interrupted"
_NOTIFICATION = re.compile(r"<task-id>(\w+)</task-id>.*?<result>\s*(.*?)\s*</result>", re.DOTALL)
_RELEVANT = ('__ask"', '__live"', "tool_result", "<task-id>")


@dataclass(slots=True, kw_only=True)
class _Call:
    id: str
    time: str
    cwd: str
    branch: str
    arguments: dict[str, Any]
    result: dict[str, Any] | None = None
    # What came back was an error message, so no page was shown.
    failed: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class Found:
    entries: list[Entry]
    # Calls that never showed a page (rejected or not delivered), and ones not understood.
    skipped: int


@dataclass(slots=True)
class _Transcript:
    """What one file's lines refer to, while it is read."""

    calls: dict[str, _Call] = field(default_factory=dict)
    pending: dict[str, _Call] = field(default_factory=dict)
    tasks: dict[str, _Call] = field(default_factory=dict)
    live: dict[str, _Call] = field(default_factory=dict)
    drafts: dict[str, _Call] = field(default_factory=dict)

    def settle(self, call: _Call, text: str) -> None:
        try:
            result = json.loads(text)
        except ValueError:
            result = None
        if not isinstance(result, dict):
            if moved := _MOVED.search(text):
                self.tasks[moved.group(1)] = call
            elif not text.startswith(_USER_INTERRUPT):
                call.failed = call.result is None
            return
        if resume := result.get("resume"):
            self.drafts[str(resume)] = call
        session = result.get("live")
        if isinstance(session, dict):
            self.live[str(session.get("session"))] = call
        # A `live` call returns messages until one returns the answer.
        if call.result is None or _outcome(result) is not Outcome.OPEN:
            call.result = result

    def read_line(self, row: dict[str, Any]) -> None:
        message = row.get("message")
        content = message.get("content") if isinstance(message, dict) else row.get("content")
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                self._tool_use(row, block)
            elif call := self.pending.get(str(block.get("tool_use_id"))):
                self.settle(call, _text(block.get("content")))
        if self.tasks:
            for text in (_text(content), _text(row.get("prompt"))):
                for task, result in _NOTIFICATION.findall(text):
                    if call := self.tasks.get(task):
                        self.settle(call, result)

    def _tool_use(self, row: dict[str, Any], block: dict[str, Any]) -> None:
        tool = _TOOL.match(str(block.get("name")))
        arguments = block.get("input")
        if tool is None or not isinstance(arguments, dict):
            return
        call_id = str(block.get("id"))
        if call_id in self.pending:
            # Claude Code may log a request again, as a line without time or folder.
            return
        if tool.group(1) == "live":
            if asked := self.live.get(str(arguments.get("session"))):
                self.pending[call_id] = asked
            return
        if earlier := self.drafts.get(str(arguments.get("resume"))):
            self.pending[call_id] = earlier
            return
        self.calls[call_id] = self.pending[call_id] = _Call(
            id=call_id,
            time=str(row.get("timestamp")),
            cwd=str(row.get("cwd") or ""),
            branch=str(row.get("gitBranch") or ""),
            arguments=arguments,
        )


def _text(content: object) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(str(b.get("text", "")) for b in content if isinstance(b, dict))


def _outcome(result: dict[str, Any]) -> Outcome:
    answers = result.get("answers")
    entries = [result, *(a for a in answers or [] if isinstance(a, dict))]
    if any(entry.get(key) for entry in entries for key in _STOPPED):
        return Outcome.STOPPED
    if result.get("cancelled"):
        return Outcome.CANCELLED
    if result.get("abandoned"):
        return Outcome.CLOSED
    if any(key in entry for entry in entries for key in ("selected", "order", "tiers")):
        return Outcome.ANSWERED
    return Outcome.OPEN


@cache
def _project(cwd: str) -> str:
    """Return the project of a folder that may be gone by now, such as a removed worktree."""
    directory = Path(cwd)
    while not directory.is_dir() and directory != directory.parent:
        directory = directory.parent
    return project_and_branch(directory)[0]


def _entry(call: _Call) -> Entry | None:
    """`call` as a history entry; None if it showed no page.

    Raises TypeError or ValueError if it is not understood.
    """
    result = call.result or {}
    if result.get("not_delivered") or call.failed:
        return None
    arguments = {k: v for k, v in call.arguments.items() if k in AskRequest.model_fields}
    if arguments.get("resume"):
        return None
    asked_at = datetime.fromisoformat(call.time)
    request = AskRequest.model_validate(arguments, extra="ignore").validated()
    if asked_at.tzinfo is None:
        return None
    outcome = _outcome(result)
    raw = result.get("answers") if request.questions is not None else [result]
    raw = raw if isinstance(raw, list) else []
    stopped = next(
        (i for i, a in enumerate(raw) if isinstance(a, dict) and any(a.get(k) for k in _STOPPED)),
        None,
    )
    return Entry(
        id=call.id,
        asked_at=asked_at,
        project=_project(request.project or call.cwd),
        branch=call.branch if call.branch != "HEAD" else "",
        agent=request.agent or "",
        outcome=outcome,
        header=request.header,
        questions=recorded_questions(
            request.steps, raw, finished=outcome is Outcome.ANSWERED, stopped=stopped
        ),
    )


def transcripts_dir() -> Path:
    base = os.environ.get("CLAUDE_CONFIG_DIR")
    return (Path(base) if base else Path.home() / ".claude") / "projects"


def read_transcripts(directory: Path) -> Found:
    """Every `ask` in the transcripts below `directory`; `HistoryError` if there is none."""
    if not directory.is_dir():
        raise HistoryError(f"no Claude Code transcripts: {directory} is not a folder")
    calls: dict[str, _Call] = {}
    for path in sorted(directory.rglob("*.jsonl")):
        transcript = _Transcript()
        try:
            with path.open(encoding="utf-8", errors="replace") as lines:
                for line in lines:
                    if not any(key in line for key in _RELEVANT):
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError:
                        # The last line of a session that is being written.
                        continue
                    if isinstance(row, dict):
                        transcript.read_line(row)
        except OSError as exc:
            raise HistoryError(f"cannot read {path}: {exc.strerror}") from exc
        for call_id, call in transcript.calls.items():
            # A resumed session copies earlier lines into its own file, at times without
            # the result.
            if call_id not in calls or calls[call_id].result is None:
                calls[call_id] = call
    kept = []
    for call in calls.values():
        try:
            entry = _entry(call)
        except (TypeError, ValueError):
            logger.info("import: a call is not understood", exc_info=True)
            continue
        if entry is not None:
            kept.append(entry)
    return Found(entries=kept, skipped=len(calls) - len(kept))

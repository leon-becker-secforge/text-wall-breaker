"""The question history: every `ask` and its answer, kept until the user deletes it.

One SQLite file beside the log, private to the user. Recording never fails an `ask`: a
problem is logged and the call goes on.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import NotRequired, TypedDict

from . import config
from .gitdiff import project_and_branch
from .log import log_path, logger

__all__ = [
    "Entry",
    "HistoryError",
    "Outcome",
    "RecordedAnswer",
    "RecordedOption",
    "RecordedQuestion",
    "add_imported",
    "begin",
    "clear",
    "delete",
    "discard",
    "entries",
    "finish",
    "history_path",
]


class HistoryError(Exception):
    """The history file cannot be read or written."""


class Outcome(StrEnum):
    """How an `ask` ended; the page shows the value."""

    ANSWERED = "answered"
    STOPPED = "stopped"
    # Only from asks before Stop replaced Cancel.
    CANCELLED = "cancelled"
    CLOSED = "closed"
    # Still open, or the agent or its process stopped waiting before the user answered.
    OPEN = "no answer"


class RecordedOption(TypedDict):
    id: str
    label: str
    recommended: bool
    caveat: NotRequired[str]
    body: NotRequired[str]
    sample: NotRequired[str]


class RecordedAnswer(TypedDict, total=False):
    """What the user gave, by option id; empty if nothing."""

    selected: list[str]
    free_text: str
    order: list[str]
    excluded: list[str]
    tiers: dict[str, list[str]]
    unsorted: list[str]


class RecordedQuestion(TypedDict):
    question: str
    options: list[RecordedOption]
    answer: RecordedAnswer
    skipped: bool
    stopped: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class Entry:
    id: str
    asked_at: datetime
    project: str
    branch: str
    agent: str
    outcome: Outcome
    header: str
    questions: list[RecordedQuestion]


_SCHEMA_VERSION = 1
# A deleted ask keeps its row with an empty `record`, so that a later import does not
# bring it back. What is left says when it was asked and a hash of its questions.
_SCHEMA = """
CREATE TABLE IF NOT EXISTS asks (
    id TEXT PRIMARY KEY,
    asked_at TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    imported INTEGER NOT NULL,
    project TEXT NOT NULL,
    branch TEXT NOT NULL,
    agent TEXT NOT NULL,
    outcome TEXT NOT NULL,
    record TEXT
);
CREATE INDEX IF NOT EXISTS asks_fingerprint ON asks (fingerprint);
"""
_BUSY_SECONDS = 5.0

# A transcript notes a call when the agent makes it, the server when it starts, which is
# later by however long the user took to permit the call.
_SAME_CALL_WINDOW = timedelta(hours=1)


def history_path() -> Path:
    return log_path().with_name("history.db")


@contextmanager
def _database() -> Generator[sqlite3.Connection]:
    """Yield a connection whose changes are committed on success; `HistoryError` otherwise."""
    path = history_path()
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.parent.chmod(0o700)
        # Before SQLite opens it, which would create it readable for everyone. SQLite gives
        # its journal the permissions of the database.
        path.touch(mode=0o600)
        path.chmod(0o600)
        db = sqlite3.connect(path, timeout=_BUSY_SECONDS)
        try:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > _SCHEMA_VERSION:
                raise HistoryError(
                    f"{path} was written by a newer text-wall-breaker; update this one"
                )
            # Deleted text is overwritten with zeros instead of staying in free pages.
            db.execute("PRAGMA secure_delete = ON")
            if version < _SCHEMA_VERSION:
                db.executescript(_SCHEMA)
                db.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
            with db:
                yield db
        finally:
            db.close()
    except (sqlite3.Error, OSError, ValueError) as exc:
        raise HistoryError(f"cannot use the question history {path}: {exc}") from exc


def _fingerprint(questions: list[RecordedQuestion]) -> str:
    asked = [[q["question"], [option["label"] for option in q["options"]]] for q in questions]
    return hashlib.sha256(json.dumps(asked).encode()).hexdigest()


def _storable(text: str) -> str:
    """`text` without half characters, which a folder name can hold and SQLite refuses."""
    return text.encode("utf-8", "replace").decode()


def _iso(moment: datetime) -> str:
    """`moment` in the one form the table holds, so that text order is time order."""
    return moment.astimezone(UTC).isoformat(timespec="milliseconds")


def _record(header: str, questions: list[RecordedQuestion]) -> str:
    return json.dumps({"header": header, "questions": questions})


def _logged[T](action: Callable[[], T]) -> T | None:
    try:
        return action()
    except HistoryError:
        logger.exception("question history not updated")
        return None


def begin(
    *,
    header: str,
    questions: list[RecordedQuestion],
    directory: Path,
    agent: str | None,
    now: datetime | None = None,
) -> str | None:
    """Record an ask that is about to open; its id, or None if nothing is recorded."""
    if not config.current.history:
        return None
    entry_id = secrets.token_hex(8)
    project, branch = project_and_branch(directory)

    def insert() -> str:
        with _database() as db:
            db.execute(
                "INSERT INTO asks VALUES (?, ?, ?, 0, ?, ?, ?, ?, ?)",
                (
                    entry_id,
                    _iso(now or datetime.now(UTC)),
                    _fingerprint(questions),
                    _storable(project),
                    _storable(branch or ""),
                    _storable(agent or ""),
                    Outcome.OPEN,
                    _record(header, questions),
                ),
            )
        return entry_id

    return _logged(insert)


def finish(
    entry_id: str | None, *, outcome: Outcome, header: str, questions: list[RecordedQuestion]
) -> None:
    """Store how the ask `begin` recorded ended; nothing if the user deleted it meanwhile."""
    if entry_id is None:
        return

    def update() -> None:
        with _database() as db:
            db.execute(
                "UPDATE asks SET outcome = ?, record = ? WHERE id = ? AND record IS NOT NULL",
                (outcome, _record(header, questions), entry_id),
            )

    _logged(update)


def discard(entry_id: str | None) -> None:
    """Forget an ask that no browser ever showed."""
    if entry_id is None:
        return

    def remove() -> None:
        with _database() as db:
            db.execute("DELETE FROM asks WHERE id = ?", (entry_id,))

    _logged(remove)


def entries() -> list[Entry]:
    """Every recorded ask, newest first."""
    with _database() as db:
        rows = db.execute(
            "SELECT id, asked_at, project, branch, agent, outcome, record FROM asks "
            "WHERE record IS NOT NULL ORDER BY asked_at DESC"
        ).fetchall()
    return [
        Entry(
            id=entry_id,
            asked_at=datetime.fromisoformat(asked_at),
            project=project,
            branch=branch,
            agent=agent,
            outcome=Outcome(outcome),
            **json.loads(record),
        )
        for entry_id, asked_at, project, branch, agent, outcome, record in rows
    ]


_FORGET = "UPDATE asks SET record = NULL, project = '', branch = '', agent = '', outcome = ''"


def delete(entry_id: str) -> bool:
    """Delete one ask; whether there was one."""
    with _database() as db:
        done = db.execute(f"{_FORGET} WHERE id = ? AND record IS NOT NULL", (entry_id,))
        return done.rowcount > 0


def clear() -> int:
    """Delete every ask; how many there were."""
    with _database() as db:
        return db.execute(f"{_FORGET} WHERE record IS NOT NULL").rowcount


def _recorded_itself(db: sqlite3.Connection, entry: Entry, taken: set[str]) -> str | None:
    """Return the id of the entry the server made for the call `entry` was read from."""
    rows = db.execute(
        "SELECT id, asked_at FROM asks WHERE fingerprint = ? AND NOT imported",
        (_fingerprint(entry.questions),),
    ).fetchall()
    near = [
        (distance, entry_id)
        for entry_id, asked_at in rows
        if entry_id not in taken
        and (distance := abs(datetime.fromisoformat(asked_at) - entry.asked_at))
        <= _SAME_CALL_WINDOW
    ]
    return min(near)[1] if near else None


def add_imported(found: list[Entry]) -> int:
    """Add asks read from elsewhere; how many were new, or answered since the last import.

    Skipped are the others imported or deleted before, and those the server recorded itself.
    """
    added = 0
    # An entry of the server's own stands for one call: the same question may be asked
    # twice within the window.
    taken: set[str] = set()
    with _database() as db:
        known = {row[0] for row in db.execute("SELECT id FROM asks WHERE imported")}
        for entry in sorted(found, key=lambda entry: entry.asked_at):
            if entry.id not in known and (own := _recorded_itself(db, entry, taken)):
                taken.add(own)
                continue
            added += db.execute(
                "INSERT INTO asks VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?) ON CONFLICT (id) "
                "DO UPDATE SET outcome = excluded.outcome, record = excluded.record "
                "WHERE record IS NOT NULL AND outcome = ? AND excluded.outcome != outcome",
                (
                    entry.id,
                    _iso(entry.asked_at),
                    _fingerprint(entry.questions),
                    _storable(entry.project),
                    _storable(entry.branch),
                    _storable(entry.agent),
                    entry.outcome,
                    _record(entry.header, entry.questions),
                    Outcome.OPEN,
                ),
            ).rowcount
    return added

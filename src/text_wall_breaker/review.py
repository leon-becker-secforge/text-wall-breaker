# Any: comments and results are JSON dicts shaped by the page and the agent client.
"""One `review` round trip: validate, write the page, open it, wait for the submission.

`run_review` is synchronous and blocking, exactly the same shape as `ask.run_ask`, see
there for the shared-tab/one-off-tab split this mirrors, and the module docstring for why
`review` is its own tool rather than a mode of `ask` (ADR 0001).

The one deliberate divergence from `ask`: cancelling a review returns whatever comments
and overall_note the operator already left, instead of discarding them the way `ask`'s
all-or-nothing cancel does, see ADR 0002. Approve, Submit and Cancel share one payload
shape; `Submission.kind` tells them apart and the result names the outcome (ADR 0007).
"""

from __future__ import annotations

import secrets
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, PrivateAttr

from . import config
from .ask import BrowserUnavailable, not_delivered, open_in_browser
from .diff import (
    DiffLine,
    InvalidDiff,
    expansion_lines,
    file_status,
    parse_unified_diff,
    rows_with_context,
    shown_new_side,
)
from .listener import LoopbackListener, SessionListener, Submission
from .origin import render_origin, validated_agent
from .page import (
    ReviewNote,
    ReviewPage,
    asset_base_url_for,
    build_review_page,
    read_saved_theme,
)
from .render import rendered_view
from .session import get_shared_session

__all__ = [
    "BrowserUnavailable",
    "InvalidReview",
    "Note",
    "Page",
    "ReviewRequest",
    "addressable_rows",
    "extract_comments",
    "result_from_submission",
    "run_review",
]

# Key of `run_review`'s result when a live session starts instead of a report: its value
# is the generation of the page on screen, and the shared tab stays claimed.
LIVE_START = "live_start"


class InvalidReview(ValueError):
    """The request cannot produce a reviewable page."""


class Page(BaseModel):
    """One file's diff, shown as one page."""

    path: Annotated[
        str, Field(description="The file's path, shown on the page and echoed on comments.")
    ]
    diff: Annotated[
        str,
        Field(
            description="Raw unified diff text for this file, as `git diff` prints it, "
            "with at least one `@@` hunk header."
        ),
    ]
    blurb: Annotated[
        str | None,
        Field(description="Optional Markdown at the top of this page only, e.g. why it changed."),
    ] = None

    def validated(self, *, label: str) -> Page:
        if not self.path.strip():
            raise InvalidReview(f"{label}: path is empty")
        if not self.diff.strip():
            raise InvalidReview(f"{label}: diff is empty")
        try:
            parse_unified_diff(self.diff)
        except InvalidDiff as exc:
            raise InvalidReview(f"{label}: {exc}") from exc
        return self


class Note(BaseModel):
    """The agent's remark on a line or run of lines of a page, GLOSSARY.md's "Agent note".

    Anchored like a comment: `side`/`line` is the first row, `end_side`/`end_line` the last
    (set both or neither). Read-only on the page and not echoed in the result.
    """

    path: Annotated[str, Field(description="The page's path, as given or as the repo diff has it.")]
    side: Annotated[
        Literal["new", "old"],
        Field(description='"new" for a line of the new file, "old" for a deleted line.'),
    ]
    line: Annotated[int, Field(description="That side's 1-based line number in the file.")]
    text: Annotated[str, Field(description="The remark, as Markdown.")]
    end_side: Annotated[
        Literal["new", "old"] | None, Field(description="Last row of a run; with end_line.")
    ] = None
    end_line: Annotated[int | None, Field(description="Last row of a run; with end_side.")] = None


class ReviewRequest(BaseModel):
    """A validated `review` call, see GLOSSARY.md's "Review" section."""

    pages: list[Page] = []
    notes: list[Note] = []
    header: str | None = None
    title: str = "Claude Code"
    # path -> the file's new-side text, set only by the `repo` source, which can read it.
    # It lets the page show the lines between the hunks; see `expansion`.
    files: dict[str, str] = {}
    # The repository the `repo` source diffed: where a rendered view finds its images.
    root: str | None = None
    agent: str | None = None
    # Notes as page data, once checked: validating parses every diff, and the tool, the
    # run and the page builder all ask. A request is not changed after it is built.
    _notes: dict[str, list[ReviewNote]] | None = PrivateAttr(default=None)
    _validated: bool = PrivateAttr(default=False)

    def validated(self) -> ReviewRequest:
        if self._validated:
            return self
        self.agent = validated_agent(self.agent, InvalidReview)
        if not self.pages:
            raise InvalidReview("pages is empty; give pages, or repo to diff a git repository")
        seen: set[str] = set()
        for index, page in enumerate(self.pages):
            page.validated(label=f"pages[{index}]")
            # Comments, notes and the page's file list are all keyed by path.
            if page.path in seen:
                raise InvalidReview(f"pages[{index}]: duplicate path {page.path!r}")
            seen.add(page.path)
        self.page_notes()
        self._validated = True
        return self

    def page_notes(self) -> dict[str, list[ReviewNote]]:
        """Per path, the notes as page data, each checked against the rows its diff shows.

        A note on a row the page does not show (an unchanged line outside the hunks, an
        old-side line that is not deleted, a wrong path) raises: a note the operator can
        never see would silently lose the agent's reasoning.
        """
        if self._notes is None:
            self._notes = self._checked_notes()
        return self._notes

    def _checked_notes(self) -> dict[str, list[ReviewNote]]:
        rows = {
            page.path: [
                (row.side, row.line)
                for row in parse_unified_diff(page.diff)
                if row.side is not None and row.line is not None
            ]
            for page in self.pages
        }
        found: dict[str, list[ReviewNote]] = {}
        for index, note in enumerate(self.notes):
            label = f"notes[{index}]"
            if note.path not in rows:
                raise InvalidReview(f"{label}: no page with path {note.path!r}")
            if not note.text.strip():
                raise InvalidReview(f"{label}: text is empty")
            shown = rows[note.path]
            if (note.end_side is None) != (note.end_line is None):
                raise InvalidReview(f"{label}: set end_side and end_line together, or neither")
            start = (note.side, note.line)
            if start not in shown:
                raise InvalidReview(
                    f"{label}: {note.side} line {note.line} is not a row of the diff of "
                    f"{note.path} (only changed lines and their context, old side for "
                    "deleted lines only)"
                )
            entry: ReviewNote = {
                "side": note.side,
                "line": note.line,
                "text": note.text.strip(),
            }
            if note.end_side is not None and note.end_line is not None:
                end = (note.end_side, note.end_line)
                if end not in shown:
                    raise InvalidReview(f"{label}: end {end[0]} line {end[1]} is not a row")
                if shown.index(end) < shown.index(start):
                    raise InvalidReview(f"{label}: the end comes before the start")
                if end != start:
                    entry["end_side"], entry["end_line"] = end
            found.setdefault(note.path, []).append(entry)
        return found

    def expansion(self) -> dict[str, list[str]]:
        """Per path, the file's lines, for each page whose text is the diff's new side.

        A text that does not match its diff is left out, so nothing is expanded from a
        file that is not the one the diff was taken from.
        """
        found: dict[str, list[str]] = {}
        for page in self.pages:
            text = self.files.get(page.path)
            lines = expansion_lines(page.diff, text) if text is not None else None
            if lines is not None:
                found[page.path] = lines
        return found


def _build_html(
    request: ReviewRequest,
    *,
    submit_url: str,
    status_url: str | None = None,
    generation: int = 0,
    live: str = "off",
) -> str:
    expansion = request.expansion()
    notes = request.page_notes()
    asset_base_url = asset_base_url_for(status_url)
    entries: list[ReviewPage] = []
    for page in request.pages:
        lines = expansion.get(page.path)
        rendered = rendered_view(
            page.path,
            lines if lines is not None else shown_new_side(page.diff),
            root=request.root,
            asset_base_url=asset_base_url,
        )
        status, renamed_from = file_status(page.diff)
        entries.append(
            {
                "path": page.path,
                "status": status,
                "renamed_from": renamed_from,
                "diff": page.diff,
                "blurb": page.blurb,
                "lines": lines,
                "notes": notes.get(page.path),
                "rendered": rendered,
            }
        )
    return build_review_page(
        pages=entries,
        header=request.header,
        title=request.title,
        accent=config.current.accent,
        theme=read_saved_theme(),
        submit_url=submit_url,
        status_url=status_url,
        generation=generation,
        live=live if status_url else "off",
        origin=render_origin(request.agent, request.root),
    )


def build_live_html(request: ReviewRequest, session: SessionListener, generation: int) -> str:
    """Return the page of a live session's `generation`, on the shared tab."""
    return _build_html(
        request,
        submit_url=session.submit_url,
        status_url=session.status_url,
        generation=generation,
        live="on",
    )


_MARKERS = {"add": "+", "del": "-", "ctx": " "}


def addressable_rows(
    pages: list[Page], expansion: dict[str, list[str]]
) -> dict[str, list[DiffLine]]:
    """Per path, the rows of its diff a comment can address, in display order.

    A comment's coordinates are checked against these rather than trusted outright, the
    page is the only thing that should ever POST here, but the result is what the agent
    acts on, same reasoning as `ask._extract_answer` filtering ids against known options.
    The rows' text doubles as `context` in the returned comment, so the agent doesn't have
    to re-parse its own diff to see what a comment was about. A page that can expand has
    its hidden lines addressable too, in the place they take between the hunks.
    """
    rows: dict[str, list[DiffLine]] = {}
    for page in pages:
        lines = expansion.get(page.path)
        rows[page.path] = (
            rows_with_context(page.diff, lines)
            if lines is not None
            else [
                row
                for row in parse_unified_diff(page.diff)
                if row.side is not None and row.line is not None
            ]
        )
    return rows


def _is_line(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _context(rows: list[DiffLine]) -> str:
    """One row's text as is; a range's rows one per line, each with its diff marker.

    A range may mix deleted and added rows, which look alike without the marker.
    """
    if len(rows) == 1:
        return rows[0].text
    return "\n".join(_MARKERS[row.kind] + row.text for row in rows)


def _valid_quote(raw: object, rows: list[DiffLine]) -> str | None:
    """`raw` if it is real text of `rows` and shorter than all of it, else None.

    Whitespace is compared loosely: the page reads a selection back from rendered text.
    """
    if not isinstance(raw, str) or not raw.strip():
        return None
    haystack = " ".join("\n".join(row.text for row in rows).split())
    needle = " ".join(raw.split())
    return raw.strip() if needle in haystack and needle != haystack else None


def extract_comments(
    pages: list[Page], raw: object, expansion: dict[str, list[str]]
) -> list[dict[str, Any]]:
    rows_by_path = addressable_rows(pages, expansion)
    index_by_path = {
        path: {(row.side, row.line): i for i, row in enumerate(rows)}
        for path, rows in rows_by_path.items()
    }
    comments: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return comments
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        path = entry.get("path")
        side = entry.get("side")
        line = entry.get("line")
        text = entry.get("text")
        if not isinstance(path, str) or side not in ("old", "new") or not _is_line(line):
            continue
        if not isinstance(text, str) or not text.strip():
            continue
        index = index_by_path.get(path, {})
        start = index.get((side, line))
        if start is None:
            continue
        end = start
        end_side, end_line = entry.get("end_side"), entry.get("end_line")
        if end_side is not None or end_line is not None:
            if end_side not in ("old", "new") or not _is_line(end_line):
                continue
            found = index.get((end_side, end_line))
            if found is None or found < start:
                continue
            end = found
        rows = rows_by_path[path][start : end + 1]
        comment: dict[str, Any] = {"path": path, "side": side, "line": line}
        if end != start:
            comment["end_side"] = end_side
            comment["end_line"] = end_line
        comment["text"] = text.strip()
        comment["context"] = _context(rows)
        quote = _valid_quote(entry.get("quote"), rows)
        if quote is not None:
            comment["quote"] = quote
        comments.append(comment)
    return comments


def _extract_page_notes(pages: list[Page], raw: object) -> list[dict[str, str]]:
    """Return the non-empty page notes whose path is one of `pages`, in the order sent."""
    if not isinstance(raw, list):
        return []
    paths = {page.path for page in pages}
    notes: list[dict[str, str]] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        path, text = entry.get("path"), entry.get("text")
        if isinstance(path, str) and path in paths and isinstance(text, str) and text.strip():
            notes.append({"path": path, "text": text.strip()})
    return notes


def result_from_submission(
    pages: list[Page],
    submission: Submission | None,
    progress: dict[str, Any] | None,
    expansion: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """Approve, submit, cancel or abandon, all in one shape, named by `outcome`.

    An abandoned review (no submission) returns what the page last reported in its
    heartbeat, the same way cancel keeps its comments (ADR 0002). `expansion` is
    `ReviewRequest.expansion()`: the hidden lines a comment may also address.
    """
    data = submission.data if submission is not None else (progress or {})
    comments = extract_comments(pages, data.get("comments"), expansion or {})
    note = data.get("overall_note")
    result: dict[str, Any] = {
        "comments": comments,
        "page_notes": _extract_page_notes(pages, data.get("page_notes")),
        "overall_note": note.strip() if isinstance(note, str) and note.strip() else None,
    }
    if submission is None:
        result["abandoned"] = True
        result["outcome"] = "abandoned"
    elif submission.kind == "cancel":
        result["cancelled"] = True
        result["outcome"] = "cancelled"
    else:
        # The page is untrusted input: "approved" holds only when nothing was left, so an
        # agent may proceed on it without reading comments.
        has_remarks = bool(comments or result["page_notes"] or result["overall_note"])
        result["outcome"] = (
            "approved" if submission.kind == "approve" and not has_remarks else "submitted"
        )
    return result


def _run_review_reusing_tab(
    request: ReviewRequest, session: SessionListener, *, live: bool
) -> dict[str, Any]:
    """Review `request` on `session`'s already-claimed, possibly already-open tab."""
    submit_url, status_url = session.submit_url, session.status_url

    generation = session.publish(
        lambda generation: _build_html(
            request,
            submit_url=submit_url,
            status_url=status_url,
            generation=generation,
            live="on" if live else "offer",
        )
    )
    if not session.show_in_tab(generation, open_in_browser):
        return not_delivered()
    if live:
        return {LIVE_START: generation}

    submission = session.wait_for_answer()
    if submission is not None and submission.kind == "live_start":
        return {LIVE_START: generation}
    session.end_question()
    return result_from_submission(
        request.pages, submission, session.progress(), request.expansion()
    )


def _run_review_with_new_tab(request: ReviewRequest) -> dict[str, Any]:
    """Review `request` with its own one-off tab, used when the shared one is busy."""
    token = secrets.token_hex(16)

    with LoopbackListener(token) as listener:
        submit_url = listener.submit_url
        html = _build_html(request, submit_url=submit_url)

        directory = Path(tempfile.mkdtemp(prefix="text-wall-breaker-review-"))
        try:
            page = directory / "review.html"
            page.write_text(html, encoding="utf-8")
            open_in_browser(page)
            submission = listener.wait()
        finally:
            shutil.rmtree(directory, ignore_errors=True)
        if not listener.page_seen:
            return not_delivered()
        progress = listener.progress()

    return result_from_submission(request.pages, submission, progress, request.expansion())


def run_review(
    request: ReviewRequest,
    *,
    live: bool = False,
    own_tab: bool = False,
    start_live: Callable[[SessionListener, int], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Open the page for `request` and block until the user ends it.

    When the user starts a live session (or `live` is set), `start_live(session, generation)`
    builds it on the shared tab and returns what the caller gets instead of a result; without
    it the result is `{LIVE_START: generation}`.

    Returns `{"outcome", "comments": [...], "page_notes": [{"path", "text"}],
    "overall_note": "..." | None}`. `outcome` is "approved" (Approve, all three empty) or
    "submitted" (Submit). Cancel adds `"cancelled": True` and outcome "cancelled"
    (comments/overall_note reflect whatever existed at that point, see the module docstring
    and ADR 0002). `"abandoned": True` with outcome "abandoned" means the tab was closed
    first (comments/overall_note from the page's last progress report). Instead of all of
    that, `{"not_delivered": True}`
    if the page never loaded in a browser at all. Each comment is
    `{"path", "side", "line", "text", "context"}`, `side` being "old" or "new", `line`
    that side's 1-based line number in the file at `path`, and `context` the diff line's
    own text (not the operator's remark), see GLOSSARY.md's "Comment".

    Tries to reuse the process's one shared browser tab first (the same one `ask`/`show`
    use), falling back to a fresh one-off tab if that shared tab is already busy with
    another call, see `ask.run_ask`'s module docstring for the same split. `own_tab` skips
    the shared tab, and with it any live session.
    """
    request = request.validated()
    if own_tab and not live:
        return _run_review_with_new_tab(request)

    session = get_shared_session()
    if session.try_claim():
        # A live session keeps the tab claimed until it ends (see live.LiveSession), so the
        # tab is released unless `start_live` took it over; if that raises, it is released.
        keep_tab = False
        try:
            result = _run_review_reusing_tab(request, session, live=live)
            if LIVE_START in result:
                if start_live is not None:
                    result = start_live(session, result[LIVE_START])
                keep_tab = True
            return result
        finally:
            if not keep_tab:
                session.release()
    if live:
        raise InvalidReview(
            "live=true needs the shared browser tab, which another call is using; "
            "try again when it is free"
        )
    return _run_review_with_new_tab(request)

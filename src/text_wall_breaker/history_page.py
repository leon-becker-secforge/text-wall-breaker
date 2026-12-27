# Any: replies to the page and results are JSON objects.
"""Serves the question history's page from this process until its tab is closed."""

from __future__ import annotations

import html
import json
import re
import secrets
import sys
import threading
import time
from http import HTTPStatus
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

from . import config, history
from .ask import open_in_browser
from .history import Entry, HistoryError, RecordedAnswer, RecordedOption, RecordedQuestion
from .listener import ABANDON_SECONDS, DELIVERY_SECONDS, BaseHandler, ThreadedServer
from .log import logger
from .markdown import render_inline, render_markdown
from .page import build_history_page, read_saved_theme, save_theme

__all__ = ["run_history"]

# A page says goodbye when it is closed and also when it is reloaded, and a second tab on
# the same history may still be open: its heartbeat comes every 5 s.
_GOODBYE_SECONDS = 12.0
_POLL_SECONDS = 0.2

_IMAGE = re.compile(r"!\[([^\]]*)\]\(([^)]*)\)")
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_MARKS = re.compile(r"[*`]|^#+ |^> ", re.MULTILINE)


def _without_images(text: str) -> str:
    # The file may have changed or gone since, and serving any path a record names would
    # open the disk to it.
    return _IMAGE.sub(lambda m: f"*[image: {m.group(1) or m.group(2)}]*", text)


def _plain(text: str) -> str:
    """Return the first paragraph of `text` without its Markdown."""
    first = _without_images(text).strip().split("\n\n")[0]
    return " ".join(_MARKS.sub("", _LINK.sub(r"\1", first)).split())


def _brief(question: RecordedQuestion) -> str:
    """Return the picks of an answer on one line."""
    answer = question["answer"]
    labels = {option["id"]: _plain(option["label"]) for option in question["options"]}

    def names(ids: list[str]) -> str:
        return ", ".join(labels[i] for i in ids if i in labels)

    if "tiers" in answer:
        parts = [f"{tier}: {names(ids)}" for tier, ids in answer["tiers"].items() if ids]
    elif "order" in answer:
        parts = [", ".join(f"{n}. {labels[i]}" for n, i in enumerate(answer["order"], 1))]
    else:
        return names(answer.get("selected", []))
    left_out = names(answer.get("excluded", []) + answer.get("unsorted", []))
    return "; ".join([*parts, *([f"left out: {left_out}"] if left_out else [])])


def _row(question: RecordedQuestion) -> dict[str, Any]:
    texts = [question["question"], question["answer"].get("free_text", "")]
    for option in question["options"]:
        texts += [option["label"], option.get("caveat", "")]
        texts += [option.get("body", ""), option.get("sample", "")]
    return {
        "title": _plain(question["question"]),
        "brief": _brief(question),
        "text": question["answer"].get("free_text", ""),
        "skipped": question["skipped"],
        "find": "\n".join(texts).lower(),
    }


def _summary(entries: list[Entry]) -> list[dict[str, Any]]:
    return [
        {
            "id": entry.id,
            "time": entry.asked_at.isoformat(),
            "project": entry.project,
            "agent": entry.agent,
            "outcome": entry.outcome,
            "questions": [_row(question) for question in entry.questions],
        }
        for entry in entries
    ]


def _option_marks(answer: RecordedAnswer) -> dict[str, str]:
    """Return what to show beside each option the user picked or placed, by its id."""
    marks = dict.fromkeys(answer.get("selected", []), "\u2713")
    marks |= {option: f"{n}." for n, option in enumerate(answer.get("order", []), 1)}
    for tier, ids in answer.get("tiers", {}).items():
        marks |= dict.fromkeys(ids, tier)
    return marks


def _option_html(option: RecordedOption, mark: str | None) -> str:
    badge = ' <span class="twb-option-recommended">Recommended</span>'
    parts = [f"<b>{render_inline(option['label'])}</b>{badge if option.get('recommended') else ''}"]
    if caveat := option.get("caveat"):
        parts.append(f'<div class="hist-caveat">{render_inline(caveat)}</div>')
    parts += [
        f'<div class="hist-body">{render_markdown(_without_images(text))}</div>'
        for text in (option.get("sample"), option.get("body"))
        if text
    ]
    chosen = " hist-chosen" if mark else ""
    return (
        f'<li class="hist-option{chosen}"><span class="hist-mark">{html.escape(mark or "")}'
        f"</span><div>{''.join(parts)}</div></li>"
    )


def _detail(entry: Entry, index: int) -> str:
    question = entry.questions[index]
    answer = question["answer"]
    marks = _option_marks(answer)
    options = "".join(_option_html(o, marks.get(o["id"])) for o in question["options"])
    pieces = [entry.project, entry.branch, entry.agent, entry.outcome]
    out = [f'<p class="hist-meta">{html.escape(" \u00b7 ".join(p for p in pieces if p))}</p>']
    if entry.header:
        context = render_markdown(_without_images(entry.header))
        out.append(f'<details class="hist-context"><summary>Context</summary>{context}</details>')
    text = render_markdown(_without_images(question["question"]))
    out.append(f'<div class="hist-question">{text}</div>')
    if options:
        out.append(f'<ul class="hist-options">{options}</ul>')
    if written := answer.get("free_text"):
        out.append(f'<div class="hist-text"><span>You wrote</span>{html.escape(written)}</div>')
    if not answer:
        out.append(f'<p class="hist-none">{"Skipped" if question["skipped"] else "No answer"}</p>')
    return "".join(out)


class _Server(ThreadedServer):
    token: str
    seen = False
    last_activity = 0.0
    goodbye: float | None = None

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"

    def page(self) -> bytes:
        """Build the page anew for every load, so that a reload keeps the chosen theme."""
        return build_history_page(
            base_url=self.base_url,
            token=self.token,
            accent=config.current.accent,
            theme=read_saved_theme(),
        ).encode()

    def note_activity(self) -> None:
        self.seen = True
        self.last_activity = time.monotonic()
        self.goodbye = None

    def ended(self, started: float) -> bool:
        now = time.monotonic()
        if not self.seen:
            return now > started + DELIVERY_SECONDS
        if self.goodbye is not None and now > self.goodbye + _GOODBYE_SECONDS:
            return True
        return now > self.last_activity + ABANDON_SECONDS


class _Handler(BaseHandler):
    @property
    def history_server(self) -> _Server:
        # cast: the handler class is only ever served by _Server, typed as BaseServer.
        return cast("_Server", self.server)

    def _allowed(self, query: dict[str, list[str]]) -> bool:
        if self._foreign_host():
            return False
        if not secrets.compare_digest(
            query.get("t", [""])[0].encode(), self.history_server.token.encode()
        ):
            self._reply(HTTPStatus.FORBIDDEN, {"error": "bad token"})
            return False
        self._trust()
        self.history_server.note_activity()
        return True

    def _reply(self, status: HTTPStatus, body: object) -> None:
        self._send(status, json.dumps(body).encode(), "application/json")

    def _send(self, status: HTTPStatus, body: bytes, content_type: str) -> None:
        self._respond(
            status, body, content_type, cors=False, headers=(("Cache-Control", "no-store"),)
        )

    def do_GET(self) -> None:
        parts = urlsplit(self.path)
        query = parse_qs(parts.query)
        if not self._allowed(query):
            return
        if parts.path == "/":
            self._send(HTTPStatus.OK, self.history_server.page(), "text/html; charset=utf-8")
            return
        try:
            entries = history.entries()
        except HistoryError as exc:
            logger.exception("cannot read the question history")
            self._reply(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
            return
        if parts.path == "/asks":
            self._reply(HTTPStatus.OK, _summary(entries))
            return
        wanted, index = query.get("id", [""])[0], query.get("question", [""])[0]
        entry = next((e for e in entries if e.id == wanted), None)
        if (
            parts.path != "/detail"
            or entry is None
            or not index.isdecimal()
            or int(index) >= len(entry.questions)
        ):
            self._reply(HTTPStatus.NOT_FOUND, {"error": "no such question"})
            return
        body = _detail(entry, int(index)).encode("utf-8", "replace")
        self._send(HTTPStatus.OK, body, "text/html; charset=utf-8")

    def do_POST(self) -> None:
        parts = urlsplit(self.path)
        if not self._allowed(parse_qs(parts.query)):
            return
        raw = self._read_body()
        if raw is None:
            return
        try:
            message = json.loads(raw)
        except ValueError:
            message = None
        if parts.path != "/submit" or not isinstance(message, dict):
            self._reply(HTTPStatus.BAD_REQUEST, {"error": "not understood"})
            return
        kind, value = message.get("kind"), str(message.get("value", ""))
        if kind == "goodbye":
            self.history_server.goodbye = time.monotonic()
        elif kind == "theme":
            save_theme(value)
        elif kind == "delete":
            try:
                history.delete(value)
            except HistoryError as exc:
                logger.exception("cannot delete from the question history")
                self._reply(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
                return
        elif kind != "heartbeat":
            self._reply(HTTPStatus.BAD_REQUEST, {"error": "unknown kind"})
            return
        self._reply(HTTPStatus.OK, {})


def run_history() -> dict[str, Any]:
    """Open the page and serve it until its tab is closed or the user presses Ctrl-C."""
    # Read here first, so that an unusable file is an error message and not an empty page.
    count = len(history.entries())
    server = _Server(("127.0.0.1", 0), _Handler)
    server.token = secrets.token_hex(16)
    thread = threading.Thread(target=server.serve_forever, args=(_POLL_SECONDS,), daemon=True)
    thread.start()
    try:
        open_in_browser(f"{server.base_url}/?t={server.token}")
        sys.stderr.write("Showing the question history. Close its tab or press Ctrl-C to end.\n")
        started = time.monotonic()
        while not server.ended(started):
            time.sleep(_POLL_SECONDS)
    except KeyboardInterrupt:
        # The normal way to end it from a terminal.
        return {"shown": count}
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    if server.seen:
        return {"shown": count}
    return {"not_delivered": True, "reason": "no browser loaded the page within 30 seconds"}

# Any: live payloads are JSON dicts exchanged with the page.
"""A live `ask` session: one question page the operator and the agent talk across.

See ADR 0005 and GLOSSARY.md's "Live session". The page talks to this through its own
`SessionListener` (`POST /submit` with kind "live", `GET /live`), the agent through `live`
calls, each running `LiveAsk.call` in a worker thread. The chat is the only exchange: one
per question, each message optionally about one option. The operator ends the session by
sending the answer, stopping or closing the tab, and the call that sees the end returns
the result a plain `ask` returns.
"""

from __future__ import annotations

import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from .advice import ChatMessage
from .listener import Submission
from .live_common import (
    LiveBase,
    LiveCall,
    LiveError,
    Reply,
    Tab,
    no_such_session,
)
from .markdown import render_markdown
from .session import detach_shared_session, forget_live, register_live

__all__ = ["ASK_ATTACH_INSTRUCTION", "LiveAsk"]

ASK_ATTACH_INSTRUCTION = (
    "Live ask: call live(session) now and keep calling it until it returns the answer. "
    "Each call returns the operator's new messages; answer with replies to chat (with "
    "several questions, to the question's id or position). Use wait=false to acknowledge "
    "before long work."
)

_MAX_MESSAGE_CHARS = 20_000
_MAX_LABEL_CHARS = 200
# A guest's messages that can wait for the operator at once, so that a link in the wrong
# hands cannot bury the chat.
_MAX_HELD = 20

# What `LiveAsk` needs to republish the page after the agent replaced the question or its
# options: given the new question and options (None: unchanged), it returns the page
# builder, the new `questions` and the option ids the operator had picked that are gone.
type Refresher = Callable[
    [str | None, list[Any] | None],
    tuple[Callable[[int], str], list[tuple[str | None, set[str]]], list[str]],
]


class _Held(StrEnum):
    WAITING = "waiting"
    PASSED = "passed"
    DISMISSED = "dismissed"


@dataclass(slots=True, kw_only=True)
class _GuestMessage:
    """A guest's chat message, kept apart from the chat the agent's calls read."""

    sent: ChatMessage
    state: _Held
    # The chat's length when it was written; once passed on, its index in the chat.
    at: int


class LiveAsk(LiveBase):
    """State of one live `ask`, shared by the page's requests and the agent's calls."""

    def __init__(
        self,
        session: Tab,
        *,
        generation: int,
        questions: list[tuple[str | None, set[str]]],
        build_result: Callable[[Submission | None], dict[str, Any]],
        prepare_refresh: Refresher | None = None,
    ) -> None:
        """Set up a live ask.

        `questions` lists each question's id (if it has one) and option ids, in order;
        `build_result` makes the `ask` result from the operator's final submission (None:
        the tab was abandoned). `prepare_refresh` validates a replacement of the question
        or its options and returns what to publish; None if the ask cannot be refreshed.
        """
        self.id = "la-" + secrets.token_hex(4)
        self._session = session
        self._questions = questions
        self._build_result = build_result
        self._prepare_refresh = prepare_refresh
        self._cond = threading.Condition()
        self._generation = generation
        self._chat: list[dict[str, Any]] = []
        self._inbox: list[dict[str, Any]] = []
        # A message's index here is its id. Nothing of one leaves for the agent unless the
        # operator passes it on, and then only its text (ADR 0011).
        self._from_guests: list[_GuestMessage] = []
        self._version = 0
        # `_blocking`: a call waits for the operator (shown on the page). `_busy`: a call
        # is anywhere past its first check, refresh included.
        self._blocking = False
        self._busy = False
        self._since = time.monotonic()
        self._final: Submission | None = None
        self._abandoned = False
        self._done = False
        self._closed = False
        session.live = self
        detach_shared_session(session)
        register_live(self.id, self)
        self._start_reaper()

    # ---- the page ----

    def poll(self, *, restore: bool) -> dict[str, Any]:  # noqa: ARG002 - same signature as the live session
        with self._cond:
            return {
                "session": self.id,
                "generation": self._generation,
                "version": self._version,
                "agent": {
                    "waiting": self._blocking,
                    "seconds": int(time.monotonic() - self._since),
                },
                "chat": self._chat,
                "held": self._held(),
                "ended": self._final is not None or self._abandoned,
            }

    def _held(self) -> list[dict[str, Any]]:
        """Return what the operator has still to pass on or dismiss."""
        if self._final is not None or self._abandoned:
            return []
        return [
            {"id": i, "name": m.sent.name, "text": m.sent.text, "q": m.sent.question}
            for i, m in enumerate(self._from_guests)
            if m.state is _Held.WAITING
        ]

    # ---- a guest of a share (see share.Share) ----

    def hold(self, message: ChatMessage) -> tuple[int, dict[str, Any]]:
        """Keep a guest's message for the operator. It does not wake the agent's call."""
        with self._cond:
            if self._final is not None or self._done or self._abandoned:
                return 409, {"error": "The discussion has ended."}
            if len(self._held()) >= _MAX_HELD:
                return 429, {
                    "error": "Too many messages are waiting. Try again once some are read."
                }
            self._from_guests.append(
                _GuestMessage(sent=message, state=_Held.WAITING, at=len(self._chat))
            )
            return 200, {"ok": True}

    def guest_view(self, guest: str) -> dict[str, Any]:
        """Return the chat as `guest` sees it: with their own messages and no one else's held.

        The agent's messages come as their Markdown, which the share renders.
        """
        with self._cond:
            own = [m for m in self._from_guests if m.sent.guest == guest]
            passed = {m.at for m in own if m.state is _Held.PASSED}
            view: list[dict[str, Any]] = []
            for index in range(len(self._chat) + 1):
                view += [
                    {"from": "guest", "state": m.state, "text": m.sent.text, "q": m.sent.question}
                    for m in own
                    if m.state is not _Held.PASSED and m.at == index
                ]
                if index == len(self._chat):
                    break
                entry = self._chat[index]
                shown = {"from": entry["from"], "text": entry["text"], "q": entry["q"]}
                if index in passed:
                    shown |= {"from": "guest", "state": _Held.PASSED}
                view.append(shown)
            return {"live": self._final is None and not self._abandoned, "chat": view}

    def handle(self, data: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """One operator event from the page: a chat message, or "pass" or "dismiss"."""
        with self._cond:
            if self._final is not None or self._done:
                return 409, {"error": "the session has ended"}
            if data.get("type") in ("pass", "dismiss"):
                return self._decide(data.get("id"), passed=data["type"] == "pass")
            if data.get("type") != "chat":
                return 400, {"error": "unknown event"}
            text = data.get("text")
            if not isinstance(text, str) or not text.strip():
                return 400, {"error": "empty message"}
            text = text.strip()[:_MAX_MESSAGE_CHARS]
            ref = self._reference(data.get("ref"))
            if ref is None:
                return 400, {"error": "unknown question"}
            index, option, label = ref
            entry: dict[str, Any] = {"from": "operator", "text": text, "q": index}
            inbox: dict[str, Any] = {"chat": text}
            if option is not None:
                entry["option"] = inbox["option"] = option
                if label:
                    entry["label"] = label
            self._say(entry, inbox)
            return 200, {}

    def _decide(self, message_id: object, *, passed: bool) -> tuple[int, dict[str, Any]]:
        if (
            type(message_id) is not int
            or not 0 <= message_id < len(self._from_guests)
            or (held := self._from_guests[message_id]).state is not _Held.WAITING
        ):
            return 404, {"error": "no such message"}
        if not passed:
            held.state = _Held.DISMISSED
            return 200, {}
        held.state, held.at = _Held.PASSED, len(self._chat)
        # From here on an ordinary message of the operator, without the guest's name.
        index, text = held.sent.question, held.sent.text
        self._say({"from": "operator", "text": text, "q": index}, {"chat": text})
        return 200, {}

    def _say(self, entry: dict[str, Any], inbox: dict[str, Any]) -> None:
        """Add a message of the operator to the chat and wake the agent's call."""
        if len(self._questions) > 1:
            inbox["question"] = self._questions[entry["q"]][0] or entry["q"]
        self._chat.append(entry)
        self._inbox.append(inbox)
        self._version += 1
        self._cond.notify_all()

    def _reference(self, raw: object) -> tuple[int, str | None, str] | None:
        """Return the question a message belongs to, its option and the option's label.

        The option is the one the message is about (if the page named a known one), with
        its label as the page showed it; None for an unknown question. The page names the
        question by its position. A single-question ask needs no reference: its one
        question is the default. The agent gets the question's id, or its position (from
        0) when it has none, only with several questions.
        """
        single = len(self._questions) == 1
        if not isinstance(raw, dict):
            return (0, None, "") if single else None
        index = raw.get("question", 0 if single else None)
        if not isinstance(index, int) or isinstance(index, bool):
            return None
        if not 0 <= index < len(self._questions):
            return None
        option = raw.get("option")
        if not isinstance(option, str) or option not in self._questions[index][1]:
            return index, None, ""
        label = raw.get("label")
        return index, option, label.strip()[:_MAX_LABEL_CHARS] if isinstance(label, str) else ""

    def on_progress(self, data: dict[str, Any]) -> None:
        """Do nothing: the listener keeps the answers so far for `resume`."""

    def on_submission(self, submission: Submission) -> None:
        if submission.kind not in ("submit", "stop"):
            return
        with self._cond:
            self._final = submission
            self._version += 1
            self._cond.notify_all()

    # ---- the agent ----

    def call(self, request: LiveCall) -> dict[str, Any]:
        """Handle one `live` call.

        Post, maybe replace the question or options, then wait for the operator's next
        message.
        """
        try:
            return self._call(request)
        finally:
            self._close_if_done()

    def _call(self, request: LiveCall) -> dict[str, Any]:
        if request.has_review_arguments():
            raise LiveError("refresh, git_range, paths, pages and notes are for review sessions")
        update = (request.question, request.options) if request.has_ask_arguments() else None
        with self._cond:
            if request.session_id != self.id or self._done:
                raise no_such_session(request.session_id)
            # `_busy` from here on, not only while waiting: a refresh runs outside the
            # lock, and a second call slipping in then would refresh from the same state.
            if self._busy:
                raise LiveError("another live call is already waiting on this session")
            if self._final is not None or self._abandoned:
                return self._finish(refresh_dropped=update is not None)
            targets = [self._reply_target(reply) for reply in request.replies]
            self._busy = True
            self._since = time.monotonic()
            self._version += 1
        try:
            extra: dict[str, Any] = {}
            if update is not None:
                dropped = self._refresh(*update)
                if dropped is None:
                    extra["refresh_dropped"] = True
                else:
                    extra["refreshed"] = {"dropped_picks": dropped}
            # After the refresh: an agent told that it failed sends its replies again.
            with self._cond:
                for reply, index in zip(request.replies, targets, strict=True):
                    self._post(reply, index)
                self._version += 1
            return self._wait(request, extra)
        finally:
            with self._cond:
                self._busy = False

    def _refresh(self, question: str | None, options: list[Any] | None) -> list[str] | None:
        """Republish the page with a new question or options.

        Return the option ids picked that no longer exist, or None if the operator answered
        first: that answer belongs to the page as it was. The page reloads itself and keeps
        what survives.
        """
        if self._prepare_refresh is None:
            raise LiveError("this session cannot be refreshed")
        if question is None and options is None:
            return []
        with self._cond:
            if self._final is not None:
                return None
            builder, questions, dropped = self._prepare_refresh(question, options)
            generation = self._session.publish(builder)
            for message in self._chat:
                if message["from"] == "agent":
                    message["html"] = self._render(message["text"])
            self._questions = questions
            self._generation = generation
            self._version += 1
        return dropped

    def _reply_target(self, reply: Reply) -> int:
        """Return the question a reply answers: its id or position, or "chat" with one question."""
        if not reply.text.strip():
            raise LiveError("a reply needs text")
        if len(self._questions) == 1:
            if reply.to != "chat":
                raise LiveError('a live ask with one question has one chat: reply to "chat"')
            return 0
        for index, (question_id, _) in enumerate(self._questions):
            if reply.to == question_id:
                return index
        if reply.to.isdecimal() and int(reply.to) < len(self._questions):
            return int(reply.to)
        raise LiveError(
            "a live ask has one chat per question: reply to a question's id, or its "
            "position from 0 when it has none"
        )

    def _post(self, reply: Reply, index: int) -> None:
        text = reply.text.strip()
        self._chat.append({"from": "agent", "text": text, "html": self._render(text), "q": index})

    def _render(self, text: str) -> str:
        # Also run again after each publish, which forgets the images rendered before it.
        return render_markdown(text, asset_base_url=self._session.asset_base_url)

    def _transcript(self) -> list[dict[str, Any]]:
        """Return every message, without the page's own fields.

        Flat for one question, grouped by question (its id, else position) for several.
        """
        flat = [
            {k: v for k, v in message.items() if k not in ("html", "q", "label")}
            for message in self._chat
        ]
        if len(self._questions) == 1:
            return flat
        groups: list[dict[str, Any]] = []
        for index, (question_id, _) in enumerate(self._questions):
            messages = [m for m, raw in zip(flat, self._chat, strict=True) if raw["q"] == index]
            if messages:
                groups.append({"question": question_id or index, "messages": messages})
        return groups

    def _finish(self, *, refresh_dropped: bool = False) -> dict[str, Any]:
        result = self._build_result(self._final)
        if refresh_dropped:
            result["refresh_dropped"] = True
        if self._chat:
            result["chat"] = self._transcript()
        self._done = True
        self._session.live = None
        self._session.end_question()
        forget_live(self.id)
        return result

# Any: a guest's payload and the answers read from it are JSON.
"""What a guest sends to a share, read as untrusted input (ADR 0011)."""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

__all__ = [
    "NAME_MAX",
    "TEXT_MAX",
    "Advice",
    "ChatMessage",
    "InvalidAdvice",
    "is_guest_key",
    "read_advice",
    "read_chat_message",
]

# Characters, per name and per question's text. The guest's page sets the same as
# `maxlength`, which counts UTF-16 units and so never lets more through.
NAME_MAX = 40
TEXT_MAX = 10_000

# Controls that reorder the text around them, so that it reads other than it is.
_BIDI_CONTROLS = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")

# What the guest's page makes up to tell its own messages from another guest's.
_GUEST_KEY = re.compile(r"[0-9a-f]{32}")


class InvalidAdvice(Exception):
    """A guest sent something that is no advice; the message is for the guest."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Advice:
    name: str
    # One per question, in order: `free_text`, plus `selected`, `order` and `excluded`,
    # or `tiers` and `unsorted` where the guest picked or sorted something.
    answers: tuple[dict[str, Any], ...]
    # The questions the operator has taken this over on, by position.
    taken: frozenset[int] = frozenset()


def _plain(text: str) -> str:
    """Return `text` without control characters, lone surrogates and bidi controls."""
    return "".join(
        c
        for c in text.replace("\r\n", "\n")
        if c in "\n\t" or (unicodedata.category(c) not in ("Cc", "Cs") and c not in _BIDI_CONTROLS)
    ).strip()


def is_guest_key(key: object) -> bool:
    return isinstance(key, str) and _GUEST_KEY.fullmatch(key) is not None


def _payload(body: bytes, unreadable: str) -> dict[str, Any]:
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise InvalidAdvice(unreadable) from exc
    if not isinstance(payload, dict):
        raise InvalidAdvice(unreadable)
    return payload


def _name(payload: dict[str, Any]) -> str:
    name = payload.get("name")
    # A name is one line.
    name = " ".join(_plain(name).split()) if isinstance(name, str) else ""
    if not name:
        raise InvalidAdvice("Enter your name first.")
    if len(name) > NAME_MAX:
        raise InvalidAdvice(f"The name is longer than {NAME_MAX} characters.")
    return name


def read_advice(
    body: bytes, answer_of: Callable[[int, object], dict[str, Any]], steps: int
) -> Advice:
    """Return the advice in `body`, or raise `InvalidAdvice`.

    `answer_of` reads what was sent for one of the `steps` questions, against that
    question; it returns {} for nothing entered.
    """
    payload = _payload(body, "The advice could not be read.")
    name = _name(payload)
    sent = payload.get("answers")
    sent = sent if isinstance(sent, list) else []
    answers = []
    for index in range(steps):
        raw = sent[index] if index < len(sent) else None
        if isinstance(raw, dict) and isinstance(text := raw.get("free_text"), str):
            text = _plain(text)
            if len(text) > TEXT_MAX:
                raise InvalidAdvice(f"A text is longer than {TEXT_MAX} characters.")
            raw = {**raw, "free_text": text}
        answers.append(answer_of(index, raw))
    if not any(answers):
        raise InvalidAdvice("Answer at least one question first.")
    return Advice(name=name, answers=tuple(answers))


@dataclass(frozen=True, slots=True, kw_only=True)
class ChatMessage:
    guest: str
    name: str
    text: str
    # The question it was written under, from 0.
    question: int


def read_chat_message(body: bytes, steps: int) -> ChatMessage:
    """Return the chat message in `body`, or raise `InvalidAdvice`."""
    unreadable = "The message could not be read."
    payload = _payload(body, unreadable)
    guest, question = payload.get("guest"), payload.get("q")
    if not is_guest_key(guest) or type(question) is not int or not 0 <= question < steps:
        raise InvalidAdvice(unreadable)
    name = _name(payload)
    text = payload.get("text")
    text = _plain(text) if isinstance(text, str) else ""
    if not text:
        raise InvalidAdvice("Write a message first.")
    if len(text) > TEXT_MAX:
        raise InvalidAdvice(f"The message is longer than {TEXT_MAX} characters.")
    return ChatMessage(guest=str(guest), name=name, text=text, question=question)

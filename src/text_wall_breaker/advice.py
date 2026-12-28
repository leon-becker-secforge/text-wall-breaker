# Any: a guest's payload and the answers read from it are JSON.
"""What a guest sends to a share, read as untrusted input (ADR 0011)."""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

__all__ = ["NAME_MAX", "TEXT_MAX", "Advice", "InvalidAdvice", "read_advice"]

# Characters, per name and per question's text. The guest's page sets the same as
# `maxlength`, which counts UTF-16 units and so never lets more through.
NAME_MAX = 40
TEXT_MAX = 10_000

# Controls that reorder the text around them, so that it reads other than it is.
_BIDI_CONTROLS = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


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


def read_advice(
    body: bytes, answer_of: Callable[[int, object], dict[str, Any]], steps: int
) -> Advice:
    """Return the advice in `body`, or raise `InvalidAdvice`.

    `answer_of` reads what was sent for one of the `steps` questions, against that
    question; it returns {} for nothing entered.
    """
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise InvalidAdvice("The advice could not be read.") from exc
    if not isinstance(payload, dict):
        raise InvalidAdvice("The advice could not be read.")
    name = payload.get("name")
    # A name is one line.
    name = " ".join(_plain(name).split()) if isinstance(name, str) else ""
    if not name:
        raise InvalidAdvice("Enter your name first.")
    if len(name) > NAME_MAX:
        raise InvalidAdvice(f"The name is longer than {NAME_MAX} characters.")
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

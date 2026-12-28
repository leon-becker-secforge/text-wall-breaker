# Any: a guest's payload and the answers read from it are JSON.
"""What a guest sends to a share, read as untrusted input (ADR 0011)."""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

__all__ = [
    "NAME_MAX",
    "TEXT_MAX",
    "Advice",
    "ChatMessage",
    "Choice",
    "Choices",
    "InvalidAdvice",
    "advice_on",
    "is_guest_key",
    "page_version",
    "read_advice",
    "read_chat_message",
    "still_offered",
]

# Characters, per name and per question's text. The guest's page sets the same as
# `maxlength`, which counts UTF-16 units and so never lets more through.
NAME_MAX = 40
TEXT_MAX = 10_000

# A model reads what a page does not show, so a guest could instruct the agent unseen
# through text the operator takes over. Besides controls, surrogates and format characters
# (with the bidi controls among them), these are invisible without being in such a category:
# the fillers, and the plane of tag characters and supplementary variation selectors.
_UNSEEN = re.compile(
    "[\u034f\u115f\u1160\u17b4\u17b5\u2065\u3164\uffa0\ufff0-\ufff8\U000e0000-\U000e0fff]"
)

# Format characters too, but scripts and emoji need them.
_JOINERS = "\u200c\u200d"
_SELECTORS = "\u180b\u180c\u180d\u180f\ufe00-\ufe0f"
_SELECTOR = re.compile(f"[{_SELECTORS}]")
# A long run of these could spell out bytes.
_JOINING_RUN = re.compile(f"[{_JOINERS}{_SELECTORS}]+")

# Beside the page's own words, one of these would read as said by the page or the agent.
_RESERVED_NAMES = frozenset(
    ("agent", "theagent", "operator", "you", "recommended", "claude", "claudecode")
)

# What the guest's page makes up to tell its own messages from another guest's.
_GUEST_KEY = re.compile(r"[0-9a-f]{32}")


class InvalidAdvice(Exception):
    """A guest sent something that is no advice; the message is for the guest."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Choice:
    """What tells whether an option of a later version of a question is this one."""

    label: str
    # The id is only the option's position: another option can get it.
    numbered: bool


# The choices of one question, by option id.
type Choices = Mapping[str, Choice]


def still_offered(then: Choices, now: Choices) -> set[str]:
    """Return the ids of `then` whose options `now` still has.

    assets/draft.js keeps a page's picks by the same rule.
    """
    return {
        key
        for key, was in then.items()
        if (is_now := now.get(key)) is not None
        and (not (was.numbered or is_now.numbered) or was.label == is_now.label)
    }


@dataclass(frozen=True, slots=True, kw_only=True)
class Advice:
    name: str
    # One per question, in order: `free_text`, plus `selected`, `order` and `excluded`,
    # or `tiers` and `unsorted` where the guest picked or sorted something.
    answers: tuple[dict[str, Any], ...]
    # The questions the operator has taken this over on, by position.
    taken: frozenset[int] = frozenset()
    # Per question, the choices the guest was shown.
    offered: tuple[Choices, ...] = ()


def advice_on(advice: Advice, now: tuple[Choices, ...]) -> dict[str, Any]:
    """Return `advice` as it applies to the questions as they are `now`.

    Picks whose options are gone are left out of `answers`; `gone` has their labels, per
    question.
    """
    answers, gone = [], []
    for answer, then, choices in zip(advice.answers, advice.offered, now, strict=True):
        kept = still_offered(then, choices)
        lost: dict[str, None] = {}

        def keep(ids: list[str], kept: set[str] = kept, lost: dict[str, None] = lost) -> list[str]:
            lost.update(dict.fromkeys(i for i in ids if i not in kept))
            return [i for i in ids if i in kept]

        answers.append(
            {
                key: {tier: keep(ids) for tier, ids in value.items()}
                if key == "tiers"
                else value
                if key == "free_text"
                else keep(value)
                for key, value in answer.items()
            }
        )
        gone.append([then[i].label for i in lost])
    return {"name": advice.name, "answers": answers, "gone": gone, "taken": sorted(advice.taken)}


def _plain(text: str) -> str:
    """Return `text` with every line break a newline and without what would not be seen."""
    kept = []
    for c in text.replace("\r\n", "\n"):
        if c in "\u2028\u2029":
            kept.append("\n")
            continue
        hidden = unicodedata.category(c) in ("Cc", "Cf", "Cs") or _UNSEEN.match(c)
        if not hidden or c in "\n\t" or c in _JOINERS:
            kept.append(c)
    return _JOINING_RUN.sub(_one_of_each, "".join(kept)).strip()


def _one_of_each(run: re.Match[str]) -> str:
    """Return at most one variation selector and one joiner of `run`, where they do something."""
    text = run.string
    # A selector varies the character before it, a joiner also needs one after it.
    before = text[run.start() - 1] if run.start() else " "
    after = text[run.end() : run.end() + 1]
    if before.isspace():
        return ""
    selector = run[0][0] if _SELECTOR.match(run[0]) else ""
    joiner = next((c for c in run[0] if c in _JOINERS), "") if after.strip() else ""
    return selector + joiner


def is_guest_key(key: object) -> bool:
    return isinstance(key, str) and _GUEST_KEY.fullmatch(key) is not None


def _payload(body: bytes, unreadable: str) -> dict[str, Any]:
    try:
        payload = json.loads(body.decode("utf-8"))
    # ValueError: not UTF-8, not JSON, or an integer with more digits than int() takes.
    except (ValueError, RecursionError) as exc:
        raise InvalidAdvice(unreadable) from exc
    if not isinstance(payload, dict):
        raise InvalidAdvice(unreadable)
    return payload


def page_version(body: bytes) -> int:
    """Return the version of the questions the guest page that sent `body` shows; 0 if none."""
    try:
        version = _payload(body, "").get("version")
    except InvalidAdvice:
        return 0
    return version if type(version) is int else 0


def _name(payload: dict[str, Any]) -> str:
    name = payload.get("name")
    # A name is one line.
    name = " ".join(_plain(name).split()) if isinstance(name, str) else ""
    if not name:
        raise InvalidAdvice("Enter your name first.")
    if len(name) > NAME_MAX:
        raise InvalidAdvice(f"The name is longer than {NAME_MAX} characters.")
    # NFKD: also in full-width letters or with accents.
    letters = "".join(c for c in unicodedata.normalize("NFKD", name) if c.isalnum())
    if letters.casefold() in _RESERVED_NAMES:
        raise InvalidAdvice(f"Choose another name: {name} could be mistaken for the page's words.")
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

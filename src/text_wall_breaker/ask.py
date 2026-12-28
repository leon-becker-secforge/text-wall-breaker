# Any: answers and results are JSON dicts shaped by the page and the agent client.
"""One `ask` round trip: validate, write the page, open it, wait for the answer.

`run_ask` is synchronous and blocking by design, it owns a socket and, ordinarily, a
browser tab for its whole duration. The MCP tool runs it in a worker thread so the
server's event loop stays free.

Two ways a call gets its tab, tried in that order:

  1. Reuse the process's one shared `SessionListener` tab (see `session.py`), if nothing
     else is using it right now (see `try_claim`). `show` calls reuse the very same
     session, so an `ask` and a `show` in the same process land in one tab between them.
     The already-open tab notices the new question itself and reloads, see `page.py`'s
     `startReusePolling`, so the person answering doesn't get a new tab per question.
  2. Fall back to a one-off `LoopbackListener` and its own freshly opened tab, exactly as
     every call worked before tab reuse existed. This is what makes two overlapping `ask`
     calls safe: the second one can't wait for the first to free the shared tab, so it
     gets its own instead of blocking or colliding with it.

A stopped or abandoned ask that had answers entered returns a `resume` id: the server keeps
them as a draft, and a call with `resume` reopens the same questions with those answers
prefilled. An abandoned page's answers are those of its last report; it reports every change.

A stopped ask (see GLOSSARY.md's Stop) ends the call at once with the answers entered so
far, the stopped-at one marked, so the agent reads it before anything else.
"""

from __future__ import annotations

import re
import secrets
import shutil
import tempfile
import threading
import time
from collections.abc import Callable, Generator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Annotated, Any, cast

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator

from . import config, history
from .advice import Advice, Choice, Choices, read_advice, still_offered
from .glossary import load as load_glossary
from .glossary import used_in
from .history import RecordedAnswer, RecordedOption, RecordedQuestion
from .listener import LoopbackListener, SessionListener, Submission, call_cancelled
from .live_ask import ASK_ATTACH_INSTRUCTION, LiveAsk
from .live_common import LiveError
from .log import active_log
from .markdown import LONG_QUESTION_CHARS, first_paragraph
from .opener import BrowserUnavailable, find_opener
from .origin import AGENT_DESCRIPTION, render_origin, validated_agent
from .page import (
    build_multi_page,
    build_page,
    read_saved_theme,
)
from .session import get_shared_session
from .share import GuestPage, Share

__all__ = [
    "AskRequest",
    "BrowserUnavailable",
    "InvalidAsk",
    "Option",
    "Question",
    "recorded_questions",
    "run_ask",
]

# Whether an answer carries how it was reached: `changed_from` (options picked, then
# abandoned) and, per entry of `questions`, `visits` (how often that step was shown).
# The user is the one being observed, so this is a single switch rather than something
# spread across the page and the result: set it to False and neither field is returned
# nor mentioned in the tool description. `expanded` predates it and is not covered.
SHARE_INTERACTION_SIGNALS = True


# The page never loaded, so nobody saw the question: the agent should fall back at once,
# not treat it like an `abandoned` one. See listener.DELIVERY_SECONDS.
def not_delivered() -> dict[str, Any]:
    path = active_log()
    details = f"Details: {path}" if path else "No log is kept (--log-level off, or the log failed)."
    return {
        "not_delivered": True,
        "reason": (
            "the browser opener ran without an error, but no browser loaded the page within "
            "the delivery window (about 30s): the browser may be on another display, profile "
            "or machine, or blocked 127.0.0.1. Fall back to text; retry only if the browser "
            f"was just starting. {details}"
        ),
    }


class InvalidAsk(ValueError):
    """The request cannot produce an answerable page."""


# Short enough that a caveat stays one line on the page. Enforced rather than documented:
# the reason caveats exist is that agents write long when allowed, and a long caveat is
# just a second body that happens to be visible.
CAVEAT_MAX_CHARS = 160


class Option(BaseModel):
    """One choice on the page."""

    # A misnamed field must fail the call, not vanish from the page.
    model_config = ConfigDict(extra="forbid")

    id: Annotated[
        str | None,
        Field(
            description="Optional stable identifier returned in `selected`; never shown "
            'to the user. Omitted: the 1-based position as a string ("1", "2", ...). '
            "Give a short slug to match answers by name."
        ),
    ] = None
    label: Annotated[
        str,
        Field(description="Short text; inline Markdown (bold, code, links) renders."),
    ]
    caveat: Annotated[
        str | None,
        Field(
            default=None,
            description="Optional one-line precondition or cost that could flip the "
            "choice, visible even while the body is collapsed. Drawn as a highlighted "
            "strip, so use it sparingly: one on every option drowns out the one that "
            f"matters. Inline Markdown, at most {CAVEAT_MAX_CHARS} characters.",
        ),
    ] = None
    body: Annotated[
        str | None,
        Field(
            default=None,
            description="Optional longer Markdown shown under the label, same role as "
            "AskUserQuestion's description.",
        ),
    ] = None
    # Keep the fence example: without it, Haiku agents sent every code sample unfenced.
    sample: Annotated[
        str | None,
        Field(
            default=None,
            description="Optional specimen of what this option would produce, for the "
            "user to compare by looking. Markdown. Code, JSON, logs and command output "
            'must be a fenced block, "```json\\n{...}\\n```"; unfenced, line breaks and '
            "indentation are lost. Plain text only for wording. Always visible, side by "
            "side with the other options' samples, so do not repeat it in body, which is "
            "for reasons. Not on a rank question.",
        ),
    ] = None
    selected: Annotated[
        bool,
        Field(
            description="Prefill: the option starts checked, for the user to keep or "
            "change. Several per question need multi_select. Not counted as picked in "
            "`changed_from`.",
        ),
    ] = False
    recommended: Annotated[
        bool,
        Field(
            description="The option you lean towards: it gets a Recommended badge and "
            "its long body starts open (not beside samples), but stays unchecked for the "
            "user to pick. Two in one question without multi_select is an error. Put the "
            "reason in caveat or body.",
        ),
    ] = False

    # The id is only the option's position: another option can get it when they are replaced.
    _numbered: bool = PrivateAttr(default=False)

    @property
    def key(self) -> str:
        """`id`, typed as filled in: `AskStep.validated` gives every option one."""
        if self.id is None:
            raise RuntimeError("option id read before AskStep.validated")
        return self.id


_OPTIONS_JSON_IN_TEXT = re.compile(r'"(?:options|label|questions)"\s*:')


class Question(BaseModel):
    """One question on a page: the single-question shape, reused for `questions`."""

    model_config = ConfigDict(extra="forbid")

    id: Annotated[
        str | None,
        Field(
            description="Optional stable identifier, echoed as `id` on this question's "
            "entry in `answers` so a result is matched by id, not position. Unique "
            "within the ask. Never shown to the user."
        ),
    ] = None
    question: Annotated[str, Field(description="The question, as Markdown.")]
    options: Annotated[
        list[Option],
        Field(description="The choices to offer. May be omitted only if allow_free_text is true."),
    ] = []
    multi_select: Annotated[
        bool, Field(description="Allow more than one option to be selected.")
    ] = False
    allow_free_text: Annotated[
        bool, Field(description="Show a free-text box alongside the options.")
    ] = True
    free_text: Annotated[
        str | None,
        Field(description="Prefill: text the free-text box starts with, for the user to edit."),
    ] = None
    rank: Annotated[
        bool | list[str] | None,
        Field(
            description="Questions only: the user ranks `options` instead of picking. "
            "true: one ordered list, items below a cut line left out. Tier names "
            '(["Now", "Next", "Later"]): sorted into those tiers. The answer carries '
            "`order` and `excluded`, or `tiers` and `unsorted`, instead of `selected`."
        ),
    ] = None
    # The `order` or `tiers` a `resume` reopens a rank question with. Kept apart from
    # `options`, whose order stays the agent's: `_entered` compares against it.
    _rank_prefill: dict[str, Any] | None = PrivateAttr(default=None)

    @property
    def tiers(self) -> list[str] | None:
        """The tier names of a tiers question, else None."""
        return self.rank if isinstance(self.rank, list) else None

    @property
    def ranked(self) -> bool:
        return self.rank is True or isinstance(self.rank, list)

    def validated(self, *, label: str) -> Question:
        """Return self, or raise `InvalidAsk` naming `label` if unanswerable."""
        if self.id is not None and not self.id.strip():
            raise InvalidAsk(f"{label}: id is empty; omit it or give a non-empty one")
        if not self.question.strip():
            raise InvalidAsk(f"{label}: question is empty")
        if self.ranked:
            self._validate_rank(label)
        if not self.options and not self.allow_free_text:
            raise InvalidAsk(
                f"{label}: options is empty and allow_free_text is false, so it would "
                "have no way to answer; supply options, or set allow_free_text"
            )
        if not self.options and _OPTIONS_JSON_IN_TEXT.search(self.question):
            # Only the combination: a question that quotes JSON, or an empty option
            # list on its own, stays valid.
            raise InvalidAsk(
                f"{label}: options is empty but the question or header text contains "
                'tool-argument JSON (`"options":`, `"label":` or `"questions":`). An '
                'unescaped or stray `\\"` in an earlier string argument probably closed '
                "it early and swallowed the rest of the call; check the quoting of "
                "`header` and `question`, and pass options as the `options` argument"
            )
        for position, option in enumerate(self.options, start=1):
            if option.id is None:
                option.id = str(position)
                option._numbered = True
        recommended = sum(1 for option in self.options if option.recommended)
        if recommended > 1 and not self.multi_select:
            raise InvalidAsk(
                f"{label}: {recommended} options are recommended but multi_select is "
                "false; recommend at most one"
            )
        prefilled = sum(1 for option in self.options if option.selected)
        if prefilled > 1 and not self.multi_select:
            raise InvalidAsk(
                f"{label}: {prefilled} options are selected but multi_select is false; "
                "prefill at most one"
            )
        seen: set[str] = set()
        for option in self.options:
            if not option.key.strip():
                raise InvalidAsk(f"{label}: every option needs a non-empty id")
            if not option.label.strip():
                raise InvalidAsk(f"{label}: option {option.id!r} has an empty label")
            if option.caveat is not None:
                if "\n" in option.caveat:
                    raise InvalidAsk(
                        f"{label}: option {option.id!r} has a caveat spanning several "
                        "lines; a caveat is one line, so move the rest into body"
                    )
                if len(option.caveat) > CAVEAT_MAX_CHARS:
                    raise InvalidAsk(
                        f"{label}: option {option.id!r} has a caveat of "
                        f"{len(option.caveat)} characters; the limit is {CAVEAT_MAX_CHARS}, "
                        "so move the rest into body"
                    )
            if option.id in seen:
                raise InvalidAsk(f"{label}: duplicate option id {option.id!r}")
            seen.add(option.key)
        return self

    def _validate_rank(self, label: str) -> None:
        if len(self.options) < 2:
            raise InvalidAsk(f"{label}: rank needs at least 2 options to rank")
        if self.multi_select or any(o.selected or o.recommended for o in self.options):
            raise InvalidAsk(
                f"{label}: multi_select, selected and recommended have no meaning on a "
                "rank question; drop them"
            )
        if any(o.sample for o in self.options):
            raise InvalidAsk(
                f"{label}: sample is not shown on a rank question; an ordered list always "
                "shows body, so put the sample there"
            )
        tiers = self.tiers
        if tiers is None:
            return
        if not tiers:
            raise InvalidAsk(f"{label}: rank is an empty list; give tier names, or true")
        if any(not name.strip() for name in tiers):
            raise InvalidAsk(f"{label}: rank has an empty tier name")
        if len(set(tiers)) != len(tiers):
            raise InvalidAsk(f"{label}: rank has a duplicate tier name")


def refuse_rank(data: Any) -> Any:
    """Return the arguments of an ask, or raise if they rank outside `questions`."""
    if isinstance(data, dict) and "rank" in data:
        raise ValueError("rank belongs to a question in `questions`, also for only one")
    return data


class AskRequest(BaseModel):
    """A validated `ask` call.

    Either the top-level `question`/`options`/`multi_select`/`allow_free_text` (one
    question) or `questions` (several, on one page) is set, never both. See
    `page.build_multi_page` for why the multi-question page is a separate builder rather
    than a generalisation of the single-question one.
    """

    model_config = ConfigDict(extra="forbid")

    question: Annotated[
        str, Field(description="The question, as Markdown. Leave unset when `questions` is used.")
    ] = ""
    options: Annotated[
        list[Option],
        Field(description="The choices to offer. May be omitted only if allow_free_text is true."),
    ] = []
    multi_select: Annotated[
        bool, Field(description="Allow more than one option to be selected.")
    ] = False
    allow_free_text: Annotated[
        bool, Field(description="Show a free-text box alongside the options.")
    ] = True
    questions: Annotated[
        list[Question] | None,
        Field(
            description="Several questions on one page, as a list of objects (not a "
            "JSON string). Set instead of "
            "question/options/multi_select/allow_free_text; the result is "
            '{"answers": [...]}.'
        ),
    ] = None
    header: Annotated[
        str,
        Field(
            description="Questions only: Markdown above every question, "
            "typically what earlier rounds settled, so the user answers with it in view. "
            "A long one collapses behind a Context toggle. With a single question, it is "
            "appended to that question as a further paragraph."
        ),
    ] = ""
    resume: str | None = None
    live: bool = False
    project: Annotated[
        str | None,
        Field(
            description="Folder whose GLOSSARY.md (or CONTEXT.md) defines terms on hover. "
            "Default: the server's working directory, walking up to the git root. Set it "
            "when you work somewhere else, such as a git worktree."
        ),
    ] = None
    agent: Annotated[str | None, Field(description=AGENT_DESCRIPTION)] = None
    free_text: str | None = None  # prefill of the single-question shorthand; set by resume only
    # The question history entry this ask is recorded under; a resumed ask keeps its own.
    _record: str | None = PrivateAttr(default=None)
    # How far the answers reached that a resumed ask starts with.
    _reached: int = PrivateAttr(default=0)
    # What guests sent to a share of this ask. Never part of the result or the history.
    _advice: list[Advice] = PrivateAttr(default_factory=list)

    _place_rank = model_validator(mode="before")(refuse_rank)

    @model_validator(mode="after")
    def _fold_header_into_single_question(self) -> AskRequest:
        # The question keeps the lead: its first paragraph renders bold and is judged by
        # `_long_question_hint`, so the header follows as context.
        if self.resume is None and self.questions is None and self.header.strip():
            self.question = f"{self.question.rstrip()}\n\n{self.header.strip()}"
            self.header = ""
        return self

    def validated(self) -> AskRequest:
        """Return self, or raise `InvalidAsk` if the page would be unanswerable."""
        if self.resume is not None:
            if (
                self.question.strip()
                or self.options
                or self.questions is not None
                or self.header.strip()
                or self.live
                or self.project is not None
                or self.agent is not None
            ):
                raise InvalidAsk("resume reopens an earlier ask and takes nothing else")
            return self
        self.agent = validated_agent(self.agent, InvalidAsk)
        if self.questions is not None:
            if self.question.strip() or self.options:
                raise InvalidAsk("set either question/options or questions, not both")
            if not self.questions:
                raise InvalidAsk("questions is empty")
            for index, question in enumerate(self.questions):
                question.validated(label=f"questions[{index}]")
            _check_question_ids(self.questions)
            return self
        self._as_single_question().validated(label="question")
        return self

    def _as_single_question(self) -> Question:
        return Question(
            question=self.question,
            options=self.options,
            multi_select=self.multi_select,
            allow_free_text=self.allow_free_text,
            free_text=self.free_text,
        )

    @property
    def steps(self) -> list[Question]:
        """The page's questions: `questions` as given, or `question` as a list of one."""
        return self.questions if self.questions is not None else [self._as_single_question()]


def open_in_browser(target: Path | str) -> None:
    """Hand `target` to the user's browser, raising `BrowserUnavailable` if it refuses.

    `target` is a `file://`-openable path for a one-shot page, or a `http://127.0.0.1:...`
    URL for a reused-tab session (see `SessionListener`). Which program opens it is
    `opener.find_opener`'s call.
    """
    opener = find_opener()
    if isinstance(opener, str):
        raise BrowserUnavailable(opener)
    opener.open(target)


def _check_question_ids(questions: list[Question]) -> None:
    """Raise `InvalidAsk` if a question id repeats within `questions`."""
    seen: set[str] = set()
    for index, question in enumerate(questions):
        if question.id is None:
            continue
        if question.id in seen:
            raise InvalidAsk(f"questions[{index}]: duplicate question id {question.id!r}")
        seen.add(question.id)


def _extract_answer(step: Question, raw: object, *, multi: bool = False) -> dict[str, Any]:
    """One `{selected, free_text, expanded}` from a page's answer for `step`.

    Plus `changed_from`, and `visits` when `multi`, unless SHARE_INTERACTION_SIGNALS is
    off.

    Ids are filtered against `step` rather than trusted: the page is the only thing
    that should ever POST here, but the answer is what the agent acts on.
    """
    known = {option.id for option in step.options}

    def _known_ids(key: str) -> list[str]:
        raw_ids = raw.get(key) if isinstance(raw, dict) else None
        return [value for value in raw_ids if value in known] if isinstance(raw_ids, list) else []

    free_text = raw.get("free_text") if isinstance(raw, dict) else None
    answer: dict[str, Any] = {
        **({"id": step.id} if step.id is not None else {}),
        **(_ranking(step, raw) if step.ranked else {"selected": _known_ids("selected")}),
        "free_text": free_text.strip() if isinstance(free_text, str) else "",
        "expanded": _known_ids("expanded"),
    }
    if (
        multi
        and isinstance(raw, dict)
        and raw.get("skipped") is True
        and not _entered(step, answer)
    ):
        answer["skipped"] = True
    if not SHARE_INTERACTION_SIGNALS:
        return answer
    if not step.ranked:
        # dict.fromkeys dedupes in first-picked order.
        final = set(answer["selected"])
        changed = dict.fromkeys(value for value in _known_ids("changed_from") if value not in final)
        answer["changed_from"] = list(changed)
    if multi:
        visits = raw.get("visits") if isinstance(raw, dict) else None
        valid = isinstance(visits, int) and not isinstance(visits, bool)
        answer["visits"] = max(visits, 0) if valid else 0
    return answer


def _ranking(step: Question, raw: object) -> dict[str, Any]:
    """`order` and `excluded`, or `tiers` and `unsorted`, from a page's rank answer.

    Every option appears exactly once: ids the page sent twice or never are repaired
    here, a missing one going to the end of `order` or into `unsorted`, in the order
    the agent gave the options. An id in both `order` and `excluded` stays in `order`.
    """
    ids = [option.key for option in step.options]
    raw = raw if isinstance(raw, dict) else {}
    tiers = step.tiers
    if tiers is None:

        def known(key: str) -> list[str]:
            sent = raw.get(key)
            return (
                list(dict.fromkeys(i for i in sent if i in ids)) if isinstance(sent, list) else []
            )

        order = known("order")
        excluded = [i for i in known("excluded") if i not in order]
        order += [i for i in ids if i not in order and i not in excluded]
        return {"order": order, "excluded": excluded}
    sent_tiers = raw.get("tiers")
    sent_tiers = sent_tiers if isinstance(sent_tiers, dict) else {}
    placed: set[str] = set()
    out: dict[str, list[str]] = {}
    for name in tiers:
        members = sent_tiers.get(name)
        members = members if isinstance(members, list) else []
        out[name] = [i for i in dict.fromkeys(members) if i in ids and i not in placed]
        placed.update(out[name])
    return {"tiers": out, "unsorted": [i for i in ids if i not in placed]}


def _entered(step: Question, answer: dict[str, Any]) -> bool:
    """Whether the user gave `answer` anything: a pick, text, a sort or a reorder."""
    if answer.get("free_text"):
        return True
    if step.tiers is not None:
        return any(answer.get("tiers", {}).values())
    if step.ranked:
        default = [option.id for option in step.options]
        return bool(answer.get("excluded")) or answer.get("order") != default
    return bool(answer.get("selected"))


def _choices(step: Question) -> Choices:
    return {o.key: Choice(label=o.label, numbered=o._numbered) for o in step.options}


def _page_option(option: Option) -> dict[str, object]:
    return {**option.model_dump(), "numbered": option._numbered}


def _without_entries(step: Question) -> Question:
    """Return `step` as a guest starts it: no option picked, nothing typed or sorted."""
    blank = step.model_copy(
        update={
            "options": [option.model_copy(update={"selected": False}) for option in step.options],
            "free_text": None,
        }
    )
    blank._rank_prefill = None
    return blank


def _theirs(step: Question, answer: dict[str, Any]) -> tuple[dict[str, str], str]:
    """Return the mark per option id and the text of the operator's `answer` to `step`.

    A ranking left in the agent's order is not marked: nothing tells it from one the
    operator never looked at.
    """
    if step.tiers is not None:
        tiers = answer["tiers"].items()
        marks = {key: f"theirs: {tier}" for tier, keys in tiers for key in keys}
    elif step.ranked:
        marks = {}
        if answer["excluded"] or answer["order"] != [option.key for option in step.options]:
            marks = {key: f"theirs: {at}" for at, key in enumerate(answer["order"], 1)}
            marks |= dict.fromkeys(answer["excluded"], "theirs: left out")
    else:
        marks = dict.fromkeys(answer["selected"], "their pick")
    return marks, answer["free_text"] if step.allow_free_text else ""


def _texts(header: str, steps: list[Question]) -> Generator[str]:
    """Yield the Markdown an ask shows, without its samples: those define no terms."""
    yield header
    for step in steps:
        yield step.question
        for option in step.options:
            yield from (option.label, option.body or "", option.caveat or "")


def _build_html(
    request: AskRequest,
    steps: list[Question],
    *,
    submit_url: str | None,
    status_url: str | None = None,
    generation: int = 0,
    live: str = "off",
    guest: bool = False,
    start: int = 0,
    entries: object = None,
    entered_among: tuple[Choices, ...] = (),
    version: int = 0,
) -> str:
    """Return the page for `request`, single-question or multi- as it calls for.

    `status_url`/`generation`/`live` are only set on the shared-session path, see
    `_run_ask_reusing_tab`, and default to "not reused, no discussion" for the one-shot
    path. `live` is "offer" (the operator may start a discussion) or "on" (one has started).
    `guest` builds a share's page, opened at question `start`; it has no `submit_url`.
    It marks `entries`, what the operator's page had entered, as that page's script
    collects it: among the choices `entered_among`, those since gone left unmarked.
    `version` counts how often the questions were replaced.
    """
    glossary = load_glossary(request.project) if config.current.glossary else None
    if guest and glossary:
        glossary = used_in(glossary, _texts(request.header, steps))
    origin = render_origin(request.agent, request.project)
    share = config.current.share and not guest
    # The operator's saved theme is not the guest's.
    theme = None if guest else read_saved_theme()
    theirs: list[tuple[dict[str, str], str]] = [({}, "")] * len(steps)
    if guest:
        sent = entries if isinstance(entries, dict) else {}
        answers = (
            [_extract_answer(steps[0], sent)]
            if request.questions is None
            else _extract_answers(steps, sent.get("answers"))
        )
        theirs = [_theirs(step, answer) for step, answer in zip(steps, answers, strict=True)]
        for index, then in enumerate(entered_among):
            kept = still_offered(then, _choices(steps[index]))
            marks, text = theirs[index]
            theirs[index] = {key: mark for key, mark in marks.items() if key in kept}, text
        steps = [_without_entries(step) for step in steps]

    def page_options(index: int) -> list[dict[str, object]]:
        marks = theirs[index][0]
        return [
            {**_page_option(option), "theirs": marks.get(option.key)}
            for option in steps[index].options
        ]

    if request.questions is None:
        step = steps[0]
        return build_page(
            question=step.question,
            options=page_options(0),
            multi_select=step.multi_select,
            allow_free_text=step.allow_free_text,
            their_text=theirs[0][1],
            free_text_prefill=step.free_text or "",
            submit_url=submit_url,
            accent=config.current.accent,
            theme=theme,
            status_url=status_url,
            generation=generation,
            live=live,
            glossary=glossary,
            origin=origin,
            share=share,
            guest=guest,
            version=version,
        )
    return build_multi_page(
        questions=[
            {
                "question": step.question,
                "options": page_options(index),
                "multi_select": step.multi_select,
                "allow_free_text": step.allow_free_text,
                "free_text": step.free_text,
                "their_text": theirs[index][1],
                "rank": step.rank if step.ranked else None,
                "rank_prefill": step._rank_prefill,
            }
            for index, step in enumerate(steps)
        ],
        header=request.header,
        submit_url=submit_url,
        accent=config.current.accent,
        theme=theme,
        status_url=status_url,
        generation=generation,
        live=live,
        glossary=glossary,
        origin=origin,
        reached=0 if guest else request._reached,
        share=share,
        guest=guest,
        start=max(0, min(start, len(steps) - 1)),
        version=version,
    )


def _share_of(request: AskRequest, steps: list[Question]) -> Share | None:
    """Return the share this ask's page can open, or None with `--no-share`."""
    if not config.current.share:
        return None

    def build_page(shown: GuestPage) -> str:
        return _build_html(
            request,
            steps,
            submit_url=None,
            generation=shown.number,
            guest=True,
            start=shown.step,
            entries=shown.entries,
            entered_among=shown.entered_among,
            version=shown.version,
        )

    def answer_of(index: int, raw: object) -> dict[str, Any]:
        return _advised(steps[index], raw)

    def choices() -> tuple[Choices, ...]:
        return tuple(_choices(step) for step in steps)

    return Share(
        build_page,
        ports=config.current.share_ports,
        read_advice=lambda body: replace(
            read_advice(body, answer_of, len(steps)), offered=choices()
        ),
        advice=request._advice,
        choices=choices,
    )


def _ids_only(raw: object) -> object:
    """Return a guest's `raw` answer without what is no string where option ids belong.

    A list or object there cannot be hashed, which reading an answer does with ids.
    """
    if not isinstance(raw, dict):
        return raw

    def strings(value: object) -> list[str]:
        return [i for i in value if isinstance(i, str)] if isinstance(value, list) else []

    tiers = raw.get("tiers")
    return {
        **raw,
        **{key: strings(raw.get(key)) for key in ("selected", "order", "excluded", "expanded")},
        "changed_from": [],
        "tiers": {name: strings(ids) for name, ids in tiers.items()}
        if isinstance(tiers, dict)
        else {},
    }


def _advised(step: Question, raw: object) -> dict[str, Any]:
    """Return what a guest's `raw` answer to `step` holds, or {} if it holds nothing."""
    answer = _extract_answer(step, _ids_only(raw))
    if not step.allow_free_text:
        answer["free_text"] = ""
    if not _entered(step, answer):
        return {}
    if not step.ranked:
        # A page sends a pick once, and a radio page one at most.
        picked = list(dict.fromkeys(answer["selected"]))
        selected = picked if step.multi_select else picked[:1]
        return {"selected": selected, "free_text": answer["free_text"]}
    # An unmoved ranking is no advice on the order, even beside a text.
    if not _entered(step, {**answer, "free_text": ""}):
        return {"free_text": answer["free_text"]}
    keys = ("order", "excluded", "tiers", "unsorted", "free_text")
    return {key: answer[key] for key in keys if key in answer}


def _extract_answers(steps: list[Question], raw_answers: object) -> list[dict[str, Any]]:
    """One answer per step from a page's `answers` list, padded empty where it's short."""
    return [
        _extract_answer(
            step,
            raw_answers[index]
            if isinstance(raw_answers, list) and index < len(raw_answers)
            else None,
            multi=True,
        )
        for index, step in enumerate(steps)
    ]


# An ask that ended unanswered keeps what the user had entered, so `resume` can reopen it.
# In memory only, and few and short-lived: a draft is for picking an ask back up
# straight away, not an archive.
_DRAFT_TTL_SECONDS = 3600.0
_DRAFT_LIMIT = 20


@dataclass(slots=True, kw_only=True)
class _Draft:
    steps: list[Question]
    header: str
    multi: bool
    answers: list[Any]
    saved: float
    project: str | None
    agent: str | None
    record: str | None = None
    # The ask's own list, so that a resumed ask shows what had arrived.
    advice: list[Advice] = field(default_factory=list)


_drafts: dict[str, _Draft] = {}
_drafts_lock = threading.Lock()


def _save_draft(
    steps: list[Question],
    header: str,
    *,
    multi: bool,
    progress: dict[str, Any] | None,
    project: str | None,
    agent: str | None = None,
) -> str | None:
    """Keep the answer a page last reported, returning its `resume` id.

    None when there is nothing worth resuming: no report, or nothing selected or typed.
    """
    raw = (progress or {}).get("answers") if multi else [progress]
    if not isinstance(raw, list) or not any(
        isinstance(entry, dict) and _entered(step, _extract_answer(step, entry))
        for step, entry in zip(steps, raw, strict=False)
    ):
        return None
    now = time.monotonic()
    draft_id = secrets.token_hex(8)
    with _drafts_lock:
        for key in [k for k, d in _drafts.items() if now - d.saved > _DRAFT_TTL_SECONDS]:
            del _drafts[key]
        while len(_drafts) >= _DRAFT_LIMIT:
            del _drafts[next(iter(_drafts))]
        _drafts[draft_id] = _Draft(
            steps=list(steps),
            header=header,
            multi=multi,
            answers=raw,
            saved=now,
            project=project,
            agent=agent,
        )
    return draft_id


def _take_draft(resume: str) -> _Draft:
    with _drafts_lock:
        draft = _drafts.pop(resume, None)
    if draft is None or time.monotonic() - draft.saved > _DRAFT_TTL_SECONDS:
        raise InvalidAsk(
            f"no draft with resume id {resume!r}: it was already resumed, expired "
            f"after {_DRAFT_TTL_SECONDS / 60:.0f} minutes, or never existed"
        )
    return draft


def _resumed_request(draft: _Draft) -> AskRequest:
    """Return the ask `draft` keeps, reopened with the user's earlier answers prefilled."""
    steps = []
    for index, step in enumerate(draft.steps):
        raw = draft.answers[index] if index < len(draft.answers) else None
        answer = _extract_answer(step, raw)
        if step.ranked:
            steps.append(_resumed_rank_step(step, answer))
            continue
        picked = set(answer["selected"])
        steps.append(
            step.model_copy(
                update={
                    "options": [
                        option.model_copy(update={"selected": option.id in picked})
                        for option in step.options
                    ],
                    "free_text": answer["free_text"] or None,
                }
            )
        )
    if draft.multi:
        resumed = AskRequest(
            questions=steps, header=draft.header, project=draft.project, agent=draft.agent
        )
        resumed._reached = max(0, min(len(draft.answers), len(steps)) - 1)
        resumed._record = draft.record
        resumed._advice = draft.advice
        return resumed
    only = steps[0]
    resumed = AskRequest(
        question=only.question,
        options=only.options,
        multi_select=only.multi_select,
        allow_free_text=only.allow_free_text,
        free_text=only.free_text,
        project=draft.project,
        agent=draft.agent,
    )
    resumed._record = draft.record
    resumed._advice = draft.advice
    return resumed


def _resumed_rank_step(step: Question, answer: dict[str, Any]) -> Question:
    resumed = step.model_copy(update={"free_text": answer["free_text"] or None})
    keys = ("order", "excluded", "tiers")
    resumed._rank_prefill = {key: answer[key] for key in keys if key in answer}
    return resumed


def _with_draft(
    result: dict[str, Any],
    steps: list[Question],
    header: str,
    *,
    multi: bool,
    progress: dict[str, Any] | None,
    project: str | None,
    agent: str | None = None,
) -> dict[str, Any]:
    """Return `result`, plus a `resume` id if there is something to resume."""
    draft_id = _save_draft(
        steps, header, multi=multi, progress=progress, project=project, agent=agent
    )
    return {**result, "resume": draft_id} if draft_id else result


def _stopped(steps: list[Question], data: dict[str, Any], *, multi: bool) -> dict[str, Any]:
    """Return the answer to an ask the user stopped at one question.

    `answers` runs up to the stopped-at question or the last one answered after it,
    whichever is later: the agent matches unnamed questions by position, so entries in
    between stay, empty.
    """
    if not multi:
        return {**_extract_answer(steps[0], data), "stopped": True}
    answers = _extract_answers(steps, data.get("answers"))
    stop = data.get("stopped")
    if not isinstance(stop, int) or isinstance(stop, bool) or not 0 <= stop < len(steps):
        stop = 0
    entered = [index for index, answer in enumerate(answers) if _entered(steps[index], answer)]
    answers = answers[: max([stop, *entered]) + 1]
    answers[stop]["stopped"] = True
    return {"answers": answers}


def recorded_questions(
    steps: list[Question], raw_answers: object, *, finished: bool, stopped: int | None = None
) -> list[RecordedQuestion]:
    """Return `steps` with their answers, as the question history keeps them.

    `finished` says the user sent the ask off, which makes an untouched ranking an answer
    too; `stopped` is the question they stopped at.
    """
    out: list[RecordedQuestion] = []
    raw_answers = raw_answers if isinstance(raw_answers, list) else []
    for index, step in enumerate(steps):
        raw = raw_answers[index] if index < len(raw_answers) else None
        answer = _extract_answer(step, raw)
        skipped = isinstance(raw, dict) and raw.get("skipped") is True
        given = _entered(step, answer) or (finished and step.ranked and not skipped)
        keys = ("selected", "free_text", "order", "excluded", "tiers", "unsorted")
        options = [
            # cast: Option without its nulls and `selected` has exactly these keys.
            cast(RecordedOption, option.model_dump(exclude_none=True, exclude={"selected"}))
            for option in step.options
        ]
        kept = {k: answer[k] for k in keys if answer.get(k)} if given else {}
        out.append(
            {
                "question": step.question,
                "options": options,
                # cast: `keys` are RecordedAnswer's.
                "answer": cast(RecordedAnswer, kept),
                "skipped": skipped and not given,
                "stopped": index == stopped,
            }
        )
    return out


def _record_end(
    record: str | None,
    steps: list[Question],
    submission: Submission | None,
    *,
    multi: bool,
    header: str,
    progress: dict[str, Any] | None,
    given_up: bool = False,
) -> None:
    """Store in the question history how an ask ended, with the answers entered until then."""
    if submission is None:
        kind = "given up" if given_up or call_cancelled() else "abandon"
    else:
        kind = submission.kind
    outcome = {
        "given up": history.Outcome.OPEN,
        "abandon": history.Outcome.CLOSED,
        "stop": history.Outcome.STOPPED,
    }.get(kind, history.Outcome.ANSWERED)
    data = progress or {} if submission is None else submission.data
    stopped = data.get("stopped") if multi else 0
    history.finish(
        record,
        outcome=outcome,
        header=header,
        questions=recorded_questions(
            steps,
            data.get("answers") if multi else [data],
            finished=outcome is history.Outcome.ANSWERED,
            stopped=stopped if outcome is history.Outcome.STOPPED else None,
        ),
    )


def _answer_from_submission(
    steps: list[Question],
    submission: Submission | None,
    *,
    multi: bool,
    header: str = "",
    progress: dict[str, Any] | None = None,
    project: str | None = None,
    agent: str | None = None,
    record: str | None = None,
    advice: list[Advice],
) -> dict[str, Any]:
    """Return the result of an ask that ended with `submission`, and record it."""
    _record_end(record, steps, submission, multi=multi, header=header, progress=progress)
    result = _result_of(
        steps,
        submission,
        multi=multi,
        header=header,
        progress=progress,
        project=project,
        agent=agent,
    )
    with _drafts_lock:
        if draft := _drafts.get(result.get("resume", "")):
            draft.record = record
            draft.advice = advice
    return result


def _result_of(
    steps: list[Question],
    submission: Submission | None,
    *,
    multi: bool,
    header: str = "",
    progress: dict[str, Any] | None = None,
    project: str | None = None,
    agent: str | None = None,
) -> dict[str, Any]:
    if submission is None or submission.kind == "stop":
        if submission is None:
            result: dict[str, Any] = {"abandoned": True}
        else:
            progress = submission.data
            result = _stopped(steps, progress, multi=multi)
        return _with_draft(
            result, steps, header, multi=multi, progress=progress, project=project, agent=agent
        )
    if not multi:
        return _extract_answer(steps[0], submission.data)
    return {"answers": _extract_answers(steps, submission.data.get("answers"))}


class _RecordedLiveAsk(LiveAsk):
    """Records how the ask ended when it does: the agent may never call `live` again."""

    def __init__(
        self, *args: Any, record_end: Callable[[Submission | None], None], **kwargs: Any
    ) -> None:
        # First: the base class starts the thread that calls `_reap`.
        self._record_end = record_end
        super().__init__(*args, **kwargs)

    def on_submission(self, submission: Submission) -> None:
        super().on_submission(submission)
        if self._final is submission:
            self._record_end(submission)

    def _reap(self) -> bool:
        ended = super()._reap()
        if ended and self._abandoned and not self._done and self._final is None:
            self._record_end(None)
        return ended


def _start_live(
    request: AskRequest, steps: list[Question], session: SessionListener, generation: int
) -> dict[str, Any]:
    """Turn the page `session` shows into a live session; the agent then calls `live`.

    The live session takes `session` over (see `session.detach_shared_session`), so the
    caller must not release it.
    """
    multi = request.questions is not None
    submit_url, status_url = session.submit_url, session.status_url

    def prepare_refresh(
        question: str | None, options: list[Any] | None
    ) -> tuple[Callable[[int], str], list[tuple[str | None, set[str]]], list[str]]:
        if multi:
            raise LiveError("refresh needs an ask with one question, not `questions`")
        changes: dict[str, Any] = {}
        if question is not None:
            changes["question"] = question
        if options is not None:
            changes["options"] = [Option.model_validate(option) for option in options]
        new = steps[0].model_copy(update=changes)
        try:
            new.validated(label="refresh")
        except InvalidAsk as exc:
            raise LiveError(str(exc)) from exc
        ids = {option.key for option in new.options}
        picked = (session.progress() or {}).get("selected")
        same = still_offered(_choices(steps[0]), _choices(new))
        dropped = [i for i in picked if i not in same] if isinstance(picked, list) else []

        def change() -> None:
            steps[0] = new

        if isinstance(session.share, Share):
            session.share.follow(change)
        else:
            change()
        refreshed = AskRequest(
            question=new.question,
            options=new.options,
            multi_select=new.multi_select,
            allow_free_text=new.allow_free_text,
            project=request.project,
            agent=request.agent,
        )
        return (
            lambda generation: _build_html(
                refreshed,
                [new],
                submit_url=submit_url,
                status_url=status_url,
                generation=generation,
                live="on",
            ),
            [(new.id, ids)],
            dropped,
        )

    live = _RecordedLiveAsk(
        session,
        generation=generation,
        questions=[(step.id, {option.key for option in step.options}) for step in steps],
        build_result=lambda submission: _answer_from_submission(
            steps,
            submission,
            multi=multi,
            header=request.header,
            progress=session.progress(),
            project=request.project,
            agent=request.agent,
            record=request._record,
            advice=request._advice,
        ),
        prepare_refresh=prepare_refresh,
        record_end=lambda submission: _record_end(
            request._record,
            steps,
            submission,
            multi=multi,
            header=request.header,
            progress=session.progress(),
        ),
    )
    if isinstance(session.share, Share):
        session.share.chat = live
    return {"live": {"session": live.id}, "instruction": ASK_ATTACH_INSTRUCTION}


def _run_ask_reusing_tab(
    request: AskRequest, steps: list[Question], session: SessionListener
) -> dict[str, Any]:
    """Answer `request` on `session`'s already-claimed, possibly already-open tab."""
    submit_url, status_url = session.submit_url, session.status_url

    session.share = _share_of(request, steps)
    generation = session.publish(
        lambda generation: _build_html(
            request,
            steps,
            submit_url=submit_url,
            status_url=status_url,
            generation=generation,
            live="on" if request.live else "offer",
        )
    )
    started = False
    try:
        # An already-open tab picks up the new content on its own (see page.py's
        # startReusePolling); show_in_tab only opens one if it doesn't.
        if not session.show_in_tab(generation, open_in_browser):
            return not_delivered()
        if request.live:
            result = _start_live(request, steps, session, generation)
            started = True
            return result
        submission = session.wait_for_answer()
        started = submission is not None and submission.kind == "live_start"
    finally:
        # A started discussion keeps the page open for answers; see `_start_live`.
        if not started:
            session.end_question()
    if started:
        return _start_live(request, steps, session, generation)
    return _answer_from_submission(
        steps,
        submission,
        multi=request.questions is not None,
        header=request.header,
        progress=session.progress(),
        project=request.project,
        agent=request.agent,
        record=request._record,
        advice=request._advice,
    )


def _run_ask_with_new_tab(request: AskRequest, steps: list[Question]) -> dict[str, Any]:
    """Answer `request` with its own one-off tab, the original, always-safe behaviour."""
    token = secrets.token_hex(16)

    # Bind before writing: the page needs the port baked into its submit URL, and a port
    # chosen any other way is a race against whatever else is starting on this machine.
    with LoopbackListener(token) as listener:
        listener.share = _share_of(request, steps)
        submit_url = listener.submit_url
        html = _build_html(request, steps, submit_url=submit_url)

        # One directory per call, removed on every exit path. Nothing outlives the call
        # it belongs to.
        directory = Path(tempfile.mkdtemp(prefix="text-wall-breaker-"))
        try:
            page = directory / "ask.html"
            page.write_text(html, encoding="utf-8")
            open_in_browser(page)
            submission = listener.wait()
        except KeyboardInterrupt:
            # Ctrl-C at the command line gives the call up, as a client does.
            _record_end(
                request._record,
                steps,
                None,
                multi=request.questions is not None,
                header=request.header,
                progress=listener.progress(),
                given_up=True,
            )
            raise
        finally:
            shutil.rmtree(directory, ignore_errors=True)
        if not listener.page_seen:
            return not_delivered()
        progress = listener.progress()

    return _answer_from_submission(
        steps,
        submission,
        multi=request.questions is not None,
        header=request.header,
        progress=progress,
        project=request.project,
        agent=request.agent,
        record=request._record,
        advice=request._advice,
    )


def _run_ask(request: AskRequest, *, own_tab: bool) -> dict[str, Any]:
    """Open the page for `request` and block until it is answered, stopped or abandoned.

    Returns `{"abandoned": True}` if the tab was closed, or
    `{"not_delivered": True}` if the page never loaded in a browser at all. Otherwise, for a
    single question (the `question` shorthand), `{"selected", "free_text", "expanded"}`;
    for `questions`, `{"answers": [{"selected", "free_text", "expanded"}, ...]}`, one
    entry per question, in order, each with the question's `id` first if it set one.
    `expanded` is the option ids whose body drawer was opened at any point before the
    answer was sent, whether or not it was closed again afterwards. With
    SHARE_INTERACTION_SIGNALS on, every answer also has `changed_from` and each entry of
    `answers` also has `visits`.

    A stopped ask returns the answer or `answers` with `stopped: True` on the stopped-at
    question, and `resume` when anything was entered; see `_stopped`.

    Tries to reuse the process's one shared browser tab first, falling back to a fresh
    one-off tab if that shared tab is already answering another call, see the module
    docstring. `own_tab` skips the shared tab, and with it any live session.
    """
    request = request.validated()
    resume = request.resume
    draft = _take_draft(resume) if resume is not None else None
    if draft is not None:
        request = _resumed_request(draft).validated()
    steps = request.steps
    fresh = request._record is None
    if fresh:
        request._record = history.begin(
            header=request.header,
            questions=recorded_questions(steps, None, finished=False),
            directory=Path(request.project or Path.cwd()),
            agent=request.agent,
        )

    def unseen() -> None:
        # Nobody saw the page, so the agent asks again: a new ask leaves no entry, and a
        # resumed one keeps its draft for the retry. After a cancelled call the user may
        # still have seen it.
        if fresh and not call_cancelled():
            history.discard(request._record)
        if resume is not None and draft is not None:
            with _drafts_lock:
                _drafts[resume] = draft

    try:
        result = _open_and_wait(request, steps, own_tab=own_tab)
    except (BrowserUnavailable, InvalidAsk):
        unseen()
        raise
    if result.get("not_delivered"):
        unseen()
    return result


def _open_and_wait(request: AskRequest, steps: list[Question], *, own_tab: bool) -> dict[str, Any]:
    if own_tab and not request.live:
        return _run_ask_with_new_tab(request, steps)
    session = get_shared_session()
    if session.try_claim():
        result: dict[str, Any] = {}
        try:
            result = _run_ask_reusing_tab(request, steps, session)
            return result
        finally:
            # A live session keeps the tab and its claim until it ends.
            if "live" not in result:
                session.release()
    if request.live:
        raise InvalidAsk(
            "live=true needs the shared browser tab, which another call is using; "
            "try again when it is free"
        )
    return _run_ask_with_new_tab(request, steps)


_LONG_QUESTION_HINT = (
    "{where} {chars} chars in its first paragraph. Open with a short lead "
    "sentence; put the context in further paragraphs, lists or blockquotes."
)


def _long_question_hint(steps: list[Question]) -> str | None:
    for index, step in enumerate(steps):
        first = first_paragraph(step.question)
        if len(first) > LONG_QUESTION_CHARS:
            where = f"Question {index + 1} has" if len(steps) > 1 else "The question has"
            return _LONG_QUESTION_HINT.format(where=where, chars=len(first))
    return None


def run_ask(request: AskRequest, *, own_tab: bool = False) -> dict[str, Any]:
    """`_run_ask`, plus a `hint` on the result if a question's first paragraph is long."""
    result = dict(_run_ask(request, own_tab=own_tab))
    # A resume carries no questions of its own to judge, and a page nobody saw says
    # nothing about its wording.
    if (
        request.resume is None
        and not result.get("not_delivered")
        and (hint := _long_question_hint(request.steps))
    ):
        result["hint"] = hint
    return result

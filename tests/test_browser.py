# Any: a call's result is the JSON dict the agent gets.
"""The pages' own scripts, driven in a real headless Firefox.

Every other test plays the browser itself and posts what the script would, so only these
notice a script that sends the wrong thing or nothing.
"""

from __future__ import annotations

import os
import shutil
import socket
import sys
import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager, suppress
from ipaddress import IPv4Network
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from selenium import webdriver
from selenium.common.exceptions import (
    ElementNotInteractableException,
    StaleElementReferenceException,
    WebDriverException,
)
from selenium.webdriver import ActionChains, Keys
from selenium.webdriver.common.by import By
from selenium.webdriver.remote.webelement import WebElement
from support import DIFF, fetch, git, wait_until

from text_wall_breaker import address, config
from text_wall_breaker import ask as ask_module
from text_wall_breaker import review as review_module
from text_wall_breaker import share as share_module
from text_wall_breaker import show as show_module
from text_wall_breaker.ask import AskRequest, Option, Question, run_ask
from text_wall_breaker.config import Config
from text_wall_breaker.listener import SessionListener
from text_wall_breaker.live import LiveSession, RepoSource, load_repo
from text_wall_breaker.live_ask import LiveAsk
from text_wall_breaker.live_common import LiveCall, Reply
from text_wall_breaker.page import read_saved_theme, save_theme
from text_wall_breaker.review import Note, Page, ReviewRequest, build_live_html
from text_wall_breaker.session import LiveTarget, live_for
from text_wall_breaker.show import ShowRequest, run_show

pytestmark = [
    pytest.mark.slow,
    pytest.mark.skipif(
        # CI has Firefox: a skip there would hide that it went missing.
        not os.environ.get("CI") and shutil.which("firefox") is None,
        reason="Firefox is not installed",
    ),
]

SECOND_FILE = DIFF.replace("a.txt", "b.txt")


@pytest.fixture(scope="module")
def firefox():
    """One browser for the module: a start takes over a second."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("SE_AVOID_STATS", "true")
        options = webdriver.FirefoxOptions()
        options.add_argument("-headless")
        driver = webdriver.Firefox(options=options)
    driver.set_page_load_timeout(15)
    yield driver
    driver.quit()


class Tab:
    """The browser tab a call opened, and the call's result once it returns."""

    def __init__(self, driver: webdriver.Firefox, call: Callable[[], dict[str, Any]]) -> None:
        self._driver = driver
        self._results: list[dict[str, Any]] = []
        self._call = threading.Thread(target=lambda: self._results.append(call()), daemon=True)
        self.address: str | None = None

    def start(self) -> Tab:
        """Make the call and leave the page to load it by itself, as in a reused tab."""
        self._call.start()
        return self

    def open(self) -> Tab:
        self.start()
        wait_until(lambda: self.address is not None)
        assert self.address is not None
        self._driver.get(self.address)
        return self

    def result(self) -> dict[str, Any]:
        self._call.join(timeout=10)
        assert self._results, "the call never returned"
        return self._results[0]

    def find(self, selector: str) -> WebElement:
        """Return the first visible match, waiting for it: a page may be reloading."""
        found: list[WebElement] = []

        def visible() -> bool:
            try:
                matches = self._driver.find_elements(By.CSS_SELECTOR, selector)
                found[:] = [match for match in matches if match.is_displayed()]
            except WebDriverException:
                return False
            return bool(found)

        wait_until(visible)
        return found[0]

    def wait_for_text(self, selector: str, text: str) -> None:
        """Wait until the element holds the text; a reload in between is no failure."""

        def shown() -> bool:
            try:
                return text in self.find(selector).text
            except WebDriverException:
                return False

        wait_until(shown)

    def wait_until_gone(self, selector: str, text: str) -> None:
        def gone() -> bool:
            try:
                return text not in self.find(selector).text
            except WebDriverException:
                return False

        wait_until(gone)

    def click(self, selector: str) -> None:
        """Click the element, again if a reload kept the click from reaching it."""

        def clicked() -> bool:
            try:
                self.find(selector).click()
            except (StaleElementReferenceException, ElementNotInteractableException):
                return False
            return True

        wait_until(clicked)

    def type(self, selector: str, text: str) -> None:
        self.find(selector).send_keys(text)

    def value(self, selector: str) -> str:
        return str(self.find(selector).get_property("value"))

    def checked(self) -> list[str]:
        script = "return [...document.querySelectorAll('input:checked')].map(i=>i.dataset.optionId)"
        return self._driver.execute_script(script)

    def reload(self) -> None:
        self._driver.refresh()

    def stop_noticing_updates(self) -> None:
        """Keep a new version from the page until Send is clicked, however slow the machine.

        The responses are held, not the requests: one may already be on its way.
        """
        self._driver.execute_script(
            "const real = Response.prototype.json; let send;"
            "const sent = new Promise(done => { send = done; });"
            "document.addEventListener('click',"
            " e => { if (e.target.closest('#twb-submit')) send(); }, true);"
            "Response.prototype.json = async function () {"
            " const body = await real.call(this);"
            " if (!this.url.includes('/live?')) return body;"
            " const page = window.twbReview || window.twbAsk;"
            " if (body.generation !== page.generation) window.newVersionHeld = true;"
            " await sent;"
            " return body;"
            "};"
        )

    def wait_until_a_new_version_is_held(self) -> None:
        wait_until(lambda: self._driver.execute_script("return !!window.newVersionHeld"))

    def never_hear_back_from_sending(self) -> None:
        """Send without a response, as when it comes after the page is gone."""
        self._driver.execute_script(
            "const real = window.fetch;"
            "window.fetch = (url, options) =>"
            " String((options && options.body) || '').includes('\"submit\"')"
            " ? new Promise(() => {}) : real(url, options);"
        )

    def send_as_the_page_leaves(self) -> None:
        """Click Send right after the page saved its state to reload for a new version."""
        self._driver.execute_script(
            "const real = Storage.prototype.setItem; let clicked = false;"
            "Storage.prototype.setItem = function (key, value) {"
            " real.call(this, key, value);"
            " if (clicked || !['twb-live:view', 'twb-ask-live-draft'].includes(key)) return;"
            " clicked = true;"
            " document.getElementById('twb-submit').click();"
            "};"
        )

    def double_click(self, selector: str) -> None:
        ActionChains(self._driver).double_click(self.find(selector)).perform()


@pytest.fixture
def tab(firefox, monkeypatch):
    def open_tab(call: Callable[[], dict[str, Any]], *, reused: bool = False) -> Tab:
        opened = Tab(firefox, call)

        def opener(target: str | Path) -> None:
            opened.address = target if isinstance(target, str) else target.as_uri()

        for module in (ask_module, review_module, show_module):
            monkeypatch.setattr(module, "open_in_browser", opener)
        return opened.start() if reused else opened.open()

    yield open_tab
    cut_off = _cut_off_text_boxes(firefox)
    firefox.get("about:blank")
    assert not cut_off


def _cut_off_text_boxes(firefox: webdriver.Firefox) -> list[str]:
    """Return the shown text boxes lower than a line of their text.

    Checked after every test, since no test of what a page does notices it.
    """
    return firefox.execute_script(
        "return [...document.querySelectorAll('textarea')].filter(box => {"
        " const style = getComputedStyle(box);"
        " const room = box.clientHeight"
        "  - parseFloat(style.paddingTop) - parseFloat(style.paddingBottom);"
        " const line = parseFloat(style.lineHeight) || parseFloat(style.fontSize);"
        " return box.checkVisibility() && room < Math.floor(line);"
        "}).map(box => box.getAttribute('aria-label') || box.id || box.className)"
    )


def _session(page: Tab) -> LiveTarget:
    session = live_for(page.result()["live"]["session"])
    assert session is not None
    return session


def _listener(session: LiveTarget) -> SessionListener:
    assert isinstance(session, LiveAsk | LiveSession)
    listener = session._session
    assert isinstance(listener, SessionListener)
    return listener


def _options(*labels: str) -> list[Option]:
    return [Option(label=label) for label in labels]


def _row(tab: Tab, line: int) -> WebElement:
    return tab.find(
        f'.deck-slide.is-active .twb-review-row-wrap[data-side="new"][data-line="{line}"] '
        ".twb-review-row"
    )


def _review(*diffs: str) -> ReviewRequest:
    return ReviewRequest(
        pages=[Page(path=f"{name}.txt", diff=diff) for name, diff in zip("ab", diffs, strict=False)]
    )


def _start_live(request: ReviewRequest):
    """What the `review` tool passes: turns the open page into a live session."""

    def start(session, generation):
        live = LiveSession(
            session,
            request,
            None,
            build_html=lambda req, generation: build_live_html(req, session, generation),
            load_repo=lambda source: ([], {}),
            generation=generation,
        )
        return {"live": {"session": live.id}}

    return start


# ---- ask


def test_a_picked_option_and_a_typed_answer_are_sent(tab):
    page = tab(lambda: run_ask(AskRequest(question="Q?", options=_options("Yes", "No"))))
    page.click('input[data-option-id="2"]')
    page.type("#twb-free-text", "but later")
    page.click("#twb-submit")
    result = page.result()
    assert (result["selected"], result["free_text"]) == (["2"], "but later")


def test_enter_on_an_option_does_not_send_and_ctrl_enter_does(tab):
    page = tab(lambda: run_ask(AskRequest(question="Q?", options=_options("Yes", "No"))))
    page.click('input[data-option-id="1"]')
    page.type('input[data-option-id="1"]', Keys.ENTER)
    page.click('input[data-option-id="2"]')
    page.type('input[data-option-id="2"]', Keys.CONTROL + Keys.ENTER)
    assert page.result()["selected"] == ["2"]


@pytest.mark.parametrize("reason", ["wrong plan", ""])
def test_stop_sends_the_answer_so_far_with_or_without_a_reason(tab, reason):
    page = tab(lambda: run_ask(AskRequest(question="Q?", options=_options("Yes", "No"))))
    page.click('input[data-option-id="1"]')
    page.click("#twb-stop")
    page.type("#twb-free-text", reason)
    page.click("#twb-stop-send")
    result = page.result()
    assert (result["stopped"], result["selected"], result["free_text"]) == (True, ["1"], reason)


def test_a_reload_keeps_the_answer(tab):
    page = tab(lambda: run_ask(AskRequest(question="Q?", options=_options("Yes", "No"))))
    page.click('input[data-option-id="2"]')
    page.type("#twb-free-text", "half a thou")
    page.reload()
    page.type("#twb-free-text", "ght")
    page.click("#twb-submit")
    result = page.result()
    assert (result["selected"], result["free_text"]) == (["2"], "half a thought")


def test_the_next_question_in_the_same_tab_starts_empty(tab):
    """Takes over a second: the answered page asks for the next question once a second."""
    first = tab(lambda: run_ask(AskRequest(question="One?", options=_options("Yes", "No"))))
    first.click('input[data-option-id="1"]')
    first.click("#twb-submit")
    first.result()
    second = tab(
        lambda: run_ask(AskRequest(question="Two?", options=_options("Yes", "No"))), reused=True
    )
    second.wait_for_text("main", "Two?")
    assert second.checked() == []
    second.click('input[data-option-id="2"]')
    second.click("#twb-submit")
    assert second.result()["selected"] == ["2"]


def _three_questions() -> AskRequest:
    return AskRequest(
        questions=[
            Question(question="One?", options=_options("Yes", "No")),
            Question(question="Order?", options=_options("A", "B", "C"), rank=True),
            Question(question="Three?", options=_options("Yes", "No")),
        ]
    )


def test_a_double_click_on_next_moves_one_question_only(tab):
    page = tab(lambda: run_ask(_three_questions()))
    page.double_click("#twb-next")
    assert page.find("#twb-progress-label").text == "Question 2 of 3"
    page.click("#twb-next")
    page.click("#twb-next")
    assert len(page.result()["answers"]) == 3


def test_a_reload_keeps_every_answer_the_order_and_the_place(tab):
    page = tab(lambda: run_ask(_three_questions()))
    page.click('input[data-option-id="2"]')
    page.click("#twb-next")
    page.click('.twb-rank-item[data-option-id="1"] [data-move="1"]')
    page.click("#twb-next")
    page.reload()
    assert page.find("#twb-progress-label").text == "Question 3 of 3"
    page.click('.twb-step-active input[data-option-id="1"]')
    page.click("#twb-next")
    one, order, three = page.result()["answers"]
    assert (one["selected"], order["order"], three["selected"]) == (["2"], ["2", "1", "3"], ["1"])


@pytest.mark.parametrize(
    ("replacement", "kept"), [(("Postgres", "Files"), ["1"]), (("Drop all data", "Postgres"), [])]
)
def test_a_pick_stays_only_on_the_same_option_when_the_agent_replaces_them(tab, replacement, kept):
    """An option without an id has its position as one, which another option can take over.

    Takes over a second: the page asks for changes every 1.5 s.
    """
    request = AskRequest(question="Store?", options=_options("Postgres", "SQLite"), live=True)
    page = tab(lambda: run_ask(request))
    session = _session(page)
    page.click('input[data-option-id="1"]')
    # The page reports a pick after a short pause, and the refresh judges by that report.
    wait_until(lambda: bool((_listener(session).progress() or {}).get("selected")))
    refresh = LiveCall(session_id=session.id, options=_options(*replacement), wait=False)
    dropped = session.call(refresh)["refreshed"]["dropped_picks"]
    page.wait_until_gone("main", "SQLite")
    assert (page.checked(), dropped) == (kept, [] if kept else ["1"])


def test_a_reload_keeps_stop_and_its_reason(tab):
    page = tab(
        lambda: run_ask(
            AskRequest(question="Q?", options=_options("Yes", "No"), allow_free_text=False)
        )
    )
    page.click("#twb-stop")
    page.type("#twb-free-text", "wrong plan")
    page.reload()
    page.click("#twb-stop-send")
    result = page.result()
    assert (result["stopped"], result["free_text"]) == (True, "wrong plan")


def test_a_reload_keeps_an_item_taken_out_of_a_tier_of_the_resumed_ask(tab):
    """Takes over a second: the answered page asks for the next question once a second."""
    question = Question(question="Sort", options=_options("A", "B"), rank=["Now"])
    first = tab(lambda: run_ask(AskRequest(questions=[question])))
    first.click('.twb-tier-chip[data-option-id="1"] [data-move="-1"]')
    first.click("#twb-stop")
    first.click("#twb-stop-send")
    resume = first.result()["resume"]
    page = tab(lambda: run_ask(AskRequest(resume=resume)), reused=True)
    page.click('[data-tier="Now"] [data-option-id="1"] [data-move="1"]:not([disabled])')
    page.find('[data-tier=""] [data-option-id="1"]')
    page.reload()
    page.click("#twb-next")
    [answer] = page.result()["answers"]
    assert answer["tiers"] == {"Now": []}


@pytest.mark.parametrize("refused_late", [False, True])
def test_sending_an_answer_the_agent_just_changed_loads_the_new_version_first(tab, refused_late):
    """The answer is refused, and the page says so after it reloaded.

    With `refused_late` an update request brings the new version while the refusal is still
    under way. Takes over a second then: the page asks for changes on a timer.
    """
    request = AskRequest(question="Store?", options=_options("Postgres", "SQLite"), live=True)
    page = tab(lambda: run_ask(request))
    session = _session(page)
    page.click('input[data-option-id="1"]')
    wait_until(lambda: bool((_listener(session).progress() or {}).get("selected")))
    page.stop_noticing_updates()
    replaced = _options("Postgres", "Files")
    session.call(LiveCall(session_id=session.id, options=replaced, wait=False))
    if refused_late:
        page.never_hear_back_from_sending()
        page.wait_until_a_new_version_is_held()
    page.click("#twb-submit")
    page.wait_for_text(".twb-live-notice", "send again")
    page.click("#twb-submit")
    assert session.call(LiveCall(session_id=session.id))["selected"] == ["1"]


def test_an_answer_sent_while_the_page_reloads_itself_says_to_send_again(tab):
    """The old page can be clicked until the new one arrives.

    Takes over a second: the page asks for changes on a timer.
    """
    request = AskRequest(question="Store?", options=_options("Postgres", "SQLite"), live=True)
    page = tab(lambda: run_ask(request))
    session = _session(page)
    page.click('input[data-option-id="1"]')
    page.never_hear_back_from_sending()
    page.send_as_the_page_leaves()
    replaced = _options("Postgres", "Files")
    session.call(LiveCall(session_id=session.id, options=replaced, wait=False))
    page.wait_for_text(".twb-live-notice", "send again")
    assert page.checked() == ["1"]


def test_the_chat_box_shows_its_line_after_a_new_version_loaded(tab, firefox):
    """Takes over a second: the page asks for changes on a timer."""
    request = AskRequest(question="Store?", options=_options("Postgres", "SQLite"), live=True)
    page = tab(lambda: run_ask(request))
    session = _session(page)
    page.click('input[data-option-id="1"]')
    replaced = _options("Postgres", "Files")
    session.call(LiveCall(session_id=session.id, options=replaced, wait=False))
    page.wait_for_text("main", "Files")
    box = page.find("#twb-live-panel textarea")
    wait_until(box.is_displayed)
    sizes = "return [arguments[0].clientHeight, arguments[0].scrollHeight]"
    height, content = firefox.execute_script(sizes, box)
    assert height >= content


# ---- review


def test_a_comment_still_in_the_box_is_sent_with_the_review(tab):
    page = tab(lambda: review_module.run_review(_review(DIFF)))
    assert page.find("#twb-submit").text == "Approve"
    _row(page, 2).click()
    page.type("#twb-dock-text", "why?")
    assert page.find("#twb-submit").text == "Send 1 comment"
    page.click("#twb-submit")
    result = page.result()
    assert result["outcome"] == "submitted"
    assert [(c["line"], c["text"]) for c in result["comments"]] == [(2, "why?")]


def test_picking_another_line_takes_the_typed_comment_along(tab):
    page = tab(lambda: review_module.run_review(_review(DIFF)))
    _row(page, 2).click()
    page.type("#twb-dock-text", "why?")
    _row(page, 1).click()
    page.type("#twb-dock-text", Keys.CONTROL + Keys.ENTER)
    page.click("#twb-submit")
    assert [(c["line"], c["text"]) for c in page.result()["comments"]] == [(1, "why?")]


def test_switching_files_keeps_the_typed_comment_on_its_line_and_closes_the_box(tab, firefox):
    page = tab(lambda: review_module.run_review(_review(DIFF, SECOND_FILE)))
    _row(page, 2).click()
    page.type("#twb-dock-text", "why?")
    page.click('.twb-file[data-index="1"]')
    assert not firefox.find_element(By.ID, "twb-dock-text").is_displayed()
    page.click("#twb-submit")
    assert [(c["path"], c["text"]) for c in page.result()["comments"]] == [("a.txt", "why?")]


def test_stop_sends_the_comments_and_the_reason(tab):
    page = tab(lambda: review_module.run_review(_review(DIFF)))
    _row(page, 2).click()
    page.type("#twb-dock-text", "why?")
    page.click("#twb-stop")
    page.type("#twb-overall-note", "wrong branch")
    page.click("#twb-stop-send")
    result = page.result()
    assert (result["outcome"], result["overall_note"]) == ("stopped", "wrong branch")
    assert [c["text"] for c in result["comments"]] == ["why?"]


def test_a_reload_keeps_the_review(tab):
    page = tab(lambda: review_module.run_review(_review(DIFF, SECOND_FILE)))
    _row(page, 1).click()
    page.type("#twb-dock-text", "first" + Keys.CONTROL + Keys.ENTER)
    page.type("#twb-overall-note", "all in all")
    page.click('.twb-file[data-index="1"]')
    _row(page, 3).click()
    page.type("#twb-dock-text", "still typ")
    page.reload()
    page.type("#twb-dock-text", "ing")
    page.click("#twb-submit")
    result = page.result()
    assert result["overall_note"] == "all in all"
    assert [(c["path"], c["line"], c["text"]) for c in result["comments"]] == [
        ("a.txt", 1, "first"),
        ("b.txt", 3, "still typing"),
    ]


@pytest.mark.parametrize("box_open", [True, False])
def test_sending_a_review_the_agent_just_changed_loads_the_new_version_first(tab, box_open):
    """With the comment box open the page holds the update back; without, it is a race.

    Takes over a second: the page asks for changes every 1.5 s.
    """
    request = _review(DIFF)
    page = tab(
        lambda: review_module.run_review(request, live=True, start_live=_start_live(request))
    )
    session = _session(page)
    _row(page, 3).click()
    page.type("#twb-dock-text", "keep me" + ("" if box_open else Keys.CONTROL + Keys.ENTER))
    if not box_open:
        page.stop_noticing_updates()
    changed = [Page(path="a.txt", diff=DIFF.replace("+TWO", "+2"))]
    session.call(LiveCall(session_id=session.id, pages=changed, wait=False))
    if box_open:
        page.find(".twb-live-held")
    page.click("#twb-submit")
    page.wait_for_text(".twb-live-notice", "send again")
    page.wait_for_text("#twb-submit", "Send 1 comment")
    page.click("#twb-submit")
    result = session.call(LiveCall(session_id=session.id))
    assert result["outcome"] == "submitted"
    assert [c["text"] for c in result["comments"]] == ["keep me"]


@pytest.mark.parametrize("already_leaving", [False, True])
def test_a_review_sent_while_the_page_reloads_itself_says_to_send_again(tab, already_leaving):
    """Send is clicked after the page began to leave, or just before an update makes it leave.

    The refusal never reaches the old page. Takes over a second: the page asks for changes on
    a timer.
    """
    page, session = _live_review(tab)
    _row(page, 3).click()
    page.type("#twb-dock-text", "keep me" + Keys.CONTROL + Keys.ENTER)
    page.wait_for_text("#twb-submit", "Send 1 comment")
    page.never_hear_back_from_sending()
    if already_leaving:
        page.send_as_the_page_leaves()
    else:
        page.stop_noticing_updates()
    changed = [Page(path="a.txt", diff=DIFF.replace("+TWO", "+2"))]
    session.call(LiveCall(session_id=session.id, pages=changed, wait=False))
    if not already_leaving:
        page.wait_until_a_new_version_is_held()
        page.click("#twb-submit")
    page.wait_for_text(".twb-live-notice", "send again")
    page.wait_for_text("#twb-submit", "Send 1 comment")


def _live_review(tab, diff: str = DIFF) -> tuple[Tab, LiveTarget]:
    request = _review(diff)
    page = tab(
        lambda: review_module.run_review(request, live=True, start_live=_start_live(request))
    )
    return page, _session(page)


@pytest.mark.parametrize(
    ("changed", "sent"),
    [
        (DIFF.replace("+TWO", "+2"), (["precious"], "")),
        (DIFF.replace(" three", "-three\n+3"), ([], "a.txt:3: precious")),
    ],
    ids=["same line", "line changed"],
)
def test_a_reload_while_an_update_waits_keeps_the_typed_comment(tab, changed, sent):
    """Takes over a second: the page asks for changes every 1.5 s."""
    page, session = _live_review(tab)
    _row(page, 3).click()
    page.type("#twb-dock-text", "precious")
    pages = [Page(path="a.txt", diff=changed)]
    session.call(LiveCall(session_id=session.id, pages=pages, wait=False))
    page.find(".twb-live-held")
    page.reload()
    wait_until(lambda: page.find("#twb-submit").text != "Approve")
    page.click("#twb-submit")
    result = session.call(LiveCall(session_id=session.id))
    assert ([c["text"] for c in result["comments"]], result["overall_note"] or "") == sent


def test_a_reload_during_an_edit_in_a_live_review_keeps_one_comment(tab):
    """The tab and the server both bring it back. Takes over a second: it loads the page twice."""
    page, session = _live_review(tab)
    _row(page, 3).click()
    page.click(".twb-live-switch")
    page.type("#twb-dock-text", "old" + Keys.CONTROL + Keys.ENTER)
    wait_until(lambda: bool(_listener(session).progress()))
    page.click('[data-act="edit"]')
    page.type("#twb-dock-text", " new")
    page.reload()
    assert page.value("#twb-dock-text") == "old new"
    page.find(".twb-live-switch")
    page.click("#twb-submit")
    result = session.call(LiveCall(session_id=session.id))
    assert [c["text"] for c in result["comments"]] == ["old new"]


def test_after_a_reload_the_box_says_that_a_comment_goes_to_the_agent(tab):
    page, _ = _live_review(tab)
    _row(page, 3).click()
    page.reload()
    wait_until(lambda: page.find("#twb-dock-add").text == "Send to agent")


def test_deleting_the_comment_being_edited_closes_the_box(tab, firefox):
    page = tab(lambda: review_module.run_review(_review(DIFF)))
    _row(page, 3).click()
    page.type("#twb-dock-text", "gone" + Keys.CONTROL + Keys.ENTER)
    page.click('[data-act="edit"]')
    page.click('[data-act="delete"]')
    assert not firefox.find_element(By.ID, "twb-dock-text").is_displayed()
    page.click("#twb-submit")
    assert page.result()["outcome"] == "approved"


def test_a_comment_across_hidden_lines_is_kept_when_another_file_opens(tab, tmp_path):
    old = [f"line {n}" for n in range(1, 41)]
    new = ["first", *old[1:-1], "last"]
    git(tmp_path, "init", "-q")
    (tmp_path / "a.txt").write_text("\n".join(old) + "\n")
    (tmp_path / "b.txt").write_text("one\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "x")
    (tmp_path / "a.txt").write_text("\n".join(new) + "\n")
    (tmp_path / "b.txt").write_text("two\n")
    pages, files = load_repo(RepoSource(str(tmp_path), None, None, 3))
    request = ReviewRequest(pages=pages, files=files, root=str(tmp_path))
    page = tab(lambda: review_module.run_review(request))
    _row(page, 2).click()
    _row(page, 39).send_keys(Keys.SHIFT + Keys.ENTER)
    page.type("#twb-dock-text", "long thought")
    page.click('.twb-file[data-index="1"]')
    assert page.find("#twb-submit").text == "Send 1 comment"
    page.click("#twb-submit")
    [comment] = page.result()["comments"]
    assert (comment["line"], comment["end_line"], comment["text"]) == (2, 39, "long thought")


def _svg(path: Path, width: int) -> Path:
    path.write_text(
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="40">'
        f'<rect width="{width}" height="40" fill="teal"/></svg>',
        encoding="utf-8",
    )
    return path


def _loaded(firefox: webdriver.Firefox, width: int, count: int) -> bool:
    script = "return [...document.querySelectorAll('main img')].map(i => i.naturalWidth)"
    return firefox.execute_script(script) == [width] * count


def test_agent_markdown_in_a_review_fits_the_page(tab, firefox, tmp_path):
    """A wide image or a long word of the agent's must not push the diff out of the window."""
    text = f"![wide]({_svg(tmp_path / 'wide.svg', 4000)})\n\n" + "W" * 400
    request = ReviewRequest(
        pages=[Page(path="a.txt", diff=DIFF, blurb=text)],
        notes=[Note(path="a.txt", side="new", line=2, text=text)],
        header="# " + "H" * 400 + "\n\n" + text,
    )
    page = tab(lambda: review_module.run_review(request))
    page.click(".twb-head-details summary")
    page.click(".twb-note-mark")
    wait_until(lambda: _loaded(firefox, 4000, 3))
    root = "document.documentElement"
    assert firefox.execute_script(f"return {root}.scrollWidth <= {root}.clientWidth")


@pytest.mark.parametrize("close", ["Escape", "click"])
def test_enlarging_an_image_of_a_review_keeps_the_open_comment_box(tab, firefox, tmp_path, close):
    """Escape and a click elsewhere drop an empty box, but here they only close the image."""
    image = _svg(tmp_path / "shot.svg", 60)
    request = ReviewRequest(pages=[Page(path="a.txt", diff=DIFF)], header=f"![shot]({image})")
    page = tab(lambda: review_module.run_review(request))
    _row(page, 2).click()
    page.click(".twb-head img")
    if close == "click":
        page.click("#twb-lightbox")
    else:
        ActionChains(firefox).send_keys(Keys.ESCAPE).perform()
    wait_until(lambda: not firefox.find_element(By.ID, "twb-lightbox").is_displayed())
    assert firefox.find_element(By.ID, "twb-dock-text").is_displayed()


def test_an_image_of_a_rendered_file_takes_a_comment_instead_of_enlarging(tab, firefox, tmp_path):
    """Its block is what a click there comments on."""
    _svg(tmp_path / "shot.svg", 60)
    diff = "--- /dev/null\n+++ b/a.md\n@@ -0,0 +1 @@\n+![shot](shot.svg)\n"
    request = ReviewRequest(pages=[Page(path="a.md", diff=diff)], root=str(tmp_path))
    page = tab(lambda: review_module.run_review(request))
    page.click(".twb-rendered img")
    assert page.find("#twb-dock-text").is_displayed()
    assert not firefox.find_element(By.ID, "twb-lightbox").is_displayed()


def test_an_image_in_a_message_of_the_agent_enlarges(tab, tmp_path):
    """The message arrives after the page has set up the images it loaded with."""
    page, session = _live_review(tab)
    text = f"![shot]({_svg(tmp_path / 'shot.svg', 60)})"
    replies = [Reply(to="chat", text=text)]
    session.call(LiveCall(session_id=session.id, replies=replies, wait=False))
    page.click(".twb-live-chat img")
    assert page.find("#twb-lightbox").is_displayed()


# ---- show


def test_acknowledge_is_reported_and_changes_the_tab_icon(tab, firefox):
    page = tab(lambda: run_show(ShowRequest(content="# Report", wait_for_acknowledge=True)))
    icon = "return document.getElementById('twb-icon').href"
    before = firefox.execute_script(icon)
    page.click("#twb-ack")
    assert page.result() == {"acknowledged": True}
    wait_until(lambda: firefox.execute_script(icon) != before)
    page.wait_for_text(".twb-answered-title", "Acknowledged")
    assert page.find("#twb-save").is_enabled()
    assert not firefox.find_element(By.ID, "twb-ack").is_displayed()


def test_a_deck_turns_by_buttons_keys_and_segments_and_stops_at_its_ends(tab, firefox):
    """Acknowledge stands out only on the last slide, but works on every one."""
    request = ShowRequest(slides=["one", "two", "three"], wait_for_acknowledge=True)
    page = tab(lambda: run_show(request))

    def at() -> tuple[str, bool, bool, bool]:
        later = "twb-later" in str(page.find("#twb-ack").get_attribute("class"))
        ends = (page.find("#twb-back").is_enabled(), page.find("#twb-next").is_enabled())
        return page.find(".deck-slide.is-active").text, *ends, later

    def press(key: str) -> None:
        ActionChains(firefox).send_keys(key).perform()

    press(Keys.ARROW_LEFT)
    assert at() == ("one", False, True, True)
    page.click("#twb-next")
    assert at() == ("two", True, True, True)
    page.click("#twb-next")
    press(Keys.ENTER)
    press(Keys.ARROW_RIGHT)
    assert at() == ("three", True, False, False)
    press(Keys.ARROW_LEFT)
    assert at()[0] == "two"
    page.click(".twb-seg:nth-child(1)")
    assert at()[0] == "one"
    assert len(firefox.find_elements(By.CSS_SELECTOR, ".twb-seg-done")) == 3
    page.click("#twb-ack")
    assert page.result() == {"acknowledged": True}
    page.wait_for_text(".twb-answered-title", "Acknowledged")
    page.click("#twb-next")
    assert page.find(".deck-slide.is-active").text == "two"


@pytest.mark.parametrize(
    ("note", "button", "title"),
    [
        ("", "#twb-submit", "Approved"),
        ("fix it", "#twb-submit", "Review sent"),
        ("wrong branch", "#twb-stop", "Stopped"),
    ],
)
def test_a_sent_review_says_so_in_view_and_stays_readable(tab, firefox, note, button, title):
    """The button is at the end of a long page, the head at its start."""
    lines = "".join(f"+line {n}\n" for n in range(80))
    diff = f"--- /dev/null\n+++ b/a.txt\n@@ -0,0 +1,80 @@\n{lines}"
    page = tab(lambda: review_module.run_review(_review(diff)))
    if note:
        page.type("#twb-overall-note", note)
    page.click(button)
    if title == "Stopped":
        page.click("#twb-stop-send")
    page.wait_for_text(".twb-answered-title", title)
    top = "return document.querySelector('.twb-answered-head').getBoundingClientRect().top"
    assert 0 <= firefox.execute_script(top) < 200
    assert _row(page, 1).is_displayed()
    assert not firefox.find_element(By.ID, "twb-submit").is_displayed()


# ---- sharing


@pytest.fixture
def guest(firefox):
    """Open a share's link in a second window; the operator's stays where it is."""
    operator = firefox.current_window_handle

    @contextmanager
    def open_link(link: str) -> Generator[Tab]:
        firefox.switch_to.new_window("window")
        try:
            firefox.get(link)
            yield Tab(firefox, dict)
        finally:
            firefox.close()
            firefox.switch_to.window(operator)

    return open_link


def _visible(page: Tab, selector: str) -> list[str]:
    """Return the ids of the matches that are shown."""
    return [
        str(match.get_attribute("id"))
        for match in page._driver.find_elements(By.CSS_SELECTOR, selector)
        if match.is_displayed()
    ]


def _confirm_share(page: Tab) -> str:
    page.click("#twb-share-btn")
    page.click("#twb-share button.primary")
    return page.value("#twb-share .twb-share-link")


@pytest.mark.parametrize("own_tab", [True, False])
def test_the_operator_shares_an_ask_and_stops_again(tab, own_tab):
    request = AskRequest(question="Q?", options=_options("Yes", "No"))
    page = tab(lambda: run_ask(request, own_tab=own_tab))
    page.click("#twb-share-btn")
    page.wait_for_text("#twb-share", "not encrypted")
    assert "whole chat" not in page.find("#twb-share").text
    page.click("#twb-share button.primary")
    link = page.value("#twb-share .twb-share-link")
    assert link.startswith("http://127.0.0.1:")
    page.click("#twb-share .twb-share-row button.primary")
    page.wait_for_text("#twb-share .twb-share-row button.primary", "Copied")
    page.reload()
    page.find("#twb-share-btn.twb-shared")
    page.click("#twb-share-btn")
    assert page.value("#twb-share .twb-share-link") == link
    page.click("#twb-share button.warn")
    page.wait_for_text("#twb-share", "Share this question")
    assert not _visible(page, "#twb-share-btn.twb-shared")


def test_a_guest_reads_the_ask_from_the_operators_question_and_can_change_nothing(tab, guest):
    save_theme("light")
    request = AskRequest(
        header="Settled: our own servers.",
        questions=[
            Question(question="One?", options=_options("Yes", "No")),
            Question(question="Two?", options=_options("Up", "Down")),
            Question(question="Three?"),
        ],
    )
    page = tab(lambda: run_ask(request))
    page.click("#twb-next")
    link = _confirm_share(page)
    with guest(link) as other:
        other.wait_for_text("#twb-progress-label", "Question 2 of 3")
        assert "our own servers" in other.find("main").text
        controls = "#twb-stop, #twb-share-btn, #twb-export-btn, #twb-submit, .twb-live-ask"
        assert _visible(other, controls) == []
        other.click("#twb-next")
        other.wait_for_text("#twb-progress-label", "Question 3 of 3")
        other.type("#twb-free-text-2", Keys.CONTROL + Keys.ENTER)
        assert _visible(other, "#twb-next, #twb-fallback") == []
        other.click("#twb-theme")
    assert read_saved_theme() == "light"
    page.click("#twb-next")
    page.click("#twb-next")
    assert len(page.result()["answers"]) == 3


def test_a_guest_cannot_send_a_single_question(tab, guest):
    page = tab(lambda: run_ask(AskRequest(question="Q?", options=_options("Yes", "No"))))
    link = _confirm_share(page)
    with guest(link) as other:
        other.click('input[data-option-id="1"]')
        other.type("#twb-free-text", Keys.CONTROL + Keys.ENTER)
        assert _visible(other, "#twb-stop, #twb-submit, #twb-fallback") == []
        assert other.find("#twb-free-text").get_attribute("readonly") is None
    page.click('input[data-option-id="2"]')
    page.click("#twb-submit")
    assert page.result()["selected"] == ["2"]


def test_the_share_dialog_of_a_live_session_says_the_guest_sees_the_chat(tab):
    request = AskRequest(question="Q?", options=_options("Yes", "No"), live=True)
    page = tab(lambda: run_ask(request))
    page.click("#twb-share-btn")
    page.wait_for_text("#twb-share", "whole chat")
    _listener(_session(page)).close()


def test_show_review_and_no_share_pages_have_no_share_button(tab, monkeypatch):
    """Takes three seconds: each answered page asks for the next one once a second."""
    shown = tab(lambda: run_show(ShowRequest(content="# R", wait_for_acknowledge=True)))
    shown.find("#twb-ack")
    assert _visible(shown, "#twb-share-btn") == []
    shown.click("#twb-ack")
    shown.result()
    # The same tab picks the next page up by itself.
    reviewed = tab(lambda: review_module.run_review(_review(DIFF)), reused=True)
    reviewed.wait_for_text("#twb-submit", "Approve")
    assert _visible(reviewed, "#twb-share-btn") == []
    reviewed.click("#twb-submit")
    reviewed.result()
    monkeypatch.setattr(config, "current", Config(share=False))
    asked = tab(lambda: run_ask(AskRequest(question="Q?")), reused=True)
    asked.type("#twb-free-text", "x")
    assert _visible(asked, "#twb-share-btn") == []
    asked.click("#twb-submit")
    asked.result()


def test_the_guest_sees_what_the_operator_had_entered_and_the_images(tab, guest, tmp_path):
    """Takes two seconds: an operator and a guest window."""
    (tmp_path / "shot.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="40" height="20">'
        '<rect width="40" height="20" fill="teal"/></svg>',
        encoding="utf-8",
    )
    request = AskRequest(
        questions=[
            Question(
                question=f"Where?\n\n![shot]({tmp_path}/shot.svg)", options=_options("A", "B")
            ),
            Question(question="Order?", options=_options("C", "D"), rank=True),
        ]
    )
    page = tab(lambda: run_ask(request))
    page.click('input[data-option-id="2"]')
    page.type("#twb-free-text-0", "only with a backup")
    page.click("#twb-next")
    page.click('[data-option-id="2"] .twb-rank-move[data-move="-1"]')
    page.click("#twb-share-btn")
    page.click("#twb-share button.primary")
    link = page.value("#twb-share .twb-share-link")
    with guest(link) as other:
        other.wait_for_text(".twb-step-active .twb-rank", "theirs: 2")
        assert other.find('[data-option-id="2"] .twb-theirs').text == "theirs: 1"
        other.click("#twb-back")
        other.wait_for_text(".twb-step-active .twb-theirs-text", "only with a backup")
        assert other.find(".twb-step-active .twb-theirs").text == "their pick"
        assert other.checked() == [] and other.value("#twb-free-text-0") == ""
        loaded = "return document.querySelector('img[alt=shot]').naturalWidth"
        wait_until(lambda: other._driver.execute_script(loaded) == 40)


def _use_network(monkeypatch, default: str, *others: tuple[str, str]) -> None:
    listed = [address.Interface(name=name, address=each) for name, each in others]
    network = address.Network(
        default_route=lambda: default,
        private=(IPv4Network("127.0.0.0/8"),),
        interfaces=lambda: listed,
    )
    monkeypatch.setattr(address, "current", network)


def _ask_to_share(tab) -> tuple[Tab, str]:
    """Open an ask's share dialog; return the page and the address it has chosen."""
    page = tab(lambda: run_ask(AskRequest(question="Q?", options=_options("Yes", "No"))))
    page.click("#twb-share-btn")
    page.wait_for_text("#twb-share", "Share this question")
    chosen = "return document.querySelector('#twb-share input:checked')?.value || ''"
    return page, page._driver.execute_script(chosen)


@pytest.mark.skipif(sys.platform == "darwin", reason="no 127.0.0.2")
def test_the_operator_picks_another_address_told_apart_by_its_interface(tab, monkeypatch):
    _use_network(monkeypatch, "127.0.0.1", ("lo:vpn", "127.0.0.2"))
    page, chosen = _ask_to_share(tab)
    assert chosen == "127.0.0.1"
    assert "lo:vpn" in page.find("#twb-share").text
    page.click('#twb-share input[value="127.0.0.2"]')
    page.click("#twb-share button.primary")
    assert page.value("#twb-share .twb-share-link").startswith("http://127.0.0.2:")
    page.click('input[data-option-id="1"]')
    page.click("#twb-submit")
    page.result()


def test_nothing_is_preselected_where_the_default_route_address_is_not_private(tab, monkeypatch):
    _use_network(monkeypatch, "203.0.113.5", ("lo", "127.0.0.1"))
    page, chosen = _ask_to_share(tab)
    assert chosen == ""
    assert not page.find("#twb-share button.primary").is_enabled()
    page.click('#twb-share input[value="127.0.0.1"]')
    page.click("#twb-share button.primary")
    assert page.value("#twb-share .twb-share-link").startswith("http://127.0.0.1:")
    page.click('input[data-option-id="1"]')
    page.click("#twb-submit")
    page.result()


def test_without_a_private_address_the_dialog_says_why_sharing_is_not_possible(tab, monkeypatch):
    _use_network(monkeypatch, "203.0.113.5")
    page = tab(lambda: run_ask(AskRequest(question="Q?", options=_options("Yes", "No"))))
    page.click("#twb-share-btn")
    page.wait_for_text("#twb-share", "not possible")
    assert "no private network address" in page.find("#twb-share").text
    assert _visible(page, "#twb-share input, #twb-share button.primary") == []
    page.click('input[data-option-id="1"]')
    page.click("#twb-submit")
    page.result()


def _send_advice(link: str, firefox, fill: Callable[[Tab], None], name: str = "Mira") -> None:
    """Open the link in a window of its own, advise as a guest and close it again."""
    operator = firefox.current_window_handle
    firefox.switch_to.new_window("window")
    try:
        firefox.get(link)
        other = Tab(firefox, dict)
        other.type("#twb-guest-name", name)
        fill(other)
        other.click("#twb-advise")
        other.wait_for_text("main", "Your advice has arrived")
        assert _visible(other, "#twb-guest-name, #twb-advise, textarea") == []
    finally:
        firefox.close()
        firefox.switch_to.window(operator)


@pytest.mark.parametrize("own_tab", [True, False])
def test_advice_appears_beside_the_operators_answer_and_changes_none_of_it(tab, firefox, own_tab):
    request = AskRequest(
        questions=[
            Question(question="One?", options=_options("Redis", "Postgres")),
            Question(question="Order?", options=_options("de", "at"), rank=True),
        ]
    )
    page = tab(lambda: run_ask(request, own_tab=own_tab))
    page.click('input[data-option-id="2"]')
    page.type("#twb-free-text-0", "mine")
    title = firefox.title
    icon = "return document.getElementById('twb-icon').href"
    before = firefox.execute_script(icon)
    link = _confirm_share(page)

    def advise(other: Tab) -> None:
        other.click('input[data-option-id="1"]')
        other.type("#twb-free-text-0", "<img src=x> theirs")
        other.click("#twb-next")
        other.click('.twb-rank-item[data-option-id="2"] [data-move="-1"]')

    _send_advice(link, firefox, advise, name="<b>Mira</b>")
    wait_until(lambda: firefox.title == "(1) <b>Mira</b> sent advice")
    assert firefox.execute_script(icon) != before
    row = page.find(".twb-advice-item")
    assert "<b>Mira</b>" in row.text and "<img src=x> theirs" in row.text
    assert firefox.find_elements(By.CSS_SELECTOR, ".twb-advice img, .twb-advice b") == []
    assert page.find(".twb-step-active .twb-option:first-child").text.endswith("<b>Mira</b>")
    assert page.checked() == ["2", None]  # None is the dialog's address radio
    assert page.value("#twb-free-text-0") == "mine"
    page.click("#twb-next")
    assert (firefox.title, firefox.execute_script(icon)) == (title, before)
    page.wait_for_text('.twb-rank-item[data-option-id="2"]', "<b>Mira</b>: 1")
    page.reload()
    page.wait_for_text(".twb-step-active .twb-advice-item", "<b>Mira</b>")
    assert firefox.title == title
    page.click("#twb-next")
    assert set(page.result()) == {"answers"}


def test_a_guest_needs_a_name_and_an_entry_and_keeps_both_over_a_reload(tab, firefox, guest):
    page = tab(lambda: run_ask(AskRequest(question="Q?", options=_options("Yes", "No"))))
    link = _confirm_share(page)
    with guest(link) as other:
        send = other.find("#twb-advise")
        other.click('input[data-option-id="1"]')
        assert not send.is_enabled()
        other.type("#twb-guest-name", "Mira")
        assert send.is_enabled()
        other.click('input[data-option-id="1"]')
        assert not send.is_enabled()
        other.type("#twb-free-text", "kept")
        other.reload()
        assert other.value("#twb-guest-name") == "Mira"
        assert other.value("#twb-free-text") == "kept"
        other.type("#twb-guest-name", Keys.ENTER)
        other.wait_for_text("main", "Your advice has arrived")
    page.wait_for_text(".twb-advice-item", "kept")
    page.click('input[data-option-id="2"]')
    page.click("#twb-submit")
    page.result()


def test_another_guest_with_the_link_open_is_told_that_the_share_closed(tab, firefox, guest):
    page = tab(lambda: run_ask(AskRequest(question="Q?", options=_options("Yes", "No"))))
    link = _confirm_share(page)
    with guest(link) as other:
        other.type("#twb-free-text", "too late")
        other.type("#twb-guest-name", "Jonas")
        second = firefox.current_window_handle
        _send_advice(link, firefox, lambda first: first.click('input[data-option-id="1"]'))
        firefox.switch_to.window(second)
        other.wait_for_text("#twb-guest-end", "This share has closed")
        assert _visible(other, "#twb-advise") == []
        assert "too late" in other.value("#twb-guest-end textarea")
    page.click('input[data-option-id="2"]')
    page.click("#twb-submit")
    page.result()


def _live_ask_of(page: Tab) -> LiveAsk:
    session = _session(page)
    assert isinstance(session, LiveAsk)
    return session


def _agent(session: LiveAsk, text: str | None = None) -> list[dict[str, Any]]:
    """One `live` call that does not wait; return the operator's messages it got."""
    replies = [Reply(to="chat", text=text)] if text else []
    return session.call(LiveCall(session_id=session.id, replies=replies, wait=False))["messages"]


def test_a_guests_message_waits_for_the_operator_to_pass_it_on_or_dismiss_it(tab, guest, firefox):
    """Takes several seconds: two windows that each poll once a second."""
    request = AskRequest(question="Where?", options=_options("Redis", "Postgres"), live=True)
    page = tab(lambda: run_ask(request))
    session = _live_ask_of(page)
    _agent(session, "**Redis** writes to disk.")
    link = _confirm_share(page)
    operator = firefox.current_window_handle
    with guest(link) as other:
        window = firefox.current_window_handle
        other.wait_for_text("#twb-live-panel .twb-live-msg strong", "Redis")
        other.type("#twb-live-panel textarea", "During upgrades?" + Keys.ENTER)
        other.wait_for_text("#twb-live-panel", "Enter your name first")
        other.type("#twb-guest-name", "Mira")
        other.type("#twb-live-panel textarea", Keys.ENTER)
        other.wait_for_text("#twb-live-panel", "waiting for the operator")
        other.type("#twb-live-panel textarea", "Drop it?" + Keys.ENTER)
        other.wait_for_text("#twb-live-panel", "Drop it?")
        other.reload()
        other.wait_for_text("#twb-live-panel", "Drop it?")

        firefox.switch_to.window(operator)
        page.wait_for_text(".twb-held", "Mira would like to ask")
        wait_until(lambda: len(_visible_texts(page, ".twb-held")) == 2)
        assert _agent(session) == []
        page.click(".twb-held button.primary")
        wait_until(lambda: len(_visible_texts(page, ".twb-held")) == 1)
        page.wait_for_text(".twb-live-msg.op", "During upgrades?")
        page.click(".twb-held button:not(.primary)")
        wait_until(lambda: not _visible_texts(page, ".twb-held"))
        assert _agent(session) == [{"chat": "During upgrades?"}]

        firefox.switch_to.window(window)
        other.wait_for_text("#twb-live-panel", "not passed on")
        states = _visible_texts(other, "#twb-live-panel .twb-live-state")
        assert states == ["not passed on", "\u2713 passed on"]
        assert _visible(other, ".twb-held") == []
    _answer_live(page, session)


def _hold(link: str, *texts: str) -> None:
    """Send chat messages as a guest of `link`, for the operator to pass on."""
    for text in texts:
        message = {"guest": "a" * 32, "name": "Mira", "q": 0, "text": text}
        assert fetch(f"{link}/chat", message).status == 200


def _aim_at_pass_on(page: Tab, text: str) -> None:
    """Put the pointer's place on the "Pass on" of the held message `text`, without pressing."""
    page._driver.execute_script(
        "const card = [...document.querySelectorAll('.twb-held')]"
        " .find(c => c.querySelector('.twb-held-text').textContent === arguments[0]);"
        "const button = card.querySelector('button.primary');"
        "const list = card.parentNode;"
        "list.scrollTop += button.getBoundingClientRect().top - list.getBoundingClientRect().top"
        " - 40;"
        "button.scrollIntoView({ block: 'center' });"
        "const box = button.getBoundingClientRect();"
        "window.aim = [box.x + box.width / 2, box.y + box.height / 2, button];",
        text,
    )
    assert _still_aimed(page)


def _still_aimed(page: Tab) -> bool:
    script = "const [x, y, button] = window.aim; return document.elementFromPoint(x, y) === button"
    return page._driver.execute_script(script)


def _in_the_chat_view(page: Tab, text: str) -> bool:
    """Whether the chat list shows the whole of the message `text`."""
    script = (
        "const list = document.querySelector('.twb-live-list');"
        "const node = [...list.children].find(n => n.textContent.includes(arguments[0]));"
        "if (!node) return false;"
        "const a = node.getBoundingClientRect(), b = list.getBoundingClientRect();"
        "return a.top >= b.top - 1 && a.bottom <= b.bottom + 1;"
    )
    return page._driver.execute_script(script, text)


def _shared_live_ask(tab) -> tuple[Tab, LiveAsk, str]:
    request = AskRequest(question="Where?", options=_options("Redis", "Postgres"), live=True)
    page = tab(lambda: run_ask(request))
    session = _live_ask_of(page)
    return page, session, _confirm_share(page)


def test_a_new_message_does_not_move_a_held_one_under_the_pointer(tab):
    """A press on "Pass on" must release the message the operator read. Takes some seconds:
    the page polls once a second."""
    page, session, link = _shared_live_ask(tab)
    _hold(link, "one", "two", "three", "four", "five")
    page.wait_for_text(".twb-live-list", "five")
    assert _visible(page, ".twb-live-below") == []
    _aim_at_pass_on(page, "two")

    _hold(link, "six")
    wait_until(lambda: len(_visible_texts(page, ".twb-held")) == 6)
    assert _still_aimed(page)
    page.wait_for_text(".twb-live-below", "New message below")
    _agent(session, "An answer of the agent.")
    page.wait_for_text(".twb-live-list", "An answer of the agent.")
    assert _still_aimed(page)

    page.click(".twb-live-below")
    wait_until(lambda: _in_the_chat_view(page, "An answer of the agent."))
    wait_until(lambda: _visible(page, ".twb-live-below") == [])
    _answer_live(page, session)


def test_the_agents_answer_does_not_move_a_held_message_below_its_typing_dots(tab):
    """The dots stand above the cards while the agent owes an answer. Takes some seconds."""
    page, session, link = _shared_live_ask(tab)
    page.type("#twb-live-panel textarea", "Which one?" + Keys.ENTER)
    page.find(".twb-live-typing")
    _hold(link, "one", "two", "three", "four", "five")
    page.wait_for_text(".twb-live-list", "five")
    _aim_at_pass_on(page, "two")
    _agent(session, "Redis.")
    page.wait_for_text(".twb-live-list", "Redis.")
    assert _still_aimed(page)
    assert _visible(page, ".twb-live-typing") == []
    _answer_live(page, session)


def test_the_chat_follows_new_messages_while_none_is_held(tab):
    """Takes some seconds: the page polls once a second."""
    page, session, link = _shared_live_ask(tab)
    for number in range(8):
        _agent(session, f"Answer {number}.")
    wait_until(lambda: _in_the_chat_view(page, "Answer 7."))
    _agent(session, "Answer 8.")
    wait_until(lambda: _in_the_chat_view(page, "Answer 8."))
    _hold(link, "held")
    wait_until(lambda: _in_the_chat_view(page, "held"))
    page.click(".twb-held button:not(.primary)")
    wait_until(lambda: not _visible_texts(page, ".twb-held"))
    _agent(session, "Answer 9.")
    wait_until(lambda: _in_the_chat_view(page, "Answer 9."))
    _answer_live(page, session)


def _answer_live(page: Tab, session: LiveAsk) -> None:
    """Send an answer, which ends the session and its share."""
    page.click('input[data-option-id="1"]')
    page.click("#twb-submit")
    result = session.call(LiveCall(session_id=session.id))
    assert result["selected"] == ["1"]


def _visible_texts(page: Tab, selector: str) -> list[str]:
    script = (
        "return [...document.querySelectorAll(arguments[0])]"
        ".filter(e => e.offsetParent !== null || e.getClientRects().length).map(e => e.textContent)"
    )
    return page._driver.execute_script(script, selector)


def test_the_guest_gets_the_chat_when_a_live_session_starts_and_keeps_text_after_the_share(
    tab, guest, firefox
):
    """Takes several seconds: two windows that each poll once a second."""
    page = tab(lambda: run_ask(AskRequest(question="Q?", options=_options("Yes", "No"))))
    bubble = ".twb-live-ask[aria-label^='Ask the agent about Yes']"
    link = _confirm_share(page)

    def notice() -> str:
        # The bubble shows on hover only, so it is read from the DOM.
        return str(page._driver.find_element(By.CSS_SELECTOR, bubble).get_attribute("title"))

    wait_until(lambda: "Your guest will see the chat" in notice())
    operator = firefox.current_window_handle
    with guest(link) as other:
        window = firefox.current_window_handle
        assert _visible(other, "#twb-live-panel") == []
        firefox.switch_to.window(operator)
        page._driver.execute_script("document.querySelector(arguments[0]).click()", bubble)
        session = _live_ask_of(page)
        page.wait_for_text("#twb-live-panel", "Your guest will see the chat")

        firefox.switch_to.window(window)
        other.wait_for_text("#twb-live-panel", "Tell me about")
        other.type("#twb-guest-name", "Mira")
        other.type("#twb-live-panel textarea", "Held." + Keys.ENTER)
        other.wait_for_text("#twb-live-panel", "waiting for the operator")
        other.type("#twb-live-panel textarea", "not sent yet")

        firefox.switch_to.window(operator)
        # The popover is still open: nothing was pressed outside it.
        page.click("#twb-share button.warn")
        wait_until(lambda: "guest" not in notice())
        page.wait_for_text(".twb-held", "Held.")

        firefox.switch_to.window(window)
        other.wait_for_text("#twb-guest-end", "This share has closed")
        assert _visible(other, "#twb-live-panel") == []
        assert "not sent yet" in other.value("#twb-guest-end textarea")
    _answer_live(page, session)


def _values(page: Tab, step: int) -> tuple[list[str], str]:
    """Return what the operator has entered on a question: the picks or ranking, the text."""
    script = (
        "const step = document.querySelectorAll('.twb-step')[arguments[0]];"
        "const rank = step.querySelector('.twb-rank');"
        "const tiers = step.querySelector('.twb-tiers');"
        "const id = n => n.dataset.optionId || '|';"
        "const entered = rank ? [...rank.children].map(id)"
        " : tiers ? [...tiers.querySelectorAll('.twb-tier')].flatMap(t =>"
        "     [...t.querySelectorAll('[data-option-id]')].map(n => t.dataset.tier + ':' + id(n)))"
        " : [...step.querySelectorAll('input:checked')].map(id);"
        "return [entered, step.querySelector('textarea')?.value || ''];"
    )
    entered, text = page._driver.execute_script(script, step)
    return entered, text


def test_take_over_enters_the_advice_as_the_operators_own_answer_once(tab, firefox):
    """Takes three seconds: two guests, each in a window of their own."""
    request = AskRequest(
        questions=[
            Question(question="Store?", options=_options("Redis", "Postgres")),
            Question(question="Events?", options=_options("paid", "cancel"), multi_select=True),
            Question(question="Order?", options=_options("de", "at", "fr"), rank=True),
            Question(question="When?", options=_options("x", "y"), rank=["Now", "Later"]),
            Question(question="Why?", options=_options("Yes", "No")),
        ]
    )
    page = tab(lambda: run_ask(request))
    page.click('input[data-step="0"][data-option-id="2"]')
    page.type("#twb-free-text-0", "mine")
    page.click("#twb-next")
    page.click('input[data-step="1"][data-option-id="1"]')

    def mira(other: Tab) -> None:
        # The guest starts where the operator is, on the second question.
        other.click("#twb-back")
        other.click('input[data-step="0"][data-option-id="1"]')
        other.type("#twb-free-text-0", "theirs")
        other.click("#twb-next")
        other.click('input[data-step="1"][data-option-id="2"]')
        other.click("#twb-next")
        other.click('.twb-step-active .twb-rank-cut [data-move="-1"]')
        other.click('.twb-step-active [data-option-id="2"] [data-move="-1"]')
        other.click("#twb-next")
        other.click('.twb-step-active [data-option-id="2"] [data-move="-1"]')
        other.click('.twb-step-active [data-option-id="2"] [data-move="-1"]')
        other.click("#twb-next")
        other.type("#twb-free-text-4", "words only")

    _send_advice(_confirm_share(page), firefox, mira)
    page.find(".twb-advice-item")
    page.click("#twb-share-btn")
    _send_advice(
        _confirm_share(page), firefox, lambda other: other.type("#twb-free-text-1", "second"), "Jo"
    )
    page.find('.twb-advice-item[data-advice="1"]')
    take = '.twb-step-active .twb-advice-item[data-advice="{}"] .twb-advice-take'.format

    page.click(take(0))
    page.click(take(1))
    assert _values(page, 1) == (["2"], "second")
    page.click("#twb-back")
    page.click(take(0))
    assert _values(page, 0) == (["1"], "mine\n\ntheirs")
    page.click("#twb-next")
    page.click("#twb-next")
    page.click(take(0))
    assert _values(page, 2) == (["2", "1", "|", "3"], "")
    page.click("#twb-next")
    assert page.find("#twb-next").text == "Skip"
    page.click(take(0))
    assert _values(page, 3) == (["Now:2", ":1"], "")
    assert page.find("#twb-next").text == "Next"
    page.find(".twb-seg-cur.twb-seg-done")
    page.click("#twb-next")
    page.click('input[data-step="4"][data-option-id="2"]')
    page.click(take(0))
    assert _values(page, 4) == (["2"], "words only")

    page.reload()
    page.wait_for_text(".twb-step-active .twb-advice-item", "taken over")
    assert _visible(page, ".twb-advice-take") == []
    assert _values(page, 4) == (["2"], "words only")
    page.click("#twb-next")
    one, two, three, four, five = page.result()["answers"]
    assert (one["selected"], one["free_text"]) == (["1"], "mine\n\ntheirs")
    assert (two["selected"], two["free_text"]) == (["2"], "second")
    assert (three["order"], three["excluded"]) == (["2", "1"], ["3"])
    assert four["tiers"] == {"Now": ["2"], "Later": []}
    assert (five["selected"], five["free_text"]) == (["2"], "words only")


def test_a_resumed_ask_does_not_take_the_same_advice_over_twice(tab, firefox):
    """Takes two seconds: the answered page asks for the next question once a second."""
    first = tab(lambda: run_ask(AskRequest(question="Q?", options=_options("Yes", "No"))))

    def advise(other: Tab) -> None:
        other.click('input[data-option-id="1"]')
        other.type("#twb-free-text", "theirs")

    _send_advice(_confirm_share(first), firefox, advise)
    send = first.find("#twb-submit")
    assert not send.is_enabled()
    first.click(".twb-advice-take")
    assert send.is_enabled()
    first.click("#twb-stop")
    first.click("#twb-stop-send")
    resume = first.result()["resume"]
    page = tab(lambda: run_ask(AskRequest(resume=resume)), reused=True)
    # The tab still shows the stopped page until the resumed one has loaded.
    page.find("#twb-stop:not([disabled])")
    page.wait_for_text(".twb-advice-item", "taken over")
    assert _visible(page, ".twb-advice-take") == []
    assert (page.checked(), page.value("#twb-free-text")) == (["1"], "theirs")
    page.click("#twb-submit")
    assert page.result()["free_text"] == "theirs"


# ---- a share's end


class Relay:
    """The network between a guest and a share, which a test can cut.

    It gives the share the Host it expects, so that the guest may open the relay's port.
    """

    def __init__(self, link: str) -> None:
        parts = urlsplit(link)
        self._target = (str(parts.hostname), int(parts.port or 0))
        self._server = socket.create_server(("127.0.0.1", 0))
        self._open: list[socket.socket] = []
        self.cut = False
        port = self._server.getsockname()[1]
        self.link = f"http://127.0.0.1:{port}{parts.path}"
        self._hosts = (f"Host: 127.0.0.1:{port}".encode(), f"Host: {parts.netloc}".encode())
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        with suppress(OSError):
            while True:
                near, _ = self._server.accept()
                if self.cut:
                    near.close()
                    continue
                far = socket.create_connection(self._target)
                self._open += [near, far]
                for source, sink in ((near, far), (far, near)):
                    threading.Thread(target=self._pump, args=(source, sink), daemon=True).start()

    def _pump(self, source: socket.socket, sink: socket.socket) -> None:
        with suppress(OSError):
            while data := source.recv(65536):
                sink.sendall(data.replace(*self._hosts))
        with suppress(OSError):
            sink.shutdown(socket.SHUT_RDWR)

    def lose(self) -> None:
        self.cut = True
        self._drop()

    def _drop(self) -> None:
        for each in self._open:
            with suppress(OSError):
                each.shutdown(socket.SHUT_RDWR)

    def close(self) -> None:
        self._server.close()
        self._drop()
        for each in self._open:
            each.close()


@contextmanager
def _operator_window(driver: webdriver.Firefox) -> Generator[None]:
    """Work in the operator's window while a guest's is open, then return to the guest's."""
    guests = driver.current_window_handle
    driver.switch_to.window(driver.window_handles[0])
    try:
        yield
    finally:
        driver.switch_to.window(guests)


@pytest.mark.parametrize(
    ("own_tab", "button", "heading"),
    [
        (True, "#twb-submit", "The question is settled"),
        (False, "#twb-stop", "The question is settled"),
        (False, "#twb-share button.warn", "This share has closed"),
    ],
)
def test_a_guest_learns_why_the_share_closed_and_keeps_their_text(
    tab, guest, firefox, own_tab, button, heading
):
    request = AskRequest(question="Where should the cart live?", options=_options("Redis", "PG"))
    page = tab(lambda: run_ask(request, own_tab=own_tab))
    link = _confirm_share(page)
    with guest(link) as other:
        other.type("#twb-free-text", "PG was fine until 10,000 carts.")
        with _operator_window(firefox):
            page.click('input[data-option-id="1"]')
            if button == "#twb-stop":
                page.click(button)
                page.click("#twb-stop-send")
            else:
                if button != "#twb-submit":
                    page.click("#twb-share-btn")
                page.click(button)
        other.wait_for_text("#twb-guest-end", heading)
        assert _visible(other, "#twb-form") == []
        kept = other.value("#twb-guest-end textarea")
        assert "Where should the cart live?" in kept and "until 10,000 carts." in kept
        other.click("#twb-guest-end button")
        other.wait_for_text("#twb-guest-end button", "Copied")
    if button.startswith("#twb-share"):
        page.click("#twb-submit")
    page.result()


def test_a_guest_who_loses_the_share_sees_it_closed_until_it_answers_again(tab, guest):
    """Takes four seconds: the guest page retries every two."""
    request = AskRequest(
        questions=[
            Question(question="One?", options=_options("Yes", "No")),
            Question(question="Two?"),
        ]
    )
    page = tab(lambda: run_ask(request))
    relay = Relay(_confirm_share(page))
    try:
        with guest(relay.link) as other:
            other.click("#twb-next")
            other.type("#twb-free-text-1", "Ask Mira.")
            relay.lose()
            other.wait_for_text("#twb-guest-end", "This share has closed")
            assert "Ask Mira." in other.value("#twb-guest-end textarea")
            relay.cut = False
            other.find("#twb-free-text-1")
            assert _visible(other, "#twb-guest-end") == []
            assert other.value("#twb-free-text-1") == "Ask Mira."
    finally:
        relay.close()
    page.click("#twb-next")
    page.click("#twb-next")
    page.result()


@pytest.mark.parametrize("own_tab", [True, False])
def test_the_operators_page_closes_the_share_as_it_goes_and_a_reload_keeps_it(
    tab, firefox, monkeypatch, own_tab
):
    """Takes five seconds: the wait for a reload is shortened to two and waited out."""
    # Not shorter: on a busy machine the reload itself takes more than a second.
    monkeypatch.setattr(share_module, "_GOODBYE_SECONDS", 2.0)
    page = tab(lambda: run_ask(AskRequest(question="Q?"), own_tab=own_tab))
    link = _confirm_share(page)
    page.reload()
    page.find("#twb-share-btn.twb-shared")
    time.sleep(2.5)
    assert fetch(link).status == 200
    # The event of a closing tab, without closing it: Firefox now and then drops what a
    # closing tab sends, and the share then ends with the abandoned ask.
    firefox.execute_script("dispatchEvent(new PageTransitionEvent('pagehide'))")
    wait_until(lambda: not _answers(link))
    # The ask goes on: the same page, opened again, still sends.
    assert page.address is not None
    firefox.get(page.address)
    page.type("#twb-free-text", "x")
    page.click("#twb-submit")
    assert page.result()["free_text"] == "x"


def _answers(link: str) -> bool:
    try:
        # Another test run may have taken the freed port: it refuses this link.
        return fetch(link).status == 200
    except OSError:
        return False


def test_the_guest_page_follows_new_options_and_keeps_what_the_guest_entered(tab, guest, firefox):
    """Takes several seconds: two windows that each poll once a second."""
    request = AskRequest(
        question="Store?",
        options=_options("Redis", "Postgres", "Files"),
        multi_select=True,
        live=True,
    )
    page = tab(lambda: run_ask(request))
    session = _live_ask_of(page)
    link = _confirm_share(page)
    with guest(link) as other:
        other.click('input[data-option-id="1"]')
        other.click('input[data-option-id="2"]')
        other.type("#twb-guest-name", "Mira")
        other.type("#twb-free-text", "kept")
        other.type("#twb-live-panel textarea", "not sent yet")
        # "2" reads the same, "1" is another option now, though it has the same number.
        options = _options("Valkey", "Postgres")
        session.call(LiveCall(session_id=session.id, options=options, wait=False))
        other.wait_for_text("main", "Valkey")
        assert other.checked() == ["2"]
        assert other.value("#twb-free-text") == "kept"
        assert other.value("#twb-guest-name") == "Mira"
        assert other.value("#twb-live-panel textarea") == "not sent yet"
        assert _visible(other, "#twb-guest-notice") == []
    # The operator's page reloads too, and an answer sent before it has would be refused.
    page.wait_for_text("main", "Valkey")
    _answer_live(page, session)


def test_advice_sent_as_the_options_change_is_kept_to_be_sent_again(tab, guest, firefox):
    """Takes several seconds: two windows that each poll once a second."""
    request = AskRequest(question="Store?", options=_options("Redis", "Postgres"), live=True)
    page = tab(lambda: run_ask(request))
    session = _live_ask_of(page)
    link = _confirm_share(page)
    with guest(link) as other:
        other.type("#twb-guest-name", "Mira")
        other.type("#twb-free-text", "either")
        # As if the page had not heard of the new version yet: its own question goes unanswered.
        other._driver.execute_script(
            "const real = window.fetch;"
            "window.fetch = (url, options) => String(url).includes('/open')"
            " ? new Promise(() => {}) : real(url, options);"
        )
        # The question already under way is answered "changed" too, unless the click is first.
        other._driver.execute_script(
            "const read = Response.prototype.text;"
            "Response.prototype.text = function () {"
            " return this.url.includes('/open') ? new Promise(() => {}) : read.call(this); };"
        )
        options = _options("Valkey", "Postgres")
        session.call(LiveCall(session_id=session.id, options=options, wait=False))
        other.click("#twb-advise")
        other.wait_for_text("#twb-guest-notice", "send it again")
        assert other.value("#twb-free-text") == "either"
        other.click("#twb-advise")
        other.wait_for_text("main", "Your advice has arrived")
    page.wait_for_text("main", "Valkey")
    page.wait_for_text(".twb-advice-item", "either")
    _answer_live(page, session)


def test_a_guests_name_on_a_ranked_option_is_no_part_of_the_recap(tab, firefox):
    request = AskRequest(
        questions=[Question(question="Order?", options=_options("Redis", "Files"), rank=True)]
    )
    page = tab(lambda: run_ask(request))

    def advise(other: Tab) -> None:
        assert "Your advice in words" in other.find(".twb-free-text").text
        other.click('[data-option-id="2"] .twb-rank-move[data-move="-1"]')

    _send_advice(_confirm_share(page), firefox, advise)
    page.wait_for_text(".twb-rank-item .twb-option-label", "Mira: ")
    page.click(".twb-advice-take")
    page.click("#twb-next")
    page.result()
    page.wait_for_text("main", "sent")
    recap = page.find("main").text
    assert "Files" in recap and "Mira: " not in recap


def test_take_over_skips_a_pick_whose_option_is_gone_and_says_so(tab, firefox):
    """Takes several seconds: a guest window and the operator's page reloading."""
    request = AskRequest(
        question="Store?", options=_options("Redis", "Postgres"), multi_select=True, live=True
    )
    page = tab(lambda: run_ask(request))
    session = _live_ask_of(page)

    def advise(other: Tab) -> None:
        other.click('input[data-option-id="1"]')

    _send_advice(_confirm_share(page), firefox, advise)
    page.wait_for_text(".twb-advice-chip", "Mira")
    page.click('input[data-option-id="2"]')
    # The page reports a pick after a short pause, and the refresh judges by that report.
    wait_until(lambda: bool((_listener(session).progress() or {}).get("selected")))
    options = _options("Valkey", "Postgres")
    session.call(LiveCall(session_id=session.id, options=options, wait=False))
    page.wait_for_text(".twb-advice-item", "No longer offered: \u201cRedis\u201d")
    assert _visible(page, ".twb-advice-chip") == []
    page.click(".twb-advice-take")
    page.wait_for_text(".twb-advice-item", "Skipped, no longer offered: \u201cRedis\u201d")
    page.click("#twb-submit")
    assert session.call(LiveCall(session_id=session.id))["selected"] == ["2"]

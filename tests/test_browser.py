# Any: a call's result is the JSON dict the agent gets.
"""The pages' own scripts, driven in a real headless Firefox.

Every other test plays the browser itself and posts what the script would, so only these
notice a script that sends the wrong thing or nothing.
"""

from __future__ import annotations

import os
import shutil
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from selenium import webdriver
from selenium.common.exceptions import WebDriverException
from selenium.webdriver import ActionChains, Keys
from selenium.webdriver.common.by import By
from selenium.webdriver.remote.webelement import WebElement
from support import DIFF, wait_until

from text_wall_breaker import ask as ask_module
from text_wall_breaker import review as review_module
from text_wall_breaker import show as show_module
from text_wall_breaker.ask import AskRequest, Option, Question, run_ask
from text_wall_breaker.listener import SessionListener
from text_wall_breaker.live import LiveSession
from text_wall_breaker.live_ask import LiveAsk
from text_wall_breaker.live_common import LiveCall
from text_wall_breaker.review import Page, ReviewRequest, build_live_html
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

    def click(self, selector: str) -> None:
        self.find(selector).click()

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
        """Freeze the page's polling, as in the moment before it notices a new version."""
        self._driver.execute_script(
            "const last = setInterval(() => {}, 1e6);"
            "for (let i = 0; i <= last; i++) clearInterval(i)"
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
    firefox.get("about:blank")


def _session(page: Tab) -> LiveTarget:
    session = live_for(page.result()["live"]["session"])
    assert session is not None
    return session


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
    wait_until(lambda: "Two?" in second.find("main").text)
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
    assert isinstance(session, LiveAsk)
    listener = session._session
    assert isinstance(listener, SessionListener)
    # The page reports a pick after a short pause, and the refresh judges by that report.
    wait_until(lambda: bool((listener.progress() or {}).get("selected")))
    refresh = LiveCall(session_id=session.id, options=_options(*replacement), wait=False)
    dropped = session.call(refresh)["refreshed"]["dropped_picks"]
    wait_until(lambda: "SQLite" not in page.find("main").text)
    assert (page.checked(), dropped) == (kept, [] if kept else ["1"])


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
    assert "send again" in page.find(".twb-live-notice").text
    wait_until(lambda: page.find("#twb-submit").text == "Send 1 comment")
    page.click("#twb-submit")
    result = session.call(LiveCall(session_id=session.id))
    assert result["outcome"] == "submitted"
    assert [c["text"] for c in result["comments"]] == ["keep me"]


# ---- show


def test_acknowledge_is_reported_and_changes_the_tab_icon(tab, firefox):
    page = tab(lambda: run_show(ShowRequest(content="# Report", wait_for_acknowledge=True)))
    icon = "return document.getElementById('twb-icon').href"
    before = firefox.execute_script(icon)
    page.click("#twb-ack")
    assert page.result() == {"acknowledged": True}
    wait_until(lambda: firefox.execute_script(icon) != before)

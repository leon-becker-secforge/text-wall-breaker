"""The question history: recording an ask, importing transcripts, the page and the command."""

from __future__ import annotations

import json
import signal
import sqlite3
import stat
import subprocess
import sys
import threading
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from support import fetch, git, wait_until

from text_wall_breaker import ask as ask_module
from text_wall_breaker import config, history, history_page, listener, live_common
from text_wall_breaker import log as log_module
from text_wall_breaker.ask import AskRequest, BrowserUnavailable, Option, Question, run_ask
from text_wall_breaker.cli import ExitCode, main
from text_wall_breaker.history import Outcome
from text_wall_breaker.live_ask import LiveAsk
from text_wall_breaker.live_common import LiveCall
from text_wall_breaker.session import live_for

OPTIONS = [{"id": "a", "label": "Apples"}, {"id": "b", "label": "Bananas"}]


@pytest.fixture
def answer(monkeypatch):
    """Run an ask against a browser that posts `messages` to its page."""

    def run(request, *messages, own_tab=True):
        def browser(target):
            url = str(target)
            if own_tab:
                url = Path(target).read_text(encoding="utf-8")
                url = json.loads(url.split("var SUBMIT_URL = ")[1].split(";\n")[0])

            else:
                threading.Thread(target=fetch, args=(url,), daemon=True).start()

            def post():
                for message in messages:
                    fetch(url, message)

            threading.Thread(target=post, daemon=True).start()

        monkeypatch.setattr(ask_module, "open_in_browser", browser)
        return run_ask(request, own_tab=own_tab)

    return run


def _submit(**data):
    return {"kind": "submit", "data": data}


def _two_questions():
    return AskRequest(
        header="What we know",
        questions=[
            Question(question="Fruit?", options=[Option.model_validate(o) for o in OPTIONS]),
            Question(question="Why?"),
        ],
        agent="Test agent",
    )


# ---- recording ----


def test_an_answered_ask_is_recorded_with_its_options_and_answer(answer, tmp_path):
    request = AskRequest(
        question="Fruit?",
        options=[Option.model_validate(o) for o in OPTIONS],
        project=str(tmp_path),
    )
    answer(request, _submit(selected=["b"], free_text="ripe"))
    [entry] = history.entries()
    assert (entry.outcome, entry.project) == (Outcome.ANSWERED, tmp_path.name)
    [question] = entry.questions
    assert question["question"] == "Fruit?"
    assert [o["label"] for o in question["options"]] == ["Apples", "Bananas"]
    assert question["answer"] == {"selected": ["b"], "free_text": "ripe"}


STOPPED_AT_THE_SECOND = {
    "kind": "stop",
    "data": {"answers": [{"selected": ["a"]}, {}], "stopped": 1},
}


def test_a_stopped_ask_keeps_what_was_entered(answer):
    answer(_two_questions(), STOPPED_AT_THE_SECOND)
    [entry] = history.entries()
    assert (entry.header, entry.agent) == ("What we know", "Test agent")
    assert entry.outcome is Outcome.STOPPED
    assert [q["answer"] for q in entry.questions] == [{"selected": ["a"]}, {}]
    assert [q["stopped"] for q in entry.questions] == [False, True]


def test_a_resumed_ask_stays_one_entry(answer):
    first = answer(_two_questions(), STOPPED_AT_THE_SECOND)
    second = _submit(answers=[{"selected": ["a"]}, {"free_text": "sweet"}])
    answer(AskRequest(resume=first["resume"]), second)
    [entry] = history.entries()
    assert entry.outcome is Outcome.ANSWERED
    assert entry.questions[1]["answer"] == {"free_text": "sweet"}


def test_an_ask_is_on_record_while_it_waits_for_the_answer(answer, monkeypatch):
    seen = []

    def killed(target):
        seen.extend(history.entries())
        raise KeyboardInterrupt

    monkeypatch.setattr(ask_module, "open_in_browser", killed)
    with pytest.raises(KeyboardInterrupt):
        run_ask(AskRequest(question="Fruit?"), own_tab=True)
    assert [(e.outcome, e.questions[0]["answer"]) for e in seen] == [(Outcome.OPEN, {})]


def test_a_closed_tab_keeps_what_was_entered(answer, monkeypatch):
    monkeypatch.setattr(listener, "ABANDON_SECONDS", 0.3)
    answer(AskRequest(question="Fruit?"), {"kind": "progress", "data": {"free_text": "half"}})
    [entry] = history.entries()
    assert (entry.outcome, entry.questions[0]["answer"]) == (Outcome.CLOSED, {"free_text": "half"})


@pytest.mark.parametrize("by_client", [True, False])
def test_an_ask_the_agent_gave_up_reads_as_unanswered(monkeypatch, by_client):
    """The client cancels the call, or Ctrl-C ends the command; the user closed nothing."""
    given_up = threading.Event()

    def browser(target):
        text = Path(target).read_text(encoding="utf-8")
        url = json.loads(text.split("var SUBMIT_URL = ")[1].split(";\n")[0])

        def post():
            fetch(url, {"kind": "progress", "data": {"free_text": "half"}})
            if by_client:
                given_up.set()
            else:
                signal.raise_signal(signal.SIGINT)

        threading.Thread(target=post, daemon=True).start()

    monkeypatch.setattr(ask_module, "open_in_browser", browser)
    with listener.cancellable(given_up), suppress(KeyboardInterrupt):
        run_ask(AskRequest(question="Fruit?"), own_tab=True)
    [entry] = history.entries()
    assert (entry.outcome, entry.questions[0]["answer"]) == (Outcome.OPEN, {"free_text": "half"})


def test_a_live_answer_is_recorded_though_the_agent_never_returns(answer):
    session = live_for(
        answer(AskRequest(question="q", live=True), own_tab=False)["live"]["session"]
    )
    assert isinstance(session, LiveAsk)
    session.on_submission(listener.Submission("submit", {"free_text": "yes"}))
    [entry] = history.entries()
    assert (entry.outcome, entry.questions[0]["answer"]) == (Outcome.ANSWERED, {"free_text": "yes"})


def test_a_live_page_closed_unwatched_is_recorded_as_closed(answer, monkeypatch):
    monkeypatch.setattr(live_common, "ABANDON_SECONDS", 0.1)
    monkeypatch.setattr(live_common, "REAP_SECONDS", 0.05)
    answer(AskRequest(question="q", live=True), own_tab=False)
    wait_until(lambda: history.entries()[0].outcome is Outcome.CLOSED)


def test_an_answer_stays_recorded_when_the_tab_closes_before_the_agent_returns(answer, monkeypatch):
    monkeypatch.setattr(live_common, "ABANDON_SECONDS", 0.1)
    monkeypatch.setattr(live_common, "REAP_SECONDS", 0.05)
    session = live_for(
        answer(AskRequest(question="q", live=True), own_tab=False)["live"]["session"]
    )
    assert isinstance(session, LiveAsk)
    session.on_submission(listener.Submission("submit", {"free_text": "yes"}))
    wait_until(lambda: session._closed)
    assert history.entries()[0].outcome is Outcome.ANSWERED


def test_a_refresh_after_the_answer_leaves_it_with_its_question(answer):
    """The operator answers while the agent's new question is on its way."""
    request = AskRequest(
        question="Old?", options=[Option.model_validate(o) for o in OPTIONS], live=True
    )
    session = live_for(answer(request, own_tab=False)["live"]["session"])
    assert isinstance(session, LiveAsk)
    session.on_submission(listener.Submission("submit", {"selected": ["a"]}))
    assert session._refresh("New?", None) is None
    assert history.entries()[0].questions[0]["question"] == "Old?"


def test_a_live_ask_records_the_question_as_last_refreshed(answer):
    request = AskRequest(
        question="Old?", options=[Option.model_validate(o) for o in OPTIONS], live=True
    )
    session = live_for(answer(request, own_tab=False)["live"]["session"])
    assert isinstance(session, LiveAsk)
    refresh = LiveCall(session_id=session.id, question="New?", wait=False, cancel=threading.Event())
    session.call(refresh)
    session.on_submission(listener.Submission("submit", {"selected": ["a"]}))
    session.call(LiveCall(session_id=session.id, cancel=threading.Event()))
    [entry] = history.entries()
    assert (entry.outcome, entry.questions[0]["question"]) == (Outcome.ANSWERED, "New?")


def test_an_untouched_ranking_that_was_sent_is_an_answer(answer):
    ranking = Question(
        question="Order?", options=[Option.model_validate(o) for o in OPTIONS], rank=True
    )
    sent = {"order": ["a", "b"], "excluded": []}
    answer(AskRequest(questions=[ranking]), _submit(answers=[sent]))
    [entry] = history.entries()
    assert entry.questions[0]["answer"] == {"order": ["a", "b"]}


def test_a_page_nobody_saw_is_not_recorded(monkeypatch):
    def refuse(target):
        raise BrowserUnavailable("no display")

    monkeypatch.setattr(ask_module, "open_in_browser", refuse)
    with pytest.raises(BrowserUnavailable):
        run_ask(AskRequest(question="q"), own_tab=True)
    monkeypatch.setattr(ask_module, "open_in_browser", lambda target: None)
    monkeypatch.setattr(listener, "DELIVERY_SECONDS", 0.1)
    assert run_ask(AskRequest(question="q"), own_tab=True)["not_delivered"] is True
    assert history.entries() == []


def test_no_history_records_nothing(answer, monkeypatch):
    monkeypatch.setattr(config, "current", config.Config(history=False))
    answer(AskRequest(question="q"), _submit(free_text="x"))
    assert not history.history_path().exists()


def test_an_unusable_history_does_not_stop_the_ask(answer):
    history.history_path().mkdir(parents=True)
    assert answer(AskRequest(question="q"), _submit(free_text="x"))["free_text"] == "x"


def test_a_worktree_is_filed_under_its_repository(answer, tmp_path):
    repo = tmp_path / "fruit"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "commit", "-q", "--allow-empty", "-m", "x")
    git(repo, "worktree", "add", "-q", str(tmp_path / "elsewhere"), "-b", "side")
    request = AskRequest(question="q", project=str(tmp_path / "elsewhere"))
    answer(request, _submit(free_text="x"))
    [entry] = history.entries()
    assert (entry.project, entry.branch) == ("fruit", "side")


# ---- the file ----


@pytest.mark.skipif(sys.platform == "win32", reason="no POSIX permissions")
def test_only_the_user_can_read_the_file(answer):
    answer(AskRequest(question="q"), _submit(free_text="x"))
    path = history.history_path()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_deleted_text_is_gone_from_the_file(answer):
    answer(AskRequest(question="Where is the TREASURE?"), _submit(free_text="x"))
    assert b"TREASURE" in history.history_path().read_bytes()
    [entry] = history.entries()
    assert history.delete(entry.id) is True
    assert history.entries() == []
    assert b"TREASURE" not in history.history_path().read_bytes()
    assert history.delete(entry.id) is False


def test_a_file_of_a_newer_version_is_left_alone():
    path = history.history_path()
    path.parent.mkdir(parents=True)
    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version = 99")
    db.close()
    with pytest.raises(history.HistoryError, match="newer text-wall-breaker"):
        history.entries()


# ---- importing ----

START = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
FRUIT = {"question": "Fruit?", "options": OPTIONS, "agent": "Old agent"}


def _call(call_id, arguments, *, tool="ask", server="text-wall-breaker", minutes=0):
    block = {"type": "tool_use", "id": call_id, "name": f"mcp__{server}__{tool}"}
    return {
        "type": "assistant",
        "timestamp": (START + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z"),
        "cwd": "/gone/fruit",
        "gitBranch": "main",
        "message": {"content": [{**block, "input": arguments}]},
    }


def _result(call_id, value):
    text = value if isinstance(value, str) else json.dumps(value)
    content = [{"type": "text", "text": text}]
    block = {"type": "tool_result", "tool_use_id": call_id, "content": content}
    return {"type": "user", "message": {"content": [block]}}


@pytest.fixture
def importing(tmp_path, monkeypatch, capfd):
    """Run `history import` over one transcript made of `rows`; its printed result."""
    monkeypatch.setattr(config, "current", config.current)
    folder = tmp_path / "projects"
    (folder / "x").mkdir(parents=True)

    def run(*rows):
        lines = "".join(json.dumps(row) + "\n" for row in rows)
        (folder / "x" / "session.jsonl").write_text(lines + '{"cut off', encoding="utf-8")
        status = main(["history", "import", "--from", str(folder)])
        assert status == ExitCode.ANSWERED
        return json.loads(capfd.readouterr().out)

    yield run
    log_module.configure("off")


def test_import_reads_a_call_and_its_answer(importing):
    done = importing(_call("t1", FRUIT), _result("t1", {"selected": ["a"], "free_text": ""}))
    assert done == {"imported": 1, "already_known": 0, "skipped": 0}
    [entry] = history.entries()
    assert (entry.asked_at, entry.branch, entry.agent) == (START, "main", "Old agent")
    assert entry.outcome is Outcome.ANSWERED
    assert entry.questions[0]["answer"] == {"selected": ["a"]}


def test_import_reads_a_call_with_a_field_that_an_option_no_longer_has(importing):
    asked = {"question": "Which?", "options": [{"id": "a", "label": "A", "colour": "red"}]}
    done = importing(_call("t1", asked), _result("t1", {"selected": ["a"]}))
    assert done["imported"] == 1


def test_import_follows_an_answer_that_came_later(importing):
    """A call past the client's limit answers through a notification, a live one through `live`."""
    note = "<task-id>k1</task-id> done <result>{}</result>"
    importing(
        _call("t1", FRUIT),
        _result("t1", "The call moved to the background as task k1."),
        {"type": "user", "message": {"content": note.format('{"selected": ["a"]}')}},
        _call("t2", {"question": "Live?"}, minutes=1),
        _result("t2", {"live": {"session": "la-1"}}),
        _call("t3", {"session": "la-1"}, tool="live"),
        _result("t3", {"messages": []}),
        _call("t4", {"session": "la-1"}, tool="live"),
        _result("t4", {"selected": [], "free_text": "yes"}),
    )
    answers = [entry.questions[0]["answer"] for entry in history.entries()]
    assert answers == [{"free_text": "yes"}, {"selected": ["a"]}]


def test_import_ignores_a_second_log_line_of_the_same_call(importing):
    copy = _call("t1", FRUIT)
    del copy["timestamp"]
    done = importing(_call("t1", FRUIT), copy, _result("t1", {"selected": ["a"]}))
    assert done["imported"] == 1


def test_import_follows_a_resumed_ask_to_its_answer(importing):
    importing(
        _call("t1", FRUIT), _result("t1", {"cancelled": True, "resume": "r1"}),
        _call("t2", {"resume": "r1"}, minutes=2), _result("t2", {"selected": ["b"]}),
    )  # fmt: skip
    [entry] = history.entries()
    assert (entry.id, entry.outcome) == ("t1", Outcome.ANSWERED)
    assert entry.questions[0]["answer"] == {"selected": ["b"]}


@pytest.mark.parametrize(
    "returned", ["moved to the background as task k1", "[Request interrupted by user]"]
)
def test_import_keeps_a_shown_call_without_an_answer(importing, returned):
    assert importing(_call("t1", FRUIT), _result("t1", returned))["imported"] == 1
    assert history.entries()[0].outcome is Outcome.OPEN


def test_import_reads_an_answer_that_quotes_claude_code(importing):
    text = "it moved to the background as task 5"
    importing(_call("t1", FRUIT), _result("t1", {"selected": [], "free_text": text}))
    assert history.entries()[0].questions[0]["answer"] == {"free_text": text}


def test_import_skips_only_the_call_it_does_not_understand(importing):
    done = importing(
        _call("t1", FRUIT), _result("t1", {"selected": [{}]}),
        _call("t2", {**FRUIT, "agent": "a\ud800"}), _result("t2", {"selected": ["a"]}),
    )  # fmt: skip
    assert done == {"imported": 1, "already_known": 0, "skipped": 1}
    assert history.entries()[0].agent == "a?"


@pytest.mark.parametrize(
    ("mark", "outcome"),
    [
        ("stopped", Outcome.STOPPED),
        ("interrupted", Outcome.STOPPED),
        ("cancelled", Outcome.CANCELLED),
    ],
)
def test_import_knows_the_old_and_new_names_of_an_early_end(importing, mark, outcome):
    importing(_call("t1", FRUIT), _result("t1", {"selected": ["a"], mark: True}))
    [entry] = history.entries()
    assert (entry.outcome, entry.questions[0]["answer"]) == (outcome, {"selected": ["a"]})


def test_import_leaves_out_calls_that_showed_no_page(importing):
    done = importing(
        _call("t1", FRUIT), _result("t1", "Error executing tool ask: options is empty"),
        _call("t2", FRUIT), _result("t2", {"not_delivered": True}),
        _call("t3", FRUIT, server="other"), _result("t3", {"selected": ["a"]}),
    )  # fmt: skip
    assert done == {"imported": 0, "already_known": 0, "skipped": 2}


def test_a_second_import_adds_only_what_changed(importing):
    open_call, answered = _call("t1", FRUIT), _result("t1", {"selected": ["a"]})
    assert importing(open_call)["imported"] == 1
    assert history.entries()[0].outcome is Outcome.OPEN
    assert importing(open_call, answered)["imported"] == 1
    assert importing(open_call, answered) == {"imported": 0, "already_known": 1, "skipped": 0}
    assert [entry.outcome for entry in history.entries()] == [Outcome.ANSWERED]


def test_import_does_not_bring_back_a_deleted_ask(importing):
    rows = _call("t1", FRUIT), _result("t1", {"selected": ["a"]})
    importing(*rows)
    history.clear()
    assert importing(*rows)["imported"] == 0
    assert history.entries() == []


def test_import_skips_an_ask_the_server_recorded_itself(importing):
    questions = ask_module.recorded_questions(
        AskRequest.model_validate(FRUIT).validated().steps, None, finished=False
    )
    history.begin(
        header="",
        questions=questions,
        directory=Path.cwd(),
        agent=None,
        now=START + timedelta(minutes=3),
    )
    rows = _call("t1", FRUIT), _result("t1", {"selected": ["a"]})
    assert importing(*rows)["imported"] == 0
    again = _call("t2", FRUIT, minutes=20)
    assert importing(*rows, again)["imported"] == 1
    assert importing(*rows, again)["imported"] == 0


def test_import_names_a_missing_folder(monkeypatch, capsys):
    monkeypatch.setattr(config, "current", config.current)
    assert main(["history", "import", "--from", "/nonexistent"]) == ExitCode.FAILED
    assert "/nonexistent is not a folder" in capsys.readouterr().err


# ---- the page and the command ----


@pytest.fixture
def page(monkeypatch):
    """Open the history page; its address, and the thread that serves it."""
    opened = []
    results = []
    monkeypatch.setattr(history_page, "open_in_browser", opened.append)
    monkeypatch.setattr(history_page, "_GOODBYE_SECONDS", 0.2)
    thread = threading.Thread(target=lambda: results.append(history_page.run_history()))

    def start():
        thread.start()
        wait_until(lambda: bool(opened))
        base, token = opened[0].split("/?t=")
        return base, token, results

    yield start
    if thread.is_alive() and opened:
        base, token = opened[0].split("/?t=")
        fetch(f"{base}/submit?t={token}", {"kind": "goodbye"})
        thread.join(timeout=5)
    assert not thread.is_alive()


def test_the_page_lists_shows_and_deletes(answer, page):
    text = "**Fruit?** <script>x</script> ![shot](/tmp/a.png)"
    request = AskRequest(question=text, options=[Option.model_validate(o) for o in OPTIONS])
    answer(request, _submit(selected=["b"], free_text="<b>ripe</b>"))
    base, token, results = page()
    assert b"Question history" in fetch(f"{base}/?t={token}").body
    [listed] = json.loads(fetch(f"{base}/asks?t={token}").body)
    [row] = listed["questions"]
    assert (row["brief"], row["text"]) == ("Bananas", "<b>ripe</b>")
    assert row["title"].startswith("Fruit?") and "apples" in row["find"]
    detail = fetch(f"{base}/detail?id={listed['id']}&question=0&t={token}").body.decode()
    assert "&lt;b&gt;ripe" in detail and "&lt;script&gt;" in detail
    assert "<script" not in detail and "<img" not in detail and "[image: shot]" in detail
    fetch(f"{base}/submit?t={token}", {"kind": "delete", "value": listed["id"]})
    assert json.loads(fetch(f"{base}/asks?t={token}").body) == []
    fetch(f"{base}/submit?t={token}", {"kind": "goodbye"})
    wait_until(lambda: bool(results))
    assert results == [{"shown": 1}]


@pytest.mark.parametrize("path", ["/", "/asks", "/detail?id=x&question=0"])
def test_the_page_needs_its_token(page, path):
    base, token, _ = page()
    joined = "&" if "?" in path else "?"
    assert fetch(f"{base}{path}").status == 403
    assert fetch(f"{base}{path}{joined}t=%C3%A4").status == 403
    assert fetch(f"{base}/submit?t=wrong", {"kind": "delete", "value": "x"}).status == 403
    reply = fetch(f"{base}/asks?t={token}")
    assert reply.status == 200 and "Access-Control-Allow-Origin" not in reply.headers


def test_a_reload_keeps_the_chosen_theme(page):
    base, token, _ = page()
    fetch(f"{base}/submit?t={token}", {"kind": "theme", "value": "dark"})
    assert b'data-theme="dark"' in fetch(f"{base}/?t={token}").body


def test_an_unknown_question_is_not_found(page):
    base, token, _ = page()
    assert fetch(f"{base}/detail?id=x&question=0&t={token}").status == 404


def test_a_ranking_reads_as_an_order_and_as_tiers(answer, page):
    def ranking(rank):
        options = [Option.model_validate(o) for o in OPTIONS]
        return Question(question="q", options=options, rank=rank)

    sent = [{"order": ["b"], "excluded": ["a"]}, {"tiers": {"Later": ["a"]}}]
    answer(AskRequest(questions=[ranking(True), ranking(["Now", "Later"])]), _submit(answers=sent))
    base, token, _ = page()
    [listed] = json.loads(fetch(f"{base}/asks?t={token}").body)
    assert [row["brief"] for row in listed["questions"]] == [
        "1. Bananas; left out: Apples",
        "Later: Apples; left out: Bananas",
    ]


@pytest.mark.parametrize("argv", [["--yes"], ["clear", "--from", "x"]])
def test_an_option_of_another_history_action_is_refused(monkeypatch, capsys, argv):
    monkeypatch.setattr(config, "current", config.current)
    opener = f"{sys.executable} -c pass"
    assert main(["history", *argv, "--opener", opener]) == ExitCode.FAILED
    assert "needs history" in capsys.readouterr().err


def test_a_page_that_never_loads_exits_with_3(monkeypatch, capsys):
    monkeypatch.setattr(config, "current", config.current)
    monkeypatch.setattr(history_page, "DELIVERY_SECONDS", 0.1)
    opener = f"{sys.executable} -c pass"
    assert main(["history", "--opener", opener]) == ExitCode.NOT_DELIVERED
    assert json.loads(capsys.readouterr().out)["not_delivered"] is True


def test_clear_deletes_only_with_yes(answer, monkeypatch, capfd):
    monkeypatch.setattr(config, "current", config.current)
    answer(AskRequest(question="q"), _submit(free_text="x"))
    assert main(["history", "clear"]) == ExitCode.FAILED
    assert "all 1 recorded asks" in capfd.readouterr().err
    assert len(history.entries()) == 1
    assert main(["history", "clear", "--yes"]) == ExitCode.ANSWERED
    assert json.loads(capfd.readouterr().out) == {"deleted": 1}
    assert history.entries() == []


def test_two_processes_can_record_at_once():
    code = (
        "from pathlib import Path\nfrom text_wall_breaker import history\n"
        "for _ in range(20):\n"
        "    assert history.begin(header='', questions=[], directory=Path('/'), agent=None)\n"
    )
    command = [sys.executable, "-c", code]
    running = [subprocess.Popen(command) for _ in range(3)]  # noqa: S603 - fixed test arguments
    assert [process.wait(timeout=30) for process in running] == [0, 0, 0]
    assert len(history.entries()) == 60

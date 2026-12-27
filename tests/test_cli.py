"""The `text-wall-breaker` command, with a script in place of the browser."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from text_wall_breaker import config, listener
from text_wall_breaker import log as log_module
from text_wall_breaker.cli import ExitCode, main

# Reads the page it is given, like a browser, and posts one message to the page's own
# submit URL. It posts from a child process, since the command starts listening only once
# the opener has returned. Without a message it only records the page.
_POST = """
import sys, urllib.request
urllib.request.urlopen(sys.argv[1], data=sys.argv[2].encode(), timeout=5).close()
"""
_BROWSER = f"""
import os, pathlib, signal, subprocess, sys
record, message, page = sys.argv[1:]
if message == '"SIGINT"':
    os.kill(os.getppid(), signal.SIGINT)
    raise SystemExit
html = pathlib.Path(page).read_text(encoding="utf-8")
pathlib.Path(record).write_text(html, encoding="utf-8")
if message:
    url = html.split('var SUBMIT_URL = "')[1].split('"')[0]
    quiet = dict.fromkeys(("stdin", "stdout", "stderr"), subprocess.DEVNULL)
    subprocess.Popen([sys.executable, "-c", {_POST!r}, url, message], **quiet)
"""


@pytest.fixture
def run(tmp_path, monkeypatch, capfdbinary):
    """Run the command against a browser that answers `message`; (status, result, page, stderr)."""
    monkeypatch.setattr(config, "current", config.current)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.chdir(tmp_path)
    script, record = tmp_path / "browser.py", tmp_path / "page.html"
    script.write_text(_BROWSER)

    def call(*argv, message=None):
        opener = [sys.executable, str(script), str(record), json.dumps(message) if message else ""]
        status = main([*argv, "--opener", shlex.join(opener)])
        out, err = capfdbinary.readouterr()
        page = record.read_text(encoding="utf-8") if record.exists() else ""
        return status, json.loads(out) if out else None, page, err.decode()

    yield call
    log_module.configure("off")


def _submit(**data):
    return {"kind": "submit", "data": data}


def test_ask_reads_json_and_prints_the_answer(run, tmp_path):
    request = {
        "question": "Which?",
        "options": [{"id": "a", "label": "A", "sample": "Sample text"}],
    }
    (tmp_path / "q.json").write_text(json.dumps(request))
    status, result, page, _ = run(
        "ask", "q.json", message=_submit(selected=["a"], free_text="schön")
    )
    assert status == ExitCode.ANSWERED
    assert result["selected"] == ["a"] and result["free_text"] == "schön"
    assert "Sample text" in page


def test_ask_reads_stdin(run, tmp_path, monkeypatch):
    path = tmp_path / "stdin.json"
    path.write_text('{"questions": [{"question": "One"}, {"question": "Two"}]}')
    with path.open(encoding="utf-8") as stdin:
        monkeypatch.setattr(sys, "stdin", stdin)
        status, result, _, _ = run(
            "ask", "-", message=_submit(answers=[{"free_text": "1"}, {"free_text": "2"}])
        )
    assert status == ExitCode.ANSWERED
    assert [answer["free_text"] for answer in result["answers"]] == ["1", "2"]


def test_ask_shorthand_returns_the_label(run):
    status, result, _, _ = run(
        "ask", "--question", "Deploy?", "--option", "Yes", "--option", "No",
        message=_submit(selected=["Yes"]),
    )  # fmt: skip
    assert status == ExitCode.ANSWERED
    assert result["selected"] == ["Yes"]


@pytest.mark.parametrize(
    "message",
    [
        {"kind": "cancel", "data": {}},
        {"kind": "interrupt", "data": {"free_text": "wait", "interrupted": True}},
    ],
)
def test_an_ask_the_user_did_not_finish_exits_with_1(run, message):
    status, result, _, _ = run("ask", "--question", "Deploy?", message=message)
    assert status == ExitCode.NOT_ANSWERED
    assert result.get("cancelled") or result.get("interrupted")


def test_a_stopped_wizard_exits_with_1_and_offers_no_resume(run, tmp_path):
    (tmp_path / "q.json").write_text('{"questions": [{"question": "One"}, {"question": "Two"}]}')
    message = {"kind": "interrupt", "data": {"answers": [{"free_text": "no"}], "interrupted": 0}}
    status, result, _, _ = run("ask", "q.json", message=message)
    assert status == ExitCode.NOT_ANSWERED
    assert result["answers"][0]["interrupted"] is True
    assert "resume" not in result


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        ("{", "not valid JSON"),
        ('{"question": "q", "optoins": []}', "optoins"),
        ('{"question": "q", "options": [{"label": "A", "bodi": "x"}]}', "options.0.bodi"),
        ('{"question": "q", "live": true}', "live works only in the MCP server"),
        ('{"question": "q", "free_text": "x"}', "questions"),
        ('{"question": "\\ud800"}', "Unicode"),
        ('{"question": " "}', "question is empty"),
        ("[]", "input"),
    ],
)
def test_a_bad_request_exits_with_2_and_says_why(run, tmp_path, content, problem):
    (tmp_path / "q.json").write_text(content)
    status, result, page, err = run("ask", "q.json")
    assert status == ExitCode.FAILED
    assert result is None and page == ""
    assert problem in err


@pytest.mark.parametrize(
    "argv", [["ask"], ["ask", "q.json", "--question", "q"], ["ask", "q.json", "--option", "A"]]
)
def test_ask_takes_either_a_file_or_a_question(run, argv):
    status, _, _, err = run(*argv)
    assert status == ExitCode.FAILED
    assert "--question" in err


def test_a_missing_file_is_named(run):
    status, _, _, err = run("show", "nope.md")
    assert status == ExitCode.FAILED
    assert "cannot read nope.md" in err


def test_schema_describes_options_and_leaves_out_what_needs_the_server(run):
    status, schema, page, _ = run("ask", "--schema")
    assert status == ExitCode.ANSWERED and page == ""
    assert "sample" in schema["$defs"]["Option"]["properties"]
    assert "question" in schema["properties"]
    assert not {"resume", "live"} & set(schema["properties"])
    assert all(field.get("description") for field in schema["properties"].values())
    assert schema["additionalProperties"] is False


def test_show_returns_at_once_and_keeps_the_page_on_disk(run, tmp_path, monkeypatch):
    """The browser reads the page after the command has ended. The file starts with a BOM,
    as Windows editors write it, which must not hide the heading."""
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    (tmp_path / "report.md").write_text("# Done", encoding="utf-8-sig")
    status, result, page, _ = run("show", "report.md")
    assert status == ExitCode.ANSWERED
    assert result["opened"] is True and Path(result["path"]).is_file()
    assert "Done</h1>" in page


def test_show_wait_returns_the_acknowledgement(run, tmp_path):
    (tmp_path / "report.md").write_text("# Done")
    status, result, _, _ = run(
        "show", "report.md", "--wait", message={"kind": "acknowledge", "data": {}}
    )
    assert (status, result) == (ExitCode.ANSWERED, {"acknowledged": True})


def _git(repo, *args):
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    identity += ["-c", "commit.gpgsign=false"]
    command = ["git", *identity, *args]
    subprocess.run(command, cwd=repo, check=True, capture_output=True)  # noqa: S603 - fixed test arguments


def test_review_diffs_the_repository_and_shows_notes(run, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    for name in ("a.txt", "b.txt"):
        (repo / name).write_text("one\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "x")
    for name in ("a.txt", "b.txt"):
        (repo / name).write_text("two\n")
    notes = [{"path": "a.txt", "side": "new", "line": 1, "text": "Because of X."}]
    (tmp_path / "notes.json").write_text(json.dumps(notes))
    _git(repo, "commit", "-qam", "y")
    status, result, page, _ = run(
        "review", "a.txt", "--repo", "repo", "--range", "HEAD~1..HEAD",
        "--notes", "notes.json", "--agent", "Release script",
        message={"kind": "approve", "data": {}},
    )  # fmt: skip
    assert status == ExitCode.ANSWERED
    assert result["outcome"] == "approved"
    assert "Release script" in page
    assert "Because of X." in page and "b.txt" not in page


def test_review_outside_a_repository_exits_with_2(run):
    status, _, _, err = run("review")
    assert status == ExitCode.FAILED
    assert err.startswith("text-wall-breaker: ")


def test_an_unusable_opener_exits_with_2(monkeypatch, capsys):
    monkeypatch.setattr(config, "current", config.current)
    assert main(["ask", "--question", "q", "--opener", "/nonexistent/browser"]) == ExitCode.FAILED
    assert "--opener" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("window", "outcome", "expected"),
    [
        ("DELIVERY_SECONDS", "not_delivered", ExitCode.NOT_DELIVERED),
        ("ABANDON_SECONDS", "abandoned", ExitCode.NOT_ANSWERED),
    ],
)
def test_a_page_nobody_answers_ends_the_call(run, monkeypatch, window, outcome, expected):
    """A script must tell a page that never opened (worth a retry) from one the user closed."""
    monkeypatch.setattr(listener, window, 0.1)
    seen = {"kind": "probe", "data": {}} if outcome == "abandoned" else None
    status, result, _, _ = run("ask", "--question", "q", message=seen)
    assert result[outcome] is True
    assert status == expected


def test_ctrl_c_exits_with_130_and_leaves_no_page_behind(tmp_path):
    """In a process of its own, since the signal would otherwise reach the test runner."""
    script = tmp_path / "browser.py"
    script.write_text(_BROWSER)
    opener = shlex.join([sys.executable, str(script), str(tmp_path / "page.html"), '"SIGINT"'])
    code = "import sys; from text_wall_breaker.cli import main; sys.exit(main())"
    pages = tmp_path / "tmp"
    pages.mkdir()
    done = subprocess.run(  # noqa: S603 - fixed test arguments
        [sys.executable, "-c", code, "ask", "--question", "q", "--opener", opener],
        env={**os.environ, "TMPDIR": str(pages), "XDG_STATE_HOME": str(tmp_path / "state")},
        capture_output=True,
        check=False,
        timeout=20,
    )
    assert (done.returncode, done.stdout) == (ExitCode.INTERRUPTED, b"")
    assert list(pages.iterdir()) == []


def test_a_closed_pipe_is_a_failure_not_a_refusal():
    """`ask --schema | head -0`: Python would exit with 1, which means the user declined."""
    reader, writer = os.pipe()
    os.close(reader)
    code = "import sys; from text_wall_breaker.cli import main; sys.exit(main())"
    try:
        done = subprocess.run(  # noqa: S603 - fixed test arguments
            [sys.executable, "-c", code, "ask", "--schema"],
            stdout=writer,
            stderr=subprocess.PIPE,
            check=False,
            timeout=20,
        )
    finally:
        os.close(writer)
    assert done.returncode == ExitCode.FAILED
    assert b"Traceback" not in done.stderr


def test_a_negative_context_is_refused(capsys):
    with pytest.raises(SystemExit) as exit_info:
        main(["review", "--context=-1"])
    assert exit_info.value.code == ExitCode.FAILED
    assert "--context" in capsys.readouterr().err

from __future__ import annotations

import logging
import stat

import pytest

from text_wall_breaker import log
from text_wall_breaker.ask import not_delivered

_TOKEN = "0123456789abcdef" * 2


@pytest.fixture(autouse=True)
def state_home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    yield tmp_path
    for handler in list(log.logger.handlers):
        handler.close()
        log.logger.removeHandler(handler)


def _flush() -> None:
    for handler in log.logger.handlers:
        handler.flush()


def test_the_session_token_never_reaches_the_file():
    path = log.configure()
    assert path is not None
    log.logger.info("opening http://127.0.0.1:1/?t=%s for generation 1", _TOKEN)
    log.logger.info("opener %s", ["xdg-open", f"http://127.0.0.1:1/asset?t={_TOKEN}&path=x"])
    _flush()
    text = path.read_text()
    assert _TOKEN not in text
    assert text.count("t=…") == 2


def test_the_token_never_reaches_the_file_in_a_traceback_or_encoded():
    path = log.configure()
    assert path is not None
    try:
        raise RuntimeError(f"cannot open http://127.0.0.1:1/?t={_TOKEN}")
    except RuntimeError:
        log.logger.exception("opening failed")
    log.logger.info("asset path=%s", f"x%26t%3D{_TOKEN}")
    _flush()
    assert _TOKEN not in path.read_text()


def test_the_secret_of_a_share_never_reaches_the_file():
    path = log.configure()
    assert path is not None
    secret = "0123456789abcdef" * 2
    log.logger.info("refused GET http://192.168.1.5:18650/s/%s", secret)
    _flush()
    assert secret not in path.read_text() and "/s/…" in path.read_text()


def test_a_bad_format_does_not_raise_at_the_call_site(capsys):
    log.configure()
    log.logger.info("two %s %s", "only one")
    assert "Logging error" in capsys.readouterr().err


def test_the_file_and_its_directory_are_private():
    path = log.configure()
    assert path is not None
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_an_existing_loose_directory_is_tightened(state_home):
    directory = state_home / "text-wall-breaker"
    directory.mkdir(mode=0o775)
    directory.chmod(0o775)
    log.configure()
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700


def test_a_large_log_is_rotated_when_the_server_starts():
    path = log.log_path()
    path.parent.mkdir(parents=True)
    path.write_text("x" * 1_100_000)
    log.configure()
    assert path.with_name(path.name + ".1").stat().st_size == 1_100_000
    assert path.stat().st_size == 0


def test_reconfiguring_closes_the_previous_handler():
    log.configure()
    (first,) = log.logger.handlers
    log.configure()
    assert isinstance(first, logging.FileHandler)
    assert first.stream is None


def test_not_delivered_names_the_log_in_use():
    path = log.configure()
    assert str(path) in not_delivered()["reason"]


def test_not_delivered_says_when_logging_is_off():
    log.configure("off")
    reason = not_delivered()["reason"]
    assert "local/state" not in reason
    assert "--log-level" in reason


@pytest.mark.parametrize(
    ("result", "line"),
    [
        ({"outcome": "approved", "comments": []}, "review ended: outcome=approved comments=0"),
        (
            {"outcome": "submitted", "comments": [{}, {}]},
            "review ended: outcome=submitted comments=2",
        ),
        ({"stopped": True}, "review ended: outcome=stopped"),
        ({"answers": [{}, {"stopped": True}]}, "review ended: outcome=stopped"),
        ({"abandoned": True}, "review ended: outcome=abandoned"),
        ({"not_delivered": True}, "review ended: outcome=not_delivered"),
        ({"answers": []}, "review ended: outcome=answered"),
        ({"opened": True}, "review ended: outcome=opened"),
    ],
)
def test_a_call_outcome_is_logged_without_its_content(result, line):
    path = log.configure()
    assert path is not None
    log.log_outcome("review", result)
    _flush()
    assert line in path.read_text()

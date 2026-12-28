from __future__ import annotations

from ipaddress import IPv4Network

import pytest

from text_wall_breaker import address
from text_wall_breaker import session as session_module


@pytest.fixture(autouse=True)
def _own_state_folder(tmp_path_factory, monkeypatch):
    """Keep tests out of the user's log, theme and question history."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path_factory.mktemp("state")))


@pytest.fixture(autouse=True)
def _isolated_sessions():
    """Give every test its own shared-tab session and live registry, closed after.

    Both are process-wide: without this, one test's claimed or leaked session would make
    a later one fall back to a one-off tab, and live sessions would pile up between tests.
    """
    original, live = session_module._session, dict(session_module._live)
    session_module._session = None
    session_module._live.clear()
    yield
    if session_module._session is not None:
        session_module._session.close()
    session_module._session = original
    session_module._live.clear()
    session_module._live.update(live)


@pytest.fixture(autouse=True)
def _loopback_network(monkeypatch):
    """Keep every share on loopback: no test listens on the machine's real network."""
    loopback = address.Network(
        default_route=lambda: "127.0.0.1",
        private=(IPv4Network("127.0.0.0/8"),),
        interfaces=list,
    )
    monkeypatch.setattr(address, "current", loopback)

from __future__ import annotations

import pytest

from text_wall_breaker import address


@pytest.mark.parametrize(
    ("default", "offered"),
    [
        ("10.0.0.1", ["10.0.0.1"]),
        ("172.16.0.1", ["172.16.0.1"]),
        ("172.31.255.254", ["172.31.255.254"]),
        ("192.168.178.24", ["192.168.178.24"]),
        ("100.64.0.1", ["100.64.0.1"]),
        ("100.127.255.254", ["100.127.255.254"]),
        ("172.32.0.1", []),
        ("100.128.0.1", []),
        ("8.8.8.8", []),
        ("169.254.1.1", []),
        ("127.0.0.1", []),
        (None, []),
    ],
)
def test_only_a_private_default_route_address_is_offered(monkeypatch, default, offered):
    monkeypatch.setattr(address, "current", address.Network(default_route=lambda: default))
    assert address.offered_addresses() == offered

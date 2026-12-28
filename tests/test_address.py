from __future__ import annotations

import sys

import pytest

from text_wall_breaker import address

# Taken before any fixture replaces `address.current`.
MACHINE = address.current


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
    monkeypatch.setattr(
        address, "current", address.Network(default_route=lambda: default, interfaces=list)
    )
    assert [each.address for each in address.offered_addresses()] == offered


def _network(default: str | None, *interfaces: tuple[str, str]) -> address.Network:
    listed = [address.Interface(name=name, address=each) for name, each in interfaces]
    return address.Network(default_route=lambda: default, interfaces=lambda: listed)


def _offered() -> list[tuple[str, str | None, bool]]:
    return [
        (each.address, each.interface, each.preselected) for each in address.offered_addresses()
    ]


def test_the_default_route_address_comes_first_and_is_preselected_before_the_others(monkeypatch):
    network = _network(
        "192.168.178.24",
        ("tun0", "10.8.0.6"),
        ("wlp3s0", "192.168.178.24"),
        ("tailscale0", "100.64.0.7"),
    )
    monkeypatch.setattr(address, "current", network)
    assert _offered() == [
        ("192.168.178.24", "wlp3s0", True),
        ("10.8.0.6", "tun0", False),
        ("100.64.0.7", "tailscale0", False),
    ]


def test_listed_addresses_outside_the_private_ranges_are_not_offered(monkeypatch):
    network = _network(
        None,
        ("lo", "127.0.0.1"),
        ("eth0", "203.0.113.5"),
        ("eth1", "169.254.7.7"),
        ("eth2", "192.168.1.2"),
    )
    monkeypatch.setattr(address, "current", network)
    assert _offered() == [("192.168.1.2", "eth2", False)]


def test_a_default_route_on_another_address_preselects_nothing(monkeypatch):
    network = _network("203.0.113.5", ("eth0", "203.0.113.5"), ("tun0", "10.8.0.6"))
    monkeypatch.setattr(address, "current", network)
    assert _offered() == [("10.8.0.6", "tun0", False)]


def test_where_listing_fails_only_the_default_route_address_is_offered(monkeypatch):
    def fail() -> list[address.Interface]:
        raise OSError("no listing here")

    network = address.Network(default_route=lambda: "192.168.1.2", interfaces=fail)
    monkeypatch.setattr(address, "current", network)
    assert _offered() == [("192.168.1.2", None, True)]


def test_a_failing_listing_is_logged_once_not_on_every_poll(monkeypatch, caplog):
    def fail() -> list[address.Interface]:
        raise OSError("still no listing")

    network = address.Network(default_route=lambda: "192.168.1.2", interfaces=fail)
    monkeypatch.setattr(address, "current", network)
    for _ in range(3):
        _offered()
    assert caplog.text.count("still no listing") == 1


# A `struct sockaddr_in` for 192.168.1.2: the family, the port, the address, padding. Linux
# starts with a 16-bit family, macOS and the BSDs with a length byte and an 8-bit family.
@pytest.mark.parametrize(
    ("family", "bsd", "expected"),
    [
        ((2).to_bytes(2, sys.byteorder), False, "192.168.1.2"),
        (bytes([16, 2]), True, "192.168.1.2"),
        ((17).to_bytes(2, sys.byteorder), False, None),
        (bytes([20, 18]), True, None),
    ],
)
def test_only_an_ipv4_socket_address_is_read(family, bsd, expected):
    sockaddr = family + bytes([0, 0, 192, 168, 1, 2]) + bytes(8)
    assert address.ipv4_of(sockaddr, bsd=bsd) == expected


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="tried on Linux only")
def test_this_machine_lists_its_addresses_with_their_interface_names():
    """Reads the real interfaces; every machine has the loopback one."""
    assert address.Interface(name="lo", address="127.0.0.1") in MACHINE.interfaces()

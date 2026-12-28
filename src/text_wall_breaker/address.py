"""Which addresses of this machine a share may listen on."""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from dataclasses import dataclass

__all__ = ["Network", "current", "default_route_address", "offered_addresses"]

# Not `IPv4Address.is_private`, which also covers loopback, link-local and more, and leaves
# out 100.64.0.0/10, where some VPNs put their peers.
_PRIVATE = tuple(
    ipaddress.IPv4Network(network)
    for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10")
)


def default_route_address() -> str | None:
    """Return the IPv4 address of the interface with the default route, or None."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            # Connecting a UDP socket sends nothing: it only makes the system pick the
            # source address it would use. 192.0.2.1 is reserved for documentation.
            probe.connect(("192.0.2.1", 9))
        except OSError:
            return None
        return str(probe.getsockname()[0])


@dataclass(frozen=True, slots=True, kw_only=True)
class Network:
    default_route: Callable[[], str | None] = default_route_address
    private: tuple[ipaddress.IPv4Network, ...] = _PRIVATE


# Read at call time as `address.current`, never imported by name: tests replace it with a
# loopback network, so that no test listens on a real one.
current = Network()


def offered_addresses() -> list[str]:
    """Return the addresses a share can be started on, the preselected one first."""
    default = current.default_route()
    if default is None:
        return []
    address = ipaddress.IPv4Address(default)
    return [default] if any(address in network for network in current.private) else []

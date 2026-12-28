"""Which addresses of this machine a share may listen on."""

from __future__ import annotations

import ctypes
import ipaddress
import os
import socket
import sys
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache

from .log import logger

__all__ = [
    "Interface",
    "Network",
    "Offered",
    "current",
    "default_route_address",
    "ipv4_of",
    "list_interfaces",
    "offered_addresses",
]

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
class Interface:
    """One IPv4 address of this machine and the interface that has it, if known."""

    name: str | None
    address: str


class _IfAddrs(ctypes.Structure):
    """The leading fields of `struct ifaddrs`, the same on Linux, macOS and the BSDs."""


_IfAddrs._fields_ = [
    ("next", ctypes.POINTER(_IfAddrs)),
    ("name", ctypes.c_char_p),
    ("flags", ctypes.c_uint),
    ("address", ctypes.c_void_p),
]
# IFF_UP and IFF_RUNNING: without a link, such as a bridge with nothing on it, an interface
# is up but no guest can reach it.
_IFF_LIVE = 0x1 | 0x40


def ipv4_of(sockaddr: bytes, *, bsd: bool) -> str | None:
    """Return the address of a `struct sockaddr` that holds an IPv4 one, else None."""
    # macOS and the BSDs put a length byte before an 8-bit family; elsewhere it has 16 bits.
    family = sockaddr[1] if bsd else int.from_bytes(sockaddr[:2], sys.byteorder)
    return str(ipaddress.IPv4Address(sockaddr[4:8])) if family == socket.AF_INET else None


def list_interfaces() -> list[Interface]:
    """Return the IPv4 addresses of the interfaces that are up and have a link.

    Windows gives no interface names. Raises OSError where the system cannot be asked.
    """
    if sys.platform == "win32":
        # There the machine's own name resolves to the addresses of all its interfaces.
        found = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
        return [Interface(name=None, address=str(entry[4][0])) for entry in found]
    libc = ctypes.CDLL(None, use_errno=True)
    try:
        getifaddrs, freeifaddrs = libc.getifaddrs, libc.freeifaddrs
    except AttributeError as exc:
        raise OSError("the C library has no getifaddrs") from exc
    getifaddrs.argtypes = [ctypes.POINTER(ctypes.POINTER(_IfAddrs))]
    freeifaddrs.argtypes = [ctypes.POINTER(_IfAddrs)]
    freeifaddrs.restype = None
    head = ctypes.POINTER(_IfAddrs)()
    if getifaddrs(ctypes.byref(head)) != 0:
        number = ctypes.get_errno()
        raise OSError(number, os.strerror(number))
    bsd = sys.platform == "darwin" or "bsd" in sys.platform
    listed: list[Interface] = []
    try:
        node = head
        while node:
            entry = node.contents
            if entry.flags & _IFF_LIVE == _IFF_LIVE and entry.address:
                # 8 bytes end with the IPv4 address; no `struct sockaddr` is shorter.
                address = ipv4_of(ctypes.string_at(entry.address, 8), bsd=bsd)
                if address is not None:
                    listed.append(Interface(name=os.fsdecode(entry.name), address=address))
            node = entry.next
    finally:
        freeifaddrs(head)
    return listed


@dataclass(frozen=True, slots=True, kw_only=True)
class Offered:
    address: str
    interface: str | None
    preselected: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class Network:
    default_route: Callable[[], str | None] = default_route_address
    private: tuple[ipaddress.IPv4Network, ...] = _PRIVATE
    interfaces: Callable[[], list[Interface]] = list_interfaces


# Read at call time as `address.current`, never imported by name: tests replace it with a
# loopback network, so that no test listens on a real one.
current = Network()


@cache
def _warn_unlisted(reason: str) -> None:
    """Log once per reason: an open share asks for the addresses every second."""
    logger.warning("cannot list this machine's addresses: %s", reason)


def offered_addresses() -> list[Offered]:
    """Return the addresses a share can be started on, the preselected one first."""
    default = current.default_route()
    try:
        listed = current.interfaces()
    except OSError as exc:
        _warn_unlisted(str(exc))
        listed = []
    names = {each.address: each.name for each in listed}
    if default is not None:
        names = {default: names.get(default), **names}
    return [
        Offered(address=each, interface=name, preselected=each == default)
        for each, name in names.items()
        if any(ipaddress.IPv4Address(each) in network for network in current.private)
    ]

# Any: the operator page's requests and their replies are JSON dicts.
"""Sharing one ask with a guest on the local network (ADR 0011).

`Share` belongs to one ask and takes the operator page's requests; `_ShareListener` serves
the guest, with a secret and routes of its own.
"""

from __future__ import annotations

import errno
import json
import os
import secrets
import socket
import socketserver
import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any, Protocol, cast
from urllib.parse import parse_qs, urlsplit

from .address import offered_addresses
from .advice import (
    Advice,
    ChatMessage,
    Choices,
    InvalidAdvice,
    advice_on,
    is_guest_key,
    page_version,
    read_chat_message,
)
from .listener import ASSET_HEADERS, BaseHandler, ThreadedServer, read_image
from .log import logger
from .markdown import plain_label, render_markdown, sharing_images

__all__ = ["AdviceReader", "GuestChat", "GuestPage", "PageBuilder", "Share"]


@dataclass(frozen=True, slots=True, kw_only=True)
class GuestPage:
    """What a share's page is built from."""

    # The question the operator was on, from 0.
    step: int
    # Tells the pages of different shares apart.
    number: int
    # What the operator had entered, unchecked, and the choices it was entered among.
    entries: object
    entered_among: tuple[Choices, ...]
    # How often the questions were replaced.
    version: int


type PageBuilder = Callable[[GuestPage], str]
# Reads the body a guest sent, or raises InvalidAdvice.
type AdviceReader = Callable[[bytes], Advice]


class GuestChat(Protocol):
    """What a live ask offers the guest of its share (see live_ask.LiveAsk)."""

    def hold(self, message: ChatMessage) -> tuple[int, dict[str, Any]]: ...
    def guest_view(self, guest: str) -> dict[str, Any]: ...


# How long the guest page's question whether the share is open is held: a share that closes
# meanwhile answers it at once, with why.
_STILL_OPEN_SECONDS = 2.0

# How long closing waits for those questions to be answered, so a guest that does not read
# cannot hold up the answer to the ask.
_NOTICE_SECONDS = 1.0

# How long after the operator's page said goodbye the share stays open: a reload says goodbye
# too, and the reloaded page asks for the share's state at once.
_GOODBYE_SECONDS = 5.0

# Windows reports a taken port with a code of its own.
_PORT_TAKEN = {errno.EADDRINUSE, getattr(errno, "WSAEADDRINUSE", errno.EADDRINUSE)}

_GUEST_HEADERS = (("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"))


class _ShareServer(ThreadedServer):
    # On Windows the option would let a second process take a port that is in use.
    allow_reuse_address = os.name != "nt"

    listener: _ShareListener

    def server_bind(self) -> None:
        # Not HTTPServer's: it also looks up the address's host name, which can stall
        # for seconds on a LAN.
        socketserver.TCPServer.server_bind(self)


class _ShareHandler(BaseHandler):
    server_version = "server"

    # What the base class answers by itself, such as 501 for a method with no do_*, comes
    # with a page and reason that tell the server apart.
    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:  # noqa: ARG002 - signature fixed by BaseHTTPRequestHandler
        self.close_connection = True
        self._respond(code, cors=False)

    @property
    def listener(self) -> _ShareListener:
        # cast: the handler class is only ever served by _ShareServer, typed as BaseServer.
        return cast("_ShareServer", self.server).listener

    def _route(self) -> str | None:
        """Return the path below the share's link ("" for the link itself).

        None after answering a request that is not for this share.
        """
        listener = self.listener
        if self._foreign_host(listener.address):
            return None
        parts = urlsplit(self.path).path.split("/", 3)
        if (
            len(parts) < 3
            or parts[1] != "s"
            or not secrets.compare_digest(parts[2].encode(), listener.secret.encode())
        ):
            self.close_connection = True
            self._respond(403, cors=False)
            return None
        self._trust()
        route = parts[3] if len(parts) == 4 else ""
        # A request can arrive in pieces, the last one after the share closed. Not "open":
        # its answer is why the share closed, which a guest must still hear.
        if listener.closed and route != "open":
            self.close_connection = True
            self._respond_json(409, {"error": "this share has closed"})
            return None
        return route

    def do_GET(self) -> None:
        route = self._route()
        if route is None:
            return
        if route == "open":
            seen = parse_qs(urlsplit(self.path).query).get("v", [""])[0]
            # Bounded: int() raises on thousands of digits.
            self._tell_whether_open(int(seen) if seen.isdecimal() and len(seen) < 20 else None)
            return
        if route == "chat":
            guest = parse_qs(urlsplit(self.path).query).get("guest", [""])[0]
            self._respond_json(*self.listener.share.read_chat(self.listener, guest))
            return
        if route:
            self._serve_image(route)
            return
        self._respond(
            200,
            self.listener.page,
            content_type="text/html; charset=utf-8",
            cors=False,
            headers=_GUEST_HEADERS,
        )

    def _tell_whether_open(self, version: int | None) -> None:
        """Answer 204 if the share stays open, else "settled" or "closed" as it closes.

        "changed" says that the page is no longer the one of `version`.
        """
        with self.listener.watching(version) as last_notice:
            notice = last_notice()
            if notice is None:
                self._respond(204, cors=False)
            else:
                self._respond(200, notice.encode(), content_type="text/plain", cors=False)

    def _serve_image(self, route: str) -> None:
        # Looked up, never parsed: the request names no path.
        path = self.listener.images.path(route)
        status, body, content_type = read_image(path) if path else (404, b"", "")
        self._respond(
            status,
            body,
            content_type=content_type or "application/json",
            cors=False,
            headers=(("Cache-Control", "no-store"), *ASSET_HEADERS),
        )

    def do_POST(self) -> None:
        route = self._route()
        if route is None or (body := self._read_body()) is None:
            return
        if route == "chat":
            self._respond_json(*self.listener.share.take_message(self.listener, body))
            return
        if route != "advice":
            self._respond(404, cors=False)
            return
        status, reply = self.listener.share.take_advice(self.listener, body)
        try:
            self._respond_json(status, reply)
        finally:
            # After the reply: the guest must hear that the advice arrived.
            if status == 200:
                self.listener.close(keep=self.request)

    def _respond_json(self, status: int, reply: dict[str, Any]) -> None:
        self._respond(status, json.dumps(reply).encode("utf-8"), cors=False, headers=_GUEST_HEADERS)


class _Images:
    """The local images one share hands out, each under a number."""

    def __init__(self, secret: str) -> None:
        self._secret = secret
        self._lock = threading.Lock()
        # Path -> route below the link; and back.
        self._routes: dict[str, str] = {}
        self._paths: dict[str, str] = {}

    def url(self, path: str) -> str:
        # Numbered, so that the URL tells nothing of the path.
        with self._lock:
            route = self._routes.setdefault(path, f"asset/{len(self._routes)}")
            self._paths[route] = path
        return f"/s/{self._secret}/{route}"

    def path(self, route: str) -> str | None:
        return self._paths.get(route)


class _ShareListener:
    """Serve one share on the first free port of `ports`, until `close`."""

    def __init__(
        self,
        address: str,
        ports: tuple[int, int],
        *,
        secret: str,
        page: bytes,
        version: int,
        images: _Images,
        share: Share,
    ) -> None:
        self.address = address
        self.page = page
        self.version = version
        self.images = images
        self.share = share
        # The agent's chat messages as this share's page shows them, by their Markdown.
        self.rendered: dict[str, str] = {}
        self.secret = secret
        # Set as soon as the share is over, which is before the port is free.
        self.closed = False
        self._changed = threading.Condition()
        self._notice: str | None = None
        self._watchers = 0
        self._httpd = self._bind(address, ports)
        self._httpd.listener = self
        self._thread = threading.Thread(target=self._httpd.serve_forever, args=(0.05,), daemon=True)
        self._thread.start()

    @staticmethod
    def _bind(address: str, ports: tuple[int, int]) -> _ShareServer:
        low, high = ports
        for port in range(low, high):
            try:
                return _ShareServer((address, port), _ShareHandler)
            except OSError as exc:
                if exc.errno not in _PORT_TAKEN:
                    raise
        return _ShareServer((address, high), _ShareHandler)

    @property
    def port(self) -> int:
        return int(self._httpd.server_address[1])

    @property
    def link(self) -> str:
        return f"http://{self.address}:{self.port}/s/{self.secret}"

    def update(self, page: bytes, version: int) -> None:
        """Serve `page` from now on, and tell the waiting guests."""
        with self._changed:
            self.page, self.version = page, version
            self._changed.notify_all()

    @contextmanager
    def watching(self, version: int | None) -> Generator[Callable[[], str | None]]:
        """Count a guest who waits for news.

        The call it yields blocks until the share closes and returns why, or until the page
        is no longer of `version` and returns "changed". It returns None while neither
        happens.
        """

        def changed() -> bool:
            return version is not None and version != self.version

        def last_notice() -> str | None:
            with self._changed:
                self._changed.wait_for(
                    lambda: self._notice is not None or changed(), _STILL_OPEN_SECONDS
                )
                return self._notice or ("changed" if changed() else None)

        with self._changed:
            self._watchers += 1
        try:
            yield last_notice
        finally:
            with self._changed:
                self._watchers -= 1
                self._changed.notify_all()

    def close(self, *, settled: bool = False, keep: socket.socket | None = None) -> None:
        """Tell the waiting guests why, then free the port and end every connection.

        `keep` is one that still has a reply to deliver.
        """
        self.closed = True
        with self._changed:
            self._notice = "settled" if settled else "closed"
            self._changed.notify_all()
        self._httpd.shutdown()
        with self._changed:
            self._changed.wait_for(lambda: not self._watchers, _NOTICE_SECONDS)
        self._httpd.shut_down_connections(keep=keep)
        self._httpd.server_close()
        self._thread.join()


class Share:
    """The share of one ask: at most one open at a time, none once the ask has ended."""

    def __init__(
        self,
        build_page: PageBuilder,
        *,
        ports: tuple[int, int],
        read_advice: AdviceReader,
        advice: list[Advice],
        choices: Callable[[], tuple[Choices, ...]],
    ) -> None:
        """`advice` is the ask's: what a guest sends is appended to it.

        `choices` returns those of each question as it is now.
        """
        self._build_page = build_page
        self._read_advice = read_advice
        self._advice = advice
        self._ports = ports
        self._lock = threading.Lock()
        self._listener: _ShareListener | None = None
        self._ended = False
        # How often the ask's questions were replaced.
        self._version = 0
        # The ask's chat, once a live session has started. Called without `_lock`: the
        # listener ends this share while it holds the live session's lock.
        self.chat: GuestChat | None = None
        self._choices = choices
        self._steps = len(choices())
        # What the open share's page was built from.
        self._shown: GuestPage | None = None
        self._images: _Images | None = None
        # Closes the share unless the operator's page is heard from again.
        self._farewell: threading.Timer | None = None
        # The page load that said goodbye last, by the id its requests carry.
        self._gone_page: object = None

    def handle(self, data: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """Take a request of the operator's page: "state", "start", "stop", "take" or "goodbye"."""
        action = data.get("action")
        with self._lock:
            if self._ended:
                return 409, {"error": "no call waits on this page"}
            page = data.get("page")
            if action == "goodbye":
                self._gone_page = page
            # Requests of a closing page can overtake its goodbye or be overtaken by it, so
            # nothing it sent counts as a sign that someone is still there.
            gone = action == "goodbye" or (page is not None and page == self._gone_page)
            if not gone:
                self._stay()
            error = None
            if action == "start":
                address = data.get("address")
                if address not in [each.address for each in offered_addresses()]:
                    # A network can drop while the dialog is open.
                    error = "That address is no longer available. Choose another."
                    return 200, self._state(error)
                error = self._start(str(address), data.get("step"), data.get("entries"))
            elif action == "stop":
                self._close()
            elif action == "take":
                if not self._take_over(data.get("advice"), data.get("question")):
                    return 400, {"error": "no such advice"}
            elif action not in ("state", "goodbye"):
                return 400, {"error": "unknown action"}
            if gone:
                self._leave()
            return 200, self._state(error)

    def follow(self, change: Callable[[], None]) -> None:
        """Make `change` to the ask's questions, and give the guest the new page."""
        # One step under the lock: advice is read against the questions of its version.
        with self._lock:
            change()
            self._version += 1
            if self._listener is None or self._shown is None or self._images is None:
                return
            self._shown = replace(self._shown, version=self._version)
            self._listener.update(self._render_page(self._shown, self._images), self._version)

    def _render_page(self, shown: GuestPage, images: _Images) -> bytes:
        with sharing_images(images.url):
            return self._build_page(shown).encode("utf-8")

    def end(self, *, settled: bool) -> None:
        """Close the share for good: the ask is over.

        `settled` says that the operator sent or stopped it.
        """
        with self._lock:
            self._ended = True
            self._stay()
            self._close(settled=settled)

    def read_chat(self, listener: _ShareListener, guest: str) -> tuple[int, dict[str, Any]]:
        """Return the chat for the guest of `listener`, the agent's Markdown rendered."""
        if listener is not self._listener:
            return 409, {"error": "this share has closed"}
        if not is_guest_key(guest):
            return 400, {"error": "no guest"}
        if self.chat is None:
            return 200, {"live": False, "chat": []}
        view = self.chat.guest_view(guest)
        for entry in view["chat"]:
            if entry["from"] == "agent":
                # Not the Markdown itself: it may name local paths.
                entry["html"] = self._render(listener, entry.pop("text"))
        return 200, view

    @staticmethod
    def _render(listener: _ShareListener, text: str) -> str:
        if (html := listener.rendered.get(text)) is None:
            with sharing_images(listener.images.url):
                html = listener.rendered[text] = render_markdown(text)
        return html

    def take_message(self, listener: _ShareListener, body: bytes) -> tuple[int, dict[str, Any]]:
        """Hold a chat message from the guest of `listener` for the operator."""
        if listener is not self._listener:
            return 409, {"error": "this share has closed"}
        if self.chat is None:
            return 409, {"error": "There is no chat to write in."}
        try:
            message = read_chat_message(body, self._steps)
        except InvalidAdvice as exc:
            return 400, {"error": str(exc)}
        return self.chat.hold(message)

    def take_advice(self, listener: _ShareListener, body: bytes) -> tuple[int, dict[str, Any]]:
        """Accept the first advice of `listener`, which is no longer the share's then.

        The caller closes a listener whose advice was accepted.
        """
        with self._lock:
            if listener is not self._listener:
                return 409, {"error": "this share has closed"}
            version = self._version
        # Read outside the lock: many large bodies would keep the operator's requests waiting.
        if page_version(body) != version:
            return 412, {"error": "The question changed."}
        advice, refusal = None, ""
        try:
            advice = self._read_advice(body)
        except InvalidAdvice as exc:
            refusal = str(exc)
        with self._lock:
            # Again: the share can have closed, also by another guest's advice, and what
            # was read against questions replaced since then counts for nothing.
            if listener is not self._listener:
                return 409, {"error": "this share has closed"}
            if version != self._version:
                return 412, {"error": "The question changed."}
            if advice is None:
                return 400, {"error": refusal}
            self._advice.append(advice)
            listener.closed = True
            self._listener = None
        logger.info("advice arrived, share on %s:%s closed", listener.address, listener.port)
        return 200, {"ok": True}

    def _take_over(self, index: object, question: object) -> bool:
        """Note that the operator took advice `index` over on `question`."""
        if type(index) is not int or not 0 <= index < len(self._advice):
            return False
        advice = self._advice[index]
        if type(question) is not int or not 0 <= question < len(advice.answers):
            return False
        self._advice[index] = replace(advice, taken=advice.taken | {question})
        return True

    def _leave(self) -> None:
        """Close the share soon: the operator's page is closing or reloading."""
        if self._listener is None or self._farewell is not None:
            return

        def close() -> None:
            with self._lock:
                # A request may have come in while this waited for the lock.
                if self._farewell is farewell:
                    self._farewell = None
                    self._close()

        farewell = threading.Timer(_GOODBYE_SECONDS, close)
        farewell.daemon = True
        farewell.start()
        self._farewell = farewell

    def _stay(self) -> None:
        if self._farewell is not None:
            self._farewell.cancel()
            self._farewell = None

    def _start(self, address: str, step: object, entries: object) -> str | None:
        """Open the share unless one is open; return what to tell the operator if it fails."""
        if self._listener is not None:
            return None
        secret = secrets.token_hex(16)
        images = _Images(secret)
        shown = GuestPage(
            step=step if isinstance(step, int) else 0,
            number=secrets.randbits(31),
            entries=entries,
            entered_among=self._choices(),
            version=self._version,
        )
        page = self._render_page(shown, images)
        self._shown, self._images = shown, images
        try:
            self._listener = _ShareListener(
                address,
                self._ports,
                secret=secret,
                page=page,
                version=self._version,
                images=images,
                share=self,
            )
        except OSError as exc:
            logger.warning("cannot share on %s: %s", address, exc)
            return self._port_error(exc)
        logger.info("share opened on %s:%s", address, self._listener.port)
        return None

    def _port_error(self, exc: OSError) -> str:
        if exc.errno not in _PORT_TAKEN:
            return f"The share could not be opened: {exc.strerror or exc}."
        low, high = self._ports
        taken = (
            f"Port {low} is not free" if low == high else f"No port from {low} to {high} is free"
        )
        return f"{taken}. Start the server with --share-port to use others."

    def _close(self, *, settled: bool = False) -> None:
        if self._listener is None:
            return
        self._listener.close(settled=settled)
        logger.info("share on %s:%s closed", self._listener.address, self._listener.port)
        self._listener = None

    def _advice_now(self) -> list[dict[str, Any]]:
        now = self._choices()
        shown = [advice_on(each, now) for each in self._advice]
        for each in shown:
            each["gone"] = [[plain_label(label) for label in labels] for labels in each["gone"]]
        return shown

    def _state(self, error: str | None) -> dict[str, Any]:
        addresses = offered_addresses()
        return {
            "link": self._listener.link if self._listener is not None else None,
            "addresses": [
                {
                    "address": each.address,
                    **({"interface": each.interface} if each.interface else {}),
                }
                for each in addresses
            ],
            "preselected": next((each.address for each in addresses if each.preselected), None),
            "advice": self._advice_now(),
            **({"error": error} if error else {}),
        }

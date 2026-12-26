"""The way from a browser to the live server, which a test can cut or spoil."""

import json
import re
import socket
import socketserver
import threading
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any

WAIT_SECONDS = 15


@dataclass
class Trap:
    """What happens to one request."""

    method: str
    path: str
    held: bool = False
    # Answers in place of the server; without it and unless passed on, the connection drops.
    answer: bytes | None = None
    passed_on: bool = False
    # Runs when the server has answered, before the browser could know it.
    then: Callable[[], None] | None = None
    body: Any = None
    caught: threading.Event = field(default_factory=threading.Event)
    released: threading.Event = field(default_factory=threading.Event)
    finished: threading.Event = field(default_factory=threading.Event)

    def wait_caught(self) -> None:
        assert self.caught.wait(WAIT_SECONDS), f"no request {self.method} {self.path}"

    def release(self) -> None:
        self.released.set()
        assert self.finished.wait(WAIT_SECONDS), "the held request got no answer"


class Connection:
    """Also stands for being offline.

    WebKit's own offline emulation fails every navigation, even one a service worker answers.
    """

    def __init__(self, server_port: int) -> None:
        self.server_port = server_port
        self.port = 0
        self._traps: list[Trap] = []
        self._answers: Callable[[str], bytes | None] = lambda _path: None
        self.restore()

    @property
    def url(self) -> str:
        return f"http://localhost:{self.port}"

    def lose_request(self, method: str, path: str) -> Trap:
        """The next such request never reaches the server."""
        return self._set(Trap(method, path))

    def lose_answer(self, method: str, path: str, then: Callable[[], None] | None = None) -> Trap:
        return self._set(Trap(method, path, passed_on=True, then=then))

    def answer(self, method: str, path: str, answer: bytes) -> Trap:
        return self._set(Trap(method, path, answer=answer))

    def hold(self, method: str, path: str) -> Trap:
        """Reaches the server only when released, also when the browser no longer waits."""
        return self._set(Trap(method, path, held=True, passed_on=True))

    def answer_by(self, answers: Callable[[str], bytes | None]) -> None:
        """Answers these paths in place of the server; None where the server answers."""
        self._answers = answers

    def _set(self, trap: Trap) -> Trap:
        self._traps.append(trap)
        return trap

    def _trap_for(self, method: str, path: str) -> Trap | None:
        for trap in self._traps:
            if trap.method == method and path.startswith(trap.path):
                self._traps.remove(trap)
                return trap
        return None

    def restore(self) -> None:
        connection = self
        self._open: list[socket.socket] = []

        class Relay(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                connection._open.append(self.request)
                head = _read_head(self.request)
                if not head:
                    return
                method, path = head.decode("latin-1").split(" ", 2)[:2]
                if trap := connection._trap_for(method, path):
                    connection._spring(trap, self.request, head)
                elif answer := connection._answers(path.split("?")[0]):
                    self.request.sendall(answer)
                else:
                    self._pass_on(head)

            def _pass_on(self, head: bytes) -> None:
                with connection._to_server() as server:
                    server.sendall(head)
                    back = threading.Thread(target=pump, args=(server, self.request), daemon=True)
                    back.start()
                    pump(self.request, server)
                    back.join()

        class Listener(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True
            block_on_close = False

        self._listener = Listener(("127.0.0.1", self.port), Relay)
        self.port = self._listener.server_address[1]
        threading.Thread(target=self._listener.serve_forever, args=(0.02,), daemon=True).start()

    def _to_server(self) -> socket.socket:
        server = socket.create_connection(("127.0.0.1", self.server_port))
        self._open.append(server)
        return server

    def _spring(self, trap: Trap, browser: socket.socket, head: bytes) -> None:
        request = _read_body(browser, head)
        # Not that of a form with a file.
        with suppress(ValueError):
            trap.body = json.loads(request.split(b"\r\n\r\n", 1)[1] or b"null")
        trap.caught.set()
        answer = trap.answer
        if trap.held:
            trap.released.wait(WAIT_SECONDS)
        if trap.passed_on:
            # Not one of the sockets that `cut` closes: this request is on its way already.
            with socket.create_connection(("127.0.0.1", self.server_port)) as server:
                server.sendall(request)
                answer = b"".join(iter(lambda: server.recv(65536), b""))
        if trap.then:
            trap.then()
        if answer and (trap.held or trap.answer):
            try:
                browser.sendall(answer)
            except OSError:
                pass
        trap.finished.set()

    def cut(self) -> None:
        self._listener.shutdown()
        self._listener.server_close()
        for end in self._open:
            _shut(end, socket.SHUT_RDWR)


def http_answer(status: str, content_type: str, body: bytes) -> bytes:
    head = (
        f"HTTP/1.1 {status}\r\nContent-Type: {content_type}\r\nContent-Length: {len(body)}\r\n"
        "Cache-Control: no-cache\r\nConnection: close\r\n\r\n"
    )
    return head.encode() + body


def _read_head(source: socket.socket) -> bytes:
    data = b""
    try:
        while b"\r\n\r\n" not in data and (more := source.recv(65536)):
            data += more
    except OSError:
        return b""
    return data if b"\r\n\r\n" in data else b""


def _read_body(source: socket.socket, data: bytes) -> bytes:
    head, body = data.split(b"\r\n\r\n", 1)
    length = re.search(rb"(?i)\r\ncontent-length: *(\d+)", head)
    while length and len(body) < int(length[1]) and (more := source.recv(65536)):
        body += more
    return head + b"\r\n\r\n" + body


def pump(source: socket.socket, target: socket.socket) -> None:
    try:
        while data := source.recv(65536):
            target.sendall(data)
    except OSError:
        pass
    _shut(target, socket.SHUT_WR)


def _shut(end: socket.socket, how: int) -> None:
    try:
        end.shutdown(how)
    except OSError:
        pass

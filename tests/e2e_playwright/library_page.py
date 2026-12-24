import re
import socket
import socketserver
import threading

from django.conf import settings
from django.test import Client
from playwright.sync_api import BrowserContext, Locator, Page, expect

OFFLINE = "No connection. Saved books open as usual."


class Connection:
    """The way to the live server, which a test can cut.

    WebKit's own offline emulation fails every navigation, even one a service worker answers.
    """

    def __init__(self, server_port: int) -> None:
        self.server_port = server_port
        self.port = 0
        self.restore()

    @property
    def url(self) -> str:
        return f"http://localhost:{self.port}"

    def restore(self) -> None:
        connection = self
        self._open: list[socket.socket] = []

        class Relay(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                with socket.create_connection(("127.0.0.1", connection.server_port)) as server:
                    connection._open += [server, self.request]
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

    def cut(self) -> None:
        self._listener.shutdown()
        self._listener.server_close()
        for end in self._open:
            _shut(end, socket.SHUT_RDWR)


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


class LibraryPage:
    def __init__(self, page: Page, server_url: str) -> None:
        self.page = page
        self.server_url = server_url

    def open(self) -> "LibraryPage":
        self.page.goto(f"{self.server_url}/library")
        expect(self.page.get_by_role("heading", name="Library")).to_be_visible()
        return self

    def rows(self) -> Locator:
        return self.page.get_by_role("list", name="Books").get_by_role("listitem")

    def row(self, title: str) -> Locator:
        return self.rows().filter(has_text=title)

    def titles(self) -> Locator:
        return self.rows().locator(".title")

    def book_link(self, title: str) -> Locator:
        return self.row(title).get_by_role("link", name=re.compile(f"^{re.escape(title)}"))

    def save(self, title: str) -> None:
        """Opens the book, returns and waits for the end of its download."""
        self.book_link(title).click()
        expect(self.page.locator("#words-container span.word").first).to_be_visible()
        self.open()
        expect(self.row(title)).to_contain_text("· Saved")

    def wait_for_service_worker(self) -> None:
        # `ready` alone would wait forever for a worker that failed to install.
        ready = """Promise.race([
            navigator.serviceWorker.ready.then(() => true),
            new Promise((resolve) => setTimeout(resolve, 10000, false)),
        ])"""
        assert self.page.evaluate(ready), "the service worker is not installed"

    def reload_without(self, connection: Connection) -> None:
        connection.cut()
        self.page.reload()
        expect(self.page.get_by_text(OFFLINE)).to_be_visible()


def sign_in(context: BrowserContext, server_url: str, user) -> None:
    client = Client()
    client.force_login(user)
    name = settings.SESSION_COOKIE_NAME
    context.add_cookies([{"name": name, "value": client.cookies[name].value, "url": server_url}])

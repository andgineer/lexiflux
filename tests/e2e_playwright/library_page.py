import re

from django.conf import settings
from django.test import Client
from playwright.sync_api import BrowserContext, Locator, Page, expect

from tests.e2e_playwright.connection import Connection

OFFLINE = "No connection. Saved books open as usual."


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

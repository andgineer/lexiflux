"""One reader's device: what is on its screen, what it has stored and what the server has."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.contrib.sessions.backends.cache import SessionStore
from django.db import OperationalError
from playwright.sync_api import BrowserContext, Page, TimeoutError, expect

from lexiflux.models import Book, DevicePlace, ReadingLoc
from tests.e2e_playwright.connection import Connection
from tests.e2e_playwright.library_page import LibraryPage, sign_in
from tests.e2e_playwright.pages import ReaderPage

# Longer than the pauses between the attempts to send that a test lets pass.
WAIT_MS = 25_000


@dataclass(frozen=True)
class Spot:
    page: int
    word: int


SHOWN = """
  const area = document.getElementById('book-page-scroller').getBoundingClientRect();
  const topOf = (element) => element.getBoundingClientRect().top;
  const top = [...document.querySelectorAll('#words-container .word')]
    .find((item) => topOf(item) >= area.top - 1 && topOf(item) < area.bottom);
  const label = document.getElementById('page-number')?.innerText ?? '';
  const shown = {
    page: Number(/^Page (\\d+) of/.exec(label)?.[1] ?? 0),
    word: top ? Number(top.id.slice('word-'.length)) : -1,
  };
"""

# From IndexedDB: localStorage is only its copy.
STORED = """
  const stored = async (code) => {
    const db = await new Promise((resolve, reject) => {
      const asked = indexedDB.open('lexiflux-places');
      asked.onupgradeneeded = () => asked.transaction.abort();
      asked.onsuccess = () => resolve(asked.result);
      asked.onerror = () => resolve(null);
    });
    if (!db) return null;
    const all = await new Promise((resolve) => {
      const asked = db.transaction('places').objectStore('places').getAll();
      asked.onsuccess = () => resolve(asked.result);
    });
    db.close();
    return all.find((record) => record.bookCode === code) ?? null;
  };
"""

# Resolves once the text has come to rest and its place is stored.
AT_REST = f"""async ([code, wait]) => {{
  {STORED}
  const frame = () => new Promise(requestAnimationFrame);
  const scroller = document.getElementById('book-page-scroller');
  const until = performance.now() + wait;
  let still = 0;
  let since = 0;
  let last = null;
  let record = null;
  let screen = null;
  while (performance.now() < until) {{
    await frame();
    still = scroller.scrollTop === last ? still + 1 : 0;
    if (!still) since = performance.now();
    last = scroller.scrollTop;
    // On a busy computer the browser pauses in the middle of a scroll.
    if (still < 5 || performance.now() - since < 200) continue;
    {SHOWN}
    screen = shown;
    record = await stored(code);
    if (record?.page === shown.page && record.word === shown.word) return record;
  }}
  throw new Error(`on the screen ${{JSON.stringify(screen)}}, stored ${{JSON.stringify(record)}}`);
}}"""


class Device:
    def __init__(self, context: BrowserContext, connection: Connection, user, book: Book) -> None:
        self.context = context
        self.connection = connection
        self.user = user
        self.book = book
        self.errors: list[str] = []
        context.on("weberror", lambda error: self.errors.append(str(error.error)))
        self.page: Page = context.pages[-1] if context.pages else context.new_page()

    @property
    def reader(self) -> ReaderPage:
        return ReaderPage(self.page, self.connection.url)

    def sign_in(self) -> None:
        sign_in(self.context, self.connection.url, self.user)

    def end_session(self) -> None:
        """The server forgets the login; the browser does not know it."""
        cookies = self.context.cookies(self.connection.url)
        [key] = [c["value"] for c in cookies if c["name"] == settings.SESSION_COOKIE_NAME]
        SessionStore(key).delete()

    def open(self, page: int | None = None) -> "Device":
        self.reader.open(self.book.code, page)
        return self

    def close_page(self) -> None:
        browser = self.context.browser
        if browser and browser.browser_type.name == "webkit":
            # About one in 200 pages that Playwright closes in WebKit, of any site, is not told.
            self.page.evaluate("() => void dispatchEvent(new PageTransitionEvent('pagehide'))")
        self.page.close()

    def reopen(self) -> "Device":
        self.page.close()
        self.page = self.context.new_page()
        return self.open()

    def save(self) -> "Device":
        """Afterwards the book opens without a connection."""
        menu = self.reader.open_menu()
        expect(menu).to_contain_text("Text saved")
        menu.get_by_role("button", name="Close menu").click()
        LibraryPage(self.page, self.connection.url).wait_for_service_worker()
        return self

    def shown(self) -> Spot:
        return Spot(**self.page.evaluate(f"() => {{ {SHOWN} return shown; }}"))

    def record(self) -> dict[str, Any] | None:
        """What this device has stored."""
        return self.page.evaluate(f"(code) => {{ {STORED} return stored(code); }}", self.book.code)

    def at_rest(self) -> Spot:
        """The place on the screen, once it is the stored one."""
        record = self.page.evaluate(AT_REST, [self.book.code, 10_000])
        return Spot(record["page"], record["word"])

    def wheel(self, pixels: int) -> None:
        """Returns as soon as the text moves."""
        before = self.page.evaluate("document.getElementById('book-page-scroller').scrollTop")
        self.reader.scroller.hover()
        self.page.mouse.wheel(0, pixels)
        self.page.wait_for_function(
            "(before) => document.getElementById('book-page-scroller').scrollTop !== before",
            arg=before,
        )

    def scroll_to_end(self) -> Spot:
        left = """() => {
          const { scrollHeight, scrollTop, clientHeight } =
            document.getElementById('book-page-scroller');
          return scrollHeight - scrollTop - clientHeight;
        }"""

        def at_end() -> bool:
            if self.page.evaluate(left) < 1:
                return True
            # Again and again: a picture that comes meanwhile ends the scroll.
            self.page.mouse.wheel(0, 100_000)
            return False

        self.reader.scroller.hover()
        self.until(at_end, lambda: "not at the end")
        return self.at_rest()

    def scroll(self, pixels: int) -> Spot:
        self.wheel(pixels)
        return self.at_rest()

    def next(self) -> Spot:
        before = self.shown()
        self.page.get_by_role("button", name="Next page").click()
        self.until(lambda: self.shown() != before, lambda: f"still {before}")
        return self.at_rest()

    def go_to_page(self, number: int) -> Spot:
        self.reader.go_to_page(number)
        return self.at_rest()

    def back(self) -> None:
        self.reader.open_menu().get_by_role("button", name="Back").click()

    def expect_at(self, spot: Spot) -> None:
        """The word is in the top line: another layout may put other words before it there."""
        there = f"""([page, word]) => {{
              {SHOWN}
              const element = document.getElementById(`word-${{word}}`);
              const first = document.getElementById(`word-${{shown.word}}`);
              return shown.page === page && element && first
                && Math.abs(topOf(element) - topOf(first)) < 2;
            }}"""
        try:
            self.page.wait_for_function(there, arg=[spot.page, spot.word], timeout=10_000)
        except TimeoutError:
            state = f"on the screen {self.shown()}, stored {self.record()}"
            raise AssertionError(f"not {spot}: {state}") from None

    def until(self, check: Callable[[], bool], what: Callable[[], str]) -> None:
        for _ in range(WAIT_MS // 50):
            if check():
                return
            self.page.wait_for_timeout(50)
        raise AssertionError(what())

    def rows(self) -> list[DevicePlace]:
        """What the server has of every device."""
        while True:
            try:
                return list(DevicePlace.objects.filter(user=self.user, book=self.book))
            except OperationalError:
                # The server is writing: SQLite in memory does not let others wait.
                self.page.wait_for_timeout(10)

    def row(self) -> DevicePlace | None:
        """What the server has of this device."""
        record = self.record()
        assert record
        return next((r for r in self.rows() if str(r.device) == record["deviceId"]), None)

    def server_has(self, spot: Spot) -> bool:
        row = self.row()
        return row is not None and Spot(row.page, row.word) == spot

    def expect_sent(self, spot: Spot) -> None:
        self.until(lambda: self.server_has(spot), lambda: f"not {spot} but {self.server()}")

    def server(self) -> list[str]:
        return [f"{place} #{place.seq}" for place in self.rows()]

    def expect_kept(self, spot: Spot, devices: int = 1) -> None:
        """Opens the book anew: the same place on the screen, on the device and at the server."""
        self.reopen()
        self.expect_at(spot)
        self.expect_sent(spot)
        record, row = self.record(), self.row()
        assert record and row
        assert Spot(record["page"], record["word"]) == spot
        assert (record["seq"], record["moveId"]) == (row.seq, str(row.move))
        assert len(self.rows()) == devices, self.server()
        if devices == 1:
            location = ReadingLoc.objects.get(user=self.user, book=self.book)
            assert Spot(location.page_number, location.word) == spot
            expect(self.page.get_by_text(re.compile("You stopped"))).to_have_count(0)

    def check_errors(self) -> None:
        # WebKit reports so every request that a navigation cuts, though the app handles it.
        errors = [e for e in self.errors if "due to access control checks." not in e]
        assert not errors, f"JavaScript errors on the page: {errors}"

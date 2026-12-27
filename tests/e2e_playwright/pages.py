import re
from collections.abc import Callable

from django.db import OperationalError
from django.urls import reverse
from playwright.sync_api import Locator, Page, expect

WAIT_MS = 20_000
CHAT_BUTTON = re.compile("^Chat( about this word)?$")


class ReaderPage:
    def __init__(self, page: Page, server_url: str) -> None:
        self.page = page
        self.server_url = server_url
        self.scroller = page.locator("#book-page-scroller")
        self.popup = page.locator("span.translation-span")

    def open(self, book_code: str, page: int | None = None) -> "ReaderPage":
        at_page = "" if page is None else f"&book-page-number={page}"
        self.page.goto(f"{self.server_url}{reverse('reader')}?book-code={book_code}{at_page}")
        self.expect_text()
        return self

    def expect_text(self) -> None:
        expect(self.page.locator("#words-container span.word").first).to_be_visible()

    def word(self, text: str) -> Locator:
        return self.page.locator("#words-container span.word", has_text=text).first

    def click_word(self, text: str) -> None:
        self.word(text).click()

    def article_button(self, title: str = "Article") -> Locator:
        return self.page.get_by_role("button", name=title, exact=True)

    def open_article(self, word: str, title: str = "Article") -> None:
        """Taps the word; an article that is open already follows it without its button."""
        self.click_word(word)
        if self.article_button(title).get_attribute("aria-pressed") != "true":
            self.article_button(title).click()

    def chat_button(self) -> Locator:
        return self.page.get_by_role("button", name=CHAT_BUTTON)

    def panel(self, number: int = 1) -> Locator:
        return self.page.locator(f"#lexical-content-{number}")

    def inline_translation(self) -> Locator:
        return self.page.locator("span.translation-span .translation-text").first

    def expect_page(self, number: int) -> None:
        expect(self.page.locator("#page-number")).to_have_text(re.compile(rf"^Page {number} of "))

    def page_number(self) -> int:
        match = re.match(r"Page (\d+) of", self.page.locator("#page-number").inner_text())
        assert match
        return int(match[1])

    def open_menu(self) -> Locator:
        self.page.get_by_role("button", name="Book menu").click()
        menu = self.page.get_by_role("dialog")
        expect(menu).to_be_visible()
        return menu

    def go_to_page(self, number: int) -> None:
        menu = self.open_menu()
        menu.get_by_label("Go to page").fill(str(number))
        menu.get_by_role("button", name="Go", exact=True).click()
        self.expect_page(number)


def until(page: Page, check: Callable[[], object]) -> None:
    for _ in range(WAIT_MS // 50):
        try:
            if check():
                return
        except OperationalError:
            # The server is writing: SQLite in memory does not let others wait.
            pass
        page.wait_for_timeout(50)
    raise AssertionError("it did not happen")

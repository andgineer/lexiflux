"""The screens of the settings."""

import csv
import re
import threading
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.conf import settings
from django.db import connection as db
from django.test import Client
from django.utils import timezone
from llmbroker import NoLLMAvailableError
from playwright.sync_api import Browser, BrowserContext, Locator, Page, expect

from lexiflux.anki import accounts
from lexiflux.anki.csv_file import export_words_to_csv_file
from lexiflux.anki.store import SyncState
from lexiflux.language import key_store
from lexiflux.language.llm import ArticleEvent, article_error
from lexiflux.models import (
    AnkiWebConnection,
    Language,
    LanguagePreferences,
    LexicalArticle,
    TranslationHistory,
    WordsExport,
)
from lexiflux.views import settings_views, words_export
from lexiflux.views.settings_views import Wrong
from tests.conftest import USER_PASSWORD
from tests.e2e_playwright.connection import Connection, http_answer
from tests.e2e_playwright.library_page import LibraryPage
from tests.e2e_playwright.pages import ReaderPage, until

pytestmark = pytest.mark.django_db(transaction=True)

PHONE = {"width": 390, "height": 844}
COMPUTER = {"width": 1280, "height": 800}
WAIT_MS = 20_000
SECRET = "sk-playwright-secret-9f3c"
OFFLINE = "No connection. Settings can be changed only with one."

# Everything that the browser keeps of this site.
KEPT = """async () => {
  const kept = [location.href, JSON.stringify({...localStorage}), JSON.stringify({...sessionStorage}),
                JSON.stringify(history.state)];
  for (const { name } of await indexedDB.databases()) {
    const db = await new Promise((resolve) => {
      const asked = indexedDB.open(name);
      asked.onsuccess = () => resolve(asked.result);
    });
    for (const store of db.objectStoreNames)
      kept.push(JSON.stringify(await new Promise((resolve) => {
        const asked = db.transaction(store).objectStore(store).getAll();
        asked.onsuccess = () => resolve(asked.result);
      })));
    db.close();
  }
  for (const name of await caches.keys()) {
    const cache = await caches.open(name);
    for (const request of await cache.keys())
      kept.push(request.url, await (await cache.match(request)).text());
  }
  return kept.join("\\n");
}"""


@pytest.fixture
def context(any_browser: Browser) -> Iterator[BrowserContext]:
    context = any_browser.new_context(viewport=PHONE, timezone_id="Europe/Belgrade")
    yield context
    context.close()


@pytest.fixture
def page(context: BrowserContext) -> Page:
    return context.new_page()


@pytest.fixture
def server_url(connection: Connection) -> str:
    return connection.url


@pytest.fixture
def page_errors(page: Page) -> Iterator[list[str]]:
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    yield errors
    # WebKit reports so every request that a navigation cuts, though the app handles it.
    errors = [error for error in errors if not error.endswith("due to access control checks.")]
    assert not errors, f"JavaScript errors on the page: {errors}"


@pytest.fixture(autouse=True)
def jobs_end() -> Iterator[None]:
    yield
    for thread in threading.enumerate():
        if re.match("lexiflux-(connect|disconnect|take-copy|export)", thread.name):
            thread.join(WAIT_MS / 1000)


@pytest.fixture(autouse=True)
def reading_locks_nothing(transactional_db) -> None:
    """Else a look at the table from here may fail what the server writes at that moment."""
    with db.cursor() as cursor:
        cursor.execute("PRAGMA read_uncommitted = 1")


def goto(page: Page, server_url: str, path: str, title: str) -> Page:
    prefix = "" if path in ("/export", "/about") else "/settings"
    page.goto(f"{server_url}{prefix}{path}")
    expect(page.get_by_role("heading", name=title, level=1)).to_be_visible()
    return page


def sign_in_again(page: Page, user) -> None:
    page.get_by_label("Username").fill(user.username)
    page.locator("input[name=password]").fill(USER_PASSWORD)
    page.locator("button[type=submit], input[type=submit]").first.click()
    expect(page).not_to_have_url(re.compile("/accounts/login/"), timeout=WAIT_MS)


@pytest.fixture
def english(approved_user, language) -> LanguagePreferences:
    return LanguagePreferences.get_or_create_language_preferences(approved_user, language)


def articles(preferences: LanguagePreferences) -> list[str]:
    return [article.title for article in preferences.get_lexical_articles()]


class TestMenu:
    def test_every_screen_from_the_library_and_back(self, logged_in_page, server_url, english):
        page = logged_in_page
        library = LibraryPage(page, server_url).open()
        page.get_by_role("link", name="Settings").click()
        expect(page.get_by_role("heading", name="Settings", level=1)).to_be_focused()
        expect(page.get_by_role("link", name=re.compile("^English"))).to_contain_text(
            "Translated to English, 4 articles"
        )
        for link, title in (
            ("English", "English"),
            ("Another language", "Another language"),
            ("AI keys", "AI keys"),
            ("Anki", "Anki"),
        ):
            page.get_by_role("link", name=re.compile(f"^{link}")).first.click()
            expect(page.get_by_role("heading", name=title, level=1)).to_be_focused()
            page.get_by_role("button", name="Back").click()
            expect(page.get_by_role("heading", name="Settings", level=1)).to_be_visible()
        page.get_by_role("link", name="My language").click()
        expect(page.get_by_label("I speak")).to_be_visible()
        page.get_by_role("button", name="Close").click()
        page.get_by_role("button", name="Back").click()
        expect(library.page.get_by_role("heading", name="Library")).to_be_visible()

    @pytest.mark.parametrize("viewport", [PHONE, COMPUTER])
    def test_main_menu(self, logged_in_page, server_url, english, viewport):
        page = logged_in_page
        page.set_viewport_size(viewport)
        LibraryPage(page, server_url).open()
        menu = page.get_by_role("navigation", name="Main")
        expect(menu.get_by_role("link")).to_have_text(
            ["Library", "Export words", "Settings", "About"]
        )
        for link, path, title in (
            ("Export words", "/export", "Export words"),
            ("About", "/about", "About Lexiflux"),
        ):
            menu.get_by_role("link", name=link).click()
            expect(page).to_have_url(server_url + path)
            expect(page.get_by_role("heading", name=title, level=1)).to_be_visible()
            expect(page.get_by_role("navigation", name="Settings")).to_have_count(0)
            if viewport == PHONE:
                page.get_by_role("button", name="Back").click()
            else:
                menu.get_by_role("link", name="Library").click()

    def test_on_a_computer_it_stands_beside_the_screen(self, logged_in_page, server_url, english):
        page = logged_in_page
        page.set_viewport_size(COMPUTER)
        # The language whose settings are the reader's newest.
        goto(page, server_url, "", "Serbian")
        expect(page.get_by_role("navigation", name="Main")).to_have_css("flex-direction", "row")
        menu = page.get_by_role("navigation", name="Settings")
        expect(menu).to_have_css("flex-direction", "column")
        expect(menu.get_by_role("link", name="Serbian")).to_have_class(re.compile("chosen"))
        menu.get_by_role("link", name="English").click()
        expect(page.get_by_role("heading", name="English", level=1)).to_be_visible()
        menu.get_by_role("link", name="AI keys").click()
        expect(page.get_by_role("heading", name="AI keys", level=1)).to_be_visible()
        menu.get_by_role("link", name="Another language").click()
        page.get_by_label("Language of the books").select_option("French")
        page.get_by_role("button", name="Set up").click()
        expect(page.get_by_role("heading", name="French", level=1)).to_be_visible()
        expect(menu.get_by_role("link", name="French")).to_be_visible()

    def test_about(self, logged_in_page, server_url, db_init):
        page = goto(logged_in_page, server_url, "/about", "About Lexiflux")
        expect(page.get_by_text(re.compile(r"\d+\.\d+\.\d+"))).to_be_visible()
        expect(page.get_by_role("link", name=re.compile("guide", re.I))).to_be_visible()

    @pytest.mark.parametrize(
        ("old", "title"),
        [
            ("/language-preferences/?language=en", "English"),
            ("/ai-keys/", "AI keys"),
            ("/anki/", "Anki"),
            ("/words-export/", "Export words"),
            ("/settings/export", "Export words"),
            ("/settings/about", "About Lexiflux"),
        ],
    )
    def test_an_old_address(self, logged_in_page, server_url, english, old, title):
        logged_in_page.goto(server_url + old)
        expect(logged_in_page.get_by_role("heading", name=title, level=1)).to_be_visible()

    def test_from_the_book_menu(self, logged_in_page, server_url, book):
        reader = ReaderPage(logged_in_page, server_url).open(book.code)
        reader.open_menu().get_by_role("link", name="Settings for English books").click()
        expect(reader.page).to_have_url(re.compile("/settings/language/en$"))
        expect(reader.page.get_by_role("heading", name="English", level=1)).to_be_visible()
        reader.page.get_by_role("button", name="Back").click()
        reader.expect_text()


class TestLanguage:
    @pytest.fixture
    def screen(self, logged_in_page, server_url, english) -> Page:
        page = goto(logged_in_page, server_url, "/language/en", "English")
        expect(page.get_by_label("Translate to")).to_be_visible()
        return page

    def test_a_change_is_saved_at_once(self, screen: Page, english):
        screen.get_by_label("Translate to").select_option("Russian")
        expect(screen.get_by_role("radio", name="AI translation")).to_be_checked()
        screen.get_by_role("radio", name="Google").check()
        screen.get_by_role("switch", name="Make cards from words I tap").uncheck()
        screen.get_by_label("Deck").fill("My English")
        screen.get_by_label("Deck").blur()

        def is_saved() -> bool:
            english.refresh_from_db()
            return (
                english.user_language_id,
                english.inline_translation_parameters,
                english.anki_instant,
                english.anki_deck,
            ) == ("ru", {"dictionary": "Google"}, False, "My English")

        until(screen, is_saved)
        screen.reload()
        expect(screen.get_by_label("Translate to")).to_have_value("ru")
        expect(screen.get_by_role("radio", name="Google")).to_be_checked()
        expect(screen.get_by_role("switch", name="Make cards")).not_to_be_checked()
        expect(screen.get_by_label("Deck")).to_have_value("My English")

    def test_the_popup_by_an_ai_article_and_back(self, screen: Page, english):
        """The inline translation editor of the old page."""
        screen.get_by_role("radio", name="Something else").check()
        screen.get_by_role("link", name="Choose the article").click()
        expect(screen.get_by_role("heading", name="Popup", level=1)).to_be_visible()
        screen.get_by_label("What it shows").select_option("Translate")
        screen.get_by_role("radio", name=re.compile("Free")).check()
        screen.get_by_role("button", name="Save").click()
        expect(screen.get_by_role("radio", name="Something else")).to_be_checked()
        expect(screen.get_by_role("radio", name="Something else")).to_have_accessible_name(
            re.compile("Translate")
        )
        english.refresh_from_db()
        assert english.inline_translation_type == "Translate"
        assert english.inline_translation_parameters["model"] == "pool"

        screen.get_by_role("radio", name="Google").check()
        until(
            screen,
            lambda: english.refresh_from_db() or english.inline_translation_type == "Dictionary",
        )
        assert english.inline_translation_parameters == {"dictionary": "Google"}

    def order(self, page: Page) -> list[str]:
        handles = page.get_by_role("button", name=re.compile("^Move (?!up|down)"))
        return [
            (label or "").removeprefix("Move ")
            for label in handles.evaluate_all("all => all.map((one) => one.ariaLabel)")
        ]

    def expect_order(self, page: Page, english, expected: list[str]) -> None:
        until(page, lambda: self.order(page) == expected and articles(english) == expected)
        page.reload()
        expect(page.get_by_label("Translate to")).to_be_visible()
        assert self.order(page) == expected

    def test_the_order_by_dragging(self, screen: Page, english):
        first, second, third, *rest = articles(english)
        handles = [screen.get_by_role("button", name=f"Move {name}") for name in (first, third)]
        handles[0].scroll_into_view_if_needed()
        start, end = (handle.bounding_box() for handle in handles)
        assert start and end
        x = start["x"] + start["width"] / 2
        screen.mouse.move(x, start["y"] + 20)
        screen.mouse.down()
        screen.mouse.move(x, start["y"] + 40, steps=3)
        screen.mouse.move(x, end["y"] + 30, steps=5)
        screen.mouse.up()
        self.expect_order(screen, english, [second, third, first, *rest])

    def test_the_order_by_keys_and_by_buttons(self, screen: Page, english):
        first, second, *rest = articles(english)
        handle = screen.get_by_role("button", name=f"Move {first}")
        handle.press("ArrowDown")
        expect(handle).to_be_focused()
        expect(screen.get_by_text(f"{first} is now 2 of {len(rest) + 2}")).to_be_attached()
        self.expect_order(screen, english, [second, first, *rest])
        screen.get_by_role("button", name=f"Move {first}").click()
        screen.get_by_role("button", name="Move up").press("Enter")
        # At the top there is nowhere to move it with this button.
        expect(handle).to_be_focused()
        self.expect_order(screen, english, [first, second, *rest])

    def test_a_name_that_is_being_typed_stays(self, screen: Page, connection, english):
        held = connection.hold("PUT", "/api/settings/en")
        screen.get_by_role("switch", name="Make cards").uncheck()
        held.wait_caught()
        screen.get_by_label("Deck").fill("My new deck")
        with screen.expect_response(
            lambda response: (
                response.url.endswith("/api/settings/en") and response.request.method == "GET"
            )
        ):
            held.release()
        screen.wait_for_timeout(300)
        expect(screen.get_by_label("Deck")).to_have_value("My new deck")
        screen.get_by_label("Deck").blur()
        until(screen, lambda: english.refresh_from_db() or english.anki_deck == "My new deck")
        assert not english.anki_instant

    def test_changes_made_while_all_languages_change_are_saved(
        self, screen: Page, connection, english
    ):
        screen.get_by_role("button", name="Use these settings for all languages").click()
        held = connection.hold("POST", "/api/settings/en/everywhere")
        screen.get_by_role("button", name="Use for all languages").click()
        held.wait_caught()
        screen.get_by_role("switch", name="Make cards").uncheck()
        screen.get_by_label("Translate to").select_option("de")
        held.release()
        until(
            screen,
            lambda: (
                english.refresh_from_db()
                or (english.anki_instant, english.user_language_id) == (False, "de")
            ),
        )

    def test_changes_after_a_refused_one_are_saved(self, screen: Page, connection, english):
        held = connection.hold("PUT", "/api/settings/en")
        with patch(
            "lexiflux.views.settings_views._check_dictionary", side_effect=Wrong("Gone", "type")
        ):
            screen.get_by_role("radio", name="Google").check()
            held.wait_caught()
            screen.get_by_role("switch", name="Make cards").uncheck()
            screen.get_by_label("Translate to").select_option("de")
            held.release()
            until(
                screen,
                lambda: (
                    english.refresh_from_db()
                    or (english.anki_instant, english.user_language_id) == (False, "de")
                ),
            )
            expect(screen.get_by_text("Gone")).to_be_visible()
            expect(screen.get_by_role("radio", name="Google")).not_to_be_checked()

    def test_a_choice_that_was_put_right_has_no_error(self, screen: Page, connection, english):
        real = settings_views._check_dictionary

        def check(name, preferences) -> None:
            if name == "Google":
                raise Wrong("Google cannot translate this", "dictionary")
            real(name, preferences)

        held = connection.hold("PUT", "/api/settings/en")
        with patch("lexiflux.views.settings_views._check_dictionary", check):
            screen.get_by_role("radio", name="Google").check()
            held.wait_caught()
            screen.get_by_role("radio", name="Wiktionary").check()
            held.release()
            until(
                screen,
                lambda: (
                    english.refresh_from_db()
                    or english.inline_translation_parameters == {"dictionary": "Wiktionary"}
                ),
            )
        expect(screen.get_by_text("Saving…")).to_have_count(0)
        expect(screen.get_by_role("radio", name="Wiktionary")).to_be_checked()
        expect(screen.get_by_text("Google cannot translate this")).to_have_count(0)

    def test_after_a_refused_change_the_other_languages_stay(
        self, screen: Page, connection, english, approved_user
    ):
        french = LanguagePreferences.get_or_create_language_preferences(
            approved_user, Language.objects.get(pk="fr")
        )
        french.lexical_articles.all().delete()
        LexicalArticle.objects.create(
            language_preferences=french, type="Origin", title="Mine", parameters={"model": "pool"}
        )
        held = connection.hold("PUT", "/api/settings/en")
        with patch(
            "lexiflux.views.settings_views._check_dictionary",
            side_effect=Wrong("Gone", "dictionary"),
        ):
            screen.get_by_role("radio", name="Google").check()
            held.wait_caught()
            screen.get_by_role("button", name="Use these settings for all languages").click()
            screen.get_by_role("button", name="Use for all languages").click()
            held.release()
            expect(screen.get_by_text("The other languages were not changed")).to_be_visible()
        expect(screen.get_by_text("Gone")).to_be_visible()
        assert articles(french) == ["Mine"]
        # Pressed again with the settings that the screen shows now.
        expect(screen.get_by_role("radio", name="Google")).not_to_be_checked()
        screen.get_by_role("button", name="Use these settings for all languages").click()
        screen.get_by_role("button", name="Use for all languages").click()
        expect(screen.get_by_text("All languages have these settings now.")).to_be_visible()
        assert articles(french) == articles(english)

    def test_a_change_under_way_is_on_the_next_screen(self, screen: Page, connection, english):
        screen.get_by_label("Deck").fill("New deck")
        held = connection.hold("PUT", "/api/settings/en")
        screen.get_by_role("button", name="Back").click()
        held.wait_caught()
        screen.get_by_role("link", name=re.compile("^Anki")).click()
        expect(screen.get_by_role("heading", name="Anki", level=1)).to_be_visible()
        screen.wait_for_timeout(500)
        held.release()
        expect(screen.get_by_text("New deck")).to_be_visible()

        screen.get_by_role("link", name="English", exact=True).click()
        held = connection.hold("PUT", "/api/settings/en")
        screen.get_by_role("switch", name="Make cards").uncheck()
        held.wait_caught()
        screen.get_by_role("button", name="Back").click()
        screen.get_by_role("link", name="English", exact=True).click()
        screen.wait_for_timeout(500)
        held.release()
        expect(screen.get_by_role("switch", name="Make cards")).not_to_be_checked()
        until(screen, lambda: english.refresh_from_db() or not english.anki_instant)

    def test_an_article_under_way_is_on_the_next_screen(self, screen: Page, connection, english):
        screen.get_by_role("link", name=re.compile("^Edit")).first.click()
        screen.get_by_label("Button name in the reader").fill("Renamed")
        held = connection.hold("PUT", "/api/settings/en/articles/")
        screen.get_by_role("button", name="Save").click()
        held.wait_caught()
        screen.get_by_role("button", name="Back").click()
        screen.wait_for_timeout(500)
        held.release()
        expect(screen.get_by_role("button", name="Move Renamed")).to_be_visible()

    def test_for_all_languages(self, screen: Page, approved_user, english, server_url):
        spanish = LanguagePreferences.get_or_create_language_preferences(
            approved_user, Language.objects.get(google_code="es")
        )
        LanguagePreferences.objects.filter(pk=spanish.pk).update(anki_deck="Palabras")
        screen.get_by_label("Translate to").select_option("Russian")
        screen.get_by_role("button", name="Use these settings for all languages").click()
        expect(screen.get_by_role("button", name="Cancel")).to_be_focused()
        screen.get_by_role("button", name="Cancel").click()
        screen.get_by_role("button", name="Use these settings for all languages").click()
        screen.get_by_role("button", name="Use for all languages").click()
        expect(screen.get_by_text("All languages have these settings now.")).to_be_visible()

        spanish.refresh_from_db()
        assert spanish.user_language_id == "ru"
        assert spanish.anki_deck == "Palabras"
        assert articles(spanish) == articles(english)

    @pytest.mark.parametrize("size", [PHONE, COMPUTER], ids=["phone", "computer"])
    def test_delete(self, logged_in_page, server_url, approved_user, english, size):
        french = LanguagePreferences.get_or_create_language_preferences(
            approved_user, Language.objects.get(pk="fr")
        )
        page = logged_in_page
        page.set_viewport_size(PHONE)
        goto(page, server_url, "", "Settings")
        page.get_by_role("link", name=re.compile("^French")).click()
        expect(page.get_by_role("heading", name="French", level=1)).to_be_visible()
        page.set_viewport_size(size)
        page.get_by_label("Deck").fill("Not saved again after that")
        page.get_by_role("button", name="Delete French").click()
        expect(page.get_by_role("button", name="Keep")).to_be_focused()
        page.get_by_role("button", name="Keep").click()
        page.get_by_role("button", name="Delete French").click()
        expect(page.get_by_text("Words waiting for export stay.")).to_be_visible()
        page.get_by_role("button", name="Delete", exact=True).click()
        title = "Settings" if size == PHONE else re.compile("English|Serbian")
        expect(page.get_by_role("heading", name=title, level=1)).to_be_visible()
        expect(page.get_by_role("link", name=re.compile("^English"))).to_be_visible()
        expect(page.get_by_role("link", name=re.compile("^French"))).to_have_count(0)
        page.wait_for_timeout(500)
        assert not LanguagePreferences.objects.filter(pk=french.pk).exists()
        assert not LanguagePreferences.objects.filter(user=approved_user, language="fr").exists()

    def test_a_language_with_books_has_no_delete(self, screen: Page, book):
        screen.reload()
        expect(screen.get_by_text("English can be deleted when")).to_be_visible()
        expect(screen.get_by_role("button", name="Delete English")).to_have_count(0)

    def test_without_a_connection_and_back(self, screen: Page, english):
        screen.context.set_offline(True)
        expect(screen.get_by_text(OFFLINE)).to_be_visible()
        expect(screen.get_by_label("Translate to")).to_be_disabled()
        screen.context.set_offline(False)
        expect(screen.get_by_text(OFFLINE)).to_have_count(0)
        screen.get_by_label("Translate to").select_option("French")
        until(screen, lambda: english.refresh_from_db() or english.user_language_id == "fr")

    def test_a_lost_change_is_sent_again(self, screen: Page, connection, english):
        lost = connection.lose_request("PUT", "/api/settings/en")
        screen.get_by_label("Translate to").select_option("French")
        lost.wait_caught()
        until(screen, lambda: english.refresh_from_db() or english.user_language_id == "fr")


class TestArticle:
    @pytest.fixture
    def editor(self, logged_in_page, server_url, english) -> Page:
        page = goto(logged_in_page, server_url, "/language/en", "English")
        page.get_by_role("link", name="Add article").click()
        expect(page.get_by_label("Button name in the reader")).to_be_visible()
        return page

    def test_add_change_and_delete_a_website(self, editor: Page, english):
        editor.get_by_label("What it shows").select_option("Website")
        editor.get_by_label("Website", exact=True).select_option("glosbe")
        expect(editor.get_by_label("Button name")).to_have_value("glosbe 1")
        editor.get_by_label("Address").fill("https://example.com/{term}")
        expect(editor.get_by_label("Button name")).to_have_value("example")
        editor.get_by_role("switch", name="Open in a new window at once").uncheck()
        editor.get_by_role("button", name="Save").click()

        link = editor.get_by_role("link", name="Edit example")
        expect(link).to_be_visible()
        article = english.lexical_articles.get(title="example")
        assert article.type == "Site"
        assert article.parameters == {"url": "https://example.com/{term}", "window": False}

        link.click()
        editor.get_by_label("Button name").fill("My site")
        editor.get_by_role("button", name="Save").click()
        editor.get_by_role("link", name="Edit My site").click()
        editor.get_by_role("button", name="Delete").click()
        editor.get_by_role("button", name="Keep").click()
        editor.get_by_role("button", name="Delete").click()
        editor.get_by_role("button", name="Delete", exact=True).click()
        expect(editor.get_by_label("Translate to")).to_be_visible()
        expect(editor.get_by_role("link", name="Edit My site")).to_have_count(0)
        assert not english.lexical_articles.filter(title__in=["example", "My site"]).exists()

    def test_errors_stand_at_their_fields(self, editor: Page, english):
        taken = articles(english)[0]
        editor.get_by_label("Button name").fill(taken)
        editor.get_by_role("button", name="Save").click()
        expect(editor.get_by_label("Button name")).to_have_accessible_description(
            "An article with this title already exists"
        )
        editor.get_by_label("Button name").fill("Mine")
        editor.get_by_label("What it shows").select_option("My own prompt")
        editor.get_by_role("button", name="Save").click()
        prompt = editor.get_by_label("What to ask the AI")
        expect(prompt).to_have_accessible_description(re.compile("Enter what to ask the AI"))
        expect(prompt).to_be_focused()
        prompt.fill("Why {word}?")
        editor.get_by_role("button", name="Save").click()
        expect(editor.get_by_role("link", name="Edit Mine")).to_be_visible()
        assert english.lexical_articles.get(title="Mine").parameters["prompt"] == "Why {word}?"

    def test_changing_the_model_resets_the_knobs(self, editor: Page):
        effort, tier = editor.get_by_label("Reasoning"), editor.get_by_label("Processing")
        note = editor.get_by_text("Priority: about 2× the price, about 3× faster.")
        models = editor.get_by_role("radiogroup", name="Who writes it")

        def choose(key: str) -> None:
            models.locator(f"input[value='{key}']").check()

        expect(models.locator("input[value='gpt-mini']")).to_be_checked()
        expect(effort).to_have_value("low")
        expect(tier).to_have_value("priority")
        expect(note).to_be_visible()
        tier.select_option("standard")
        expect(note).to_have_count(0)
        choose("opus")
        expect(effort).to_have_value("low")
        expect(tier).to_have_count(0)
        choose("gpt-fast")
        expect(effort).to_have_value("low")
        expect(tier).to_have_value("priority")
        expect(note).to_be_visible()
        effort.select_option("high")
        choose("pool")
        expect(effort).to_have_count(0)
        expect(tier).to_have_count(0)
        choose("gpt-mini")
        expect(effort).to_have_value("low")
        expect(tier).to_have_value("priority")

    def test_a_dictionary_says_what_it_is_good_for(self, editor: Page):
        editor.get_by_label("What it shows").select_option("Dictionary")
        choices = editor.get_by_role("radiogroup", name="Dictionary")
        expect(choices).to_contain_text("Best for the inline popup")
        expect(choices).to_contain_text("Best as an article")
        expect(choices).to_contain_text("without its sentence")

    def test_a_lost_answer_adds_one(self, editor: Page, connection, english):
        editor.get_by_label("Button name").fill("Once")
        lost = connection.lose_answer("POST", "/api/settings/en/articles")
        editor.get_by_role("button", name="Save").dblclick()
        lost.wait_caught()
        expect(editor.get_by_role("link", name="Edit Once")).to_have_count(1, timeout=WAIT_MS)
        assert english.lexical_articles.filter(title__startswith="Once").count() == 1

    def test_what_was_typed_outlives_a_reload_and_an_expired_login(
        self, editor: Page, approved_user
    ):
        editor.get_by_label("Button name").fill("Kept")
        editor.reload()
        expect(editor.get_by_label("Button name")).to_have_value("Kept")
        editor.context.clear_cookies(name=settings.SESSION_COOKIE_NAME)
        editor.get_by_role("button", name="Save").click()
        sign_in_again(editor, approved_user)
        expect(editor.get_by_label("Button name")).to_have_value("Kept")

    def test_without_a_connection_nothing_typed_is_lost(self, editor: Page, english):
        editor.get_by_label("Button name").fill("Later")
        editor.context.set_offline(True)
        expect(editor.get_by_text(OFFLINE)).to_be_visible()
        expect(editor.get_by_role("button", name="Save")).to_be_disabled()
        editor.context.set_offline(False)
        editor.get_by_role("button", name="Save").click()
        expect(editor.get_by_role("link", name="Edit Later")).to_be_visible()


class TestKeys:
    @staticmethod
    def row(page: Page, name: str) -> Locator:
        return page.get_by_role("button", name=re.compile(f"^{name} "))

    @pytest.mark.usefixtures("single_user")
    def test_save_and_remove(self, logged_in_page, server_url, approved_user, server_keys):
        server_keys("GROQ_API_KEY", "gsk-server-key-never-shown")
        page = goto(logged_in_page, server_url, "/ai-keys", "AI keys")
        expect(page.get_by_text("uses the server’s key if the server has one")).to_be_visible()
        expect(page.get_by_text("Your own key pays for your AI articles.")).to_be_visible()
        expect(self.row(page, "Groq")).to_contain_text("Server’s key")
        self.row(page, "Groq").click()
        expect(page.locator("form a").first).to_have_attribute("target", "_blank")
        expect(self.row(page, "OpenAI")).to_contain_text("Not set")
        self.row(page, "OpenAI").click()
        expect(page.get_by_role("button", name="Save")).to_be_disabled()
        expect(page.get_by_role("button", name="Remove the key")).to_have_count(0)

        page.get_by_label("OpenAI key", exact=True).fill(SECRET)
        page.get_by_role("button", name="Save").click()
        expect(self.row(page, "OpenAI")).to_contain_text(f"Set, ends {SECRET[-4:]}")
        assert key_store.own_key(approved_user.id, "OPENAI_API_KEY") == SECRET
        page.reload()
        expect(self.row(page, "OpenAI")).to_contain_text(f"Set, ends {SECRET[-4:]}")
        self.row(page, "OpenAI").click()
        expect(page.get_by_label("OpenAI key", exact=True)).to_have_value("")
        assert SECRET not in page.content()
        assert "gsk-server-key-never-shown" not in page.content()

        page.get_by_role("button", name="Remove the key").click()
        expect(self.row(page, "OpenAI")).to_contain_text("Not set")
        assert key_store.own_key(approved_user.id, "OPENAI_API_KEY") is None

    def test_other_readers_of_the_server_hear_nothing_of_its_keys(
        self, logged_in_page, server_url, server_keys
    ):
        server_keys("GROQ_API_KEY", "gsk-server-key-never-shown")
        page = goto(logged_in_page, server_url, "/ai-keys", "AI keys")
        expect(self.row(page, "Groq")).to_contain_text("Not set")
        expect(page.locator("main")).not_to_contain_text("server")
        expect(page.locator("main")).not_to_contain_text("Brave")
        expect(page.locator("main")).not_to_contain_text("Web search")

    def test_a_short_key_shows_only_that_it_is_set(self, logged_in_page, server_url, server_keys):
        page = goto(logged_in_page, server_url, "/ai-keys", "AI keys")
        self.row(page, "OpenAI").click()
        page.get_by_label("OpenAI key", exact=True).fill("sk-12345")
        page.get_by_role("button", name="Save").click()
        expect(self.row(page, "OpenAI").locator(".state")).to_have_text("Set")

    def test_a_key_is_kept_nowhere_on_the_device(self, logged_in_page, server_url, server_keys):
        page = goto(logged_in_page, server_url, "/ai-keys", "AI keys")
        LibraryPage(page, server_url).wait_for_service_worker()
        self.row(page, "OpenAI").click()
        page.get_by_label("OpenAI key", exact=True).fill(SECRET)
        page.wait_for_timeout(500)
        assert SECRET not in page.evaluate(KEPT)
        page.get_by_role("button", name="Save").click()
        expect(self.row(page, "OpenAI")).to_contain_text("Set")
        assert SECRET not in page.evaluate(KEPT)
        page.get_by_role("button", name="Back").click()
        page.go_back()
        assert SECRET not in page.content()

    def test_an_expired_login_loses_the_key(
        self, logged_in_page, server_url, approved_user, server_keys
    ):
        page = goto(logged_in_page, server_url, "/ai-keys", "AI keys")
        self.row(page, "OpenAI").click()
        page.get_by_label("OpenAI key", exact=True).fill(SECRET)
        page.context.clear_cookies(name=settings.SESSION_COOKIE_NAME)
        page.get_by_role("button", name="Save").click()
        expect(page.get_by_label("Username")).to_be_visible()
        assert SECRET not in page.evaluate(KEPT)
        sign_in_again(page, approved_user)
        self.row(page, "OpenAI").click()
        expect(page.get_by_label("OpenAI key", exact=True)).to_have_value("")
        assert key_store.own_key(approved_user.id, "OPENAI_API_KEY") is None

    def test_a_refusal_that_is_not_json(self, logged_in_page, server_url, server_keys):
        page = goto(logged_in_page, server_url, "/ai-keys", "AI keys")
        page.context.clear_cookies(name=settings.CSRF_COOKIE_NAME)
        self.row(page, "OpenAI").click()
        page.get_by_label("OpenAI key", exact=True).fill(SECRET)
        page.get_by_role("button", name="Save").click()
        expect(page.get_by_role("alert")).to_have_text("The server refused it (error 403).")

    def test_a_lost_answer_is_waited_for(
        self, logged_in_page, server_url, approved_user, connection, server_keys
    ):
        page = goto(logged_in_page, server_url, "/ai-keys", "AI keys")
        self.row(page, "OpenAI").click()
        page.get_by_label("OpenAI key", exact=True).fill(SECRET)
        lost = connection.lose_answer("POST", "/api/ai-keys/")
        page.get_by_role("button", name="Save").click()
        lost.wait_caught()
        expect(self.row(page, "OpenAI")).to_contain_text("Set, ends", timeout=WAIT_MS)
        assert key_store.own_key(approved_user.id, "OPENAI_API_KEY") == SECRET

    def test_from_the_alert_of_an_article_without_a_key(
        self, logged_in_page, server_url, book, fake_stream, server_keys
    ):
        reader = ReaderPage(logged_in_page, server_url).open(book.code)
        fake_stream.scripts["page"] = [
            lambda req: ArticleEvent.error(
                article_error(NoLLMAvailableError("none", reason="no_keys"), req, had_text=False),
            ),
        ]
        reader.open_article("page")
        panel = reader.panel(1)
        expect(panel).to_contain_text("You have no free pool key of your own")
        panel.get_by_role("link", name="AI keys page").click()
        expect(reader.page).to_have_url(re.compile("/settings/ai-keys$"))
        expect(self.row(reader.page, "Groq")).to_be_visible()


class AnkiWeb:
    """Stands for the accounts module; closed, AnkiWeb does not answer."""

    def __init__(self) -> None:
        self.gate = threading.Event()
        self.gate.set()
        self.login: SimpleNamespace | None = None
        self.state = "open"
        self.error: str | None = None
        self.refusal: Exception | None = None
        self.warning: str | None = None
        self.calls: list[tuple[str, ...]] = []
        self.status = SyncState(
            enabled=True,
            last_result="ok",
            last_sync_at=datetime(2026, 12, 12, 8, 15, tzinfo=UTC),
            unsynced_changes=False,
            full_sync_required=False,
        )

    def log_in(self, username: str, source: str = AnkiWebConnection.OWN) -> None:
        self.login = SimpleNamespace(account=username, username=username, source=source)

    def _work(self, *call: str) -> None:
        self.calls.append(call)
        assert self.gate.wait(WAIT_MS / 1000)
        if self.refusal:
            raise self.refusal

    def connect(self, _user, username: str, password: str) -> str | None:
        self._work("connect", username, password)
        self.log_in(username)
        return self.warning

    def disconnect(self, _user) -> str | None:
        self._work("disconnect")
        self.login = None
        return self.warning

    def take_ankiweb_copy(self, _account: str) -> None:
        self._work("take-copy")
        self.status = replace(self.status, full_sync_required=False)

    def install(self, monkeypatch) -> None:
        for name in ("connect", "disconnect", "take_ankiweb_copy"):
            monkeypatch.setattr(accounts, name, getattr(self, name))
        monkeypatch.setattr(accounts, "login_of", lambda _user: self.login)
        monkeypatch.setattr(
            accounts, "needs_ankiweb_copy", lambda _account: self.status.full_sync_required
        )
        monkeypatch.setattr(
            accounts, "status_of", lambda _account: (self.state, self.status, self.error)
        )


@pytest.fixture
def ankiweb(monkeypatch) -> Iterator[AnkiWeb]:
    ankiweb = AnkiWeb()
    ankiweb.install(monkeypatch)
    yield ankiweb
    ankiweb.gate.set()


class TestAnki:
    @pytest.fixture
    def screen(self, logged_in_page, server_url, english, ankiweb) -> Callable[[], Page]:
        return lambda: goto(logged_in_page, server_url, "/anki", "Anki")

    @staticmethod
    def fill(page: Page) -> None:
        page.get_by_label("AnkiWeb e-mail").fill("reader@example.com")
        page.get_by_label("AnkiWeb password").fill(SECRET)

    def connect(self, page: Page) -> None:
        self.fill(page)
        page.get_by_role("button", name="Connect", exact=True).click()

    def test_connect_and_disconnect(self, screen, ankiweb):
        page = screen()
        expect(page.get_by_text("Not connected")).to_be_visible()
        self.connect(page)
        expect(page.get_by_text("Connected to AnkiWeb.")).to_be_visible()
        expect(page.get_by_text("reader@example.com")).to_be_visible()
        expect(page.get_by_label("AnkiWeb password")).to_have_count(0)
        ankiweb.warning = "Disconnected, but the last sync failed: down"
        with patch("lexiflux.views.anki_views.accounts.disconnect", lambda _u: self.leave(ankiweb)):
            page.get_by_role("button", name="Disconnect").click()
            expect(page.get_by_role("alert")).to_contain_text("the last sync failed: down")
        expect(page.get_by_text("Not connected")).to_be_visible()

    @staticmethod
    def leave(ankiweb: AnkiWeb) -> str:
        ankiweb.login = None
        return "down"

    def test_a_refused_login_keeps_the_form(self, screen, ankiweb):
        ankiweb.refusal = accounts.ConnectError("AnkiWeb rejected this e-mail or password.")
        page = screen()
        self.connect(page)
        expect(page.get_by_role("alert")).to_have_text("AnkiWeb rejected this e-mail or password.")
        expect(page.get_by_label("AnkiWeb e-mail")).to_have_value("reader@example.com")
        ankiweb.refusal = None
        page.get_by_role("button", name="Connect", exact=True).click()
        expect(page.get_by_text("Connected to AnkiWeb.")).to_be_visible()

    def test_a_slow_ankiweb_holds_up_nothing_and_ends_by_itself(
        self, screen, ankiweb, server_url, connection
    ):
        """The test server answers one request at a time: one that waited would hold all others."""
        ankiweb.gate.clear()
        page = screen()
        self.fill(page)
        page.get_by_role("button", name="Connect", exact=True).dblclick()
        expect(page.get_by_text("Connecting to AnkiWeb…")).to_be_visible()
        expect(page.get_by_role("button", name="Connect", exact=True)).to_be_disabled()
        page.get_by_role("button", name="Back").click()
        page.get_by_role("link", name=re.compile("^AI keys")).click()
        expect(page.get_by_role("button", name=re.compile("^Groq"))).to_be_visible()
        page.get_by_role("button", name="Back").click()
        page.get_by_role("link", name=re.compile("^Anki")).click()
        expect(page.get_by_text("Connecting to AnkiWeb…")).to_be_visible()
        connection.cut()
        page.wait_for_timeout(1_500)
        connection.restore()
        ankiweb.gate.set()
        expect(page.get_by_text("Connected to AnkiWeb.")).to_be_visible(timeout=WAIT_MS)
        expect(page.get_by_text("reader@example.com")).to_be_visible()
        assert [call[0] for call in ankiweb.calls] == ["connect"]

    def test_an_app_opened_anew_waits_for_the_end_too(self, screen, ankiweb):
        ankiweb.gate.clear()
        page = screen()
        self.connect(page)
        until(page, lambda: ankiweb.calls)
        page.reload()
        expect(page.get_by_text("Connecting to AnkiWeb…")).to_be_visible()
        ankiweb.gate.set()
        expect(page.get_by_text("Connected to AnkiWeb.")).to_be_visible(timeout=WAIT_MS)
        assert len(ankiweb.calls) == 1

    def test_the_password_is_kept_nowhere_on_the_device(self, screen, ankiweb, server_url):
        ankiweb.gate.clear()
        page = screen()
        LibraryPage(page, server_url).wait_for_service_worker()
        self.fill(page)
        page.wait_for_timeout(500)
        assert SECRET not in page.evaluate(KEPT)
        page.get_by_role("button", name="Connect", exact=True).click()
        until(page, lambda: ankiweb.calls)
        assert SECRET not in page.evaluate(KEPT)
        page.reload()
        expect(page.get_by_text("Connecting to AnkiWeb…")).to_be_visible()
        assert SECRET not in page.content()
        ankiweb.gate.set()
        expect(page.get_by_text("Connected to AnkiWeb.")).to_be_visible(timeout=WAIT_MS)
        assert SECRET not in page.evaluate(KEPT)

    def test_the_last_sync_in_the_readers_time(self, screen, ankiweb):
        ankiweb.log_in("reader@example.com")
        page = screen()
        expect(page.locator(".sync")).to_contain_text("09:15")
        expect(page.locator(".sync")).to_contain_text("nothing waiting")
        expect(page.get_by_text("changes from your other devices")).to_have_count(0)

    def test_changes_from_other_devices_are_not_called_waiting(self, screen, ankiweb):
        ankiweb.log_in("reader@example.com")
        ankiweb.status = replace(ankiweb.status, ankiweb_newer=True)
        page = screen()
        expect(page.locator(".sync")).to_contain_text("nothing waiting")
        expect(page.get_by_text("changes from your other devices")).to_be_visible()

    def test_the_servers_login(self, screen, ankiweb):
        ankiweb.log_in("owner@example.com", AnkiWebConnection.ENVIRONMENT)
        page = screen()
        expect(page.get_by_text("With the server’s AnkiWeb login")).to_be_visible()
        expect(page.get_by_role("button", name="Disconnect")).to_have_count(0)
        page.get_by_role("button", name="Use your own login").click()
        expect(page.get_by_text("Your own login replaces the server’s.")).to_be_visible()

    def test_a_collection_that_is_being_prepared_shows_when_it_is_ready(self, screen, ankiweb):
        ankiweb.log_in("reader@example.com")
        ankiweb.state = "preparing"
        page = screen()
        expect(page.locator(".sync")).to_have_text("Preparing your collection…")
        ankiweb.state = "open"
        expect(page.locator(".sync")).to_contain_text("Last sync", timeout=WAIT_MS)

    def test_take_ankiwebs_copy(self, screen, ankiweb):
        ankiweb.log_in("reader@example.com")
        ankiweb.status = replace(ankiweb.status, full_sync_required=True)
        page = screen()
        page.get_by_role("button", name="Take AnkiWeb’s copy").click()
        expect(page.get_by_text("Lexiflux has AnkiWeb’s copy")).to_be_visible()
        expect(page.get_by_role("button", name="Take AnkiWeb’s copy")).to_have_count(0)
        assert ankiweb.calls == [("take-copy",)]

    def test_a_copy_that_was_taken_elsewhere_is_not_taken_again(self, screen, ankiweb):
        ankiweb.log_in("reader@example.com")
        ankiweb.status = replace(ankiweb.status, full_sync_required=True)
        page = screen()
        expect(page.get_by_role("button", name="Take AnkiWeb’s copy")).to_be_visible()
        ankiweb.status = replace(ankiweb.status, full_sync_required=False)
        page.get_by_role("button", name="Take AnkiWeb’s copy").click()
        expect(page.get_by_role("alert")).to_contain_text("Nothing was taken")
        expect(page.get_by_role("button", name="Take AnkiWeb’s copy")).to_have_count(0)
        assert ankiweb.calls == []

    def test_an_old_connect_does_not_undo_a_newer_disconnect(
        self, screen, ankiweb, connection, approved_user
    ):
        page = screen()
        self.fill(page)
        ankiweb.gate.clear()
        page.get_by_role("button", name="Connect", exact=True).click()
        until(page, lambda: ankiweb.calls)
        expect(page.get_by_text("Connecting to AnkiWeb…")).to_be_visible()
        connection.cut()
        ankiweb.gate.set()
        until(page, lambda: ankiweb.login)
        self.finish()
        phone = Client()
        phone.force_login(approved_user)
        phone.post("/api/anki/disconnect", {"id": "phone"}, content_type="application/json")
        until(page, lambda: ankiweb.login is None)
        connection.restore()
        expect(page.get_by_text("from another device")).to_be_visible(timeout=WAIT_MS)
        expect(page.get_by_text("Not connected")).to_be_visible()
        expect(page.get_by_label("AnkiWeb password")).to_have_value("")
        assert [call[0] for call in ankiweb.calls] == ["connect", "disconnect"]

    @staticmethod
    def finish() -> None:
        for thread in threading.enumerate():
            if thread.name.startswith("lexiflux-"):
                thread.join(WAIT_MS / 1000)

    def test_two_quick_switches_are_both_saved(self, screen, english, approved_user, connection):
        french = LanguagePreferences.get_or_create_language_preferences(
            approved_user, Language.objects.get(pk="fr")
        )
        page = screen()
        held = connection.hold("PUT", "/api/settings/en")
        page.get_by_role("switch", name="English cards").uncheck()
        held.wait_caught()
        page.get_by_role("switch", name="French cards").uncheck()
        held.release()
        until(page, lambda: french.refresh_from_db() or not french.anki_instant)
        english.refresh_from_db()
        assert not english.anki_instant
        expect(page.get_by_role("switch", name="French cards")).not_to_be_checked()

    def test_cards_of_a_language(self, screen, english):
        page = screen()
        expect(page.get_by_text("Lexiflux - English")).to_be_visible()
        page.get_by_role("switch", name="English cards").uncheck()
        expect(page.get_by_text("Off", exact=True)).to_be_visible()
        until(page, lambda: english.refresh_from_db() or not english.anki_instant)


class TestExport:
    @pytest.fixture
    def words(self, approved_user, language, translation_history) -> TranslationHistory:
        LanguagePreferences.get_or_create_language_preferences(approved_user, language)
        return translation_history

    @pytest.fixture
    def screen(self, logged_in_page, server_url, words) -> Page:
        page = goto(logged_in_page, server_url, "/export", "Export words")
        expect(page.get_by_text("1 word to export")).to_be_visible()
        expect(page.get_by_role("button", name="Export words")).to_be_enabled()
        return page

    def test_an_empty_history(self, logged_in_page, server_url, english):
        page = goto(logged_in_page, server_url, "/export", "Export words")
        expect(
            page.get_by_text(
                "Your translation history is empty. Please translate some words before exporting."
            )
        ).to_be_visible()
        expect(page.get_by_role("button", name=re.compile("Export"))).to_have_count(0)

    def test_what_it_starts_with(self, screen: Page):
        expect(screen.get_by_label("Language").locator("option:checked")).to_have_text("English")
        expect(screen.get_by_role("radio", name="Anki on this computer")).to_be_checked()
        expect(screen.get_by_label("Deck")).to_have_value("Lexiflux - English")
        targets = screen.get_by_role("radiogroup", name="Send to").bounding_box()
        assert screen.get_by_label("Deck").bounding_box()["y"] >= targets["y"] + targets["height"]

    def test_it_starts_from_the_last_export(
        self, logged_in_page, server_url, approved_user, language, words
    ):
        WordsExport.objects.create(
            user=approved_user,
            language=language,
            export_datetime=datetime(2026, 11, 3, 10, 30, tzinfo=UTC),
            word_count=10,
            deck_name="Previous Deck",
            export_format="ankiFile",
        )
        page = goto(logged_in_page, server_url, "/export", "Export words")
        expect(page.get_by_label("Words since")).to_have_value("2026-11-03T11:30")
        expect(page.get_by_text("Starts from your last export.")).to_be_visible()
        expect(page.get_by_role("radio", name="Anki file")).to_be_checked()
        expect(page.get_by_label("Deck")).to_have_value("Previous Deck")

    def test_a_csv_file(self, screen: Page, words, tmp_path):
        screen.get_by_role("radio", name="CSV file").check()
        expect(screen.get_by_label("Deck")).to_have_count(0)
        with screen.expect_download() as download:
            screen.get_by_role("button", name="Export words").click()
        file = tmp_path / "words.csv"
        download.value.save_as(file)
        assert download.value.suggested_filename.endswith(".csv")
        rows = list(csv.reader(file.read_text("utf-8").splitlines()))
        assert rows[1][:2] == [words.term, words.translation]
        expect(screen.get_by_text("Exported 1 word to")).to_be_visible()
        expect(screen.get_by_text("No words are waiting for export.")).to_be_visible()
        assert WordsExport.objects.count() == 1

    def test_an_anki_file(self, screen: Page, tmp_path):
        screen.get_by_role("radio", name="Anki file").check()
        screen.get_by_label("Deck").fill("Mine")
        with screen.expect_download() as download:
            screen.get_by_role("button", name="Export words").click()
        file = tmp_path / "words.apkg"
        download.value.save_as(file)
        assert zipfile.is_zipfile(file)
        until(screen, lambda: WordsExport.objects.filter(deck_name="Mine").count() == 1)

    def test_to_anki_on_this_computer_however_long_it_takes(self, screen: Page, words, language):
        gate = threading.Event()
        calls = []

        def slow(chosen, exported, deck) -> int:
            calls.append((chosen, [word.term for word in exported], deck))
            assert gate.wait(WAIT_MS / 1000)
            return 0

        with patch("lexiflux.views.words_export.export_words_to_anki_connect", slow):
            screen.get_by_role("button", name="Export words").dblclick()
            expect(screen.get_by_role("button", name="Exporting…")).to_be_disabled()
            screen.get_by_role("button", name="Back").click()
            screen.get_by_role("link", name=re.compile("^Export words")).click()
            expect(screen.get_by_role("button", name="Exporting…")).to_be_disabled()
            gate.set()
            expect(
                screen.get_by_text(
                    "Successfully exported words to Anki. 1 word was skipped due to duplication."
                )
            ).to_be_visible(timeout=WAIT_MS)
        assert calls == [(language, [words.term], "Lexiflux - English")]
        expect(screen.get_by_text("No words are waiting for export.")).to_be_visible()

    def test_an_app_opened_anew_gets_the_file(self, screen: Page):
        gate = threading.Event()

        def slow(*args):
            assert gate.wait(WAIT_MS / 1000)
            return export_words_to_csv_file(*args)

        screen.get_by_role("radio", name="CSV file").check()
        with patch("lexiflux.views.words_export.export_words_to_csv_file", slow):
            screen.get_by_role("button", name="Export words").click()
            until(screen, lambda: words_export.JOBS._jobs)
            screen.reload()
            expect(screen.get_by_role("button", name="Exporting…")).to_be_disabled()
            with screen.expect_download(timeout=WAIT_MS):
                gate.set()
        expect(screen.get_by_text("Exported 1 word to")).to_be_visible()
        until(screen, lambda: not any(words_export.JOBS._jobs.values()))
        screen.reload()
        expect(screen.get_by_text("No words are waiting for export.")).to_be_visible()
        expect(screen.get_by_text("Exported 1 word to")).to_have_count(0)

    def test_a_file_that_another_device_took(self, screen: Page, connection, approved_user):
        gate = threading.Event()

        def slow(*args):
            assert gate.wait(WAIT_MS / 1000)
            return export_words_to_csv_file(*args)

        phone = Client()
        phone.force_login(approved_user)
        screen.get_by_role("radio", name="CSV file").check()
        with patch("lexiflux.views.words_export.export_words_to_csv_file", slow):
            screen.get_by_role("button", name="Export words").click()
            until(screen, lambda: words_export.JOBS.last(approved_user.pk))
            expect(screen.get_by_role("button", name="Exporting…")).to_be_visible()
            connection.cut()
            gate.set()
            until(screen, lambda: WordsExport.objects.count() == 1)
            until(screen, lambda: words_export.JOBS.last(approved_user.pk).state == "done")
        taken = phone.get("/api/words-export").json()["work"]["id"]
        phone.delete(f"/api/export-words/{taken}")
        later = {"id": "later", "language": "en", "since": "2020-01-01T00:00", "method": "csvFile"}
        phone.post("/api/export-words/", later, content_type="application/json")
        connection.restore()
        expect(screen.get_by_text("their file was taken on another device")).to_be_visible(
            timeout=WAIT_MS
        )
        assert WordsExport.objects.count() == 2

    def test_words_that_are_not_counted_yet_are_told_of(self, screen: Page, connection):
        screen.get_by_role("radio", name="CSV file").check()
        held = connection.hold("GET", "/api/word-count/")
        screen.get_by_label("Words since").fill("2020-01-01T00:00")
        held.wait_caught()
        screen.get_by_role("button", name="Export words").click()
        expect(screen.get_by_text("Exported 1 word to")).to_be_visible(timeout=WAIT_MS)
        held.release()

    def test_a_failure_is_told_and_can_be_tried_again(self, screen: Page):
        name = "lexiflux.views.words_export.export_words_to_anki_connect"
        with patch(name, side_effect=ValueError("Failed to connect to AnkiConnect.")):
            screen.get_by_role("button", name="Export words").click()
            expect(screen.get_by_role("alert")).to_have_text("Failed to connect to AnkiConnect.")
        with patch(name, return_value=1):
            screen.get_by_role("button", name="Export words").click()
            expect(screen.get_by_text("Successfully exported words to Anki.")).to_be_visible()

    def test_a_lost_answer_is_one_export(self, screen: Page, connection):
        screen.get_by_role("radio", name="CSV file").check()
        lost = connection.lose_answer("POST", "/api/export-words/")
        with screen.expect_download(timeout=WAIT_MS):
            screen.get_by_role("button", name="Export words").click()
            lost.wait_caught()
        until(screen, lambda: WordsExport.objects.count() == 1)

    def test_the_count_follows_the_date(self, screen: Page):
        tomorrow = (timezone.now() + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
        screen.get_by_label("Words since").fill(tomorrow)
        expect(screen.get_by_text("No words to export")).to_be_visible()
        expect(screen.get_by_role("button", name="Export words")).to_be_disabled()
        screen.get_by_label("Words since").fill("2020-01-01T00:00")
        expect(screen.get_by_text("1 word to export")).to_be_visible()
        expect(screen.get_by_role("button", name="Export words")).to_be_enabled()

    def test_a_group_of_languages(self, logged_in_page, server_url, language_group, words):
        page = goto(logged_in_page, server_url, "/export", "Export words")
        choice = page.get_by_label("Language")
        expect(choice.locator("option:checked")).to_have_text("Test Group")
        choice.select_option("English")
        expect(page.get_by_text("1 word to export")).to_be_visible()
        expect(page.get_by_role("button", name="Export words")).to_be_enabled()

    def test_without_a_connection(self, screen: Page):
        screen.context.set_offline(True)
        expect(screen.get_by_role("button", name="Export words")).to_be_disabled()
        screen.context.set_offline(False)
        expect(screen.get_by_text("1 word to export")).to_be_visible()
        expect(screen.get_by_role("button", name="Export words")).to_be_enabled()


class TestReader:
    """The settings may change in another tab or on another device while a book is open."""

    @pytest.fixture
    def reader(self, logged_in_page, server_url, english, book) -> Iterator[ReaderPage]:
        english.lexical_articles.all().delete()
        for order, name in enumerate(["Origin", "Sentence"]):
            LexicalArticle.objects.create(
                language_preferences=english,
                type=name,
                title=name,
                parameters={"model": "pool"},
                order=order,
            )

        def by_type(request) -> Iterator[ArticleEvent]:
            yield ArticleEvent.delta(f"{request.article_type} by {request.model}")

        with patch("lexiflux.views.lexical_views.stream_article", side_effect=by_type):
            yield ReaderPage(logged_in_page, server_url).open(book.code)

    @staticmethod
    def article(reader: ReaderPage) -> Locator:
        return reader.page.locator(".lexical-content:visible")

    def test_after_a_reorder_a_button_shows_its_own_article(
        self, reader, server_url, english, connection
    ):
        other = goto(reader.page.context.new_page(), server_url, "/language/en", "English")
        other.get_by_role("button", name="Move Sentence").press("ArrowUp")
        until(other, lambda: articles(english) == ["Sentence", "Origin"])
        other.close()
        reader.open_article("page", "Origin")
        expect(self.article(reader)).to_have_text("Origin by pool")
        expect(reader.page.get_by_role("button", name="Sentence").first).to_be_visible()
        self.expect_saved(reader, connection, "Origin by pool")

    @staticmethod
    def tap_again(reader: ReaderPage, word: str) -> None:
        popups = reader.page.locator("span.translation-span")
        expect(popups).to_have_count(2)
        reader.click_word(word)
        expect(popups).to_have_count(1)
        reader.click_word(word)
        expect(popups).to_have_count(2)

    def expect_saved(self, reader: ReaderPage, connection: Connection, text: str) -> None:
        reader.click_word("Content")
        expect(self.article(reader)).to_have_text(text)
        reader.page.wait_for_timeout(500)
        connection.cut()
        self.tap_again(reader, "page")
        expect(self.article(reader)).to_have_text(text)
        reader.page.get_by_role("button", name="Sentence", exact=True).first.click()
        expect(self.article(reader)).to_contain_text("Needs a connection")

    def test_after_an_edit_the_old_text_is_not_shown(self, reader, english, connection):
        reader.open_article("page", "Origin")
        expect(self.article(reader)).to_have_text("Origin by pool")
        changed = english.lexical_articles.get(title="Origin")
        changed.parameters = {"model": "gpt-fast"}
        changed.save()
        reader.click_word("Content")
        expect(self.article(reader)).to_have_text("Origin by gpt-fast")
        reader.page.wait_for_timeout(500)
        connection.cut()
        # Answered by the old settings only.
        self.tap_again(reader, "page")
        expect(self.article(reader)).to_contain_text("Needs a connection")
        connection.restore()
        expect(self.article(reader)).to_have_text("Origin by gpt-fast", timeout=WAIT_MS)

    def test_a_deleted_article_leaves_the_reader(self, reader, english):
        english.lexical_articles.get(title="Origin").delete()
        reader.open_article("page", "Origin")
        expect(reader.article_button("Origin")).to_have_count(0)


CODE = "/static/lexiflux/app/assets/settings-"


class TestTheirCode:
    """It is not saved on the device."""

    @pytest.fixture
    def library(self, logged_in_page, server_url, english) -> LibraryPage:
        library = LibraryPage(logged_in_page, server_url).open()
        library.wait_for_service_worker()
        return library

    def test_opened_without_a_connection_a_screen_comes_with_it(
        self, library, server_url, connection
    ):
        page = library.page
        connection.cut()
        page.goto(f"{server_url}/settings/ai-keys")
        expect(page.get_by_text("This screen opens by itself once there is one.")).to_be_visible()
        connection.restore()
        expect(page.get_by_role("heading", name="AI keys", level=1)).to_be_visible(timeout=WAIT_MS)

    def test_the_library_is_open_meanwhile(self, library, server_url, connection):
        page = library.page
        connection.cut()
        page.goto(f"{server_url}/settings")
        page.get_by_role("link", name="To the library").click()
        expect(page.get_by_role("heading", name="Library")).to_be_visible()
        connection.restore()

    def test_after_an_update_of_the_app(self, library, connection):
        """The old file is gone from the server; the page of the new app asks for another one."""
        gone = [True]

        def answers(path: str) -> bytes | None:
            if path.startswith("/settings"):
                gone.clear()
            if gone and path.startswith(CODE):
                return http_answer("404 Not Found", "text/plain", b"gone")
            return None

        connection.answer_by(answers)
        library.page.get_by_role("link", name="Settings").click()
        expect(library.page.get_by_role("heading", name="Settings", level=1)).to_be_visible(
            timeout=WAIT_MS
        )
        assert not gone

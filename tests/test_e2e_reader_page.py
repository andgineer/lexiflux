from unittest.mock import patch, MagicMock

import pytest
from django.urls import reverse
import allure

from tests.conftest import USER_PASSWORD
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.common.by import By

from lexiflux.language.llm import ArticleEvent

from tests.page_models.reader_page import ReaderPage


@allure.epic("End-to-end (selenium)")
@allure.feature("Reader page")
@allure.story("Un-approved user cannot access reader page")
@pytest.mark.docker
@pytest.mark.selenium
@pytest.mark.django_db
def test_e2e_reader_page_upapproved_user_cannot_access(browser, user):
    browser.login(user, USER_PASSWORD, wait_view=None)
    WebDriverWait(browser, 3).until(
        EC.url_to_be(browser.host + reverse("login")),  # raise TimeoutException if not
        message="Expected to be redirected to login page again after login with unapproved user.",
    )
    assert "Your account is not approved yet." in browser.errors_text

    # just to be sure
    allure.attach(
        browser.get_screenshot_as_png(),
        name="after_unapproved_login_screenshot",
        attachment_type=allure.attachment_type.PNG,
    )


def mock_translate(term):
    return "Mocked translation of: " + term.word


def mock_generate_article(*args, **kwargs):
    return "Mocked article content"


@allure.epic("End-to-end (selenium)")
@allure.feature("Reader page")
@allure.story("Click to translate")
@pytest.mark.docker
@pytest.mark.selenium
@pytest.mark.django_db
@patch("lexiflux.views.lexical_views.get_translator")
@patch("lexiflux.views.lexical_views.generate_article")
def test_e2e_reader_page_click_to_translate(
    mock_generate, mock_get_translator, browser, approved_user, book
):
    mock_translator = MagicMock()
    mock_translator.translate.side_effect = mock_translate
    mock_get_translator.return_value = mock_translator

    mock_generate.side_effect = mock_generate_article

    with allure.step("Login and navigate to reader"):
        browser.login(approved_user, USER_PASSWORD)
        browser.goto(reverse("reader") + f"?book-code={book.code}")
        reader_page = ReaderPage(browser)

    with allure.step("Verify page content is loaded"):
        page_content = reader_page.get_page_content()
        allure.attach(
            page_content, name="Page Content", attachment_type=allure.attachment_type.TEXT
        )
        assert "Content of page 1" in page_content, (
            f"Expected content not found. Actual content: {page_content}"
        )

    with allure.step("Click on a word and verify translation"):
        reader_page.click_word("page")

        try:
            translation = reader_page.wait_for_translation()
            assert translation is not None, "Translation span did not appear"

            translation_text = reader_page.get_translation()
            assert translation_text != "", "Translation is empty"

            allure.attach(
                browser.get_screenshot_as_png(),
                name="translation_screenshot",
                attachment_type=allure.attachment_type.PNG,
            )
        except Exception as e:
            allure.attach(
                browser.get_screenshot_as_png(),
                name="translation_error_screenshot",
                attachment_type=allure.attachment_type.PNG,
            )
            raise e

    browser.take_screenshot("Final")


def fake_stream_article(requests):
    def stream(req):
        requests.append(req)
        yield ArticleEvent.delta(f"**{req.article_type}** on ")
        yield ArticleEvent.delta(f"{req.model}: {req.word}")

    return stream


@allure.epic("End-to-end (selenium)")
@allure.feature("Reader page")
@allure.story("Default sidebar articles stream into their panels")
@pytest.mark.docker
@pytest.mark.selenium
@pytest.mark.django_db
@patch("lexiflux.views.lexical_views.get_translator")
def test_e2e_reader_page_default_sidebar_articles(
    mock_get_translator, browser, approved_user, book
):
    mock_translator = MagicMock()
    mock_translator.translate.side_effect = mock_translate
    mock_get_translator.return_value = mock_translator
    requests = []

    with patch(
        "lexiflux.views.lexical_views.stream_article", side_effect=fake_stream_article(requests)
    ):
        browser.login(approved_user, USER_PASSWORD)
        browser.goto(reverse("reader") + f"?book-code={book.code}")
        reader_page = ReaderPage(browser)
        reader_page.wait_for_page_load()

        with allure.step("The sidebar has the default tabs"):
            assert reader_page.sidebar_tab_titles() == [
                "Book chat",
                "Article",
                "In depth",
                "Sentence",
                "glosbe",
            ]

        with allure.step("Article streams from the free pool"):
            reader_page.click_word("page")
            reader_page.open_sidebar()
            article = reader_page.wait_for_article(1, "pool: page")
            assert article.find_element(By.TAG_NAME, "b").text == "AI dictionary"

        with allure.step("In depth streams from Sol with its default knobs"):
            reader_page.switch_sidebar_tab(2)
            reader_page.wait_for_article(2, "gpt-mini: page")

        browser.take_screenshot("Sidebar articles")

    by_type = {req.article_type: req for req in requests}
    assert (by_type["AI dictionary"].model, by_type["AI dictionary"].effort) == ("pool", None)
    assert (by_type["In depth"].model, by_type["In depth"].effort, by_type["In depth"].tier) == (
        "gpt-mini",
        "low",
        "priority",
    )


@allure.epic("End-to-end (selenium)")
@allure.feature("Reader page")
@allure.story("The menu links to the AI keys page")
@pytest.mark.docker
@pytest.mark.selenium
@pytest.mark.django_db
def test_e2e_reader_page_menu_links_to_ai_keys(browser, approved_user, book):
    browser.login(approved_user, USER_PASSWORD)
    browser.goto(reverse("reader") + f"?book-code={book.code}")
    reader_page = ReaderPage(browser)
    reader_page.wait_for_page_load()

    titles = reader_page.menu_item_titles()

    assert "Dictionary & AI Insights Settings" in titles
    assert "AI Keys" in titles

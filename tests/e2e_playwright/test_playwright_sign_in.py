"""Django's own pages: signing in, signing up and errors."""

import re
from collections.abc import Iterator
from contextlib import suppress
from unittest.mock import patch
from urllib.parse import urlparse
from urllib.request import urlopen

import allure
import pytest
from django.contrib.auth import get_user_model
from playwright.sync_api import Browser, Page, expect

from tests.conftest import USER_PASSWORD

pytestmark = [
    allure.epic("User"),
    allure.feature("Signing in"),
    pytest.mark.django_db(transaction=True),
]

PHONE = {"width": 390, "height": 844}
COMPUTER = {"width": 1280, "height": 800}
EXPIRED = "The form has expired"
NOT_FOUND = "Page not found"
FAILED = "Something went wrong"
BROKEN = RuntimeError("Broken")


@pytest.fixture(params=[PHONE, COMPUTER], ids=["phone", "computer"])
def page(request, any_browser: Browser, server_url: str, db_init) -> Iterator[Page]:
    context = any_browser.new_context(viewport=request.param, base_url=server_url)
    page = context.new_page()
    hosts = set()
    page.on("request", lambda sent: hosts.add(urlparse(sent.url).netloc))
    yield page
    context.close()
    # The server takes requests in turn: after this one nothing holds the database.
    with suppress(OSError):
        urlopen(f"{server_url}/sw.js").read()
    assert hosts == {urlparse(server_url).netloc}


def expect_app_look(page: Page, heading: str) -> None:
    title = page.get_by_role("heading", name=heading, level=1)
    expect(title).to_be_visible()
    expect(page.locator("body")).to_have_css("background-color", "rgb(245, 247, 248)")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    for control in page.locator("input:not([type=hidden]), .button").all():
        box = control.bounding_box()
        assert box and box["height"] >= 44


def log_in(page: Page, username: str, password: str) -> None:
    page.get_by_label("Username").fill(username)
    page.get_by_label("Password").fill(password)
    page.get_by_role("button", name="Log in").click()


class TestLogin:
    def test_a_wrong_password_then_the_right_one(self, page, approved_user):
        page.goto("/library/my-language")
        expect(page).to_have_url(re.compile(r"/accounts/login/\?next="))
        expect_app_look(page, "Log in")
        log_in(page, approved_user.username, "wrong")

        expect(page.get_by_role("alert")).to_have_text("Invalid username or password.")
        expect_app_look(page, "Log in")
        expect(page.get_by_label("Username")).to_have_value(approved_user.username)
        expect(page.get_by_label("Password")).to_have_value("")
        log_in(page, approved_user.username, USER_PASSWORD)
        expect(page).to_have_url(re.compile(r"/library/my-language$"))

    def test_an_unknown_user_is_told_the_same(self, page, db_init):
        page.goto("/accounts/login/")
        log_in(page, "nobody", USER_PASSWORD)
        expect(page.get_by_role("alert")).to_have_text("Invalid username or password.")

    def test_an_unapproved_user(self, page, user):
        page.goto("/accounts/login/?next=/library")
        log_in(page, user.username, USER_PASSWORD)
        expect(page.get_by_role("alert")).to_have_text(
            "Your account is not approved yet. "
            "Please wait for an administrator to approve your account."
        )

    def test_with_the_keyboard_only(self, page, approved_user):
        page.goto("/accounts/login/?next=/library")
        expect(page.get_by_label("Username")).to_be_focused()
        page.keyboard.type(approved_user.username)
        page.keyboard.press("Tab")
        expect(page.get_by_label("Password")).to_be_focused()
        page.keyboard.type(USER_PASSWORD)
        page.keyboard.press("Enter")
        expect(page).to_have_url(re.compile(r"/library$"))


class TestSignup:
    def test_errors_then_success(self, page, user):
        page.goto("/accounts/login/")
        page.get_by_role("link", name="Sign up").click()
        expect_app_look(page, "Sign up")

        def fill(username: str, password: str, again: str) -> None:
            page.get_by_label("Username").fill(username)
            page.get_by_label("Email").fill("newcomer@example.com")
            page.get_by_label("Password", exact=True).fill(password)
            page.get_by_label("Password confirmation").fill(again)
            page.get_by_role("button", name="Sign up").click()

        fill(user.username, "ocean-song-7", "ocean-song-8")
        username, again = page.get_by_label("Username"), page.get_by_label("Password confirmation")
        expect(username).to_have_accessible_description(re.compile("already exists"))
        expect(username).to_have_attribute("aria-invalid", "true")
        expect(username).to_have_value(user.username)
        expect(again).to_have_accessible_description(re.compile("password fields didn.t match"))
        expect_app_look(page, "Sign up")

        fill("newcomer", "ocean-song-7", "ocean-song-7")
        expect(page).to_have_url(re.compile(r"/accounts/login/$"))
        newcomer = get_user_model().objects.get(username="newcomer")
        assert (newcomer.email, newcomer.is_approved) == ("newcomer@example.com", False)

    def test_the_way_back_to_signing_in(self, page):
        page.goto("/accounts/signup/")
        page.get_by_role("link", name="Log in").click()
        expect_app_look(page, "Log in")


class TestErrors:
    def test_an_unknown_address(self, page, approved_user):
        response = page.goto("/no-such-page")
        assert response and response.status == 404
        expect_app_look(page, NOT_FOUND)
        page.get_by_role("link", name="Open Lexiflux").click()
        expect(page).to_have_url(re.compile(r"/accounts/login/"))

    def test_a_form_open_for_too_long(self, page, approved_user):
        page.goto("/accounts/login/?next=/library/my-language?from=a%26b")
        page.context.clear_cookies()
        log_in(page, approved_user.username, USER_PASSWORD)
        expect_app_look(page, EXPIRED)
        page.get_by_role("link", name="Log in").click()
        log_in(page, approved_user.username, USER_PASSWORD)
        expect(page).to_have_url(re.compile(r"/library/my-language\?from=a&b$"))

    def test_a_failing_view(self, page):
        page.goto("/accounts/login/")
        with patch("lexiflux.views.auth_views.UserModel.objects.get", side_effect=BROKEN):
            with page.expect_response("**/accounts/login/") as answer:
                log_in(page, "somebody", USER_PASSWORD)
            assert answer.value.status == 500
            expect_app_look(page, FAILED)
            expect(page.get_by_text("Broken")).to_have_count(0)

    def test_the_app_itself_gets_json(self, page, approved_user):
        page.goto("/accounts/login/?next=/library")
        with patch("lexiflux.views.app_views._visible_books", side_effect=BROKEN):
            with page.expect_response("**/api/boot") as answer:
                log_in(page, approved_user.username, USER_PASSWORD)
            assert (answer.value.status, answer.value.json()["error"]) == (500, "Broken")

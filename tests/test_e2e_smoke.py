"""The way through the app in the browsers that only Selenium covers."""

import allure
import pytest
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import Select, WebDriverWait

from lexiflux.models import LanguagePreferences
from tests.conftest import USER_PASSWORD

WAIT_SECONDS = 20


@allure.epic("End-to-end (selenium)")
@allure.feature("The app")
@allure.story("From signing in to the settings")
@pytest.mark.docker
@pytest.mark.selenium
@pytest.mark.django_db
def test_the_way_through_the_app(browser, approved_user, book):
    wait = WebDriverWait(browser, WAIT_SECONDS)

    def shown(by: str, value: str):
        return wait.until(EC.visibility_of_element_located((by, value)), f"no {value}")

    def expect_page(number: int) -> None:
        shown(By.XPATH, f"//*[@id='page-number'][contains(., 'Page {number} of 5')]")
        shown(By.XPATH, f"//*[@id='words-container'][contains(., 'Content of page {number}')]")

    browser.login(approved_user, USER_PASSWORD)
    with allure.step("Open a book from the library"):
        shown(By.PARTIAL_LINK_TEXT, book.title).click()
        expect_page(1)

    with allure.step("Turn a page"):
        shown(By.CSS_SELECTOR, "[aria-label='Next page']").click()
        expect_page(2)

    with allure.step("Find the place again"):
        browser.goto("library")
        shown(By.PARTIAL_LINK_TEXT, book.title).click()
        expect_page(2)
        browser.take_screenshot("The place after reopening")

    with allure.step("Save a setting"):
        browser.goto("settings/language/en")
        label = shown(By.XPATH, "//label[contains(., 'Translate to')]")
        field = browser.find_element(By.ID, label.get_attribute("for"))
        Select(field).select_by_visible_text("French")

        def is_saved(_browser) -> bool:
            preferences = LanguagePreferences.objects.get(user=approved_user, language="en")
            return preferences.user_language_id == "fr"

        wait.until(is_saved, "the setting is not saved")
        browser.refresh()
        label = shown(By.XPATH, "//label[contains(., 'Translate to')]")
        field = browser.find_element(By.ID, label.get_attribute("for"))
        assert Select(field).first_selected_option.text == "French"
        browser.take_screenshot("The settings")

    assert browser.check_js_log(browser.get_log())

import pytest
from playwright.sync_api import Playwright

from lexiflux.safe_markup import remove_active_content, to_html
from pagesmith import parse_partial_html
from tests.test_safe_markup import HOSTILE

SHOW = """async (pages) => {
    window.alert = (value) => (window.ran = (window.ran ?? 0) + 1);
    for (const html of pages) {
        const box = document.body.appendChild(document.createElement("div"));
        box.innerHTML = html;
        for (const element of box.querySelectorAll("*"))
            element.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    }
    await new Promise((resolve) => setTimeout(resolve, 500));
    return window.ran ?? 0;
}"""


def cleaned(html: str) -> str:
    root = parse_partial_html(html)
    remove_active_content(root)
    return to_html(root)


@pytest.mark.parametrize("engine", ["chromium", "webkit"])
def test_hostile_pages_run_nothing_in_a_browser(playwright: Playwright, engine):
    browser = getattr(playwright, engine).launch()
    try:
        page = browser.new_page()
        page.set_content("<p>x</p>")
        assert page.evaluate(SHOW, HOSTILE) >= 5, "the pages are harmless even as they came"

        page = browser.new_page()
        page.set_content("<p>x</p>")
        assert page.evaluate(SHOW, [cleaned(html) for html in HOSTILE]) == 0
        assert page.url == "about:blank"
    finally:
        browser.close()

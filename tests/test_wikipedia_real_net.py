import os
from urllib.parse import urlparse

import pytest

from lexiflux.language.book_chat import wikipedia

pytestmark = [
    pytest.mark.real_net,
    pytest.mark.skipif(
        os.environ.get("LEXIFLUX_REAL_NET") != "1",
        reason="makes one real Wikipedia search; set LEXIFLUX_REAL_NET=1",
    ),
]


@pytest.fixture
def no_real_wikipedia_calls():
    # Overrides the conftest's guard: this test is the one that reaches Wikipedia.
    return []


def test_one_real_wikipedia_search_gives_titles_urls_and_opening_sections():
    articles = wikipedia.search("en", "Lewis Carroll", wikipedia.SEARCH_SECONDS)

    assert 1 <= len(articles) <= wikipedia.MAX_RESULTS
    assert any(article.title == "Lewis Carroll" for article in articles)
    for article in articles:
        assert article.edition == "en"
        assert urlparse(article.url).hostname == "en.wikipedia.org"
        assert len(article.text) <= wikipedia.RESULT_TEXT_CHARS
    carroll = next(article for article in articles if article.title == "Lewis Carroll")
    assert "Alice" in carroll.text

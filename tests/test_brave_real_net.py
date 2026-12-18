import os
from urllib.parse import urlparse

import pytest

from lexiflux.language.book_chat import web_search

pytestmark = [
    pytest.mark.real_net,
    pytest.mark.skipif(
        os.environ.get("LEXIFLUX_REAL_NET") != "1" or not os.environ.get("BRAVE_API_KEY"),
        reason="makes one real Brave search; set LEXIFLUX_REAL_NET=1 and BRAVE_API_KEY",
    ),
]

KEY = os.environ.get("BRAVE_API_KEY", "")


@pytest.fixture
def no_real_brave_calls():
    # Overrides the conftest's guard: this test is the one that reaches Brave.
    return []


def test_brave_llm_context_answers_with_the_fields_web_search_reads():
    response = web_search._get(KEY, "Lewis Carroll Alice's Adventures in Wonderland", 10.0)

    assert response.status_code == 200
    generic = response.json()["grounding"]["generic"]
    assert 1 <= len(generic) <= web_search.MAX_RESULTS
    for item in generic:
        assert urlparse(item["url"]).scheme in {"http", "https"}
        assert isinstance(item["title"], str)
        assert all(isinstance(snippet, str) for snippet in item["snippets"])
    results = web_search._results(response.json())
    assert results
    assert any("carroll" in (result.title + result.text).lower() for result in results)
    for result in results:
        assert result.domain == urlparse(result.url).hostname
        assert len(result.text) <= web_search.RESULT_TEXT_CHARS

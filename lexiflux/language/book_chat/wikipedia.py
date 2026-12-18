import re
import threading
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx

from lexiflux.__about__ import __version__

MAX_RESULTS = 5
SEARCH_SECONDS = 10.0
RESULT_TEXT_CHARS = 1_000
USER_AGENT = f"lexiflux/{__version__} (+https://github.com/andgineer/lexiflux)"
ENGLISH = "en"

BUSY = "Wikipedia is busy"
TIMED_OUT = "timed out"
FAILED = "failed"
NO_RESULTS = "no Wikipedia results"

# Google Translate codes whose Wikipedia edition has another name.
_EDITIONS = {"fil": "tl", "iw": "he", "jw": "jv"}
_EDITION = re.compile(r"[a-z]{2,3}(-[a-z]+)*")


class WikipediaError(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Article:
    edition: str
    title: str
    url: str
    text: str


def edition(language_code: str | None) -> str:
    code = (language_code or ENGLISH).split("-")[0].lower()
    return _EDITIONS.get(code, code)


def editions(*language_codes: str | None) -> tuple[str, ...]:
    """The editions offered for a question: the given languages' editions, then English."""
    found = [edition(code) for code in language_codes] + [ENGLISH]
    return tuple(dict.fromkeys(code for code in found if _EDITION.fullmatch(code)))


def api_url(wiki: str) -> str:
    return f"https://{wiki}.wikipedia.org/w/api.php"


def http_client() -> httpx.Client:
    return httpx.Client()


def _get(wiki: str, query: str, seconds: float) -> httpx.Response:
    client = http_client()
    try:
        return client.get(
            api_url(wiki),
            params={
                "action": "query",
                "format": "json",
                "formatversion": "2",
                "generator": "search",
                "gsrsearch": query,
                "gsrlimit": MAX_RESULTS,
                "prop": "extracts|info",
                "inprop": "url",
                "exintro": "1",
                "explaintext": "1",
                "exlimit": MAX_RESULTS,
            },
            headers={"Accept": "application/json", "User-Agent": USER_AGENT},
            timeout=seconds,
        )
    finally:
        client.close()


def cut_at_word_end(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit]
    if not text[limit].isspace() and any(char.isspace() for char in cut):
        cut = cut.rsplit(None, 1)[0]
    return cut.rstrip()


def _articles(wiki: str, payload: Any) -> list[Article]:
    query = payload.get("query") if isinstance(payload, dict) else None
    pages = query.get("pages") if isinstance(query, dict) else None
    pages = [page for page in pages if isinstance(page, dict)] if isinstance(pages, list) else []
    pages.sort(key=lambda page: page.get("index") if isinstance(page.get("index"), int) else 0)
    articles = []
    for page in pages:
        url = page.get("fullurl")
        title = page.get("title")
        if not isinstance(url, str) or not isinstance(title, str) or not title.strip():
            continue
        parsed = urlparse(url.strip())
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            continue
        text = page.get("extract")
        text = text.strip() if isinstance(text, str) else ""
        articles.append(
            Article(wiki, title.strip(), url.strip(), cut_at_word_end(text, RESULT_TEXT_CHARS)),
        )
    return articles


def search(wiki: str, query: str, seconds: float) -> list[Article]:
    """One request to a Wikipedia edition, at most `seconds` long; failures raise WikipediaError."""
    outcome: dict[str, Any] = {}

    def run() -> None:
        try:
            outcome["response"] = _get(wiki, query, seconds)
        except Exception as exc:  # noqa: BLE001 - every failure is reported to the model.
            outcome["error"] = exc

    # httpx's timeout bounds each read, not the whole request.
    thread = threading.Thread(target=run, name="wikipedia-search", daemon=True)
    thread.start()
    thread.join(seconds)
    if thread.is_alive() or isinstance(outcome.get("error"), httpx.TimeoutException):
        raise WikipediaError(TIMED_OUT)
    response = outcome.get("response")
    if response is None:
        raise WikipediaError(FAILED)
    if response.status_code in {429, 503}:
        raise WikipediaError(BUSY)
    if response.status_code != httpx.codes.OK:
        raise WikipediaError(FAILED)
    try:
        payload = response.json()
    except ValueError as exc:
        raise WikipediaError(FAILED) from exc
    if not isinstance(payload, dict) or "error" in payload:
        raise WikipediaError(FAILED)
    articles = _articles(wiki, payload)
    if not articles:
        raise WikipediaError(NO_RESULTS)
    return articles

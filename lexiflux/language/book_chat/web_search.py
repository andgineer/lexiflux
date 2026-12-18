import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from llmbroker.standalone.secrets import parse_env_file

from lexiflux.language import broker, key_store

BRAVE_KEY_REF = "BRAVE_API_KEY"
BRAVE_URL = "https://api.search.brave.com/res/v1/llm/context"
MAX_RESULTS = 5
SEARCH_SECONDS = 10.0
RESULT_TEXT_CHARS = 1_000

KEY_REFUSED = "the search key was refused"
BUSY = "Brave is busy or out of credit"
TIMED_OUT = "timed out"
FAILED = "failed"
NO_RESULTS = "no web results"


class WebSearchError(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class WebResult:
    url: str
    domain: str
    title: str
    text: str


def env_file() -> Path:
    return broker.env_file()


def server_key() -> str | None:
    """The server's Brave key: the environment first, then .env; single-user mode only."""
    if not broker.serves_server_keys():
        return None
    value = os.environ.get(BRAVE_KEY_REF, "").strip()
    if not value:
        try:
            values = parse_env_file(env_file().read_text(encoding="utf-8"))
        except OSError:
            values = {}
        value = (values.get(BRAVE_KEY_REF) or "").strip()
    return value or None


def brave_key(user_id: int) -> str | None:
    return key_store.own_key(user_id, BRAVE_KEY_REF) or server_key()


def http_client() -> httpx.Client:
    return httpx.Client()


def _get(key: str, query: str, seconds: float) -> httpx.Response:
    client = http_client()
    try:
        return client.get(
            BRAVE_URL,
            params={"q": query, "maximum_number_of_urls": MAX_RESULTS},
            headers={"Accept": "application/json", "X-Subscription-Token": key},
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


def _results(payload: Any) -> list[WebResult]:
    grounding = payload.get("grounding") if isinstance(payload, dict) else None
    items = grounding.get("generic") if isinstance(grounding, dict) else None
    results = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        if not isinstance(url, str):
            continue
        parsed = urlparse(url.strip())
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            continue
        snippets = item.get("snippets")
        snippets = snippets if isinstance(snippets, list) else []
        text = "\n\n".join(s.strip() for s in snippets if isinstance(s, str) and s.strip())
        title = item.get("title")
        title = title.strip() if isinstance(title, str) else ""
        results.append(
            WebResult(
                url=url.strip(),
                domain=parsed.hostname,
                title=title or parsed.hostname,
                text=cut_at_word_end(text, RESULT_TEXT_CHARS),
            ),
        )
    return results


def search(key: str, query: str, seconds: float) -> list[WebResult]:
    """One request to Brave; waits at most `seconds`. Failures raise WebSearchError."""
    outcome: dict[str, Any] = {}

    def run() -> None:
        try:
            outcome["response"] = _get(key, query, seconds)
        except Exception as exc:  # noqa: BLE001 - every failure is reported to the model.
            outcome["error"] = exc

    # httpx's timeout bounds each read, not the whole request.
    thread = threading.Thread(target=run, name="brave-search", daemon=True)
    thread.start()
    thread.join(seconds)
    if thread.is_alive() or isinstance(outcome.get("error"), httpx.TimeoutException):
        raise WebSearchError(TIMED_OUT)
    response = outcome.get("response")
    if response is None:
        raise WebSearchError(FAILED)
    if response.status_code in {401, 403}:
        raise WebSearchError(KEY_REFUSED)
    if response.status_code in {402, 429}:
        raise WebSearchError(BUSY)
    if response.status_code != httpx.codes.OK:
        raise WebSearchError(FAILED)
    try:
        payload = response.json()
    except ValueError as exc:
        raise WebSearchError(FAILED) from exc
    results = _results(payload)
    if not results:
        raise WebSearchError(NO_RESULTS)
    return results

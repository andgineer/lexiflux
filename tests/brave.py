import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx


def brave_result(url: str, title: str | None = "A page", snippets: list | None = None) -> dict:
    item: dict[str, Any] = {
        "url": url,
        "snippets": ["Some text."] if snippets is None else snippets,
    }
    if title is not None:
        item["title"] = title
    return item


def brave_reply(*results: dict) -> httpx.Response:
    return httpx.Response(200, json={"grounding": {"generic": list(results)}, "sources": {}})


BraveStep = httpx.Response | Exception | Callable[[httpx.Request], httpx.Response]


@dataclass
class FakeBrave:
    """Brave's LLM Context API answering from a script; without one, one result per request."""

    script: list[BraveStep] = field(default_factory=list)
    requests: list[httpx.Request] = field(default_factory=list)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if not self.script:
            query = request.url.params.get("q", "")
            return brave_reply(brave_result("https://example.org/page", f"About {query}"))
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        if callable(step) and not isinstance(step, httpx.Response):
            return step(request)
        return step

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handle))

    def queries(self) -> list[str]:
        return [request.url.params.get("q", "") for request in self.requests]

    def describe(self) -> str:
        return json.dumps([str(request.url) for request in self.requests])

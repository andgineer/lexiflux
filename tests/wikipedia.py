import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

RECORDED = Path(__file__).parent / "resources" / "wikipedia"
OZ = "en_the_wonderful_wizard_of_oz.json"
SCHIMMELREITER = "de_der_schimmelreiter.json"


def recorded(name: str) -> dict[str, Any]:
    return json.loads((RECORDED / name).read_text(encoding="utf-8"))


def article(
    title: str, extract: str = "Some text.", url: str | None = None, index: int = 1
) -> dict:
    page: dict[str, Any] = {"ns": 0, "title": title, "index": index, "extract": extract}
    page["fullurl"] = (
        "https://en.wikipedia.org/wiki/" + title.replace(" ", "_") if url is None else url
    )
    return page


def reply(*pages: dict) -> httpx.Response:
    if not pages:
        return httpx.Response(200, json={"batchcomplete": True})
    return httpx.Response(200, json={"batchcomplete": True, "query": {"pages": list(pages)}})


def recorded_reply(name: str) -> httpx.Response:
    return httpx.Response(200, json=recorded(name))


WikipediaStep = httpx.Response | Exception | Callable[[httpx.Request], httpx.Response]


@dataclass
class FakeWikipedia:
    """Wikipedia's search API answering from a script; without one, the recorded Oz reply."""

    script: list[WikipediaStep] = field(default_factory=list)
    requests: list[httpx.Request] = field(default_factory=list)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if not self.script:
            return recorded_reply(OZ)
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        if callable(step) and not isinstance(step, httpx.Response):
            return step(request)
        return step

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handle))

    def queries(self) -> list[str]:
        return [request.url.params.get("gsrsearch", "") for request in self.requests]

    def editions(self) -> list[str]:
        return [(request.url.host or "").split(".")[0] for request in self.requests]

import copy
import json
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from llmbroker import LLMTimeoutError, StreamInterruptedError

from lexiflux.language.llm import ArticleEvent, ArticleRequest, article_error

STEP_TIMEOUT_SECONDS = 10


class DroppedConnection(Exception):
    pass


Step = str | ArticleEvent | threading.Event | float | Exception | Callable[[ArticleRequest], Any]


def cut_off(req: ArticleRequest) -> ArticleEvent:
    return ArticleEvent.error(
        article_error(StreamInterruptedError("died", llm_name="fake"), req, had_text=True)
    )


def busy(req: ArticleRequest) -> ArticleEvent:
    return ArticleEvent.error(article_error(LLMTimeoutError("wait ran out"), req, had_text=False))


@dataclass
class FakeArticleStream:
    scripts: dict[str, list[Step]] = field(default_factory=dict)
    requests: list[ArticleRequest] = field(default_factory=list)
    finished: list[str] = field(default_factory=list)
    closed: list[str] = field(default_factory=list)
    gates: list[threading.Event] = field(default_factory=list)

    def gate(self) -> threading.Event:
        event = threading.Event()
        self.gates.append(event)
        return event

    def release_all(self) -> None:
        for event in self.gates:
            event.set()

    def __call__(self, req: ArticleRequest) -> Iterator[ArticleEvent]:
        self.requests.append(req)
        return self._run(req, self.scripts.get(req.word, [f"Article about {req.word}"]))

    def _run(self, req: ArticleRequest, steps: list[Step]) -> Iterator[ArticleEvent]:
        try:
            for step in steps:
                if isinstance(step, threading.Event):
                    assert step.wait(STEP_TIMEOUT_SECONDS), "the test never released a gate"
                elif isinstance(step, float):
                    time.sleep(step)
                elif isinstance(step, Exception):
                    raise step
                elif isinstance(step, str):
                    yield ArticleEvent.delta(step)
                elif isinstance(step, ArticleEvent):
                    yield step
                else:
                    yield step(req)
            self.finished.append(req.word)
        except GeneratorExit:
            self.closed.append(req.word)
            raise


@dataclass
class FakePool:
    answer: str = ""
    stall: threading.Event | None = None
    prompts: list[str] = field(default_factory=list)

    def ask(self, prompt: str, **_kwargs: Any) -> SimpleNamespace:
        self.prompts.append(prompt)
        if self.stall is not None:
            assert self.stall.wait(STEP_TIMEOUT_SECONDS), "the test never released the stalled pool"
        return SimpleNamespace(text=self.answer)


PoolStep = str | threading.Event | Exception


@dataclass
class FakeFollowUpPool:
    # Each question asked takes the next script; with none left, a one-line reply.
    scripts: list[list[PoolStep]] = field(default_factory=list)
    prompts: list[str] = field(default_factory=list)
    gates: list[threading.Event] = field(default_factory=list)

    def gate(self) -> threading.Event:
        event = threading.Event()
        self.gates.append(event)
        return event

    def release_all(self) -> None:
        for event in self.gates:
            event.set()

    @contextmanager
    def stream(self, prompt: str, **_kwargs: Any) -> Iterator[Iterator[str]]:
        self.prompts.append(prompt)
        steps = self.scripts.pop(0) if self.scripts else [f"Reply {len(self.prompts)}"]
        yield self._run(steps)

    def _run(self, steps: list[PoolStep]) -> Iterator[str]:
        for step in steps:
            if isinstance(step, threading.Event):
                assert step.wait(STEP_TIMEOUT_SECONDS), "the test never released a gate"
            elif isinstance(step, Exception):
                raise step
            else:
                yield step


BookChatStep = SimpleNamespace | threading.Event | Exception


def chat_answer(text: str) -> SimpleNamespace:
    return SimpleNamespace(text=text, tool_calls=None)


def chat_tool_call(name: str, **args: Any) -> SimpleNamespace:
    call = {
        "id": f"call-{name}",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }
    return SimpleNamespace(text="", tool_calls=[call])


@dataclass
class FakeBookChatPool:
    # Each model call takes the next reply from the script, waiting at the gates before it.
    script: list[BookChatStep] = field(default_factory=list)
    calls: list[dict[str, Any]] = field(default_factory=list)
    gates: list[threading.Event] = field(default_factory=list)

    def gate(self) -> threading.Event:
        event = threading.Event()
        self.gates.append(event)
        return event

    def release_all(self) -> None:
        for event in self.gates:
            event.set()

    def chat(self, messages: list[dict[str, Any]], **kwargs: Any) -> SimpleNamespace:
        self.calls.append({"messages": copy.deepcopy(messages), **kwargs})
        while self.script:
            step = self.script.pop(0)
            if isinstance(step, threading.Event):
                assert step.wait(STEP_TIMEOUT_SECONDS), "the test never released a gate"
            elif isinstance(step, Exception):
                raise step
            else:
                return step
        return chat_answer(f"Answer {len(self.calls)}")

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from html import unescape
from typing import Any

from llmbroker import StreamReplacementError

from lexiflux.language.ai_models import POOL
from lexiflux.language.broker import llms_for
from lexiflux.language.llm import (
    POOL_FASTEST_OF,
    POOL_WAIT_SECONDS,
    ArticleEvent,
    llm_error,
    prompt_template,
)

FOLLOW_UP = "Follow-up question"
MAX_QUESTION_CHARS = 1_000
# Several times an in-depth article and a long conversation, yet inside the context and
# per-minute token allowance of the pool's smaller models.
MAX_FOLLOW_UP_PROMPT_CHARS = 32_000

_CELL_BREAK = re.compile(r"\s*</t[dh]>\s*<t[dh][^>]*>\s*", re.IGNORECASE)
_ROW_EDGE = re.compile(r"(?:\s*</?(?:tr|table|thead|tbody)[^>]*>\s*)+", re.IGNORECASE)
_LINE_BREAK = re.compile(r"<br\s*/?>", re.IGNORECASE)
_TAG = re.compile(r"</?[A-Za-z][^<>]*>")
_BLANK_LINES = re.compile(r"\n{3,}")
_PLACEHOLDER = re.compile(r"\{(text_language|user_language|material|question)\}")


@dataclass(frozen=True)
class Exchange:
    question: str
    answer: str


@dataclass(frozen=True)
class FollowUpRequest:
    word: str
    sentence: str
    text_language: str
    user_language: str
    article_title: str
    article: str
    question: str
    exchanges: tuple[Exchange, ...] = ()
    user: Any = field(default=None, compare=False, hash=False)


class FollowUpRefusedError(ValueError):
    def __init__(self, detail: str, *, too_large: bool = False) -> None:
        super().__init__(detail)
        self.too_large = too_large


def reading_text(html: str) -> str:
    text = _CELL_BREAK.sub(" | ", html)
    text = _ROW_EDGE.sub("\n", text)
    text = _LINE_BREAK.sub("\n", text)
    text = unescape(_TAG.sub("", text))
    lines = "\n".join(line.rstrip() for line in text.splitlines())
    return _BLANK_LINES.sub("\n\n", lines).strip()


def follow_up_request(  # noqa: PLR0913 - everything the reader can see in the panel.
    *,
    word: str,
    sentence: str,
    text_language: str,
    user_language: str,
    article_title: str,
    article: str,
    question: str,
    exchanges: Iterable[Exchange] = (),
    user: Any = None,
) -> FollowUpRequest:
    return FollowUpRequest(
        word=word.strip(),
        sentence=sentence.strip(),
        text_language=text_language,
        user_language=user_language,
        article_title=article_title.strip(),
        article=reading_text(article),
        question=question.strip(),
        exchanges=tuple(
            Exchange(exchange.question.strip(), exchange.answer.strip())
            for exchange in exchanges
            if exchange.question.strip() and exchange.answer.strip()
        ),
        user=user,
    )


def _section(name: str, body: str) -> str:
    return f"=== {name} ===\n{body}\n=== END OF {name} ==="


def _material(req: FollowUpRequest) -> str:
    lines = [f'The selected wording: "{req.word}"']
    if req.sentence and req.sentence != req.word:
        lines.append(f'Its place in the text: "{req.sentence}"')
    # Named as the panel's tab names it, so a reply that cites it cites what the reader sees.
    sections = ["\n".join(lines), _section(req.article_title, req.article)]
    if req.exchanges:
        turns = "\n\n".join(
            f"Question {number}: {exchange.question}\nYour answer {number}: {exchange.answer}"
            for number, exchange in enumerate(req.exchanges, start=1)
        )
        sections.append(_section("EARLIER QUESTIONS", turns))
    return "\n\n".join(sections)


def build_follow_up_prompt(req: FollowUpRequest) -> str:
    values = {
        "text_language": req.text_language,
        "user_language": req.user_language,
        "material": _material(req),
        "question": req.question,
    }
    # One pass, so a brace pair in the reader's text is never taken for a placeholder.
    return _PLACEHOLDER.sub(lambda match: values[match[1]], prompt_template(FOLLOW_UP))


def follow_up_prompt(req: FollowUpRequest) -> str:
    if not req.question:
        raise FollowUpRefusedError("Type a question.")
    if len(req.question) > MAX_QUESTION_CHARS:
        raise FollowUpRefusedError(
            f"This question is too long: no more than {MAX_QUESTION_CHARS} characters.",
        )
    prompt = build_follow_up_prompt(req)
    if len(prompt) > MAX_FOLLOW_UP_PROMPT_CHARS:
        raise FollowUpRefusedError(
            f"This article and its conversation are too long to ask about: {len(prompt)}"
            f" characters, and a question can carry no more than {MAX_FOLLOW_UP_PROMPT_CHARS}.",
            too_large=True,
        )
    return prompt


def stream_follow_up(req: FollowUpRequest, prompt: str) -> Iterator[ArticleEvent]:
    # Closing the generator early must close the pool's stream, hence the context manager.
    written = False
    try:
        with llms_for(req.user).stream(
            prompt,
            operation=FOLLOW_UP,
            fastest_of=POOL_FASTEST_OF,
            wait=POOL_WAIT_SECONDS,
        ) as stream:
            for delta in stream:
                written = True
                yield ArticleEvent.delta(delta)
    except StreamReplacementError as exc:
        yield ArticleEvent.replace(exc.replacement.text or "")
    except Exception as exc:  # noqa: BLE001
        yield ArticleEvent.error(llm_error(exc, POOL, FOLLOW_UP, req.user, had_text=written))

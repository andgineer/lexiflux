import json
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from llmbroker import AuthError, MissingKeyError, NoLLMAvailableError

from lexiflux.language.ai_models import POOL
from lexiflux.language.book_chat import discovery, look_inside
from lexiflux.language.book_chat.evidence import CalibreOffer, Evidence, ToolResult
from lexiflux.language.book_chat.prompt import (
    BOOK_CHAT,
    MAX_PROMPT_CHARS,
    BookChatRequest,
    TurnPrompt,
    messages_size,
)
from lexiflux.language.book_chat.tools import (
    BOOK_OPTION,
    SEARCH_BOOK,
    Tool,
    ToolArgumentError,
    ToolContext,
    offered_tools,
)
from lexiflux.language.broker import llms_for
from lexiflux.language.llm import POOL_FASTEST_OF, ArticleEvent, llm_error
from lexiflux.models import Book

MAX_TOOL_ROUNDS = 3
TOTAL_SECONDS = 90.0
MIN_FINAL_SECONDS = 10.0
NO_ROOM = "No room for more evidence in this question. Answer with what you have."
NO_MORE_SEARCHES = "You can make no more searches. Answer now with what you have."

_now = time.monotonic


class EmptyAnswerError(RuntimeError):
    pass


@dataclass
class Question:
    prompt: TurnPrompt
    convo: list[dict[str, Any]]
    found: list[str] = field(default_factory=list, init=False)

    def specs(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    def run_calls(self, calls: list[dict[str, Any]]) -> Iterator[dict[str, str]]:
        raise NotImplementedError

    def answer(self, text: str) -> dict[str, Any]:
        raise NotImplementedError

    def final_messages(self, found: list[str] | None = None) -> list[dict[str, Any]]:
        found = self.found if found is None else found
        if not found:
            return self.prompt.messages(NO_MORE_SEARCHES)
        evidence = "\n\n".join(found)
        return self.prompt.messages(
            f"=== WHAT YOUR SEARCHES FOUND ===\n{evidence}\n"
            f"=== END OF WHAT YOUR SEARCHES FOUND ===\n\n{NO_MORE_SEARCHES}",
        )

    def fits(self, tool_message: dict[str, Any], found: str) -> bool:
        return (
            messages_size([*self.convo, tool_message]) <= MAX_PROMPT_CHARS
            and messages_size(self.final_messages([*self.found, found])) <= MAX_PROMPT_CHARS
        )


@dataclass
class _Question(Question):
    ctx: ToolContext
    tools: dict[str, Tool]

    def specs(self) -> list[dict[str, Any]]:
        return [tool.spec(self.ctx) for tool in self.tools.values()]

    def run_calls(self, calls: list[dict[str, Any]]) -> Iterator[dict[str, str]]:
        return _run_calls(self, calls)

    def answer(self, text: str) -> dict[str, Any]:
        return _answer_event(text, self.ctx)

    def commit(self, result: ToolResult) -> None:
        self.ctx.commit(result)
        if self.ctx.meaning_supported and (self.ctx.books or self.ctx.calibre_books):
            self.tools.setdefault(SEARCH_BOOK.name, SEARCH_BOOK)


def _key_problem(exc: BaseException) -> bool:
    if isinstance(exc, NoLLMAvailableError):
        return exc.reason == "no_keys"
    return isinstance(exc, (MissingKeyError, AuthError))


def _error_event(exc: BaseException, user: Any) -> dict[str, Any]:
    return ArticleEvent.error(llm_error(exc, POOL, BOOK_CHAT, user, had_text=False)).to_dict()


def arguments(call: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    function = call.get("function")
    if not isinstance(function, dict):
        raise ToolArgumentError("the call names no function")
    name = str(function.get("name") or "")
    try:
        args = json.loads(function.get("arguments") or "{}")
    except (json.JSONDecodeError, TypeError) as exc:
        raise ToolArgumentError("the arguments are not valid JSON") from exc
    if not isinstance(args, dict):
        raise ToolArgumentError("the arguments must be a JSON object")
    return name, args


def _load_calibre(ctx: ToolContext, offer: CalibreOffer) -> None:
    candidates, _ = discovery.collect(
        ctx.user,
        discovery.Search(source="calibre"),
        exclude=ctx.text.book.pk,
        queue=False,
    )
    record = next(
        (i.record for i in candidates if i.record and i.record.id == offer.calibre_id),
        None,
    )
    if record is None or (record.title, record.author) != (offer.title, offer.author):
        raise ToolArgumentError("the Calibre record changed or is unavailable")
    job = look_inside.JOBS.start(record, ctx.user, add=False)
    if job.thread and job.thread.ident is not None:
        job.thread.join(timeout=max(0, ctx.remaining() - MIN_FINAL_SECONDS))
    if job.state != look_inside.READY:
        ctx.evidence.commit(ToolResult("", offers=(offer,)))
    if job.state == look_inside.READING:
        raise ToolArgumentError("still importing from Calibre. Use Look inside to continue")
    book = Book.objects.filter(pk=job.book_id, owner=ctx.user).first()
    if job.state != look_inside.READY or book is None or book.pk == ctx.text.book.pk:
        raise ToolArgumentError("could not read this Calibre book")
    ctx.commit(ToolResult("", books=((offer.search_id, book),)))
    if offer in ctx.evidence.offers:
        ctx.evidence.offers.remove(offer)


def _run_calls(question: _Question, calls: list[dict[str, Any]]) -> Iterator[dict[str, str]]:
    for call in calls:
        message: dict[str, Any] = {"role": "tool", "tool_call_id": call.get("id") or ""}
        try:
            name, args = arguments(call)
            tool = question.tools.get(name)
            if tool is None:
                raise ToolArgumentError(
                    f"there is no tool `{name}`; tools: {', '.join(question.tools)}",
                )
            value = tool.parse(args)
            options = tool.parse_options(args)
            book = options.get(BOOK_OPTION)
            if book is not None and book not in question.ctx.books:
                offer = question.ctx.calibre_books.get(book)
                if offer is None:
                    raise ToolArgumentError(
                        f"book {book} was not returned by find_book in this question",
                    )
                yield {
                    "event": "progress",
                    "tool": name,
                    "text": f"Reading “{offer.title}” from Calibre…",
                }
                _load_calibre(question.ctx, offer)
        except ToolArgumentError as exc:
            message["content"] = f"Not run: {exc}."
            question.convo.append(message)
            continue
        if refused := tool.not_run(question.ctx, value, options):
            message["content"] = refused
            question.convo.append(message)
            continue
        text = tool.progress_line(question.ctx, value, options)
        yield {"event": "progress", "tool": name, "text": text}
        result = tool.run(question.ctx, value, **options)
        shown = json.dumps(value, ensure_ascii=False)
        if options:
            shown += ", " + json.dumps(options, ensure_ascii=False)
        found = f"{name}({shown}):\n{result.text}"
        message["content"] = result.text
        if question.fits(message, found):
            question.commit(result)
            question.found.append(found)
        else:
            message["content"] = NO_ROOM
        question.convo.append(message)


def _answer_event(text: str, ctx: ToolContext) -> dict[str, Any]:
    return {
        "event": "answer",
        "text": text,
        "passages_read": [entry.to_dict() for entry in ctx.evidence.read],
        "offers": [offer.to_dict() for offer in ctx.evidence.offers],
    }


def ask_book(req: BookChatRequest, prompt: TurnPrompt) -> Iterator[dict[str, Any]]:
    """Progress while the model searches, then the answer or an error.

    Closing the generator between events stops the question before its next model or tool call.
    """
    deadline = _now() + TOTAL_SECONDS
    question = _Question(
        prompt=prompt,
        ctx=ToolContext(
            text=req.scope.text,
            evidence=Evidence(),
            remaining=lambda: deadline - _now(),
            editions=req.editions if req.web else (),
            spoilers=req.scope.spoilers,
            user=req.user,
            meaning_supported=req.meaning_supported,
        ),
        convo=prompt.messages(),
        tools=offered_tools(
            req.meaning_search,
            req.web,
            catalog=req.calibre_size is not None,
            recommendations=req.meaning_supported,
        ),
    )
    if req.imported_book is not None:
        question.commit(ToolResult("", books=(("B1", req.imported_book),)))
    yield from run_question(question, req.user, deadline)


def run_question(question: Question, user: Any, deadline: float) -> Iterator[dict[str, Any]]:
    llms = llms_for(user)
    for _ in range(MAX_TOOL_ROUNDS):
        specs = question.specs()
        remaining = deadline - _now()
        if remaining <= 0 or messages_size(question.convo) > MAX_PROMPT_CHARS:
            break
        try:
            reply = llms.chat(
                question.convo,
                tools=specs,
                operation=BOOK_CHAT,
                fastest_of=POOL_FASTEST_OF,
                wait=remaining,
            )
        except Exception as exc:  # noqa: BLE001
            if _key_problem(exc):
                yield _error_event(exc, user)
                return
            break
        if not reply.tool_calls:
            if (reply.text or "").strip():
                yield question.answer(reply.text)
                return
            break
        # Echoed as received: providers attach fields of their own (Gemini's thought signatures)
        # and refuse the next round without them.
        question.convo.append(
            {
                "role": "assistant",
                "content": reply.text or None,
                "tool_calls": reply.tool_calls,
            },
        )
        yield from question.run_calls(reply.tool_calls)
    try:
        reply = llms.chat(
            question.final_messages(),
            operation=BOOK_CHAT,
            fastest_of=POOL_FASTEST_OF,
            wait=max(deadline - _now(), MIN_FINAL_SECONDS),
        )
        if not (reply.text or "").strip():
            raise EmptyAnswerError("the model gave no answer")
    except Exception as exc:  # noqa: BLE001
        yield _error_event(exc, user)
        return
    yield question.answer(reply.text)

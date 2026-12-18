import json
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from llmbroker import AuthError, MissingKeyError, NoLLMAvailableError

from lexiflux.language.ai_models import POOL
from lexiflux.language.book_chat.evidence import Evidence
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

MAX_TOOL_ROUNDS = 3
TOTAL_SECONDS = 90.0
MIN_FINAL_SECONDS = 10.0
NO_ROOM = "No room for more evidence in this question. Answer with what you have."
NO_MORE_SEARCHES = "You can make no more searches. Answer now with what you have."

_now = time.monotonic


class EmptyAnswerError(RuntimeError):
    pass


@dataclass
class _Question:
    prompt: TurnPrompt
    ctx: ToolContext
    convo: list[dict[str, Any]]
    tools: dict[str, Tool]
    found: list[str] = field(default_factory=list)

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


def _key_problem(exc: BaseException) -> bool:
    if isinstance(exc, NoLLMAvailableError):
        return exc.reason == "no_keys"
    return isinstance(exc, (MissingKeyError, AuthError))


def _error_event(exc: BaseException, user: Any) -> dict[str, Any]:
    return ArticleEvent.error(llm_error(exc, POOL, BOOK_CHAT, user, had_text=False)).to_dict()


def _arguments(call: dict[str, Any]) -> tuple[str, dict[str, Any]]:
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


def _run_calls(question: _Question, calls: list[dict[str, Any]]) -> Iterator[dict[str, str]]:
    for call in calls:
        message: dict[str, Any] = {"role": "tool", "tool_call_id": call.get("id") or ""}
        try:
            name, args = _arguments(call)
            tool = question.tools.get(name)
            if tool is None:
                raise ToolArgumentError(
                    f"there is no tool `{name}`; tools: {', '.join(question.tools)}",
                )
            value = tool.parse(args)
            options = tool.parse_options(args)
            book = options.get(BOOK_OPTION)
            if book is not None and book not in question.ctx.books:
                raise ToolArgumentError(
                    f"book {book} was not returned by find_book in this question",
                )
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
            question.ctx.commit(result)
            question.found.append(found)
            if question.ctx.books and question.ctx.meaning_supported:
                question.tools.setdefault(SEARCH_BOOK.name, SEARCH_BOOK)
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
        tools=offered_tools(req.meaning_search, req.web),
    )
    llms = llms_for(req.user)
    for _ in range(MAX_TOOL_ROUNDS):
        specs = [tool.spec(question.ctx) for tool in question.tools.values()]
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
                yield _error_event(exc, req.user)
                return
            break
        if not reply.tool_calls:
            if (reply.text or "").strip():
                yield _answer_event(reply.text, question.ctx)
                return
            break
        # Echoed as received: providers attach fields of their own (Gemini's thought signatures)
        # and refuse the next round without them.
        question.convo.append(
            {"role": "assistant", "content": reply.text or None, "tool_calls": reply.tool_calls},
        )
        yield from _run_calls(question, reply.tool_calls)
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
        yield _error_event(exc, req.user)
        return
    yield _answer_event(reply.text, question.ctx)

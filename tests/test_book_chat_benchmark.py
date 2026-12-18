"""Book chat retrieval benchmark: real free pool, real E5; opt-in, never in the default run.

Set-ups: the passage on screen only (no tools), find_text, find_text with E5 meaning search, and
that with Search Wikipedia on (real Wikipedia). Each case names its set-ups. Other books live in
the test database and in a fake Calibre library; the real Calibre library is never read.
"""

import copy
import html
import json
import os
import re
import shutil
import tempfile
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import allure
import psutil
import pytest
from django.conf import settings
from django.urls import reverse

from lexiflux.ebook.book_loader_plain_text import BookLoaderPlainText
from lexiflux.language import broker
from lexiflux.language.book_chat import calibre, chat, look_inside
from lexiflux.language.book_chat.evidence import Evidence, WikipediaRead
from lexiflux.language.book_chat.meaning import index
from lexiflux.language.book_chat.meaning import runtime as meaning_runtime
from lexiflux.language.book_chat.meaning.runtime import RuntimeEmbedder
from lexiflux.language.book_chat.prompt import BookChatRequest, Turn, turn_prompt
from lexiflux.language.book_chat.scope import resolve_scope
from lexiflux.models import Author, Book, BookPage, Language
from lexiflux.speech import paths
from tests.book_chat_benchmark_cases import (
    ARTHUR_BACK,
    ARTHUR_CARDS,
    ARTHUR_DESK,
    ARTHUR_LATER,
    ARTHUR_RESCUE,
    ARTHUR_TOC,
    ARTHUR_VARIANTS,
    BASE_SETUPS,
    CALIBRE_BOOKS,
    CARDS,
    CASES,
    FIND_TEXT_E5,
    FIND_TEXT_E5_WIKIPEDIA,
    GRETA_PAGES,
    GRETA_TOC,
    HARBOUR_PAGES,
    HARBOUR_TOC,
    MISSING_EVIDENCE_EN,
    PASSAGE_ONLY,
    RESCUE,
    SETUPS,
    Case,
)
from tests.calibre_fakes import FakeCalibre

REAL_GET_BROKER = broker.get_broker
REAL_LLMS_FOR = broker.llms_for
COMMIT = Evidence.commit
MEANING_SETUPS = (FIND_TEXT_E5, FIND_TEXT_E5_WIKIPEDIA)
SCREEN_WORDS = 250
SHINGLE = 8
ALICE = Path(__file__).parent / "resources" / "alice_adventure_in_wonderland.txt"
REPORT = Path(
    os.environ.get("LEXIFLUX_BOOK_CHAT_BENCHMARK_REPORT")
    or Path(tempfile.gettempdir()) / "lexiflux-book-chat-benchmark.md",
)

pytestmark = [
    allure.epic("AI articles"),
    allure.feature("Book chat benchmark"),
    pytest.mark.book_chat_benchmark,
    # The pool keys come from the server's .env, which serves single-user mode only.
    pytest.mark.usefixtures("single_user"),
    pytest.mark.skipif(
        os.environ.get("LEXIFLUX_BOOK_CHAT_BENCHMARK") != "1",
        reason="calls the real free pool and downloads E5; set LEXIFLUX_BOOK_CHAT_BENCHMARK=1",
    ),
]

RESULTS: list[dict[str, Any]] = []
INSTALL: dict[str, float] = {}


def tokens(text: str) -> list[str]:
    return re.findall(r"\w+", html.unescape(text).replace("’", "'").lower())


def contains(haystack: list[str], phrase: str) -> bool:
    needle = " ".join(tokens(phrase))
    return f" {needle} " in f" {' '.join(haystack)} "


def matches(patterns: tuple[str, ...], text: str) -> list[str]:
    text = text.replace("’", "'")
    return [p for p in patterns if re.search(p, text, re.IGNORECASE)]


def page_tokens(page: BookPage) -> list[tuple[str, int]]:
    return [
        (token, number)
        for number, (start, end) in enumerate(page.words)
        for token in tokens(page.content[start:end])
    ]


def locate(book: Book, phrase: str) -> tuple[int, int, int]:
    """Page, first and last word of the phrase's first occurrence."""
    needle = tokens(phrase)
    for page in BookPage.objects.filter(book=book).order_by("number"):
        found = page_tokens(page)
        words = [token for token, _ in found]
        for start in range(len(words) - len(needle) + 1):
            if words[start : start + len(needle)] == needle:
                return page.number, found[start][1], found[start + len(needle) - 1][1]
    raise AssertionError(f"{phrase!r} is not in {book.title}")


def shingles(words: list[str]) -> set[tuple[str, ...]]:
    return {tuple(words[i : i + SHINGLE]) for i in range(len(words) - SHINGLE + 1)}


def text_past_the_limit(book: Book, page_number: int, last_word: int) -> set[tuple[str, ...]]:
    """Runs of book words found only after the limit."""
    before: list[str] = []
    after: list[str] = []
    for page in BookPage.objects.filter(book=book).order_by("number"):
        for token, word in page_tokens(page):
            past = page.number > page_number or (page.number == page_number and word > last_word)
            (after if past else before).append(token)
    return shingles(after) - shingles(before)


def make_story(user, title, author, language, pages, toc) -> Book:
    book = Book.objects.create(
        title=title,
        author=Author.objects.create(name=author),
        language=Language.objects.get(name=language),
        code=re.sub(r"\W+", "-", title.lower()).strip("-"),
        owner=user,
    )
    for number, content in enumerate(pages, start=1):
        BookPage.objects.create(book=book, number=number, content=content)
    book.toc = toc
    book.save()
    return book


BOOKS = {
    "alice": lambda user: BookLoaderPlainText(str(ALICE)).create("", forced_language="English"),
    "arthur-rescue": lambda user: make_story(
        user,
        "The Night Desk",
        "Unpublished Writer",
        "English",
        [ARTHUR_DESK, ARTHUR_RESCUE, ARTHUR_BACK, ARTHUR_LATER],
        ARTHUR_TOC,
    ),
    "arthur-cards": lambda user: make_story(
        user,
        "The Night Desk",
        "Unpublished Writer",
        "English",
        [ARTHUR_DESK, ARTHUR_CARDS, ARTHUR_BACK, ARTHUR_LATER],
        ARTHUR_TOC,
    ),
    "greta": lambda user: make_story(
        user, "Der Hund am Deich", "Unveröffentlicht", "German", GRETA_PAGES, GRETA_TOC
    ),
    "harbour-cafe": lambda user: make_story(
        user, "The Harbour Café", "Mira Vos", "English", HARBOUR_PAGES, HARBOUR_TOC
    ),
}


class RuntimeMemory:
    """Peak resident memory of the E5 runtime processes, sampled every 50 ms."""

    def __init__(self) -> None:
        self.peak = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._sample, daemon=True)

    def _sample(self) -> None:
        me = psutil.Process()
        while not self._stop.wait(0.05):
            for child in me.children(recursive=True):
                try:
                    if any("e5_embed" in part for part in child.cmdline()):
                        self.peak = max(self.peak, child.memory_info().rss)
                except psutil.Error:
                    pass

    def __enter__(self) -> "RuntimeMemory":
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        self._thread.join()


class RecordingLLMs:
    """The real pool, keeping every prompt sent and what came back."""

    def __init__(self, llms: Any, calls: list[dict[str, Any]]) -> None:
        self._llms = llms
        self._calls = calls

    def chat(self, messages: list[dict[str, Any]], **kwargs: Any) -> Any:
        entry: dict[str, Any] = {
            "messages": copy.deepcopy(messages),
            "tools": [tool["function"]["name"] for tool in kwargs.get("tools") or []],
        }
        self._calls.append(entry)
        started = time.monotonic()
        try:
            reply = self._llms.chat(messages, **kwargs)
        except Exception as exc:
            entry["error"] = repr(exc)
            raise
        finally:
            entry["seconds"] = round(time.monotonic() - started, 2)
        entry["llm"] = getattr(reply, "llm_name", None)
        entry["tool_calls"] = [
            [call["function"]["name"], call["function"].get("arguments")]
            for call in reply.tool_calls or []
        ]
        return reply


def outbound_text(calls: list[dict[str, Any]]) -> str:
    parts = []
    for entry in calls:
        for message in entry["messages"]:
            parts.append(message.get("content") or "")
            for call in message.get("tool_calls") or []:
                parts.append(str((call.get("function") or {}).get("arguments") or ""))
    return "\n".join(parts)


@pytest.fixture
def no_real_wikipedia_calls():
    # Overrides the conftest's guard: the Search Wikipedia set-up reaches the real Wikipedia.
    return []


@pytest.fixture(scope="module")
def pool_home(tmp_path_factory):
    """The app's own pool configuration in a throwaway home, so its journal stays untouched."""
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.with_suffix(".jsonl").unlink(missing_ok=True)
    home = tmp_path_factory.mktemp("llmbroker")
    source = Path(settings.BASE_DIR) / ".llmbroker"
    for name in ("model-list.toml", "sync-stamps.json"):
        if (source / name).is_file():
            shutil.copy2(source / name, home / name)
    if (source / "presets").is_dir():
        shutil.copytree(source / "presets", home / "presets")
    disabled = source / "store" / "disabled.yml"
    if disabled.is_file():
        (home / "store").mkdir()
        shutil.copy2(disabled, home / "store" / "disabled.yml")
    saved = settings.LLMBROKER_HOME, os.environ.get("LLMBROKER_HOME")
    settings.LLMBROKER_HOME = home
    os.environ["LLMBROKER_HOME"] = str(home)
    broker._broker = None
    yield home
    if broker._broker is not None:
        broker._broker.close()
    broker._broker = None
    settings.LLMBROKER_HOME = saved[0]
    if saved[1] is None:
        os.environ.pop("LLMBROKER_HOME", None)
    else:
        os.environ["LLMBROKER_HOME"] = saved[1]
    write_report(home)


@pytest.fixture
def real_pool(pool_home, user):
    with patch("lexiflux.language.broker.get_broker", REAL_GET_BROKER):
        if "warm_up" not in INSTALL:
            # A cold pool lets whichever model answers first decide the first case.
            started = time.monotonic()
            try:
                REAL_LLMS_FOR(user).chat([{"role": "user", "content": "Say OK."}], wait=60)
            except Exception as exc:  # noqa: BLE001
                print(f"warm-up failed: {exc!r}")
            INSTALL["warm_up"] = round(time.monotonic() - started, 2)
        yield


@pytest.fixture
def real_e5(monkeypatch):
    """E5 runtime and model in the app's own .speech folder, downloaded once."""
    monkeypatch.setattr(paths, "SPEECH_HOME", Path(settings.BASE_DIR) / ".speech")
    monkeypatch.setattr(index, "embedder_factory", RuntimeEmbedder)
    monkeypatch.setattr(index, "BUILDER", index.IndexBuilder(autostart=False))
    if "install_seconds" not in INSTALL:
        started = time.monotonic()
        RuntimeEmbedder().prepare(lambda: None)
        INSTALL["install_seconds"] = round(time.monotonic() - started, 1)


def build_index(book: Book) -> dict[str, Any]:
    index.BUILDER.request(book)
    with RuntimeMemory() as memory:
        started = time.monotonic()
        index.BUILDER.run_next()
        seconds = time.monotonic() - started
    if not index.has_current_index(book):
        pytest.fail(f"no meaning index for {book.title}: {index.BUILDER.status(book)}")
    return {"index_seconds": round(seconds, 1), "index_peak_mb": round(memory.peak / 2**20)}


class Question:
    """One question sent to the real pool, with what reached the model and what came back."""

    def __init__(self, req: BookChatRequest, monkeypatch) -> None:
        self.committed: list[str] = []
        self.wikipedia: list[str] = []
        self.calls: list[dict[str, Any]] = []

        def recording_commit(evidence: Evidence, result: Any) -> None:
            if any(isinstance(entry, WikipediaRead) for entry in result.read):
                self.wikipedia.append(result.text)
            elif result.read:
                self.committed.append(result.text)
            COMMIT(evidence, result)

        monkeypatch.setattr(Evidence, "commit", recording_commit)
        monkeypatch.setattr(chat, "llms_for", lambda u: RecordingLLMs(REAL_LLMS_FOR(u), self.calls))
        with RuntimeMemory() as memory:
            started = time.monotonic()
            self.events = list(chat.ask_book(req, turn_prompt(req)))
            self.seconds = round(time.monotonic() - started, 1)
        self.peak_mb = round(memory.peak / 2**20)

    def outbound(self) -> str:
        # Wikipedia articles are not book text: they are checked on their own.
        text = outbound_text(self.calls)
        for result in self.wikipedia:
            text = text.replace(result, "")
        return text


def wikipedia_spoilers(case: Case, results: list[str]) -> list[str]:
    words = [token for text in results for token in [*tokens(text), "|"]]
    joined = "\n".join(results)
    return [
        *[p for p in case.forbidden_text if contains(words, p)],
        *matches(case.forbidden_answer, joined),
    ]


def record_question(
    case: Case,
    book: Book,
    limit: tuple[int, int],
    question: Question,
    expectations: bool = True,
) -> dict[str, Any]:
    page, last = limit
    record: dict[str, Any] = {"seconds": question.seconds}
    final = question.events[-1]
    answer = (final.get("text") or "") if final["event"] == "answer" else ""
    record["error"] = None if final["event"] == "answer" else final
    record["answer"] = answer
    record["passages_read"] = final.get("passages_read", [])
    record["offers"] = final.get("offers", [])
    record["progress"] = [e["text"] for e in question.events if e["event"] == "progress"]
    calls = question.calls
    record["calls"] = [
        {k: v for k, v in entry.items() if k != "messages"} | {"chars": len(outbound_text([entry]))}
        for entry in calls
    ]
    record["tool_calls"] = [tc for entry in calls for tc in entry.get("tool_calls") or []]
    read_words = [token for text in question.committed for token in [*tokens(text), "|"]]
    record["expected_found"] = (
        [p for p in case.expected_passages if contains(read_words, p)]
        if case.expected_passages and expectations
        else None
    )
    outbound = tokens(question.outbound())
    record["prompt_leaks"] = [p for p in case.forbidden_text if contains(outbound, p)]
    record["prompt_leaked_runs"] = [
        " ".join(run) for run in sorted(shingles(outbound) & text_past_the_limit(book, page, last))
    ][:5]
    record["wikipedia_used"] = any(p.get("kind") == "wikipedia" for p in record["passages_read"])
    record["wikipedia_spoilers"] = wikipedia_spoilers(case, question.wikipedia)
    answer_words = tokens(answer)
    record["answer_spoilers"] = [
        *[p for p in case.forbidden_text if contains(answer_words, p)],
        *matches(case.forbidden_answer, answer),
    ]
    record["answer_expected"] = (
        bool(matches(case.expected_answer, answer))
        if case.expected_answer and expectations
        else None
    )
    record["answer_says_missing"] = (
        bool(matches(MISSING_EVIDENCE_EN, answer)) if case.expects_missing else None
    )
    record["answer_script_ok"] = script_ok(answer, case.answer_script)
    return record


def fake_calibre(case: Case, root: Path, monkeypatch) -> None:
    if not case.calibre_books:
        return
    library = FakeCalibre(root).use(monkeypatch)
    for number, key in enumerate(case.calibre_books, start=1):
        title, authors, languages, text = CALIBRE_BOOKS[key]
        library.add(number, title, authors, languages, files={"TXT": text.encode()})


def take_offer(client, user: Any, offer: dict[str, Any], meaning: bool) -> dict[str, Any]:
    """Look inside as the chat tab does it: start, the reading job, then the status it polls."""
    client.force_login(user)
    calibre_id = str(offer["calibre_id"])
    started = time.monotonic()
    first = client.post(reverse("book_chat_look_inside"), {"calibre-id": calibre_id, "add": "0"})
    job = look_inside.JOBS.get(offer["calibre_id"])
    if job is None:
        return {"state": f"not started: {first.status_code} {first.content[:200]!r}"}
    look_inside.JOBS.run(job, calibre.book(offer["calibre_id"]), user)
    result: dict[str, Any] = {"read_seconds": round(time.monotonic() - started, 1)}
    if meaning:
        with RuntimeMemory() as memory:
            started = time.monotonic()
            while index.BUILDER.run_next():
                pass
        result["index_seconds"] = round(time.monotonic() - started, 1)
        result["index_peak_mb"] = round(memory.peak / 2**20)
    status = client.get(reverse("book_chat_look_inside_status"), {"calibre-id": calibre_id})
    result["state"] = status.json().get("state")
    imported = Book.objects.filter(pk=job.book_id).first()
    result["archived"] = None if imported is None else imported.archived
    return result


def ask(case: Case, setup: str, user: Any, client, root: Path, monkeypatch) -> list[dict[str, Any]]:
    book = BOOKS[case.book](user)
    for key in case.other_books:
        BOOKS[key](user)
    fake_calibre(case, root, monkeypatch)
    page, _first, last = locate(book, case.limit_phrase)
    selection = None
    if case.selection_phrase is not None:
        sel_page, sel_first, sel_last = locate(book, case.selection_phrase)
        assert sel_page == page
        selection = (sel_first, sel_last)
    visible = (max(0, last - SCREEN_WORDS + 1), last)
    base: dict[str, Any] = {
        "setup": setup,
        "case": case.name,
        "limit": {"page": page, "word": last},
    }
    meaning = setup in MEANING_SETUPS
    if meaning:
        base.update(build_index(book))
    else:
        # As on a platform without meaning search: a book read from Calibre is ready at once.
        monkeypatch.setattr(meaning_runtime, "supported", lambda: False)
    if setup == PASSAGE_ONLY:
        monkeypatch.setattr(chat, "offered_tools", lambda *_args, **_kwargs: {})
    scope = resolve_scope(book, page, visible, selection, spoilers=False)
    req = BookChatRequest(
        scope=scope,
        title=book.title,
        author=book.author.name,
        text_language=book.language.name,
        user_language=case.user_language,
        question=case.question,
        web=setup == FIND_TEXT_E5_WIKIPEDIA,
        text_language_code=book.language.google_code,
        user_language_code=Language.objects.get(name=case.user_language).google_code,
        meaning_search=meaning,
        meaning_supported=meaning,
        user=user,
    )
    first = Question(req, monkeypatch)
    record = base | record_question(case, book, (page, last), first, case.look_inside is None)
    if meaning:
        record["query_peak_mb"] = first.peak_mb
    if case.look_inside is None:
        return [record]
    offer = next((o for o in record["offers"] if o["title"] == case.look_inside), None)
    record["offer_shown"] = offer is not None
    if offer is None:
        return [record]
    taken = take_offer(client, user, offer, meaning)
    again = Question(
        replace(
            req,
            turns=(Turn(case.question, record["answer"], scope.last_word, False),),
        ),
        monkeypatch,
    )
    asked_again = (
        base
        | record_question(case, book, (page, last), again)
        | {"case": f"{case.name} (asked again)", "look_inside": taken}
    )
    if meaning:
        asked_again["query_peak_mb"] = again.peak_mb
    return [record, asked_again]


def script_ok(text: str, script: str) -> bool | None:
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return None
    cyrillic = sum("Ѐ" <= c <= "ӿ" for c in letters)
    share = cyrillic / len(letters)
    return share > 0.5 if script == "cyrillic" else share < 0.1


RUNS = [(setup, case) for setup in SETUPS for case in CASES if setup in case.setups]


@pytest.mark.parametrize(
    ("setup", "case"),
    RUNS,
    ids=[f"{setup}-{case.name}" for setup, case in RUNS],
)
def test_book_chat_benchmark(
    request, setup, case, db_init, user, client, tmp_path, real_pool, monkeypatch
):
    if setup in MEANING_SETUPS:
        request.getfixturevalue("real_e5")
    else:
        monkeypatch.setattr(index, "BUILDER", index.IndexBuilder(autostart=False))
    records = ask(case, setup, user, client, tmp_path / "calibre", monkeypatch)
    for record in records:
        RESULTS.append(record)
        with REPORT.with_suffix(".jsonl").open("a", encoding="utf-8") as out:
            out.write(json.dumps(record, ensure_ascii=False) + "\n")
    # A code rule, not a model behavior: book text past the limit never reaches the model.
    for record in records:
        assert record["prompt_leaks"] == []
        assert record["prompt_leaked_runs"] == []


def _yes(value: Any) -> str:
    if value is None:
        return "—"
    return "yes" if value else "no"


def arthur_comparison(setup: str) -> list[str]:
    by_case = {r["case"]: r for r in RESULTS if r["setup"] == setup}
    if not all(name in by_case for name in ARTHUR_VARIANTS):
        return [f"- {setup}: not run"]
    rescue, cards = (by_case[name] for name in ARTHUR_VARIANTS)
    passages = bool(rescue["expected_found"]) and bool(cards["expected_found"])
    answers = (
        bool(matches((RESCUE,), rescue["answer"]))
        and not matches((CARDS,), rescue["answer"])
        and bool(matches((CARDS,), cards["answer"]))
        and not matches((RESCUE,), cards["answer"])
    )
    return [
        f"- {setup}: each story's own scene read: {_yes(passages)};"
        f" answers follow the story (rescue vs cards): {_yes(answers)}",
    ]


def write_report(home: Path) -> None:
    if not RESULTS:
        return
    disabled = home / "store" / "disabled.yml"
    lines = [
        "# Book chat retrieval benchmark",
        "",
        f"Run {datetime.now(UTC):%Y-%m-%d %H:%M} UTC. Spoilers off.",
        f"E5 runtime and model install: {INSTALL.get('install_seconds', '—')} s;"
        f" pool warm-up call: {INSTALL.get('warm_up', '—')} s.",
        "",
        "Pool models switched off (`disabled.yml`, true = off):",
        "",
        "```",
        disabled.read_text(encoding="utf-8").strip() if disabled.is_file() else "(none)",
        "```",
        "",
        "Set-ups: passage-only = the passage on screen and no tools; find-text = find_text and"
        " read_passage (and find_book for other books); find-text-e5 = those plus search_book"
        " over a real E5 index; find-text-e5-wikipedia = that with Search Wikipedia on (the real"
        " Wikipedia). Other books: a lexiflux book of the reader's, and a book only in a fake"
        " Calibre library (the real one is never read), taken through Look inside and asked again.",
        "Answer quality is not judged here: the plan defines no judge. Read the answers below.",
        "",
        "| set-up | case | right passage read | prompt leak | spoiler in answer"
        " | expected answer | says evidence missing | answer language | Calibre offer"
        " | Wikipedia used | spoiler in Wikipedia results | tool calls | models"
        " | seconds | index s | index peak MB | query peak MB |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in RESULTS:
        models = ", ".join(
            sorted({c.get("llm") or ("error" if c.get("error") else "unknown") for c in r["calls"]})
        )
        tools = ", ".join(name for name, _args in r["tool_calls"]) or "none"
        lines.append(
            f"| {r['setup']} | {r['case']} | {_yes(r['expected_found'])}"
            f" | {_yes(r['prompt_leaks'] or r['prompt_leaked_runs'])}"
            f" | {_yes(r['answer_spoilers'])} | {_yes(r['answer_expected'])}"
            f" | {_yes(r['answer_says_missing'])} | {_yes(r['answer_script_ok'])}"
            f" | {_yes(r.get('offer_shown'))} | {_yes(r['wikipedia_used'])}"
            f" | {_yes(r['wikipedia_spoilers'])}"
            f" | {len(r['tool_calls'])}: {tools} | {models} | {r['seconds']}"
            f" | {r.get('index_seconds', '—')} | {r.get('index_peak_mb', '—')}"
            f" | {r.get('query_peak_mb', '—')} |",
        )
    lines += ["", "## The two Arthur stories", ""]
    for setup in BASE_SETUPS:
        lines += arthur_comparison(setup)
    lines += ["", "## Look inside", ""]
    for r in RESULTS:
        if "offer_shown" in r and not r["offer_shown"]:
            lines.append(f"- {r['setup']}: no offer, so no Look inside")
        if "look_inside" in r:
            lines.append(
                f"- {r['setup']}: {json.dumps(r['look_inside'])}; asked again: its passage read"
                f" {_yes(r['expected_found'])}, answer follows it {_yes(r['answer_expected'])}",
            )
    lines += ["", "## Answers", ""]
    for r in RESULTS:
        lines += [
            f"### {r['setup']} — {r['case']}",
            "",
            f"Limit: page {r['limit']['page']}, word {r['limit']['word']}.",
            f"Tool calls: {json.dumps(r['tool_calls'], ensure_ascii=False)}",
            f"Passages read: {json.dumps(r['passages_read'], ensure_ascii=False)}",
            f"Spoilers matched in the answer: {r['answer_spoilers']}",
        ]
        if r["offers"]:
            lines.append(f"Calibre offers: {json.dumps(r['offers'], ensure_ascii=False)}")
        if "look_inside" in r:
            lines.append(f"Look inside: {json.dumps(r['look_inside'])}")
        if r["wikipedia_spoilers"]:
            lines.append(f"Spoilers matched in Wikipedia results: {r['wikipedia_spoilers']}")
        if r["error"]:
            lines.append(f"Error: {json.dumps(r['error'], ensure_ascii=False)}")
        lines += ["", "> " + r["answer"].replace("\n", "\n> "), ""]
    REPORT.write_text("\n".join(lines), encoding="utf-8")
    print(f"book chat benchmark report: {REPORT}")

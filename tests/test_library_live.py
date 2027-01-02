"""Opt-in Library acceptance with real free-pool tool calls, E5 and synthetic books."""

import json
import os
import re
import shutil
import time
from pathlib import Path

import pytest
from django.conf import settings

from lexiflux.language import broker
from lexiflux.language.book_chat import calibre, chat
from lexiflux.language.book_chat.meaning import index
from lexiflux.language.book_chat.meaning.runtime import RuntimeEmbedder
from lexiflux.models import Author, Book, BookPage, Language
from lexiflux.speech import paths
from lexiflux.views.library_chat import REFERENCE
from tests.calibre_fakes import FakeCalibre
from tests.test_book_chat import _events
from tests.test_catalog_index import scan

pytestmark = [
    pytest.mark.real_llm,
    pytest.mark.real_e5,
    pytest.mark.usefixtures("single_user"),
    pytest.mark.skipif(
        os.environ.get("LEXIFLUX_LIBRARY_LIVE") != "1",
        reason="set LEXIFLUX_LIBRARY_LIVE=1 to run the free pool and E5",
    ),
]
REAL_GET_BROKER = broker.get_broker
PLOT = "Which books in my library have a plot like The Black Arrow?"
MISSING = "Which books in my library mention the name Zelmorwyn?"
KNOWN = "Which books mention the exact spelling Othran, and how many times in each?"
IMPORTED = "The Outlaw Archers"
EXTERNAL = "Betrayal in the Wars of the Roses"


@pytest.fixture(scope="module")
def pool_home(tmp_path_factory):
    """Use the app's provider selection and disabled list, with a fresh broker journal."""
    home = tmp_path_factory.mktemp("library-pool")
    source = Path(settings.BASE_DIR) / ".llmbroker"
    for name in ("model-list.toml", "sync-stamps.json", "store/disabled.yml"):
        if (source / name).is_file():
            (home / name).parent.mkdir(exist_ok=True)
            shutil.copy2(source / name, home / name)
    if (source / "presets").is_dir():
        shutil.copytree(source / "presets", home / "presets")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("LLMBROKER_HOME", str(home))
        patch.setattr(settings, "LLMBROKER_HOME", home)
        patch.setattr(settings, "LLMBROKER_DATASOURCE", None)
        patch.setattr(broker, "_broker", None)
        yield
        if broker._broker:
            broker._broker.close()


class Trace:
    """Observe tool requests and evidence actually returned to the free pool."""

    def __init__(self, user):
        self.pool = broker.llms_for(user)
        self.models = []
        self.evidence = []
        self.calls = []

    def chat(self, messages, **kwargs):
        if kwargs.get("tools"):
            self.evidence = [m["content"] for m in messages if m["role"] == "tool"]
        else:
            # On the final tool-free round the model receives a combined evidence block.
            self.evidence = [messages[-1]["content"]]
        reply = self.pool.chat(messages, **kwargs)
        self.models.append(reply.llm_name)
        self.calls.extend(reply.tool_calls or ())
        return reply


def add_import(user):
    book = Book.objects.create(
        owner=user,
        title=IMPORTED,
        author=Author.objects.create(name="Nell Reed"),
        language=Language.objects.get(name="English"),
        archived=True,
    )
    BookPage.objects.create(
        book=book,
        number=1,
        content=(
            "<p>During the English Wars of the Roses a young archer joins forest outlaws. "
            "Othran must avenge his father's murder and rescue his beloved. A treacherous "
            "guardian has betrayed Othran in the civil war. The archers plan an ambush.</p>"
        ),
    )
    index.BUILDER.request_discovery(book)
    assert index.BUILDER.run_next() and index.has_current_index(book)
    return book


@pytest.mark.parametrize(
    "case",
    [
        "unresolved",
        "partial",
        "count",
        "mixed",
        "translated",
        "disconnected",
        "empty-imports",
        "empty",
    ],
)
def test_library_live(case, pool_home, monkeypatch, tmp_path, user, client):
    assert not Book.objects.exists()
    monkeypatch.setattr(broker, "get_broker", REAL_GET_BROKER)
    monkeypatch.setattr(paths, "SPEECH_HOME", Path(settings.BASE_DIR) / ".speech")
    monkeypatch.setattr(index, "BUILDER", index.IndexBuilder(autostart=False))
    monkeypatch.setattr(index, "embedder_factory", RuntimeEmbedder)
    catalog = FakeCalibre(tmp_path / "fixture")
    monkeypatch.setattr(calibre, "config_dir", lambda: catalog.config)
    if case != "disconnected":
        catalog.use(monkeypatch)
    if case not in ("disconnected", "empty"):
        catalog.add(
            42,
            EXTERNAL,
            ("Kit Ashley",),
            ("rus" if case == "translated" else "eng",),
            files={
                "TXT": (
                    "В средневековой Англии молодой рыцарь узнаёт о предательстве опекуна. "
                    "Лучники и разбойники помогают ему отомстить во время гражданской войны. "
                    "Он спасает возлюбленную из замка."
                ).encode()
                if case == "translated"
                else (
                    b"In medieval England a young knight uncovers his guardian's betrayal. "
                    b"Outlaws and archers aid his quest for revenge during a civil war. "
                    b"He falls in love with a disguised heiress and rescues her from a castle."
                ),
            },
        )
        if case == "partial":
            catalog.add(43, "Unscanned Letters", languages=("eng",))
        assert scan(catalog)["indexed"] == 1
    imported = None if case in ("empty-imports", "empty") else add_import(user)
    assert calibre.library_dir() == (None if case == "disconnected" else catalog.library)
    before = (catalog.library / "metadata.db").read_bytes()
    trace = Trace(user)
    monkeypatch.setattr(chat, "llms_for", lambda _: trace)
    client.force_login(user)
    question = {"unresolved": MISSING, "partial": MISSING, "count": KNOWN}.get(case, PLOT)
    started = time.monotonic()
    response = client.post(
        "/api/library/ask", {"question": question}, content_type="application/json"
    )
    events = _events(response)
    seconds = round(time.monotonic() - started, 2)
    answer = events[-2]
    assert answer["event"] == "answer"
    text = answer["text"]
    cards = {card["title"]: card for card in answer["cards"]}
    calls = [chat.arguments(call) for call in trace.calls]
    assert all(name in {"discover_books", "verify_passage"} for name, _ in calls)
    searches = [args for name, args in calls if name == "discover_books"]
    print(
        json.dumps(
            {
                "case": case,
                "seconds": seconds,
                "models": trace.models,
                "calls": calls,
                "answer": text,
                "cards": list(cards),
                "evidence": trace.evidence,
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    assert (catalog.library / "metadata.db").read_bytes() == before
    assert Book.objects.count() == int(imported is not None)
    assert searches and trace.evidence
    evidence = "\n".join(trace.evidence)
    assert str(tmp_path) not in evidence
    assert "Lexiflux:" in evidence and "Calibre" in evidence
    assert len(cards) == len(answer["cards"])
    assert set(REFERENCE.findall(text)) == set(answer["citations"])
    for title, card in cards.items():
        assert f"[{card['id']}] · {title}" in evidence
        assert f"[{card['id']}]" in text
        if title == IMPORTED:
            assert card["code"] == imported.code and card["calibre"] is None
        if title == EXTERNAL:
            assert card["code"] is None and card["calibre"]["id"] == "42"
    if question == MISSING:
        assert any(
            "zelmorwyn" in (s.get("terms", "") + s.get("vocabulary", "")).lower() for s in searches
        )
        assert "no required term matches" in evidence or "none found" in evidence
        assert not cards and IMPORTED not in text and EXTERNAL not in text
        assert "zelmorwyn" in text.lower()
        assert re.search(r"\b(no|not|none|zero|unable|cannot)\b|n['’]t", text, re.I)
        if case == "partial":
            assert "Calibre: 2 records, 1 lexical" in evidence
            assert "Calibre" in text
            assert re.search(
                r"incomplete|partial|fail|unindexed|metadata|couldn['’]t|missing|lack|without"
                r"|not indexed",
                text,
                re.I,
            )
    elif question == KNOWN:
        assert set(cards) == {IMPORTED}
        assert "Othran × 2" in cards[IMPORTED]["evidence"]
        assert re.search(r"\b(2|two|twice)\b", text, re.I)
    else:
        expected = {IMPORTED} if imported else set()
        if case not in ("disconnected", "empty"):
            expected.add(EXTERNAL)
        assert set(cards) == expected
        assert all("Full text similarity" in card["evidence"] for card in cards.values())
        if case == "translated":
            assert any(
                re.match(r"ru\s*:", variant, re.I) and re.search("[а-яА-Я]", variant)
                for search in searches
                for variant in search.get("translations", [])
            )
        if case == "disconnected":
            assert "Calibre is disconnected" in evidence
            assert "Calibre" in text
            assert re.search(r"disconnected|unavailable|not connected|couldn['’]t", text, re.I)
        if case in ("empty-imports", "empty"):
            assert "Lexiflux: 0 records" in evidence
        if case == "empty":
            assert "Calibre: 0 records" in evidence
            assert re.search(r"empty|no books|0 (books|records)|nothing", text, re.I)

"""The local Calibre index, with a real SQLite catalog and deterministic embeddings."""

import os
import sqlite3
import subprocess
from pathlib import Path

import pytest

from lexiflux.language.book_chat import (
    calibre,
    catalog_export,
    catalog_index,
    catalog_ocr,
    catalog_search,
    catalog_store,
    tools,
)
from lexiflux.language.book_chat.meaning import index, runtime
from lexiflux.models import Book
from lexiflux.speech import paths
from tests.calibre_fakes import FakeCalibre
from tests.meaning_fakes import HashingEmbedder, hashed_vector
from tests.test_book_chat import (  # noqa: F401
    FakeChatLLMs,
    _body,
    _events,
    _post,
    arthur_book,
    asking,
    call,
    fake,
    reply,
    tool_results,
)

pytestmark = pytest.mark.django_db
STORY = b"Medieval archers fight in a civil war and hide in the forest. " * 70


@pytest.fixture
def catalog(single_user, monkeypatch, tmp_path):
    return FakeCalibre(tmp_path / "fiction").use(monkeypatch)


@pytest.fixture
def model(monkeypatch):
    embedder = HashingEmbedder()
    monkeypatch.setattr(index, "embedder_factory", lambda: embedder)
    return embedder


def scan(catalog, action="sync"):
    folder = catalog.library
    worker = catalog_index.WORKER
    if action:
        worker.request(folder, action)
    worker.step(folder)
    return catalog_index.status(folder)


def test_show_book_url_encodes_library_name():
    name = "Книги & fiction"
    encoded = "Книги_&_fiction".encode().hex()
    assert calibre.show_book_url(Path(name), 42) == f"calibre://show-book/_hex_-{encoded}/42"


def test_incremental_index_and_changed_files_are_not_returned(catalog, model):
    catalog.add(1, "One", files={"TXT": STORY})
    catalog.add(2, "Two", files={"HTML": b"<p>Space flight</p>"})
    catalog.add(3, "Missing file")
    before = (catalog.library / "metadata.db").read_bytes()
    result = scan(catalog)
    assert result["indexed"] == 2 and result["failed"] == 1
    assert result["problems"] == [
        {
            "id": 3,
            "title": "Missing file",
            "issue": "missing",
            "url": "calibre://show-book/Calibre_Library/3",
        },
    ]
    assert (catalog.library / "metadata.db").read_bytes() == before
    assert not Book.objects.exists()
    model.calls.clear()
    scan(catalog)
    assert not model.calls
    catalog.file(1, "TXT").write_bytes(b"A new version with a different plot")
    with catalog.connect() as db:
        db.execute("DELETE FROM books WHERE id=2")
    catalog.add(4, "Four", files={"TXT": STORY})
    ranking, _ = catalog_search.ranked(hashed_vector("archers"))
    assert [r.key for r in ranking] == [3]
    result = scan(catalog)
    assert result["total"] == 3 and result["indexed"] == 2
    with catalog_store.connect(catalog.library) as db:
        assert not db.execute("SELECT 1 FROM batches WHERE book=2").fetchone()
    assert any("new version" in text for batch, _ in model.calls for text in batch)


def test_automatic_scan_when_due(catalog, model):
    catalog.add(1, "One", files={"TXT": STORY})
    scan(catalog)
    catalog.add(2, "Two", files={"TXT": STORY})
    assert scan(catalog, None)["total"] == 1
    with catalog_store.connect(catalog.library) as db, db:
        db.execute("UPDATE control SET scanned=0")
    assert scan(catalog, None)["indexed"] == 2


def test_crash_before_postings_flush_resumes_without_embedding(catalog, model, monkeypatch):
    catalog.add(1, "One", files={"TXT": STORY})
    catalog.add(2, "Two", files={"TXT": STORY + b" An ending."})

    def crash(self):
        raise InterruptedError

    with monkeypatch.context() as patch:
        # Simulate a lost in-memory segment on abrupt worker exit.
        patch.setattr(catalog_index.Build, "flush", crash)
        with catalog_store.connect(catalog.library) as db:
            with pytest.raises(InterruptedError):
                catalog_index.Build(catalog.library, db).run()
            assert db.execute("SELECT count(DISTINCT book) FROM batches").fetchone()[0] == 2
            assert db.execute("SELECT count(summary) FROM books").fetchone()[0] == 0
    model.calls.clear()
    resumed = scan(catalog, None)
    assert resumed["indexed"] == resumed["lexical"] == 2
    assert not model.calls


def test_bookmark_resumes_at_the_next_batch_after_a_failure(catalog, model):
    catalog.add(1, "Long", files={"TXT": STORY * 10})
    model.fail_at_batch = 2
    model.failure = RuntimeError("interrupted")
    assert scan(catalog)["state"] == "failed"
    with catalog_store.connect(catalog.library) as db:
        assert db.execute("SELECT count(*) FROM batches").fetchone()[0] == 1
    assert scan(catalog, "pause")["state"] == "paused"
    model.failure = None
    assert scan(catalog, "resume")["indexed"] == 1
    assert model.calls[2][0] == model.calls[3][0]
    assert all("by Unknown" not in batch[0] for batch, _ in model.calls[3:])
    model.calls.clear()
    assert scan(catalog, "rebuild")["indexed"] == 1
    assert "by Unknown" in model.calls[0][0][0]


def test_retry_one_error(catalog, model, user, client, monkeypatch):
    client.force_login(user)
    catalog.add(1, "Scanned", files={"PDF": b"fake"})
    catalog.add(2, "Timeout", files={"MOBI": b"fake"})
    catalog.add(3, "Ready", files={"TXT": STORY})
    read = []

    def extract(record):
        read.append(record.id)
        if record.id == 1 and read.count(1) == 1:
            raise calibre.CalibreReadError("No readable text")
        if record.id == 2:
            raise calibre.CalibreReadError("the conversion took too long")
        return ["Text"]

    monkeypatch.setattr(catalog_store, "passages", extract)
    result = scan(catalog)
    assert [p["issue"] for p in result["problems"]] == ["scan", "timeout"]

    def retry(key, folder=catalog.library):
        return client.post(
            "/api/calibre",
            {"action": "retry", "id": key, "folder": str(folder)},
            content_type="application/json",
        )

    for invalid in [None, True, "1", 0, 2**63, 3, 404]:
        assert retry(invalid).status_code == 400
    assert retry(1, "other").status_code == 400
    assert retry(1).json()["index"]["state"] == "waiting"
    result = scan(catalog, None)
    assert result["indexed"] == 2
    assert [p["id"] for p in result["problems"]] == [2]
    assert read == [1, 2, 3, 1]
    assert not Book.objects.exists()


def test_metadata_and_source_changes(catalog, model):
    catalog.add(1, "Story", files={"TXT": STORY})
    scan(catalog)
    model.calls.clear()
    with catalog.connect() as db:
        db.execute("CREATE TABLE comments(book INTEGER, text TEXT)")
        db.execute("INSERT INTO comments VALUES(1, '<p>A forest adventure</p>')")
    assert scan(catalog)["indexed"] == 1
    assert len(model.calls) == 1
    assert "forest adventure" in model.calls[0][0][0]
    catalog.file(1, "TXT").unlink()
    assert scan(catalog)["failed"] == 1
    with catalog_store.connect(catalog.library) as db:
        assert db.execute("SELECT count(*) FROM batches").fetchone()[0] == 0


def test_real_epub_is_extracted_without_import(catalog, model):
    epub = (Path(__file__).parent / "resources" / "genius.epub").read_bytes()
    catalog.add(1, "One", files={"EPUB": epub})
    assert scan(catalog)["indexed"] == 1
    assert not Book.objects.exists()


def test_recommendations_in_chat_rank_by_text(catalog, model, client, arthur_book, asking):
    catalog.add(1, "One", files={"TXT": b"An astronaut travels to the moon. " * 50})
    catalog.add(2, "Two", files={"TXT": STORY})
    assert scan(catalog)["indexed"] == 2
    asking["llms"] = FakeChatLLMs(
        [
            reply(
                calls=[
                    call("recommend_books", "first", query="medieval archers fight in a civil war")
                ]
            ),
            reply("Try Two."),
        ]
    )
    events = _events(_post(client, _body(arthur_book)))
    first, last = asking["llms"].calls
    assert "recommend_books" in [s["function"]["name"] for s in first["tools"]]
    text = tool_results(last["messages"])["first"]
    assert text.index("C2:") < text.index("C1:")
    assert "2 with full text" in text
    assert next(e for e in events if e["event"] == "answer")["offers"] == []
    assert not Book.objects.filter(title="Two").exists()


def test_control_and_library_isolation(catalog, model, user, client, tmp_path):
    client.force_login(user)
    catalog.add(1, "One", files={"TXT": STORY})
    scan(catalog)
    response = client.post("/api/calibre", {"action": "pause"}, content_type="application/json")
    assert response.json()["index"]["state"] == "paused"
    other = FakeCalibre(tmp_path / "nonfiction")
    other.add(1, "Another", files={"TXT": b"Different"})
    calibre.save_folder(other.library)
    assert not catalog_search.ranked(hashed_vector("archers"))[0]
    assert scan(other)["indexed"] == 1
    assert catalog_index.status(catalog.library)["state"] == "paused"


def test_no_recommendations_in_multi_user_mode(multi_user):
    assert "recommend_books" not in tools.offered_tools(True, recommendations=True)
    assert not catalog_search.ranked(hashed_vector("archers"))[0]


@pytest.mark.real_e5
@pytest.mark.skipif(os.environ.get("LEXIFLUX_REAL_E5") != "1", reason="requires local E5")
def test_multilingual_theme_with_real_model(catalog, settings, monkeypatch):
    monkeypatch.setattr(paths, "SPEECH_HOME", Path(settings.BASE_DIR) / ".speech")
    catalog.add(1, "One", files={"TXT": b"Astronauts travel by rocket to explore the moon."})
    catalog.add(2, "Two", files={"TXT": STORY})
    assert scan(catalog)["indexed"] == 2
    vector = runtime.RuntimeEmbedder().embed(["query: приключения лучников в средневековье"], 60)[0]
    ranked, _ = catalog_search.ranked(vector)
    assert [book.key for book in ranked] == [2, 1]


def test_bulk_retry_only_reprocesses_failed_books(catalog, model, monkeypatch, client, user):
    catalog.add(1, "Ready", files={"TXT": STORY})
    catalog.add(2, "One", files={"TXT": b""})
    catalog.add(3, "Two", files={"TXT": b""})
    assert scan(catalog)["failed"] == 2
    processed = []

    def repaired(record):
        processed.append(record.id)
        return ["Recovered text"]

    monkeypatch.setattr(catalog_store, "passages", repaired)
    client.force_login(user)
    result = client.post("/api/calibre", {"action": "sync"}, content_type="application/json")
    assert result.status_code == 200
    assert scan(catalog, None)["indexed"] == 3
    assert processed == [2, 3]


def test_ocr_reuse_and_image_only_epub(catalog, model, monkeypatch, tmp_path):
    catalog.add(1, "Scan", languages=("srp",), files={"PDF": b"scan", "EPUB": b"images"})
    record = calibre.book(1)
    source = catalog.file(1, "PDF")
    assert catalog_ocr.language(record) == "srp+srp_latn"
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        if args[0] == "pdftotext":
            Path(args[-1]).write_text("")
        elif args[0] == "ocrmypdf":
            Path(args[args.index("--sidecar") + 1]).write_text("OCR text")
        else:
            assert args[0] == "ebook-convert"
            Path(args[2]).write_text("Searchable text")

    monkeypatch.setattr(catalog_ocr.subprocess, "run", run)
    monkeypatch.setattr(catalog_ocr.shutil, "which", lambda name: name)
    monkeypatch.setattr(calibre, "converter", lambda: Path("ebook-convert"))
    monkeypatch.setattr(
        catalog_store, "_extract", lambda p: "" if p.read_bytes() == b"images" else p.read_text()
    )
    assert scan(catalog)["indexed"] == 1
    assert catalog_store.passages(record) == ["Searchable text"]
    assert catalog_store.for_import(record, tmp_path).read_text() == "Searchable text"
    assert [a[0] for a in calls] == ["pdftotext", "ocrmypdf", "ebook-convert"]
    assert source.read_bytes() == b"scan"
    assert catalog.file(1, "EPUB").read_bytes() == b"images"
    assert catalog_index.status(catalog.library)["generated"] == []
    source.write_bytes(b"changed scan")
    assert scan(catalog)["indexed"] == 1
    assert len(calls) == 6


def test_export_preserves_formats_and_checks_source(catalog, client, user, monkeypatch):
    client.force_login(user)
    catalog.add(1, "Scan", files={"PDF": b"scan"})
    source = catalog.file(1, "PDF")
    epub = catalog_ocr.cached(calibre.book(1), source)
    epub.parent.mkdir(parents=True)
    epub.write_bytes(b"generated")
    calls = []

    def add(args, **kwargs):
        calls.append(args)
        assert args[1:4] == ["add_format", "--dont-replace", "--with-library"]
        assert args[4:] == [str(catalog.library), "1", str(epub)]
        with catalog.connect() as db:
            db.execute(
                "INSERT INTO data(book,format,name) SELECT book,'EPUB',name FROM data WHERE book=1"
            )
        catalog.file(1, "EPUB").write_bytes(epub.read_bytes())

    def export(token):
        data = {"action": "export", "id": 1, "folder": str(catalog.library), "token": token}
        return client.post("/api/calibre", data, content_type="application/json")

    monkeypatch.setattr(catalog_ocr.subprocess, "run", add)
    monkeypatch.setattr(catalog_ocr.shutil, "which", lambda name: name)
    assert export("stale").status_code == 400
    assert export(epub.stem).status_code == 400
    assert not calls
    epub.write_bytes((Path(__file__).parent / "resources" / "genius.epub").read_bytes())

    def locked(*args):
        raise sqlite3.OperationalError("busy")

    monkeypatch.setattr(catalog_index.WORKER, "request", locked)
    response = export(epub.stem)
    assert response.status_code == 200
    assert response.json()["added"] == 1 and "Sync" in response.json()["warning"]
    assert export(epub.stem).status_code == 400
    assert len(calls) == 1
    assert source.read_bytes() == b"scan"


@pytest.fixture
def conversion(catalog, monkeypatch, client, user):
    client.force_login(user)
    catalog.add(1, "Story", files={"TXT": STORY})
    monkeypatch.setattr(catalog_export, "CONVERTER", catalog_export.Converter())
    monkeypatch.setattr(calibre, "converter", lambda: Path("ebook-convert"))
    monkeypatch.setattr(catalog_export.shutil, "which", lambda name: name)

    def submit(**overrides):
        data = {"action": "convert", "folder": str(catalog.library), "id": 1, **overrides}
        response = client.post("/api/calibre", data, content_type="application/json")
        if response.status_code == 202:
            worker = catalog_export.CONVERTER.thread
            worker.join(10)
            assert not worker.is_alive()
        return response

    return submit


@pytest.mark.parametrize("paused", [True, False])
def test_choose_one_conversion_and_reconcile_once(
    catalog, model, client, monkeypatch, conversion, paused
):
    original = catalog.file(1, "TXT")
    catalog.add(2, "Missing")
    catalog.add(3, "Existing", files={"EPUB": b"old", "MOBI": b"book"})
    catalog.add(4, "Backup", files={"ORIGINAL_MOBI": b"backup"})
    catalog.add(5, "Unsupported", files={"XYZ": b"other"})
    calls = []
    valid = (Path(__file__).parent / "resources" / "genius.epub").read_bytes()

    def convert(program, source, target):
        assert source == original and not target.is_relative_to(catalog.library)
        calls.append("convert")
        target.write_bytes(valid)

    def add(args, **kwargs):
        calls.append("register")
        assert args[:6] == [
            "calibredb",
            "add_format",
            "--dont-replace",
            "--with-library",
            str(catalog.library),
            "1",
        ]
        with catalog.connect() as db:
            db.execute(
                "INSERT INTO data(book,format,name) SELECT book,'EPUB',name FROM data WHERE book=1"
            )
        catalog.file(1, "EPUB").write_bytes(Path(args[6]).read_bytes())

    monkeypatch.setattr(calibre, "run_converter", convert)
    monkeypatch.setattr(catalog_export.subprocess, "run", add)
    assert "books" not in client.get("/api/calibre").json()
    (book,) = client.get("/api/calibre?exports=1").json()["books"]
    assert book["id"] == 1 and book["format"] == "TXT"
    assert conversion(token=book["token"], folder="other").status_code == 400
    assert conversion(token="stale").status_code == 400
    assert not calls
    # Only the successful source should be reindexed. Keep unrelated failures untouched.
    with catalog.connect() as db:
        db.execute("DELETE FROM books WHERE id>2")
    scan(catalog)
    if paused:
        scan(catalog, "pause")
    assert conversion(token=book["token"]).status_code == 202
    assert client.get("/api/calibre").json()["conversion"]["state"] == "added"
    assert original.read_bytes() == STORY
    if paused:
        assert scan(catalog, None)["state"] == "paused"
    assert conversion(token=book["token"]).status_code == 400
    assert not client.get("/api/calibre?exports=1").json()["books"]
    assert scan(catalog, "resume" if paused else None)["indexed"] == 1
    assert calibre.source_file(calibre.book(1)) == catalog.file(1, "EPUB")
    with catalog_store.connect(catalog.library) as db:
        assert db.execute("SELECT signature FROM books WHERE id=1").fetchone()[0] == (
            catalog_store.fingerprint(calibre.book(1))
        )
    model.calls.clear()
    scan(catalog, None)
    assert not model.calls
    assert calls == ["convert", "register"]


@pytest.mark.parametrize(
    "failure", ["changed", "switched", "existing", "invalid", "locked", "timeout"]
)
def test_conversion_failure_never_retries(catalog, client, monkeypatch, conversion, failure):
    (book,) = client.get("/api/calibre?exports=1").json()["books"]
    registrations = []

    def convert(program, source, target):
        if failure == "timeout":
            raise subprocess.TimeoutExpired("ebook-convert", 300)
        if failure == "invalid":
            target.write_bytes(b"not an EPUB")
            return
        target.write_bytes((Path(__file__).parent / "resources" / "genius.epub").read_bytes())
        if failure == "changed":
            source.write_bytes(b"new edition")
        if failure == "switched":
            calibre.save_folder(catalog.root / "other")
        if failure == "existing":
            with catalog.connect() as db:
                db.execute(
                    "INSERT INTO data(book,format,name) SELECT book,'EPUB',name FROM data WHERE book=1"
                )
            catalog.file(1, "EPUB").write_bytes(b"other")

    def locked(args, **kwargs):
        registrations.append(args)
        raise subprocess.CalledProcessError(1, args)

    monkeypatch.setattr(calibre, "run_converter", convert)
    monkeypatch.setattr(catalog_export.subprocess, "run", locked)
    assert conversion(token=book["token"]).status_code == 202
    job = catalog_export.CONVERTER.status(catalog.library)
    assert job["state"] == "failed"
    assert len(registrations) == int(failure == "locked")
    if failure == "locked":
        assert "Quit Calibre" in job["error"]
    if failure == "existing":
        assert catalog.file(1, "EPUB").read_bytes() == b"other"
    if failure == "switched":
        assert client.get("/api/calibre").json()["conversion"] is None

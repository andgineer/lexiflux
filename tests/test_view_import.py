"""Adding a book: what is refused at once, and what the import in the background leaves."""

import threading
import uuid
from pathlib import Path
from unittest.mock import patch

import allure
import pytest
import requests
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse

from lexiflux.ebook.book_loader_plain_text import BookLoaderPlainText
from lexiflux.ebook.import_jobs import FAILED, READY, WORKING, ImportJobs
from lexiflux.models import APIToken, Book, BookPage
from lexiflux.views import import_views
from tests.conftest import html_response

pytestmark = [
    pytest.mark.django_db,
    allure.epic("Pages endpoints"),
    allure.feature("Book import"),
]

STORY = "Marta climbed the lighthouse stairs every evening to look at the sea."
PAGE = f"""
<html><head><title>The Keeper</title></head><body>
  <nav><a href="/menu">Menu of the site</a></nav>
  <article><h1>The Keeper</h1><p>{STORY}</p><p>{STORY}</p></article>
</body></html>
"""


@pytest.fixture(autouse=True)
def jobs(monkeypatch) -> ImportJobs:
    jobs = ImportJobs(in_background=False)
    monkeypatch.setattr(import_views, "JOBS", jobs)
    return jobs


@pytest.fixture
def reader(client, approved_user) -> Client:
    client.force_login(approved_user)
    return client


@pytest.fixture
def web(monkeypatch) -> list[str]:
    asked = []

    def get(url, **_kwargs):
        asked.append(url)
        return html_response(PAGE)

    monkeypatch.setattr(requests, "get", get)
    return asked


def add(client, **fields):
    fields.setdefault("id", str(uuid.uuid4()))
    return client.post(reverse("import_book"), fields)


def pasted(text: str) -> SimpleUploadedFile:
    return SimpleUploadedFile("pasted", text.encode())


def state(client, job_id):
    return client.get(reverse("import_state", kwargs={"job_id": job_id}))


def new_book(response) -> Book:
    assert response.status_code == 200
    answer = response.json()
    assert (answer["state"], answer["error"], answer["fields"]) == (READY, "", {})
    return Book.objects.get(pk=answer["book"])


class TestWhatIsImported:
    @pytest.mark.parametrize(
        "name, content",
        [
            ("Tide - Ada Bell.txt", STORY.encode()),
            ("Tide - Ada Bell.HTML", f"<p>{STORY}</p>".encode()),
        ],
    )
    def test_a_file(self, reader, approved_user, name, content):
        book = new_book(add(reader, importType="file", file=SimpleUploadedFile(name, content)))

        assert (book.title, book.author.name) == ("Tide", "Ada Bell")
        assert "lighthouse stairs" in book.pages.first().content
        assert (book.owner, book.public) == (approved_user, False)
        listed = reader.get(reverse("api_library")).json()["books"]
        assert [item["id"] for item in listed] == [book.pk]

    def test_an_epub_with_its_pictures(self, reader):
        content = Path("tests/resources/genius.epub").read_bytes()
        file = SimpleUploadedFile("genius.epub", content)
        book = new_book(add(reader, importType="file", file=file))
        assert book.pages.count() > 1
        assert book.images.exists()

    def test_a_large_file_is_still_there_after_the_request(self, reader, settings):
        settings.FILE_UPLOAD_MAX_MEMORY_SIZE = 10
        file = SimpleUploadedFile("Tide.txt", STORY.encode())
        book = new_book(add(reader, importType="file", file=file))
        assert "lighthouse stairs" in book.pages.first().content

    @pytest.mark.parametrize("cleaning, menu", [("minimal", True), ("aggressive", False)])
    def test_a_web_page(self, reader, web, cleaning, menu):
        url = "https://example.com/keeper"
        book = new_book(add(reader, importType="url", url=f" {url} ", cleaning_level=cleaning))

        text = "".join(book.pages.values_list("content", flat=True))
        assert web == [url]
        assert "The Keeper" in book.title
        assert STORY in text
        assert ("Menu of the site" in text) is menu

    @pytest.mark.parametrize("level", ["moderate", None])
    def test_a_web_page_is_cleaned_moderately_by_default(self, reader, web, level):
        fields = {} if level is None else {"cleaning_level": level}
        with patch.object(import_views, "BookLoaderURL", wraps=import_views.BookLoaderURL) as made:
            new_book(add(reader, importType="url", url="https://example.com/keeper", **fields))
        made.assert_called_once_with("https://example.com/keeper", cleaning_level="moderate")

    @pytest.mark.parametrize("format_, shown", [("txt", "&lt;b&gt;"), ("html", "<b>")])
    def test_pasted_text(self, reader, format_, shown):
        text = pasted(f"<b>{STORY}</b>")
        fields = {"pasted_content": text, "paste_format": format_}
        book = new_book(add(reader, importType="paste", **fields))
        assert shown in book.pages.first().content
        assert STORY in book.pages.first().content

    def test_a_pasted_text_longer_than_django_takes_in_a_field(self, reader, settings):
        settings.DATA_UPLOAD_MAX_MEMORY_SIZE = 1000
        book = new_book(add(reader, importType="paste", pasted_content=pasted(STORY * 100)))
        assert book.pages.exists()


class TestWhatIsRefused:
    @pytest.mark.parametrize(
        "fields, field, message",
        [
            ({}, "file", "No file provided"),
            (
                {"file": SimpleUploadedFile("test.pdf", b"content")},
                "file",
                "Unsupported file format for test.pdf",
            ),
            ({"importType": "url", "url": ""}, "url", "No URL provided"),
            ({"importType": "url", "url": "not-a-valid-url"}, "url", "Invalid URL format"),
            ({"importType": "url", "url": "ftp://example.com/a"}, "url", "Invalid URL format"),
            (
                {"importType": "url", "url": "https://example.com", "cleaning_level": "x"},
                "cleaning_level",
                "Unknown cleaning level: x",
            ),
            ({"importType": "paste"}, "pasted_content", "Choose a file, or paste a link or text"),
            (
                {"importType": "paste", "pasted_content": pasted("  \n\t ")},
                "pasted_content",
                "Choose a file, or paste a link or text",
            ),
            ({"importType": "unknown"}, "importType", "Unknown import type: unknown"),
        ],
    )
    def test_at_once_with_the_field(self, reader, fields, field, message):
        response = add(reader, **fields)
        assert response.status_code == 400
        assert response.json() == {"error": message, "fields": {field: message}}
        assert not Book.objects.exists()

    def test_without_an_id(self, reader):
        assert add(reader, id="7").status_code == 400

    def test_get(self, reader):
        response = reader.get(reverse("import_book"))
        assert response.status_code == 405
        assert "Method GET not allowed" in response.json()["error"]

    def test_without_a_session(self, client):
        for response in (add(client), state(client, uuid.uuid4())):
            assert response.status_code == 401
            assert response.json()["error"]

    def test_without_the_csrf_token(self, approved_user):
        client = Client(enforce_csrf_checks=True)
        client.force_login(approved_user)
        file = SimpleUploadedFile("Tide.txt", STORY.encode())
        assert add(client, file=file).status_code == 403
        assert not Book.objects.exists()


class TestImportsThatFail:
    def test_a_page_that_does_not_load(self, reader, monkeypatch):
        def get(*_args, **_kwargs):
            raise requests.ConnectionError("no route to example.com")

        monkeypatch.setattr(requests, "get", get)
        answer = add(reader, importType="url", url="https://example.com/a").json()

        message = "The page could not be loaded: no route to example.com"
        assert (answer["state"], answer["book"]) == (FAILED, None)
        assert answer["fields"] == {"url": message}
        assert state(reader, answer["id"]).json() == answer

    def test_leaves_no_half_made_book_and_no_file(self, reader, tmp_path, monkeypatch):
        monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
        with patch.object(BookPage.objects, "bulk_create", side_effect=ValueError("Broken page")):
            answer = add(reader, file=SimpleUploadedFile("Tide.txt", STORY.encode())).json()

        assert answer["fields"] == {"file": "Broken page"}
        assert not Book.objects.exists()
        assert list(tmp_path.iterdir()) == []


class TestJobs:
    def test_a_request_sent_twice_adds_one_book(self, reader):
        job_id = str(uuid.uuid4())
        first = add(reader, id=job_id, importType="paste", pasted_content=pasted(STORY))
        second = add(reader, id=job_id, importType="paste", pasted_content=pasted(STORY))
        assert first.json() == second.json() == state(reader, job_id).json()
        assert Book.objects.count() == 1

    def test_a_restarted_server_knows_what_was_added(self, reader, monkeypatch):
        job_id = str(uuid.uuid4())
        first = add(reader, id=job_id, importType="paste", pasted_content=pasted(STORY)).json()
        assert first["state"] == READY

        monkeypatch.setattr(import_views, "JOBS", ImportJobs(in_background=False))
        assert state(reader, job_id).json() == first
        again = add(reader, id=job_id, importType="paste", pasted_content=pasted(STORY))
        assert again.json() == first
        assert Book.objects.count() == 1

        other = get_user_model().objects.create_user("other", "other@example.com", "password")
        reader.force_login(other)
        assert state(reader, job_id).status_code == 404

    def test_another_reader_does_not_see_it(self, reader):
        job_id = add(reader, importType="paste", pasted_content=pasted(STORY)).json()["id"]
        other = get_user_model().objects.create_user("other", "other@example.com", "password")
        reader.force_login(other)
        assert state(reader, job_id).status_code == 404

    def test_an_unknown_one(self, reader):
        assert state(reader, uuid.uuid4()).status_code == 404

    def test_goes_on_after_the_answer(self):
        jobs = ImportJobs()
        gate = threading.Event()
        done = threading.Event()

        def work() -> Book:
            gate.wait(10)
            done.set()
            return Book(pk=7)

        job_id = uuid.uuid4()
        assert jobs.start(1, job_id, "file", work).state == WORKING
        assert jobs.get(1, job_id).state == WORKING
        gate.set()
        assert done.wait(10)
        for thread in threading.enumerate():
            if thread.name == "lexiflux-import":
                thread.join(10)
        assert (jobs.get(1, job_id).state, jobs.get(1, job_id).book_id) == (READY, 7)


class TestCalibreToken:
    def test_a_new_one_replaces_the_old(self, reader, approved_user):
        url = reverse("generate_api_token")
        body = {"name": "Calibre Plugin"}
        first = reader.post(url, body, content_type="application/json").json()["token"]
        second = reader.post(url, body, content_type="application/json").json()["token"]
        assert first != second
        assert [token.token for token in APIToken.objects.filter(user=approved_user)] == [second]

    def test_without_a_session(self, client):
        assert client.post(reverse("generate_api_token")).status_code == 401


def test_loaders_keep_the_book_they_made(db_init):
    with patch.object(BookPage.objects, "bulk_create", side_effect=ValueError("Broken page")):
        loader = BookLoaderPlainText("tests/resources/alice_adventure_in_wonderland.txt")
        with pytest.raises(ValueError, match="Broken page"):
            loader.create(None)
    assert loader.book == Book.objects.get()

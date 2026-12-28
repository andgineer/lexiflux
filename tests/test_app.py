"""The app's page, its service worker and the data it takes to the device."""

import json
from datetime import timedelta

import allure
import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from lexiflux.models import Author, Book, BookImage, BookPage, DevicePlace, Language, ReadingLoc
from lexiflux.views import app_views

pytestmark = [
    pytest.mark.django_db,
    allure.epic("Pages endpoints"),
    allure.feature("App"),
]


@pytest.fixture
def build(tmp_path, settings):
    settings.WEBAPP_DIR = tmp_path
    (tmp_path / "index.html").write_text("<title>Lexiflux</title>")
    (tmp_path / "sw.js").write_text("// worker")
    return tmp_path


@pytest.fixture
def stranger(db_init):
    return get_user_model().objects.create_user("stranger", "stranger@example.com", "password")


def new_book(title, owner, pages=("<p>One two</p>",), language="English", **fields):
    author, _ = Author.objects.get_or_create(name="Ada Bell")
    book = Book.objects.create(
        title=title,
        author=author,
        language=Language.objects.get(name=language),
        owner=owner,
        **fields,
    )
    for number, content in enumerate(pages, start=1):
        BookPage.objects.create(book=book, number=number, content=content)
    return book


def text_url(book):
    return reverse("book_text", kwargs={"book_code": book.code})


def listed(client):
    return {book["title"]: book for book in client.get(reverse("api_library")).json()["books"]}


class TestAppPage:
    @pytest.mark.parametrize(
        "path",
        [
            "/",
            "/library",
            "/library/add",
            "/library/edit/1?added",
            "/library/my-language",
            "/settings",
            "/settings/language/zh-CN",
            "/settings/language/de/article/7",
            "/settings/ai-keys",
            "/settings/anki",
            "/export",
            "/about",
            "/settings/export",
            "/settings/about",
            "/reader",
            "/reader?book-code=some-book",
        ],
    )
    def test_the_same_page_for_everybody(self, client, user, build, path):
        signed_out = client.get(path)
        client.force_login(user)
        signed_in = client.get(path)

        assert signed_out.status_code == signed_in.status_code == 200
        assert signed_in.content == signed_out.content == (build / "index.html").read_bytes()
        assert signed_in["Content-Type"].startswith("text/html")
        assert signed_in["Cache-Control"] == "no-cache"

    def test_the_service_worker_is_at_the_root_and_never_stale(self, client, build):
        response = client.get("/sw.js")

        assert response.content == b"// worker"
        assert response["Content-Type"].startswith("text/javascript")
        assert response["Cache-Control"] == "no-cache"

    def test_without_a_build_it_says_what_to_run(self, client, build):
        (build / "index.html").unlink()
        response = client.get("/library")

        assert response.status_code == 503
        assert "invoke buildjs" in response.content.decode()


class TestSignedOut:
    @pytest.mark.parametrize("path", ["/api/boot", "/api/library", "/api/books/some/text"])
    def test_401_json_and_no_redirect(self, client, path):
        response = client.get(path)

        assert response.status_code == 401
        assert response.json()["error"]

    def test_signing_in_leads_back_to_the_app(self, client, approved_user):
        page = client.get("/accounts/login/?next=/library").content.decode()
        assert 'name="next" value="/library"' in page

        form = {"username": approved_user.username, "password": "12345", "next": "/library"}
        approved_user.set_password("12345")
        approved_user.save()
        assert client.post(reverse("login"), form).url == "/library"
        assert client.post(reverse("login"), form | {"next": "https://evil.example/"}).url == (
            reverse("reader")
        )


class TestBoot:
    def test_the_reader_and_the_languages_of_their_books(self, client, approved_user, stranger):
        new_book("Mine", approved_user, language="Serbian")
        new_book("Theirs", stranger, language="French")
        client.force_login(approved_user)

        boot = client.get(reverse("boot")).json()

        assert boot["user"] == approved_user.id
        assert boot["user_language"] == "en"
        assert boot["single_user"] is False
        assert boot["version"]
        assert list(boot["languages"]) == ["sr"]
        serbian = boot["languages"]["sr"]
        assert serbian["user_language"] == "en"
        assert serbian["translator"]["parameters"] == {"dictionary": "LLMTranslation"}
        article = serbian["articles"][0]
        assert (article["title"], article["type"]) == ("Article", "AI dictionary")
        assert article["parameters"] == {"model": "pool"}
        assert article["takes_follow_ups"] is True
        # A site is an address, the others are text.
        assert {item["type"] for item in serbian["articles"] if not item["keeps_line_breaks"]} == {
            "Site"
        }

    def test_a_language_keeps_what_it_is_translated_to(self, client, approved_user):
        new_book("Mine", approved_user, language="Serbian")
        client.force_login(approved_user)
        client.get(reverse("boot"))
        approved_user.language = Language.objects.get(google_code="es")
        approved_user.save()

        boot = client.get(reverse("boot")).json()

        assert boot["user_language"] == "es"
        assert boot["languages"]["sr"]["user_language"] == "en"

    def test_reader_settings_of_each_book_and_the_latest(self, client, approved_user, book):
        client.force_login(approved_user)
        assert client.get(reverse("boot")).json()["reader_settings"] == {
            "default": {"font_family": None, "font_size": None},
            "books": {},
        }

        form = {"book_code": book.code, "font_size": "20px", "font_family": "Georgia"}
        client.post(reverse("save_reader_settings"), form)

        font = {"font_family": "Georgia", "font_size": "20px"}
        assert client.get(reverse("boot")).json()["reader_settings"] == {
            "default": font,
            "books": {book.code: font},
        }

    def test_every_login_changes_the_cookie_that_ties_the_saved_data_to_it(
        self, client, approved_user
    ):
        client.force_login(approved_user)
        client.get(reverse("boot"))
        first = client.cookies["csrftoken"].value
        client.get(reverse("boot"))
        assert client.cookies["csrftoken"].value == first

        approved_user.set_password("12345")
        approved_user.save()
        client.post(reverse("login"), {"username": approved_user.username, "password": "12345"})
        client.get(reverse("boot"))
        assert client.cookies["csrftoken"].value != first


class TestLibrary:
    def test_own_shared_and_public_books_but_no_others(self, client, user, stranger):
        new_book("Own", user)
        new_book("Shared", stranger).shared_with.add(user)
        new_book("Public", stranger, public=True)
        new_book("Private", stranger)
        client.force_login(user)

        assert set(listed(client)) == {"Own", "Shared", "Public"}

    def test_a_book_shared_with_many_is_listed_once(self, client, user, stranger):
        new_book("Shared", stranger, public=True).shared_with.add(user, stranger)
        client.force_login(user)

        assert len(client.get(reverse("api_library")).json()["books"]) == 1

    def test_a_superuser_sees_every_book(self, client, user, stranger):
        new_book("Private", stranger)
        user.is_superuser = True
        user.save()
        client.force_login(user)

        assert set(listed(client)) == {"Private"}

    def test_archived_only_for_the_owner(self, client, user, stranger):
        new_book("Mine", user, archived=True)
        new_book("Theirs", stranger, archived=True, public=True)
        client.force_login(user)

        assert {title: book["archived"] for title, book in listed(client).items()} == {
            "Mine": True,
            "Theirs": False,
        }

    def test_what_is_listed_of_a_book(self, client, user):
        pages = [f"<p>page {number}</p>" for number in range(1, 5)]
        book = new_book("Mine", user, pages, toc=[["Chapter I", 1, 0], ["Chapter II", 3, 1]])
        client.force_login(user)
        assert listed(client)["Mine"]["place"] is None

        now = timezone.now()
        ReadingLoc.objects.create(
            user=user, book=book, page_number=3, word=1, last_access=now - timedelta(hours=1)
        )
        row = listed(client)["Mine"]
        place = row.pop("place")

        assert row == {
            "id": book.id,
            "code": book.code,
            "title": "Mine",
            "author": "Ada Bell",
            "language": "en",
            "language_name": "English",
            "archived": False,
            "pages": 4,
            "text_version": client.get(text_url(book)).json()["version"],
        }
        assert (place["page"], place["word"], place["chapter"]) == (3, 1, "Chapter II")
        assert place["read_age_ms"] == pytest.approx(3_600_000, abs=60_000)
        assert place["opened_age_ms"] == pytest.approx(3_600_000, abs=60_000)

    def test_the_age_of_the_place_is_not_that_of_a_later_opening(self, client, user, book):
        now = timezone.now()
        ReadingLoc.objects.create(user=user, book=book, page_number=2, word=0, last_access=now)
        DevicePlace.objects.create(
            user=user,
            book=book,
            device="00000000-0000-4000-8000-000000000001",
            move="00000000-0000-4000-8000-000000000002",
            seq=1,
            page=2,
            word=0,
            read_at=now - timedelta(days=1),
        )
        client.force_login(user)

        place = listed(client)[book.title]["place"]
        assert place["read_age_ms"] == pytest.approx(86_400_000, abs=60_000)
        assert place["opened_age_ms"] == pytest.approx(0, abs=60_000)

    def test_listing_marks_no_book_as_read(self, client, user, book):
        client.force_login(user)
        client.get(reverse("api_library"))
        client.get(text_url(book))

        assert not ReadingLoc.objects.exists()


class TestText:
    def test_every_page_as_the_reader_shows_it(self, client, user):
        pages = ["<p>One two</p>", "<p> </p>", "<p>Three</p>"]
        book = new_book("Mine", user, pages, toc=[["Chapter I", 1, 0]])
        client.force_login(user)

        text = client.get(text_url(book)).json()

        assert text["title"] == "Mine"
        assert text["contents"] == [{"title": "Chapter I", "page": 1, "word": 0}]
        assert (text["page_count"], text["next_page"]) == (3, None)
        assert [page["text_end_page"] for page in text["pages"]] == [None, 1, 1]
        for page in text["pages"]:
            query = {"book-code": book.code, "book-page-number": page["number"]}
            shown = client.get(reverse("page"), query).json()
            assert page["html"] == shown["html"]
            assert page["text_end_page"] == shown["data"]["textEndPage"]

    def test_a_changed_page_is_not_shown_as_it_was(self, client, user, book):
        client.force_login(user)
        query = {"book-code": book.code, "book-page-number": 1}
        client.get(reverse("page"), query)
        page = book.pages.get(number=1)
        page.content, page.word_slices = "<p>Quite new</p>", None
        page.save()
        shown = client.get(reverse("page"), query).json()["html"]
        assert '<span id="word-0" class="word">Quite</span>' in shown

    def test_parts_make_up_the_whole(self, client, user):
        book = new_book(
            "Mine", user, [f"<p>w{n}</p>" if n != 3 else "<p> </p>" for n in range(1, 6)]
        )
        client.force_login(user)
        whole = client.get(text_url(book)).json()

        parts, start = [], 1
        while start is not None:
            parts.append(client.get(text_url(book), {"from": start, "count": 2}).json())
            start = parts[-1]["next_page"]

        assert [len(part["pages"]) for part in parts] == [2, 2, 1]
        assert [page for part in parts for page in part["pages"]] == whole["pages"]
        assert ["links" in part for part in parts] == [True, False, False]
        assert {part["version"] for part in parts} == {whole["version"]}

    def test_link_targets(self, client, user):
        pages = [
            '<p>See <a href="notes.html#n1">note</a></p>',
            '<p>Some words before <a id="n1"></a>the note</p>',
        ]
        targets = {"notes.html": {"page": 2}, "notes.html#n1": {"page": 2}, "lost": {"page": 9}}
        book = new_book("Mine", user, pages, anchor_map=targets)
        client.force_login(user)

        links = client.get(text_url(book)).json()["links"]

        assert links == {
            "notes.html": {"page": 2, "word": 0},
            "notes.html#n1": {"page": 2, "word": 3},
        }

    def test_a_book_of_another_reader_is_refused(self, client, user, stranger):
        private = new_book("Private", stranger)
        client.force_login(user)

        assert client.get(text_url(private)).status_code == 403
        assert client.get("/api/books/no-such-book/text").status_code == 404

        private.shared_with.add(user)
        assert client.get(text_url(private)).status_code == 200

    def test_an_archived_book_is_still_there(self, client, user):
        client.force_login(user)
        assert client.get(text_url(new_book("Old", user, archived=True))).status_code == 200

    def test_a_wrong_part_is_refused(self, client, user, book):
        client.force_login(user)
        assert client.get(text_url(book), {"from": "x"}).status_code == 400


class TestTextVersion:
    @pytest.fixture
    def ask(self, client, user):
        client.force_login(user)

        def ask(book, etag=None):
            headers = {"If-None-Match": etag} if etag else {}
            return client.get(text_url(book), headers=headers)

        return ask

    def test_304_without_a_body_while_nothing_changed(self, ask, book):
        first = ask(book)
        again = ask(book, first["ETag"])

        assert again.status_code == 304
        assert again.content == b""
        assert again["ETag"] == first["ETag"] == f'"{first.json()["version"]}"'

    def change_page(self, book):
        page = book.pages.get(number=2)
        page.content = "Other words"
        page.save()

    def add_page(self, book):
        BookPage.objects.create(book=book, number=6, content="More")

    def delete_page(self, book):
        book.pages.last().delete()

    def add_picture(self, book):
        BookImage.objects.create(
            book=book, filename="a.png", image_data=b"x", content_type="image/png"
        )

    def change_contents(self, book):
        book.toc = [["Chapter I", 2, 0]]
        book.save()

    @pytest.mark.parametrize(
        "change", [change_page, add_page, delete_page, add_picture, change_contents]
    )
    def test_a_changed_text_has_another_version(self, client, ask, book, change):
        etag = ask(book)["ETag"]
        change(self, book)
        changed = ask(book, etag)

        assert changed.status_code == 200
        assert changed["ETag"] != etag
        assert listed(client)[book.title]["text_version"] == changed.json()["version"]

    def test_another_renderer_has_another_version(self, ask, book, monkeypatch):
        etag = ask(book)["ETag"]
        monkeypatch.setattr(app_views, "RENDERER_VERSION", app_views.RENDERER_VERSION + 1)

        assert ask(book, etag).status_code == 200

    def test_a_new_title_and_reading_keep_the_version(self, client, ask, book):
        etag = ask(book)["ETag"]
        client.put(
            reverse("api_book", kwargs={"book_id": book.id}),
            {"title": "New title", "author": "New Author", "language": "en"},
            content_type="application/json",
        )
        _ = book.pages.first().word_sentence_mapping

        assert ask(book, etag).status_code == 304
        assert json.loads(ask(book).content)["title"] == "New title"


def test_a_hash_started_before_a_change_is_not_kept(client, user, book):
    asked = Book.objects.get(pk=book.pk)
    book.toc = [["Chapter I", 1, 0]]
    book.save()
    BookPage.objects.filter(book=book, number=1).first().save()
    asked.current_text_hash()

    kept = Book.objects.get(pk=book.pk).text_hash
    Book.forget_text_hash(book.pk)
    assert kept == Book.objects.get(pk=book.pk).current_text_hash()


def test_a_book_with_an_empty_page(client, user):
    book = new_book("Mine", user, ["<p>One</p>", "<p>x</p>", "<p>Three</p>"])
    BookPage.objects.filter(book=book, number=2).update(content="", word_slices=None)
    client.force_login(user)

    text = client.get(text_url(book)).json()

    assert [page["html"] == "" for page in text["pages"]] == [False, True, False]
    assert text["pages"][2]["text_end_page"] == 1

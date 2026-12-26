"""Editing and deleting a book, and the authors offered while typing."""

import allure
import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse

from lexiflux.models import Author, Book
from lexiflux.views.library_views import AUTHOR_SUGGESTION_PAGE_SIZE

pytestmark = [pytest.mark.django_db, allure.epic("Pages endpoints")]


def url(book_id):
    return reverse("api_book", kwargs={"book_id": book_id})


def put(client, book, **changes):
    fields = {"title": "New Title", "author": "New Author", "language": "en", **changes}
    return client.put(url(book.id), fields, content_type="application/json")


@pytest.fixture
def owner(client, approved_user, book):
    client.force_login(approved_user)
    return approved_user


@pytest.fixture
def stranger(client, db_init):
    stranger = get_user_model().objects.create_user("otheruser", "other@example.com", "password")
    client.force_login(stranger)
    return stranger


@allure.feature("Book Details")
class TestBookDetails:
    def test_the_owner(self, client, owner, book):
        answer = client.get(url(book.id)).json()
        languages = answer.pop("languages")
        assert answer == {
            "id": book.id,
            "code": book.code,
            "title": book.title,
            "author": book.author.name,
            "language": "en",
            "public": False,
            "archived": False,
            "can_delete": True,
        }
        assert {"code": "en", "name": "English"} in languages
        assert languages == sorted(languages, key=lambda language: language["name"])

    def test_a_single_reader_has_nobody_to_show_books_to(self, client, owner, book, monkeypatch):
        monkeypatch.setattr("lexiflux.lexiflux_settings.settings.lexiflux.skip_auth", True)
        assert client.get(url(book.id)).json()["public"] is None
        assert put(client, book, public=True).status_code == 200
        book.refresh_from_db()
        assert book.public is False

    def test_a_reader_of_a_public_book(self, client, stranger, book):
        Book.objects.filter(pk=book.pk).update(public=True)
        answer = client.get(url(book.id)).json()
        assert (answer["public"], answer["archived"], answer["can_delete"]) == (None, None, False)

    @pytest.mark.parametrize("method", ["get", "put", "delete"])
    def test_no_such_book(self, client, owner, method):
        response = getattr(client, method)(url(999), {}, content_type="application/json")
        assert response.status_code == 404
        assert response.json()["error"] == "There is no such book"

    @pytest.mark.parametrize("method", ["get", "put", "delete"])
    def test_another_readers_book(self, client, stranger, book, method):
        response = getattr(client, method)(url(book.id), {}, content_type="application/json")
        assert response.status_code == 403
        assert "does not have permission to read book" in response.json()["error"]
        assert Book.objects.filter(pk=book.pk).exists()

    @pytest.mark.parametrize("method", ["get", "put", "delete"])
    def test_without_a_session(self, client, book, method):
        response = getattr(client, method)(url(book.id), {}, content_type="application/json")
        assert response.status_code == 401
        assert response.json()["error"]

    @pytest.mark.parametrize("method", ["put", "delete"])
    def test_without_the_csrf_token(self, approved_user, book, method):
        client = Client(enforce_csrf_checks=True)
        client.force_login(approved_user)
        response = getattr(client, method)(url(book.id), {}, content_type="application/json")
        assert response.status_code == 403
        assert Book.objects.filter(pk=book.pk).exists()


@allure.feature("Book Details")
class TestUpdate:
    def test_saves_everything(self, client, owner, book):
        fields = {"title": " Updated ", "author": " Ada Bell ", "language": "sr"}
        response = put(client, book, **fields, public=True, archived=True)

        assert response.status_code == 200
        assert response.json()["title"] == "Updated"
        book.refresh_from_db()
        assert (book.title, book.author.name, book.language_id) == ("Updated", "Ada Bell", "sr")
        assert (book.public, book.archived) == (True, True)

    def test_what_is_not_sent_stays(self, client, owner, book):
        Book.objects.filter(pk=book.pk).update(public=True, archived=True)
        assert put(client, book).status_code == 200
        book.refresh_from_db()
        assert (book.public, book.archived) == (True, True)

    def test_the_first_of_authors_with_one_name(self, client, owner, book):
        first, _ = Author.objects.create(name="Twin"), Author.objects.create(name="Twin")
        assert put(client, book, author="Twin").status_code == 200
        book.refresh_from_db()
        assert book.author == first

    @pytest.mark.parametrize(
        "changes, errors",
        [
            ({"title": ""}, {"title": "Title is required"}),
            (
                {"title": " ", "author": None, "language": None},
                {
                    "title": "Title is required",
                    "author": "Author is required",
                    "language": "Language is required",
                },
            ),
            ({"title": "x" * 201}, {"title": "At most 200 characters"}),
            ({"author": "x" * 101}, {"author": "At most 100 characters"}),
            ({"language": "invalid_code"}, {"language": "Unknown language"}),
            ({"language": ["en"]}, {"language": "Unknown language"}),
            ({"archived": "on"}, {"archived": "Must be true or false"}),
        ],
    )
    def test_wrong_fields_save_nothing(self, client, owner, book, changes, errors):
        response = put(client, book, **changes)
        assert response.status_code == 400
        assert response.json()["fields"] == errors
        book.refresh_from_db()
        assert book.title == "Alice in Wonderland"
        assert not Author.objects.filter(name="New Author").exists()

    @pytest.mark.parametrize("body", ["", "[]", "{"])
    def test_a_body_that_is_not_an_object(self, client, owner, book, body):
        response = client.put(url(book.id), body, content_type="application/json")
        assert response.status_code == 400

    def test_a_reader_of_a_shared_book_cannot_show_it_to_everybody(self, client, stranger, book):
        book.shared_with.add(stranger)
        assert put(client, book, public=True, archived=True).status_code == 200
        book.refresh_from_db()
        assert (book.title, book.public, book.archived) == ("New Title", False, False)


@allure.feature("Book Details")
class TestDelete:
    def test_the_owner(self, client, owner, book):
        assert client.delete(url(book.id)).json() == {"success": "Book deleted successfully"}
        assert not Book.objects.filter(pk=book.pk).exists()

    def test_a_reader_of_a_public_book(self, client, stranger, book):
        Book.objects.filter(pk=book.pk).update(public=True)
        response = client.delete(url(book.id))
        assert response.status_code == 403
        assert response.json()["error"] == "Only its owner can delete this book"
        assert Book.objects.filter(pk=book.pk).exists()

    def test_a_book_of_nobody(self, client, stranger, book):
        Book.objects.filter(pk=book.pk).update(public=True, owner=None)
        assert client.delete(url(book.id)).status_code == 200


@allure.feature("Author Search")
class TestSearchAuthors:
    def ask(self, client, text):
        return client.get(reverse("search_authors"), {"author": text}).json()

    def test_nothing_typed(self, client, owner):
        assert self.ask(client, " ") == {"authors": [], "more": False}

    def test_the_beginning_of_a_word(self, client, owner):
        for name in ("Jean-Paul", "St.John", "Mary Paulson", "Epaul"):
            Author.objects.create(name=name)
        assert self.ask(client, "lew") == {"authors": ["Lewis Carroll"], "more": False}
        assert self.ask(client, "Paul")["authors"] == ["Jean-Paul", "Mary Paulson"]
        assert self.ask(client, "John")["authors"] == ["St.John"]

    def test_several_words(self, client, owner):
        assert self.ask(client, "is car")["authors"] == ["Lewis Carroll"]

    def test_each_name_once(self, client, owner):
        Author.objects.create(name="Lewis Carroll")
        assert self.ask(client, "Lewis")["authors"] == ["Lewis Carroll"]

    def test_says_that_there_are_more(self, client, owner):
        for number in range(AUTHOR_SUGGESTION_PAGE_SIZE):
            Author.objects.create(name=f"Lewis {number}")
        answer = self.ask(client, "Lewis")
        assert (len(answer["authors"]), answer["more"]) == (AUTHOR_SUGGESTION_PAGE_SIZE, True)

    def test_without_a_session(self, client):
        assert client.get(reverse("search_authors"), {"author": "x"}).status_code == 401

"""Tests for Calibre integration views."""

import base64
import json
from pathlib import Path
from unittest.mock import patch

import allure
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from lexiflux.ebook.book_loader_plain_text import BookLoaderPlainText
from lexiflux.models import APIToken, Author, Book, BookDiscovery, BookPage
from lexiflux.views import calibre_views

STORY = "Marta climbed the lighthouse stairs every evening to look at the sea."


@allure.epic("API endpoints")
@allure.story("Calibre Integration")
@pytest.mark.django_db
class TestCalibreHandshake:
    """Test Calibre device handshake endpoint."""

    def test_handshake_stage_1(self, client):
        """Test initial handshake stage."""
        response = client.get(reverse("calibre_handshake"), {"stage": "1"})

        assert response.status_code == 200
        data = response.json()
        assert data["stage"] == 1
        assert data["device_name"] == "Lexiflux"
        assert data["device_version"] == "1.0.0"
        assert "epub" in data["preferred_formats"]
        assert data["can_stream_books"] is True
        assert data["can_receive_books"] is True
        assert data["password_required"] is False

    def test_handshake_stage_2(self, client):
        """Test connection confirmation stage."""
        response = client.get(reverse("calibre_handshake"), {"stage": "2"})

        assert response.status_code == 200
        data = response.json()
        assert data["stage"] == 2
        assert data["device_name"] == "Lexiflux"
        assert data["status"] == "connected"
        assert "session_id" in data

    def test_handshake_invalid_stage(self, client):
        """Test invalid handshake stage."""
        response = client.get(reverse("calibre_handshake"), {"stage": "99"})

        assert response.status_code == 400
        data = response.json()
        assert "Invalid handshake stage" in data["error"]

    def test_handshake_default_stage(self, client):
        """Test handshake without stage parameter defaults to stage 1."""
        response = client.get(reverse("calibre_handshake"))

        assert response.status_code == 200
        data = response.json()
        assert data["stage"] == 1


@pytest.fixture
def token(approved_user) -> str:
    return APIToken.generate_for_user(approved_user).token


def send_form(client, token, filename, content, metadata):
    return client.post(
        reverse("calibre_upload_book"),
        {
            "book_file": SimpleUploadedFile(filename, content),
            "metadata": json.dumps(metadata),
        },
        HTTP_AUTHORIZATION=f"Bearer {token}",
    )


def send_json(client, token, filename, content, metadata):
    return post_json(
        client,
        token,
        {
            "opcode": "UPLOAD_BOOK",
            "book_data": {"filename": filename, "content": base64.b64encode(content).decode()},
            "metadata": metadata,
        },
    )


def post_json(client, token, data):
    return client.post(
        reverse("calibre_upload_book"),
        data if isinstance(data, str) else json.dumps(data),
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {token}",
    )


both_transports = pytest.mark.parametrize("send", [send_form, send_json])


@allure.epic("API endpoints")
@allure.story("Calibre Integration")
@pytest.mark.django_db
class TestCalibreUploadBook:
    @pytest.mark.parametrize(
        "send, extra",
        [(send_form, {}), (send_json, {"opcode": "UPLOAD_BOOK_RESPONSE"})],
    )
    @pytest.mark.parametrize(
        "filename, content, text",
        [
            ("Tide.txt", STORY.encode(), STORY),
            ("Tide.HTML", f"<p>{STORY}</p>".encode(), STORY),
            ("genius.epub", Path("tests/resources/genius.epub").read_bytes(), "genius"),
        ],
        ids=["txt", "html", "epub"],
    )
    def test_imports_each_format(self, client, token, send, extra, filename, content, text):
        metadata = {"title": "Calibre Title", "authors": ["Calibre Author"], "language": "sr"}

        response = send(client, token, filename, content, metadata)

        book = Book.objects.get()
        assert response.status_code == 200
        assert response.json() == {
            **extra,
            "status": "success",
            "book_id": book.pk,
            "book_code": book.code,
            "title": "Calibre Title",
            "message": "Book 'Calibre Title' imported successfully",
        }
        assert (book.title, book.author.name) == ("Calibre Title", "Calibre Author")
        assert book.language.google_code == "sr"
        assert text in "".join(book.pages.values_list("content", flat=True))
        assert BookDiscovery.objects.filter(book=book).exists()

    def test_a_large_file(self, client, token, settings):
        settings.FILE_UPLOAD_MAX_MEMORY_SIZE = 10
        assert send_form(client, token, "Tide.txt", STORY.encode(), {}).status_code == 200
        assert STORY in Book.objects.get().pages.first().content

    @both_transports
    @pytest.mark.parametrize("email", ["", "reader@example.com"])
    def test_the_book_is_private_and_belongs_to_the_token_user(
        self, client, token, approved_user, send, email
    ):
        approved_user.email = email
        approved_user.save()

        assert send(client, token, "Tide.txt", STORY.encode(), {}).status_code == 200

        book = Book.objects.get()
        assert (book.owner, book.public) == (approved_user, False)

    @both_transports
    @pytest.mark.parametrize(
        "broken",
        [
            (BookLoaderPlainText, "load_text"),
            (BookPage.objects, "bulk_create"),
            (Author.objects, "get_or_create"),
            (calibre_views, "source_ids"),
        ],
        ids=["reading the file", "saving pages", "saving the author", "applying metadata"],
    )
    def test_a_failed_import_leaves_no_book_and_no_file(
        self, client, token, tmp_path, monkeypatch, send, broken
    ):
        monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
        with patch.object(*broken, side_effect=ValueError("Broken book")):
            response = send(client, token, "Tide.txt", STORY.encode(), {})

        assert response.status_code == 500
        assert response.json() == {"error": "Broken book"}
        assert not Book.objects.exists()
        assert list(tmp_path.iterdir()) == []

    @both_transports
    def test_unsupported_format(self, client, token, send):
        response = send(client, token, "test.pdf", b"content", {})
        assert response.status_code == 500
        assert response.json() == {"error": "Unsupported file format: pdf"}

    @both_transports
    def test_an_unknown_language_keeps_the_detected_one(self, client, token, caplog, send):
        metadata = {"language": "unknown_lang_code"}
        assert send(client, token, "Tide.txt", STORY.encode(), metadata).status_code == 200
        assert Book.objects.get().language is not None
        assert "Language unknown_lang_code not found in database" in caplog.text

    def test_broken_form_metadata_is_ignored(self, client, token):
        response = client.post(
            reverse("calibre_upload_book"),
            {"book_file": SimpleUploadedFile("Tide.txt", STORY.encode()), "metadata": "{"},
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )
        assert response.status_code == 200
        assert response.json()["title"] == "Tide"

    @both_transports
    def test_without_a_valid_token(self, client, approved_user, send):
        revoked = APIToken.generate_for_user(approved_user)
        revoked.is_active = False
        revoked.save()
        for token in (revoked.token, "unknown"):
            response = send(client, token, "Tide.txt", STORY.encode(), {})
            assert response.status_code == 401
            assert response.json() == {"error": "Authentication required"}
        assert client.post(reverse("calibre_upload_book")).status_code == 401
        assert not Book.objects.exists()

    def test_no_file(self, client, token):
        response = client.post(reverse("calibre_upload_book"), HTTP_AUTHORIZATION=f"Bearer {token}")
        assert response.status_code == 400
        assert response.json() == {"error": "No file provided"}

    @pytest.mark.parametrize(
        "data, error",
        [
            ("invalid json", "Invalid JSON"),
            ({"opcode": "UNKNOWN", "data": {}}, "Unknown opcode: UNKNOWN"),
            ({"opcode": "UPLOAD_BOOK"}, "No book content provided"),
            ({"opcode": "UPLOAD_BOOK", "book_data": {"content": "a"}}, "Invalid base64 content"),
        ],
    )
    def test_json_that_is_refused(self, client, token, data, error):
        response = post_json(client, token, data)
        assert response.status_code == 400
        assert response.json()["error"].startswith(error)


@allure.epic("API endpoints")
@allure.story("Calibre Integration")
@pytest.mark.django_db
class TestCalibreStatus:
    """Test Calibre device status endpoint."""

    def test_status_endpoint(self, client, book, approved_user):
        """Test status endpoint returns correct information."""
        response = client.get(reverse("calibre_status"))

        assert response.status_code == 200
        data = response.json()
        assert data["device_name"] == "Lexiflux"
        assert data["device_version"] == "1.0.0"
        assert data["status"] == "ready"
        assert data["book_count"] >= 1  # At least the test book
        assert data["user_count"] >= 1  # At least the test user
        assert "epub" in data["preferred_formats"]
        assert "timestamp" in data

    def test_with_a_token(self, client, token, approved_user):
        approved_user.email = "reader@example.com"
        approved_user.save()
        url = reverse("calibre_status")

        data = client.get(url, HTTP_AUTHORIZATION=f"Bearer {token}").json()
        assert (data["authenticated"], data["user_email"]) == (True, "reader@example.com")

        data = client.get(url).json()
        assert (data["authenticated"], data["user_email"]) == (False, None)

        response = client.get(url, HTTP_AUTHORIZATION="Bearer unknown")
        assert response.status_code == 401
        assert response.json() == {"error": "Invalid or expired token"}

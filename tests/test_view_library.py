import json
from unittest.mock import patch, MagicMock

import allure
import pytest
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile, TemporaryUploadedFile
from django.urls import reverse

from lexiflux.models import Author
from lexiflux.views.library_views import AUTHOR_SUGGESTION_PAGE_SIZE


@allure.epic("Pages endpoints")
@allure.story("Book Import")
@pytest.mark.django_db
class TestImportBook:
    def test_import_book_not_post(self, client, approved_user):
        client.force_login(approved_user)
        response = client.get(reverse("import_book"))
        assert response.status_code == 405
        print(response.content)
        assert "Method GET not allowed" in json.loads(response.content)["error"]

    def test_import_book_no_file(self, client, approved_user):
        client.force_login(approved_user)
        response = client.post(reverse("import_book"))
        assert response.status_code == 200
        content = response.content.decode()
        assert "No file provided" in content

    def test_import_book_unsupported_format(self, client, approved_user):
        client.force_login(approved_user)
        file = SimpleUploadedFile("test.pdf", b"file content", content_type="application/pdf")
        response = client.post(reverse("import_book"), {"file": file})
        assert response.status_code == 200
        content = response.content.decode()
        assert "Unsupported file format" in content

    @pytest.mark.parametrize(
        "file_ext,loader_class",
        [
            ("txt", "BookLoaderPlainText"),
            ("html", "BookLoaderHtml"),
            ("epub", "BookLoaderEpub"),
        ],
    )
    def test_import_book_success_simple_file(
        self, client, approved_user, book, file_ext, loader_class
    ):
        client.force_login(approved_user)

        # Create test file
        file = SimpleUploadedFile(
            f"test.{file_ext}", b"file content", content_type=f"text/{file_ext}"
        )

        with patch(f"lexiflux.views.import_views.{loader_class}") as MockLoader:
            mock_processor = MagicMock()
            mock_processor.create.return_value = book
            MockLoader.return_value = mock_processor

            response = client.post(reverse("import_book"), {"file": file})

        assert response.status_code == 200
        assert len(response.content) > 5000
        assert 'id="editBookModal"' in response.content.decode()
        assert book.title in response.content.decode()
        assert book.author.name in response.content.decode()

    def test_import_book_with_temporary_file(self, client, approved_user, book):
        client.force_login(approved_user)

        # Mock TemporaryUploadedFile
        mock_temp_file = MagicMock(spec=TemporaryUploadedFile)
        mock_temp_file.name = "test.txt"
        mock_temp_file.temporary_file_path.return_value = "/tmp/test.txt"

        with patch("lexiflux.views.import_views.BookLoaderPlainText") as MockLoader:
            mock_processor = MagicMock()
            mock_processor.create.return_value = book
            MockLoader.return_value = mock_processor

            with patch(
                "django.core.files.uploadhandler.TemporaryFileUploadHandler.new_file",
                return_value=mock_temp_file,
            ):
                response = client.post(
                    reverse("import_book"), {"file": SimpleUploadedFile("test.txt", b"content")}
                )

        assert response.status_code == 200
        assert len(response.content) > 5000
        assert 'id="editBookModal"' in response.content.decode()
        assert book.title in response.content.decode()
        assert book.author.name in response.content.decode()

    def test_import_book_error_handling(self, client, approved_user):
        client.force_login(approved_user)
        file = SimpleUploadedFile("test.txt", b"file content", content_type="text/plain")

        with patch("lexiflux.views.import_views.BookLoaderPlainText") as MockLoader:
            MockLoader.side_effect = Exception("Test error")
            response = client.post(reverse("import_book"), {"file": file})

        assert response.status_code == 200
        content = response.content.decode()
        assert "Test error" in content


@allure.epic("Pages endpoints")
@allure.story("Book Details")
@pytest.mark.django_db
class TestBookDetailView:
    def test_get_book_details_not_found(self, client, approved_user):
        client.force_login(approved_user)
        invalid_id = 999
        response = client.get(reverse("edit_book_modal", kwargs={"book_id": invalid_id}))
        assert response.status_code == 400
        assert f"Book ({{'id': {invalid_id}}}) not found" in str(response.json()["error"])

    def test_get_book_details_success(self, client, approved_user, book):
        client.force_login(approved_user)
        response = client.get(reverse("edit_book_modal", kwargs={"book_id": book.id}))
        assert response.status_code == 200
        assert "editBookModal" in str(response.content)
        # Check that the book details are in the HTML
        content = str(response.content)
        assert book.title in content
        assert book.author.name in content
        assert book.language.google_code in content
        assert book.code in content

    def test_update_book_not_found(self, client, approved_user):
        client.force_login(approved_user)
        invalid_id = 999
        response = client.post(
            reverse("edit_book_modal", kwargs={"book_id": invalid_id}),
            data={"title": "New Title", "author": "New Author", "language": "en"},
        )
        assert response.status_code == 400
        assert f"Book ({{'id': {invalid_id}}}) not found" in str(response.json()["error"])

    def test_update_book_validation_error(self, client, approved_user, book):
        client.force_login(approved_user)
        response = client.post(
            reverse("edit_book_modal", kwargs={"book_id": book.id}),
            data={
                "title": "",  # Empty title should trigger validation error
                "author": "New Author",
                "language": book.language.google_code,
            },
        )
        assert response.status_code == 200
        assert "Title is required" in str(response.content)

    def test_update_book_success(self, client, approved_user, book, language):
        client.force_login(approved_user)
        new_data = {
            "title": "Updated Title",
            "author": "New Author",
            "language": language.google_code,
        }

        response = client.post(
            reverse("edit_book_modal", kwargs={"book_id": book.id}), data=new_data
        )

        assert response.status_code == 200
        assert response.content == b""

        # Verify database was updated
        book.refresh_from_db()
        assert book.title == "Updated Title"
        assert book.author.name == "New Author"
        assert book.language.google_code == language.google_code

    def test_delete_book_not_found(self, client, approved_user):
        client.force_login(approved_user)
        invalid_id = 999
        response = client.delete(reverse("edit_book_modal", kwargs={"book_id": invalid_id}))
        assert response.status_code == 400
        assert f"Book ({{'id': {invalid_id}}}) not found" in str(response.json()["error"])

    def test_delete_book_unauthorized(self, client, book):
        # Create and login as another user who doesn't own the book
        other_user = get_user_model().objects.create_user(
            "otheruser", "other@example.com", "password123"
        )
        client.force_login(other_user)

        response = client.delete(reverse("edit_book_modal", kwargs={"book_id": book.id}))
        assert response.status_code == 403
        assert f"{other_user.email} does not have permission to read book '(ID: {book.id})" in str(
            response.json()["error"]
        )

    def test_delete_book_success(self, client, approved_user, book):
        client.force_login(approved_user)
        response = client.delete(reverse("edit_book_modal", kwargs={"book_id": book.id}))
        assert response.status_code == 200
        data = json.loads(response.content)
        assert data["success"] == "Book deleted successfully"

        # Verify book was deleted
        assert not book._meta.model.objects.filter(id=book.id).exists()

    @pytest.fixture
    def book_with_owner(self, book, approved_user):
        book.owner = approved_user
        book.save()
        return book

    def test_update_book_unauthorized(self, client, book_with_owner):
        other_user = get_user_model().objects.create_user(
            "otheruser", "other@example.com", "password123"
        )
        client.force_login(other_user)

        response = client.post(
            reverse("edit_book_modal", kwargs={"book_id": book_with_owner.id}),
            data={
                "title": "Updated Title",
                "author": "New Author",
                "language": book_with_owner.language.google_code,
            },
        )
        assert response.status_code == 403

    def test_update_book_invalid_language(self, client, approved_user, book):
        client.force_login(approved_user)
        response = client.post(
            reverse("edit_book_modal", kwargs={"book_id": book.id}),
            data={"title": "Updated Title", "author": "New Author", "language": "invalid_code"},
        )
        assert response.status_code == 400
        assert "does not exist" in response.json()["error"]


@allure.epic("Pages endpoints")
@allure.story("Author Search")
@pytest.mark.django_db
class TestSearchAuthors:
    def test_search_authors_empty_query(self, client, approved_user, author):
        client.force_login(approved_user)
        response = client.get(reverse("search_authors"), {"author": ""})
        assert response.status_code == 200
        assert b"No matching authors found" in response.content

    def test_search_authors_single_word(self, client, approved_user, author):
        # Use the existing author fixture and create one additional author
        get_user_model().objects.create_user("otheruser", "other@example.com", "password123")

        client.force_login(approved_user)
        response = client.get(reverse("search_authors"), {"author": author.name.split()[0]})

        assert response.status_code == 200
        print(response.content)
        assert author.name in response.content.decode()
        assert response.content.count(b"list-group-item-action") == 1

    def test_search_authors_pagination(self, client, approved_user, author):
        # Create additional authors with similar names to test pagination
        base_name = author.name.split()[0]
        for i in range(AUTHOR_SUGGESTION_PAGE_SIZE):  # Create enough authors to trigger pagination
            author._meta.model.objects.create(name=f"{base_name} {i}")

        client.force_login(approved_user)
        response = client.get(reverse("search_authors"), {"author": base_name})

        assert response.status_code == 200
        assert response.content.count(b"list-group-item-action") == AUTHOR_SUGGESTION_PAGE_SIZE
        assert "And more..." in response.content.decode()

    def test_search_authors_special_characters(self, client, approved_user, author):
        # Create authors with special characters in their names using the Author model
        Author.objects.create(name="Jean-Paul")
        Author.objects.create(name="St. John")

        client.force_login(approved_user)

        # Test hyphenated name
        response = client.get(reverse("search_authors"), {"author": "Paul"})
        assert "Jean-Paul" in response.content.decode()

        # Test name with period
        response = client.get(reverse("search_authors"), {"author": "John"})
        assert "St. John" in response.content.decode()

import allure
import pytest
from lxml import html as lxml_html
from django.urls import reverse
from django.contrib.auth import get_user_model
from lexiflux.models import ReaderSettings, BookImage


@allure.epic("Pages endpoints")
@allure.feature("Reader")
@pytest.mark.django_db
def test_normalize_path_removes_dots_and_slashes():
    from lexiflux.ebook.book_loader_base import normalize_path

    test_cases = [
        ("../path/to/file.jpg", "path/to/file.jpg"),
        ("path//to///file.jpg", "path/to/file.jpg"),
        ("./path/to/file.jpg", "path/to/file.jpg"),
        ("path/../../file.jpg", "file.jpg"),
        ("path/%2E%2E/file.jpg", "file.jpg"),  # URL encoded ..
        ("path/../to/./file.jpg", "to/file.jpg"),
    ]

    for input_path, expected in test_cases:
        assert normalize_path(input_path) == expected


@allure.epic("Pages endpoints")
@allure.feature("Reader")
@pytest.mark.django_db
def test_set_sources_replaces_image_sources(book, client):
    from lexiflux.views.reader_views import rewire_epub_references

    # Create a test BookImage
    test_image = BookImage.objects.create(
        book=book, filename="test.jpg", image_data=b"fake_image_data", content_type="image/jpeg"
    )

    test_html = '<img src="test.jpg"><img src="../images/test.jpg">'
    processed_html = rewire_epub_references(test_html, book)

    images = lxml_html.fragment_fromstring(processed_html, create_parent="div").findall(".//img")

    expected_url = reverse(
        "serve_book_image", kwargs={"book_code": book.code, "image_filename": test_image.filename}
    )

    assert len(images) == 2
    assert all(img.get("src") == expected_url for img in images)


def add_pictures(book, *filenames):
    for number, filename in enumerate(filenames):
        BookImage.objects.create(
            book=book,
            filename=filename,
            image_data=f"{number}".encode(),
            content_type="image/png",
        )


@allure.epic("Pages endpoints")
@allure.feature("Reader")
@pytest.mark.django_db
@pytest.mark.parametrize(
    ("stored", "src", "expected"),
    [
        (["11.jpg", "1.jpg"], "1.jpg", "1.jpg"),
        (["11.jpg", "1.jpg"], "../images/1.jpg", "1.jpg"),
        (["11.jpg"], "1.jpg", None),
        (["OEBPS/images/11.jpg", "OEBPS/images/1.jpg"], "../images/1.jpg", "OEBPS/images/1.jpg"),
        (["a/logo.png", "b/logo.png"], "b/logo.png", "b/logo.png"),
        (["a/logo.png", "logo.png"], "../c/logo.png", "logo.png"),
        (["a/logo.png", "b/logo.png"], "../c/logo.png", None),
        (["1.jpg", "1.jpg"], "1.jpg", "1.jpg"),
    ],
)
def test_a_source_finds_only_its_own_picture(book, stored, src, expected):
    from lexiflux.views.reader_views import rewire_epub_references

    add_pictures(book, *stored)

    processed = rewire_epub_references(f'<img src="{src}">', book)

    found = lxml_html.fragment_fromstring(processed, create_parent="div").find(".//img")
    url = expected and reverse("serve_book_image", args=[book.code, expected])
    assert found.get("src") == (url or src)


@allure.epic("Pages endpoints")
@allure.feature("Reader")
@pytest.mark.django_db
def test_a_name_stored_twice_serves_the_first_picture(client, book, approved_user):
    add_pictures(book, "1.jpg", "1.jpg")
    client.force_login(approved_user)

    response = client.get(reverse("serve_book_image", args=[book.code, "1.jpg"]))

    assert response.status_code == 200
    assert response.content == b"0"


@allure.epic("Pages endpoints")
@allure.feature("Reader")
@pytest.mark.django_db
def test_set_sources_handles_internal_links(book):
    from lexiflux.views.reader_views import rewire_epub_references

    test_html = """
        <a href="#chapter1">Anchor Link</a>
        <a href="chapter2.html">Internal Page</a>
        <a href="../folder/page.html">Internal Path</a>
        <a href="http://external.com">External Link</a>
        <a href="https://another.com">Another External</a>
    """
    processed_html = rewire_epub_references(test_html, book)
    root = lxml_html.fragment_fromstring(processed_html, create_parent="div")
    links = {link.text_content(): link for link in root.findall(".//a")}

    # Internal links should be converted to javascript:void(0); with original href stored in data-href
    internal_links = [
        ("Anchor Link", "#chapter1"),
        ("Internal Page", "chapter2.html"),
        ("Internal Path", "folder/page.html"),  # normalized path
    ]
    for text, original_href in internal_links:
        link = links[text]
        assert link.get("href") == "javascript:void(0);"
        assert link.get("data-href") == original_href

    # External links (with protocol) should remain unchanged
    external_links = [
        ("External Link", "http://external.com"),
        ("Another External", "https://another.com"),
    ]
    for text, original_href in external_links:
        link = links[text]
        assert link.get("href") == original_href
        assert "data-href" not in link.attrib


@allure.epic("Pages endpoints")
@allure.feature("Reader")
@pytest.mark.django_db
def test_serve_book_image_success(client, book, approved_user):
    # Create a test image
    test_image = BookImage.objects.create(
        book=book, filename="test.jpg", image_data=b"fake_image_data", content_type="image/jpeg"
    )

    client.force_login(approved_user)
    response = client.get(
        reverse(
            "serve_book_image",
            kwargs={"book_code": book.code, "image_filename": test_image.filename},
        )
    )

    assert response.status_code == 200
    assert response.content == b"fake_image_data"
    assert response["Content-Type"] == "image/jpeg"


@allure.epic("Pages endpoints")
@allure.feature("Reader")
@pytest.mark.django_db
def test_serve_book_image_unauthorized(client, book):
    # Create another user who does not have access to the book
    AnotherUser = get_user_model()
    another_user = AnotherUser.objects.create_user(
        username="another_user", password="67890", email="email"
    )
    client.force_login(another_user)

    # Create a test image
    test_image = BookImage.objects.create(
        book=book, filename="test.jpg", image_data=b"fake_image_data", content_type="image/jpeg"
    )

    response = client.get(
        reverse(
            "serve_book_image",
            kwargs={"book_code": book.code, "image_filename": test_image.filename},
        )
    )

    assert response.status_code == 403


@allure.epic("Pages endpoints")
@allure.feature("Reader")
@pytest.mark.django_db
def test_save_reader_settings_success(client, approved_user, book):
    client.force_login(approved_user)

    settings_data = {
        "book_code": book.code,
        "font_family": "Arial, sans-serif",
        "font_size": "16px",
    }

    response = client.post(reverse("save_reader_settings"), settings_data)

    assert response.status_code == 200

    # Verify settings were saved
    saved_settings = ReaderSettings.objects.get(user=approved_user, book=book)
    assert saved_settings.font_family == "Arial, sans-serif"
    assert saved_settings.font_size == "16px"

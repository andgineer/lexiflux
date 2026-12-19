import allure
import pytest
from django.urls import reverse
from django.contrib.auth import get_user_model

from lexiflux.models import BookPage
from lexiflux.views.reader_views import render_page


@allure.epic("Pages endpoints")
@allure.feature("Reader")
@pytest.mark.django_db
def test_page_view_retrieves_book_page_successfully(client, user, book):
    client.force_login(user)
    page_number = 1
    response = client.get(
        reverse("page") + f"?book-code={book.code}&book-page-number={page_number}"
    )

    assert response.status_code == 200
    assert "html" in response.json()
    assert "data" in response.json()
    assert response.json()["data"]["bookCode"] == book.code
    assert response.json()["data"]["pageNumber"] == page_number


@allure.epic("Pages endpoints")
@allure.feature("Reader")
@pytest.mark.django_db
def test_page_view_handles_nonexistent_book_page(client, user, book):
    client.force_login(user)
    non_existent_page_number = 100
    response = client.get(
        reverse("page") + f"?book-code={book.code}&book-page-number={non_existent_page_number}"
    )

    assert response.status_code == 200
    print(response.content.decode())
    assert response.json()["data"]["pageNumber"] == book.pages.count()


@allure.epic("Pages endpoints")
@allure.feature("Reader")
@pytest.mark.django_db
def test_page_view_respects_access_control(client, user, book):
    # Assuming the setup creates a book not shared with or owned by 'another_user'
    another_user = get_user_model().objects.create_user(
        username="another_user", password="67890", email="email"
    )
    client.force_login(another_user)

    page_number = 1
    response = client.get(
        reverse("page") + f"?book-code={book.code}&book-page-number={page_number}"
    )

    # Expect a 403 Forbidden response since 'another_user' should not have access to 'book'
    assert response.status_code == 403


@allure.epic("Pages endpoints")
@allure.feature("Reader")
@pytest.mark.parametrize(
    "content,expected_output",
    [
        (
            "Hello world <br/> New line",
            '<span id="word-0" class="word">Hello</span> <span id="word-1" class="word">world</span> <br> <span id="word-2" class="word">New</span> <span id="word-3" class="word">line</span>',
        ),
        ("<br/>", "<br>"),
        ("SingleWord", '<span id="word-0" class="word">SingleWord</span>'),
        (
            'conserving O<sub class="calibre9"><small class="calibre10"><span class="calibre10"><span class="calibre2">2</span></span></small></sub>, has',
            '<span id="word-0" class="word">conserving</span> <span id="word-1" class="word">O</span><sub class="calibre9"><small class="calibre10"><span class="calibre10"><span class="calibre2"><span id="word-2" class="word">2</span></span></span></small></sub>, <span id="word-3" class="word">has</span>',
        ),
    ],
)
@pytest.mark.django_db
def test_render_page(content, expected_output, book):
    page = BookPage.objects.create(
        book=book,
        number=book.pages.count() + 1,  # Use a new page number
        content=content,
    )
    assert render_page(page) == expected_output


@allure.epic("Pages endpoints")
@allure.feature("Reader")
@pytest.mark.django_db
def test_page_view_names_the_nearest_earlier_page_with_words(client, user, book):
    client.force_login(user)
    last = book.pages.count()
    BookPage.objects.create(book=book, number=last + 1, content="<p> </p>")
    BookPage.objects.create(book=book, number=last + 2, content="<p> </p>")

    def text_end(number):
        response = client.get(reverse("page") + f"?book-code={book.code}&book-page-number={number}")
        return response.json()["data"]["textEndPage"]

    assert text_end(last + 2) == last
    assert text_end(2) == 1
    assert text_end(1) is None

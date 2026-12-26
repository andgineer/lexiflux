import allure
import pytest
from lexiflux.models import Book, Author, Language


@allure.epic("Book import")
@allure.feature("Book Code Generation")
@pytest.mark.django_db
def test_generate_unique_book_code_cyrillic():
    author = Author.objects.create(name="Лев Толстой")
    language = Language.objects.get(name="Russian")
    book = Book(title="Война и мир", author=author, language=language)
    book.save()

    assert book.code == "vojna-mir-tolstoj"


@allure.epic("Book import")
@allure.feature("Book Code Generation")
@pytest.mark.django_db
def test_generate_unique_book_code_chinese():
    author = Author.objects.create(name="老子")
    language = Language.objects.get(name="Chinese (Simplified)")
    book = Book(title="道德经", author=author, language=language)
    book.save()

    assert book.code == "dao-de-zi"


@allure.epic("Book import")
@allure.feature("Book Code Generation")
@pytest.mark.django_db
def test_generate_unique_book_code_mixed_script():
    author = Author.objects.create(name="Haruki 村上")
    language = Language.objects.get(name="Japanese")
    book = Book(title="1Q84 いちきゅうはちよん", author=author, language=language)
    book.save()

    assert book.code == "1q84-ichikiyuuhachiyon-shang"


@allure.epic("Book import")
@allure.feature("Book Code Generation")
@pytest.mark.django_db
def test_generate_unique_book_code_with_diacritics():
    author = Author.objects.create(name="François Rabelais")
    language = Language.objects.get(name="French")
    book = Book(title="Gargantua et Pantagruel", author=author, language=language)
    book.save()

    assert book.code == "gargantua-pantagruel-rabelais"


@allure.epic("Book import")
@allure.feature("Book Code Generation")
@pytest.mark.django_db
def test_generate_unique_book_code_arabic():
    author = Author.objects.create(name="نجيب محفوظ")
    language = Language.objects.get(name="Arabic")
    book = Book(title="أولاد حارتنا", author=author, language=language)
    book.save()

    assert book.code == "wld-hrtn-mhfwz"


@allure.epic("Book import")
@allure.feature("Book Code Generation")
@pytest.mark.django_db
def test_generate_unique_book_code_greek():
    author = Author.objects.create(name="Νίκος Καζαντζάκης")
    language = Language.objects.get(name="Greek")
    book = Book(title="Βίος και Πολιτεία του Αλέξη Ζορμπά", author=author, language=language)
    book.save()

    assert book.code == "vios-kai-kazantzakis"


@allure.epic("Book import")
@allure.feature("Book Code Generation")
@pytest.mark.django_db
def test_generate_unique_book_code_long_title():
    author = Author.objects.create(name="Victor Hugo")
    language = Language.objects.get(name="French")
    book = Book(
        title="Les Misérables: A French Historical Novel by Victor Hugo, First Published in 1862, Considered One of the Greatest Novels of the 19th Century",
        author=author,
        language=language,
    )
    book.save()

    assert len(book.code) <= 100
    assert book.code == "les-miserables-hugo"


@allure.epic("Book import")
@allure.feature("Book Code Generation")
@pytest.mark.django_db
def test_generate_unique_book_code_collision():
    author1 = Author.objects.create(name="John Doe")
    author2 = Author.objects.create(name="Jane Doe")
    language = Language.objects.get(name="English")

    book1 = Book(title="The Test Book", author=author1, language=language)
    book1.save()

    book2 = Book(title="The Test Book", author=author2, language=language)
    book2.save()

    assert book1.code != book2.code
    assert book1.code == "test-book-doe"
    assert book2.code == "test-book-doe-1"


@allure.epic("Book import")
@allure.feature("Book Code Generation")
@pytest.mark.django_db
def test_generate_unique_book_code_special_characters():
    author = Author.objects.create(name="A!u@t#h$o%r^")
    language = Language.objects.get(name="English")
    book = Book(title="S*p(e)c_i+a=l C_h/a\\r<a>c{t}e[r]s", author=author, language=language)
    book.save()

    assert book.code == "special-characters-author"


@allure.epic("Book import")
@allure.feature("Book Code Generation")
@pytest.mark.django_db
def test_generate_unique_book_code_empty():
    author = Author.objects.create(name="@#$%^")
    language = Language.objects.get(name="English")
    book = Book(title="*()_+= _/\\<>{}[]", author=author, language=language)
    book.save()

    assert book.code == "book"


@allure.epic("Book import")
@allure.feature("Book Code Generation")
@pytest.mark.django_db
def test_generate_unique_book_code_ignore_initials():
    author = Author.objects.create(name="Толстой Л.Н.")
    language = Language.objects.get(name="Russian")
    book = Book(title="Война и мир", author=author, language=language)
    book.save()

    assert book.code == "vojna-mir-tolstoj"


@pytest.fixture
def harry_potter(db):
    author = Author.objects.create(name="Joan Rowling")
    language = Language.objects.get(name="English")
    return lambda title: Book.objects.create(title=title, author=author, language=language)


@allure.epic("Book import")
@allure.feature("Book Code Generation")
@pytest.mark.parametrize(
    "delete",
    [
        lambda book: book.delete(),
        lambda book: Book.objects.filter(pk=book.pk).delete(),
        lambda book: book.author.delete(),
        lambda book: Book.objects.filter(pk=book.pk)._raw_delete("default"),
    ],
    ids=["book", "many", "author", "raw"],
)
def test_the_code_of_a_deleted_book_is_not_given_again(harry_potter, delete):
    first = harry_potter("Harry Potter Stone")
    code = first.code
    delete(first)
    author = Author.objects.create(name="Joan Rowling")
    language = Language.objects.get(name="English")
    later = [
        Book.objects.create(title=title, author=author, language=language).code
        for title in ("Harry Potter Chamber", "Harry Potter Stone")
    ]
    assert len({code, *later}) == 3


@allure.epic("Book import")
@allure.feature("Book Code Generation")
def test_a_code_taken_at_the_same_moment_gives_way_to_the_next(harry_potter, monkeypatch):
    first = harry_potter("Harry Potter Stone")
    generate = Book.generate_unique_book_code
    # As when both looked before either was saved.
    generated = iter([lambda _book: first.code, generate])
    monkeypatch.setattr(Book, "generate_unique_book_code", lambda book: next(generated)(book))
    assert harry_potter("Harry Potter Chamber").code == f"{first.code}-1"

"""The language the reader speaks, from signing up to changing it later."""

import allure
import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse

from lexiflux.models import Author, Book, Language, LanguagePreferences

pytestmark = [pytest.mark.django_db, allure.epic("User"), allure.feature("My language")]

DEFAULTS = ["Article", "In depth", "Sentence", "glosbe"]


def ask(client):
    return client.get(reverse("api_my_language")).json()


def choose(client, code, **fields):
    data = {"language": code, **fields}
    return client.put(reverse("api_my_language"), data, content_type="application/json")


def preferences(user, code):
    return LanguagePreferences.objects.get(user=user, language=code)


def titles(user, code):
    return [article.title for article in preferences(user, code).get_lexical_articles()]


def new_book(owner, language, **fields):
    return Book.objects.create(
        title="Tide",
        author=Author.objects.create(name="Ada Bell"),
        language=Language.objects.get(google_code=language),
        owner=owner,
        **fields,
    )


@pytest.fixture
def speaker(client, approved_user):
    """Speaks English and has read a French book."""
    client.force_login(approved_user)
    LanguagePreferences.get_or_create_language_preferences(
        approved_user, Language.objects.get(google_code="fr")
    )
    return approved_user


class TestFirstRun:
    @pytest.fixture
    def newcomer(self, client, db_init):
        """Signed up on the page, approved by the admin and signed in on the page."""
        name, password = "newcomer", "ocean-song-7"
        form = {
            "username": name,
            "email": "newcomer@example.com",
            "password1": password,
            "password2": password,
        }
        assert client.post(reverse("signup"), form).status_code == 302
        user = get_user_model().objects.get(username=name)
        user.is_approved = True
        user.save()
        form = {"username": name, "password": password}
        assert client.post(reverse("login"), form).status_code == 302
        return user

    @pytest.mark.parametrize("code, lingea", [("ru", ["lingea"]), ("en", ["lingea"]), ("ka", [])])
    @pytest.mark.parametrize("read_before", [False, True])
    def test_the_choice_reaches_every_language_read(
        self, client, newcomer, code, lingea, read_before
    ):
        def open_library():
            boot = client.get(reverse("boot")).json()
            return boot["user_language"], boot["languages"]

        if read_before:
            new_book(newcomer, "sr")
        assert open_library()[0] is None
        assert ask(client)["language"] is None

        answer = choose(client, code)
        assert answer.status_code == 200
        assert answer.json()["language"] == code

        if not read_before:
            new_book(newcomer, "sr")
        new_book(newcomer, "de")
        language, languages = open_library()
        assert language == code
        assert [item["title"] for item in languages["sr"]["articles"]] == [*DEFAULTS, *lingea]
        assert [item["title"] for item in languages["de"]["articles"]] == DEFAULTS
        for read in ("sr", "de"):
            assert preferences(newcomer, read).user_language_id == code
            assert languages[read]["translator"]["parameters"] == {"dictionary": "LLMTranslation"}

    def test_the_settings_page_opens_before_any_choice(self, client, newcomer):
        assert client.get(reverse("language-preferences")).status_code == 200
        assert titles(newcomer, "sr") == DEFAULTS


class TestChange:
    def test_only_the_language(self, client, speaker):
        assert ask(client)["language"] == "en"
        assert choose(client, "ru").status_code == 200
        speaker.refresh_from_db()
        assert speaker.language_id == "ru"
        assert preferences(speaker, "fr").user_language_id == "en"

    def test_for_all_books(self, client, speaker):
        assert choose(client, "ru", everywhere=True).status_code == 200
        speaker.refresh_from_db()
        assert speaker.language_id == "ru"
        assert preferences(speaker, "fr").user_language_id == "ru"

    def test_adds_no_articles(self, client, speaker):
        speaker.language = Language.objects.get(google_code="ka")
        speaker.save()
        serbian = preferences(speaker, "sr")
        serbian.lexical_articles.filter(title="lingea").delete()
        choose(client, "ru", everywhere=True)
        assert titles(speaker, "sr") == DEFAULTS

    def test_the_languages_are_listed_by_name(self, client, speaker):
        names = [language["name"] for language in ask(client)["languages"]]
        assert names == sorted(names)
        assert len(names) == Language.objects.count()


class TestRefused:
    @pytest.mark.parametrize(
        "code, message",
        [
            ("invalid_code", "Unknown language"),
            ("", "Choose your language"),
            (None, "Choose your language"),
            (7, "Unknown language"),
        ],
    )
    def test_a_wrong_language(self, client, speaker, code, message):
        response = choose(client, code)
        assert response.status_code == 400
        assert response.json()["fields"] == {"language": message}
        speaker.refresh_from_db()
        assert speaker.language_id == "en"

    def test_a_body_that_is_not_json(self, client, speaker):
        url = reverse("api_my_language")
        assert client.put(url, "{", content_type="application/json").status_code == 400

    def test_without_a_session(self, client, db_init):
        assert client.get(reverse("api_my_language")).status_code == 401
        assert choose(client, "en").status_code == 401

    def test_without_the_csrf_token(self, approved_user):
        client = Client(enforce_csrf_checks=True)
        client.force_login(approved_user)
        assert choose(client, "ru").status_code == 403
        approved_user.refresh_from_db()
        assert approved_user.language_id == "en"

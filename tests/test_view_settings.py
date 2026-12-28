from unittest.mock import patch

import allure
import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from lexiflux.language.translation import AVAILABLE_TRANSLATORS
from lexiflux.language_preferences_default import DEFAULT_LEXICAL_ARTICLES
from lexiflux.models import (
    Language,
    LanguagePreferences,
    LexicalArticle,
    TranslationHistory,
)

pytestmark = [
    pytest.mark.django_db,
    allure.epic("Pages endpoints"),
    allure.story("Language Preferences"),
]

DEFAULT_TITLES = [article["title"] for article in DEFAULT_LEXICAL_ARTICLES]


@pytest.fixture
def reader(client, approved_user):
    client.force_login(approved_user)
    return approved_user


@pytest.fixture
def preferences(reader, language):
    return LanguagePreferences.get_or_create_language_preferences(reader, language)


@pytest.fixture
def make_article(preferences):
    def make(title="Edit me", article_type="Translate", order=10, **parameters):
        return LexicalArticle.objects.create(
            language_preferences=preferences,
            type=article_type,
            title=title,
            parameters=parameters or {"model": "gpt-mini"},
            order=order,
        )

    return make


def titles(preferences) -> list[str]:
    return [article.title for article in preferences.get_lexical_articles()]


def ask(client, code="en"):
    return client.get(reverse("api_language_settings", args=[code]))


def change(client, code="en", **changes):
    return client.put(
        reverse("api_language_settings", args=[code]), changes, content_type="application/json"
    )


def add(client, title="Knobs", article_type="In depth", code="en", **parameters):
    return client.post(
        reverse("api_add_article", args=[code]),
        {"title": title, "type": article_type, "parameters": parameters},
        content_type="application/json",
    )


def edit(client, article, title=None, article_type=None, **parameters):
    return client.put(
        reverse("api_article", args=["en", article.id]),
        {
            "title": article.title if title is None else title,
            "type": article_type or article.type,
            "parameters": parameters,
        },
        content_type="application/json",
    )


def reorder(client, articles):
    return client.put(
        reverse("api_article_order", args=["en"]),
        {"articles": articles},
        content_type="application/json",
    )


ENDPOINTS = [
    ("get", reverse("api_settings")),
    ("get", reverse("api_language_settings", args=["en"])),
    ("put", reverse("api_language_settings", args=["en"])),
    ("post", reverse("api_add_article", args=["en"])),
    ("put", reverse("api_article", args=["en", 1])),
    ("delete", reverse("api_article", args=["en", 1])),
    ("put", reverse("api_article_order", args=["en"])),
    ("post", reverse("api_use_everywhere", args=["en"])),
    ("get", reverse("api_ai_keys")),
    ("post", reverse("ai_key_api", args=["OPENAI_API_KEY"])),
    ("delete", reverse("ai_key_api", args=["OPENAI_API_KEY"])),
    ("get", reverse("api_anki")),
    ("post", reverse("anki_connect")),
    ("post", reverse("anki_disconnect")),
    ("post", reverse("anki_take_copy")),
    ("get", reverse("api_words_export")),
    ("get", reverse("word_count")),
    ("post", reverse("export_words")),
    ("delete", reverse("forget_export", args=["one"])),
    ("get", reverse("export_file", args=["one"])),
]


@pytest.mark.parametrize(("method", "url"), ENDPOINTS)
def test_without_a_login_the_answer_is_401_json(client, method, url):
    response = getattr(client, method)(url)
    assert response.status_code == 401
    assert response.json() == {"error": "Sign in first"}


@pytest.mark.parametrize(
    "url",
    [
        reverse("api_language_settings", args=["en"]),
        reverse("api_article_order", args=["en"]),
    ],
)
@pytest.mark.parametrize("body", ["", "not json", "[1]"])
def test_a_body_that_is_not_a_json_object_is_refused(client, preferences, url, body):
    response = client.put(url, body, content_type="application/json")
    assert response.status_code == 400
    assert response.json()["error"] == "The request is not a JSON object"


class TestOldAddresses:
    @pytest.mark.parametrize(
        ("old", "new"),
        [
            ("/language-preferences/", "/settings"),
            ("/language-preferences/?language=sr", "/settings/language/sr"),
            ("/language-preferences/?language=zh-CN", "/settings/language/zh-CN"),
            ("/language-preferences/?language=xx", "/settings"),
            ("/ai-keys/", "/settings/ai-keys"),
            ("/anki/", "/settings/anki"),
            ("/words-export/", "/settings/export"),
        ],
    )
    def test_they_lead_to_the_new_screens(self, client, db_init, old, new):
        response = client.get(old)
        assert (response.status_code, response.url) == (302, new)


@pytest.mark.parametrize("address", ["/settings", "/settings/", "/settings/anki"])
@pytest.mark.usefixtures("reader")
def test_the_addresses_of_the_app(client, address, settings, tmp_path):
    settings.WEBAPP_DIR = tmp_path
    (tmp_path / "index.html").write_text("<title>Lexiflux</title>")
    assert client.get(address).status_code == 200


class TestOverview:
    def test_the_menu_shows_the_languages_with_their_settings(self, client, preferences):
        answer = client.get(reverse("api_settings")).json()
        assert {
            "code": "en",
            "name": "English",
            "user_language": "English",
            "articles": len(DEFAULT_TITLES),
        } in answer["languages"]
        assert {"code": "fr", "name": "French"} in answer["all_languages"]
        assert answer["last_language"] in [item["code"] for item in answer["languages"]]
        assert answer["keys"]["set"] == 0
        assert answer["keys"]["total"] > 0

    def test_a_reader_without_books_gets_the_defaults(self, client, approved_user, db_init):
        client.force_login(approved_user)
        LanguagePreferences.objects.filter(user=approved_user).delete()
        approved_user.refresh_from_db()
        answer = client.get(reverse("api_settings")).json()
        assert [item["code"] for item in answer["languages"]] == ["sr"]


class TestLanguage:
    def test_everything_the_screen_shows(self, client, preferences):
        answer = ask(client).json()
        assert answer["name"] == "English"
        assert answer["user_language"] == "en"
        assert answer["inline"] == {
            "type": "Dictionary",
            "parameters": {"dictionary": "LLMTranslation"},
        }
        assert [article["title"] for article in answer["articles"]] == DEFAULT_TITLES
        assert answer["anki_connected"] is False
        assert (answer["anki_instant"], answer["anki_deck"]) == (True, "Lexiflux - English")
        assert {"code": "fr", "name": "French"} in answer["languages"]
        assert answer["default_model"] == "gpt-mini"
        assert "Origin" in answer["types"]

    def test_a_language_without_settings_gets_them(self, client, preferences):
        assert ask(client, "fr").json()["name"] == "French"
        assert LanguagePreferences.objects.filter(
            user=preferences.user, language__google_code="fr"
        ).exists()

    def test_an_unknown_language(self, client, preferences):
        response = ask(client, "xx")
        assert response.status_code == 404
        assert response.json()["error"] == "There is no such language"

    def test_the_language_opened_last_is_what_a_new_one_starts_with(
        self, client, reader, preferences
    ):
        change(client, user_language="fr")
        ask(client, "en")
        assert ask(client, "de").json()["user_language"] == "fr"
        reader.refresh_from_db()
        assert reader.default_language_preferences.language_id == "de"

    def test_the_user_language(self, client, preferences):
        response = change(client, user_language="ru")
        assert response.status_code == 200
        assert response.json()["user_language"] == "ru"
        preferences.refresh_from_db()
        assert preferences.user_language_id == "ru"

    @pytest.mark.parametrize("code", ["xx", None, 7])
    def test_an_unknown_user_language(self, client, preferences, code):
        response = change(client, user_language=code)
        assert response.status_code == 400
        assert response.json()["fields"] == {"user_language": "Unknown language"}
        preferences.refresh_from_db()
        assert preferences.user_language_id == "en"

    def test_a_change_leaves_the_rest_alone(self, client, preferences):
        before = ask(client).json()
        after = change(client, anki_instant=False).json()
        assert after == {**before, "anki_instant": False}

    def test_anki_cards(self, client, preferences):
        answer = change(client, anki_instant=False, anki_deck="  My words ").json()
        assert (answer["anki_instant"], answer["anki_deck"]) == (False, "My words")
        answer = change(client, anki_instant=True, anki_deck="Lexiflux - English").json()
        assert (answer["anki_instant"], answer["anki_deck"]) == (True, "Lexiflux - English")
        preferences.refresh_from_db()
        assert preferences.anki_deck == ""

    def test_too_long_a_deck(self, client, preferences):
        response = change(client, anki_deck="x" * 256)
        assert response.status_code == 400
        assert response.json()["fields"] == {"anki_deck": "At most 255 characters"}

    def test_another_users_settings_stay(self, client, preferences):
        intruder = get_user_model().objects.create_user(
            username="intruder", email="i@example.com", password="x", is_approved=True
        )
        client.force_login(intruder)
        change(client, anki_deck="Hijacked", user_language="ru")
        preferences.refresh_from_db()
        assert (preferences.anki_deck, preferences.user_language_id) == ("", "en")


class TestInlineTranslation:
    def inline(self, client, article_type, code="en", **parameters):
        return change(client, code, inline={"type": article_type, "parameters": parameters})

    def test_it_is_saved(self, client, preferences):
        response = self.inline(client, "Translate", model="gpt-mini")
        assert response.json()["inline"] == {
            "type": "Translate",
            "parameters": {"model": "gpt-mini"},
        }
        preferences.refresh_from_db()
        assert preferences.inline_translation_type == "Translate"
        assert preferences.inline_translation_parameters == {"model": "gpt-mini"}

    def test_valid_knobs_are_kept_and_invalid_ones_refused(self, client, preferences):
        valid = {"model": "gpt-fast", "effort": "low", "tier": "priority"}
        assert self.inline(client, "Translate", **valid).status_code == 200
        response = self.inline(client, "Translate", model="opus", tier="priority")
        assert response.status_code == 400
        assert list(response.json()["fields"]) == ["tier"]
        preferences.refresh_from_db()
        assert preferences.inline_translation_parameters == valid

    @pytest.mark.parametrize(
        ("article_type", "parameters", "field", "message"),
        [
            (
                "Site",
                {"url": "https://glosbe.com/{term}", "window": True},
                "type",
                "A Site cannot be the inline translation",
            ),
            (
                "Dictionary",
                {"dictionary": "invalid_dict"},
                "dictionary",
                "Unknown dictionary invalid_dict",
            ),
            ("Dictionary", {}, "dictionary", "Please select a dictionary"),
            ("Nonsense", {}, "type", "Unknown kind of article"),
        ],
    )
    def test_refusals(self, client, preferences, article_type, parameters, field, message):
        response = self.inline(client, article_type, **parameters)
        assert response.status_code == 400
        assert response.json() == {"error": message, "fields": {field: message}}
        preferences.refresh_from_db()
        assert preferences.inline_translation_parameters == {"dictionary": "LLMTranslation"}

    def test_a_dictionary_that_is_not_a_name(self, client, preferences):
        assert self.inline(client, "Dictionary", dictionary=["Google"]).status_code == 400

    def test_an_unsupported_language_pair(self, client, preferences):
        response = self.inline(client, "Dictionary", "fr", dictionary="Wiktionary")
        assert response.status_code == 400
        assert response.json()["error"] == "Wiktionary cannot translate from French to English"
        assert ask(client, "fr").json()["inline"]["parameters"] == {"dictionary": "LLMTranslation"}

    def test_a_dictionary_needs_the_user_language(self, client, preferences):
        LanguagePreferences.objects.filter(pk=preferences.pk).update(user_language=None)
        response = self.inline(client, "Dictionary", dictionary="Google")
        assert response.json()["error"] == "Please set your user language"

    @pytest.mark.parametrize("dictionary", list(AVAILABLE_TRANSLATORS))
    def test_saving_a_dictionary_translates_nothing(self, client, preferences, dictionary):
        with (
            patch("lexiflux.language.translation.translate_inline") as translate_inline,
            patch("lexiflux.language.translation.wiktionary.lookup") as wiktionary_lookup,
            patch("httpx.Client.send") as http_send,
        ):
            response = self.inline(client, "Dictionary", dictionary=dictionary)

        assert response.status_code == 200
        assert response.json()["inline"]["parameters"] == {"dictionary": dictionary}
        translate_inline.assert_not_called()
        wiktionary_lookup.assert_not_called()
        http_send.assert_not_called()


class TestOffered:
    def test_the_models_with_their_knobs(self, client, preferences):
        answer = ask(client).json()
        models = {model["key"]: model for model in answer["models"]}
        assert list(models) == ["pool", "gpt-mini", "gpt-fast", "opus"]
        assert models["pool"]["efforts"] == [] and models["pool"]["tiers"] == []
        assert models["pool"]["defaults"] == {}
        assert models["gpt-mini"]["efforts"] == ["low", "medium", "high"]
        assert models["gpt-mini"]["tiers"] == ["priority", "standard"]
        assert models["gpt-mini"]["defaults"] == {"effort": "low", "tier": "priority"}
        assert models["gpt-fast"]["defaults"] == {"effort": "low", "tier": "priority"}
        assert models["opus"]["tiers"] == []
        assert models["opus"]["defaults"] == {"effort": "low"}
        assert answer["default_model"] == "gpt-mini"

    def test_every_model_says_what_it_costs(self, client, preferences):
        hints = {model["key"]: model["hint"] for model in ask(client).json()["models"]}
        assert hints["pool"].startswith("Free.")
        assert all("cents an article" in hint for key, hint in hints.items() if key != "pool")

    def test_a_model_the_catalog_dropped_is_hidden(self, client, preferences):
        with patch(
            "lexiflux.language.ai_models._catalog_providers",
            return_value={"gpt-mini": "openai", "gpt-fast": "openai"},
        ):
            models = ask(client).json()["models"]
        assert [model["key"] for model in models] == ["pool", "gpt-mini", "gpt-fast"]

    def test_the_three_translators_llm_first(self, client, preferences):
        translators = ask(client).json()["translators"]
        assert [(t["value"], t["label"]) for t in translators] == [
            ("LLMTranslation", "LLM translation"),
            ("Wiktionary", "Wiktionary"),
            ("Google", "Google"),
        ]
        hints = {t["value"]: t["hint"] for t in translators}
        assert "Best for the inline popup" in hints["LLMTranslation"]
        assert "Best as an article" in hints["Wiktionary"]
        assert "without its sentence" in hints["Google"]


class TestArticles:
    def test_add_puts_it_last(self, client, preferences):
        response = add(client, "Test Article", "Translate", model="gpt-mini")
        assert response.status_code == 200
        article = LexicalArticle.objects.get(id=response.json()["article"]["id"])
        assert (article.title, article.type) == ("Test Article", "Translate")
        assert article.parameters == {"model": "gpt-mini"}
        assert titles(preferences) == [*DEFAULT_TITLES, "Test Article"]

    def test_adding_the_same_again_adds_nothing(self, client, preferences):
        first = add(client, model="pool").json()
        assert add(client, model="pool").json() == first
        assert titles(preferences) == [*DEFAULT_TITLES, "Knobs"]

    def test_another_article_with_the_title_is_refused(self, client, preferences, make_article):
        make_article("Knobs")
        message = "An article with this title already exists"
        response = add(client, model="pool")
        assert response.status_code == 400
        assert response.json() == {"error": message, "fields": {"title": message}}
        response = edit(client, make_article("Other"), title="Knobs", model="pool")
        assert response.status_code == 400
        assert response.json()["fields"] == {"title": message}

    def test_edit(self, client, make_article):
        article = make_article("Original Title", model="gpt-fast")
        response = edit(client, article, title="Updated Title", model="opus")
        assert response.status_code == 200
        article.refresh_from_db()
        assert article.title == "Updated Title"
        assert article.parameters == {"model": "opus"}
        assert article.order == 10

    def test_delete(self, client, make_article):
        article = make_article()
        url = reverse("api_article", args=["en", article.id])
        assert client.delete(url).status_code == 200
        assert not LexicalArticle.objects.filter(id=article.id).exists()
        assert client.delete(url).status_code == 404

    def test_a_language_without_settings_has_no_articles(self, client, preferences):
        assert add(client, code="fr", model="pool").status_code == 404

    def test_another_users_article_is_not_found(self, client, make_article):
        article = make_article()
        intruder = get_user_model().objects.create_user(
            username="intruder", email="i@example.com", password="x", is_approved=True
        )
        client.force_login(intruder)
        assert edit(client, article, title="Hijacked", model="pool").status_code == 404
        assert client.delete(reverse("api_article", args=["en", article.id])).status_code == 404
        assert LexicalArticle.objects.get(id=article.id).title == "Edit me"

    def test_a_site(self, client, preferences):
        response = add(client, "duden", "Site", url=" https://duden.de/{term} ", window=False)
        assert response.json()["article"]["parameters"] == {
            "url": "https://duden.de/{term}",
            "window": False,
        }

    def test_an_own_prompt(self, client, preferences):
        response = add(client, "Mine", "AI", model="pool", prompt="Explain {word}")
        assert response.json()["article"]["parameters"] == {
            "model": "pool",
            "prompt": "Explain {word}",
        }

    @pytest.mark.parametrize(
        ("title", "article_type", "parameters", "field"),
        [
            ("  ", "In depth", {"model": "pool"}, "title"),
            ("x" * 101, "In depth", {"model": "pool"}, "title"),
            ("Mine", "Site", {"url": " "}, "url"),
            ("Mine", "Dictionary", {}, "dictionary"),
            ("Mine", "AI", {"model": "pool", "prompt": " \n"}, "prompt"),
            ("Mine", "In depth", {}, "model"),
            ("Mine", "Nonsense", {"model": "pool"}, "type"),
        ],
    )
    def test_what_is_missing_is_said_at_its_field(
        self, client, preferences, title, article_type, parameters, field
    ):
        response = add(client, title, article_type, **parameters)
        assert response.status_code == 400
        assert list(response.json()["fields"]) == [field]
        assert titles(preferences) == DEFAULT_TITLES


class TestKnobs:
    def test_they_are_saved_in_the_parameters(self, client, preferences):
        given = {"model": "gpt-mini", "effort": "high", "tier": "standard"}
        assert add(client, **given).json()["article"]["parameters"] == given

    def test_the_model_default_and_foreign_parameters_are_dropped(self, client, preferences):
        response = add(client, model="gpt-fast", effort="", tier="", url="https://x", prompt="p")
        assert response.json()["article"]["parameters"] == {"model": "gpt-fast"}

    @pytest.mark.parametrize(
        ("parameters", "field", "message"),
        [
            (
                {"model": "opus", "tier": "priority"},
                "tier",
                "Processing tier `priority` is not available for model `opus`",
            ),
            (
                {"model": "pool", "effort": "low"},
                "effort",
                "Reasoning effort `low` is not available for model `pool`",
            ),
            (
                {"model": "gpt-mini", "effort": "extreme"},
                "effort",
                "Reasoning effort `extreme` is not available for model `gpt-mini`",
            ),
            ({"model": "claude-sonnet-4-0"}, "model", "Model `claude-sonnet-4-0` is not offered"),
        ],
    )
    def test_invalid_ones_are_refused(
        self, client, preferences, make_article, parameters, field, message
    ):
        response = add(client, **parameters)
        assert response.status_code == 400
        assert response.json() == {"error": message, "fields": {field: message}}
        assert not LexicalArticle.objects.filter(title="Knobs").exists()

        article = make_article(model="gpt-mini", effort="low")
        assert edit(client, article, **parameters).status_code == 400
        article.refresh_from_db()
        assert article.parameters == {"model": "gpt-mini", "effort": "low"}

    def test_edit_changes_the_model_and_its_knobs(self, client, make_article):
        article = make_article(model="gpt-mini", effort="low", tier="priority")
        assert edit(client, article, model="opus", effort="low", tier="").status_code == 200
        article.refresh_from_db()
        assert article.parameters == {"model": "opus", "effort": "low"}


class TestOrder:
    def test_the_given_order_is_kept(self, client, preferences):
        ids = [article.id for article in preferences.get_lexical_articles()]
        wanted = [ids[2], ids[0], ids[3], ids[1]]
        for _ in range(2):
            response = reorder(client, wanted)
            assert response.status_code == 200
            assert [article["id"] for article in response.json()["articles"]] == wanted
            assert [article.id for article in preferences.get_lexical_articles()] == wanted

    def test_an_article_added_meanwhile_goes_last(self, client, preferences, make_article):
        ids = [article.id for article in preferences.get_lexical_articles()]
        make_article("New", order=-1)
        assert reorder(client, ids[::-1]).status_code == 200
        assert titles(preferences) == [*DEFAULT_TITLES[::-1], "New"]

    @pytest.mark.parametrize("ids", [[99999], "1", None, [[1]]])
    def test_what_is_not_a_list_of_its_articles_is_refused(self, client, preferences, ids):
        assert reorder(client, ids).status_code == 400
        assert titles(preferences) == DEFAULT_TITLES


class TestEverywhere:
    def test_other_languages_get_the_same_settings(self, client, reader, preferences):
        french = LanguagePreferences.get_or_create_language_preferences(
            reader, Language.objects.get(google_code="fr")
        )
        LanguagePreferences.objects.filter(pk=french.pk).update(
            anki_instant=False, anki_deck="Mots"
        )
        change(
            client,
            user_language="ru",
            inline={"type": "Translate", "parameters": {"model": "pool"}},
        )
        add(client, "Mine", "AI", model="pool", prompt="Explain {word}")
        ids = [article.id for article in preferences.get_lexical_articles()]
        reorder(client, ids[::-1])

        response = client.post(reverse("api_use_everywhere", args=["en"]))

        assert response.status_code == 200
        french.refresh_from_db()
        assert french.user_language_id == "ru"
        assert french.inline_translation == {"type": "Translate", "parameters": {"model": "pool"}}
        assert titles(french) == ["Mine", *DEFAULT_TITLES[::-1]]
        # A language whose cards were off must not start to fill the collection.
        assert (french.anki_instant, french.anki_deck) == (False, "Mots")
        assert ask(client, "de").json()["user_language"] == "ru"

    def test_a_language_without_settings(self, client, preferences):
        assert client.post(reverse("api_use_everywhere", args=["fr"])).status_code == 404


class TestDelete:
    @pytest.fixture
    def french(self, reader, preferences):
        return LanguagePreferences.get_or_create_language_preferences(
            reader, Language.objects.get(google_code="fr")
        )

    @staticmethod
    def delete(client, code="fr"):
        return client.delete(reverse("api_language_settings", args=[code]))

    def test_its_settings_go_and_its_words_stay(self, client, reader, french, book):
        word = TranslationHistory.objects.create(
            user=reader,
            book=book,
            term="pomme",
            translation="apple",
            source_language=french.language,
            target_language=book.language,
        )
        assert ask(client, "fr").json()["kept_because"] == ""

        # The second one is asked when the answer to the first was lost.
        for _ in range(2):
            response = self.delete(client)
            assert response.status_code == 200
            assert response.json()["last_language"] == "en"

        assert not LanguagePreferences.objects.filter(pk=french.pk).exists()
        assert not LexicalArticle.objects.filter(language_preferences_id=french.pk).exists()
        assert TranslationHistory.objects.filter(pk=word.pk).exists()
        assert client.get(reverse("api_words_export")).json()["selected"] == "fr"
        client.get(reverse("boot"))
        languages = client.get(reverse("api_settings")).json()["languages"]
        assert "fr" not in [item["code"] for item in languages]

    def test_a_language_with_books_stays(self, client, french, book):
        book.language = french.language
        book.save()
        response = self.delete(client)
        assert response.status_code == 400
        assert "no books in it" in response.json()["error"]
        assert ask(client, "fr").json()["kept_because"] == response.json()["error"]
        assert LanguagePreferences.objects.filter(pk=french.pk).exists()

    def test_the_only_language_stays(self, client, reader, french):
        reader.language_preferences.exclude(pk=french.pk).delete()
        response = self.delete(client)
        assert response.status_code == 400
        assert LanguagePreferences.objects.filter(pk=french.pk).exists()

    def test_an_unknown_language(self, client, reader):
        assert self.delete(client, "xx").status_code == 404

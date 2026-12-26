import allure
import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from lexiflux.language.translation import AVAILABLE_TRANSLATORS
from lexiflux.language_preferences_default import add_language_pair_articles
from lexiflux.models import LanguagePreferences, Language, LexicalArticle


def new_user(name: str, **fields):
    """Has the settings of Serbian, as after opening a first Serbian book."""
    user = get_user_model().objects.create_user(
        username=name, email=f"{name}@example.com", password="testpass123", **fields
    )
    assert user.default_language_preferences is None
    serbian = Language.objects.get(google_code="sr")
    preferences = LanguagePreferences.get_or_create_language_preferences(user, serbian)
    assert user.default_language_preferences == preferences
    return user


@allure.epic("User")
@allure.feature("Language Preferences")
@pytest.mark.django_db
def test_a_first_book_in_another_language_makes_the_defaults_too(db_init):
    user = get_user_model().objects.create_user("first", "first@example.com", "testpass123")

    german = LanguagePreferences.get_or_create_language_preferences(
        user, Language.objects.get(google_code="de")
    )

    user.refresh_from_db()
    assert german.language_id == "de"
    assert user.default_language_preferences.language_id == "sr"
    assert user.language_preferences.count() == 2

    user.save()
    LanguagePreferences.get_or_create_language_preferences(user, german.language)
    assert user.language_preferences.count() == 2


@allure.epic("User")
@allure.feature("Language Preferences")
@pytest.mark.django_db
def test_new_user_gets_the_default_articles_and_inline_translation(db_init):
    user = new_user("defaults")
    preferences = user.default_language_preferences

    articles = [
        (article.title, article.type, article.parameters)
        for article in preferences.get_lexical_articles()
    ]
    assert articles == [
        ("Article", "AI dictionary", {"model": "pool"}),
        ("In depth", "In depth", {"model": "gpt-mini", "effort": "low", "tier": "priority"}),
        ("Sentence", "Sentence", {"model": "gpt-mini", "effort": "low", "tier": "priority"}),
        (
            "glosbe",
            "Site",
            {"url": "https://glosbe.com/{langCode}/{toLangCode}/{term}", "window": True},
        ),
    ]
    assert preferences.inline_translation_type == "Dictionary"
    assert preferences.inline_translation_parameters == {"dictionary": "LLMTranslation"}
    assert next(iter(AVAILABLE_TRANSLATORS)) == "LLMTranslation"


@allure.epic("User")
@allure.feature("Language Preferences")
@pytest.mark.django_db
def test_default_articles_pass_validation(db_init):
    user = new_user("valid")
    for article in user.default_language_preferences.get_lexical_articles():
        article.full_clean()


@allure.epic("User")
@allure.feature("Language Preferences")
@pytest.mark.django_db
def test_preferences_for_another_language_copy_defaults_in_order(db_init):
    user = new_user("copy")
    french = Language.objects.get(name="French")
    copied = LanguagePreferences.get_or_create_language_preferences(user, french)
    assert [a.title for a in copied.get_lexical_articles()] == [
        "Article",
        "In depth",
        "Sentence",
        "glosbe",
    ]


LINGEA = (
    "lingea",
    "Site",
    {"url": "https://recnici.lingea.rs/{toLangLingea}-srpski/{termLatin}", "window": True},
)


def _articles(preferences):
    return [
        (article.title, article.type, article.parameters)
        for article in preferences.get_lexical_articles()
    ]


@allure.epic("User")
@allure.feature("Language Preferences")
@pytest.mark.django_db
@pytest.mark.parametrize("user_language", ["ru", "en", "de"])
def test_serbian_for_a_reader_of_a_lingea_language_gets_lingea_after_glosbe(db_init, user_language):
    user = new_user("lingea", language=Language.objects.get(google_code=user_language))

    articles = _articles(user.default_language_preferences)

    assert [title for title, *_ in articles] == [
        "Article",
        "In depth",
        "Sentence",
        "glosbe",
        "lingea",
    ]
    assert articles[-1] == LINGEA


@allure.epic("User")
@allure.feature("Language Preferences")
@pytest.mark.django_db
@pytest.mark.parametrize("user_language", [None, "ka"])
def test_serbian_for_other_readers_has_no_lingea(db_init, user_language):
    user = new_user(
        "other", language=Language.objects.get(google_code=user_language) if user_language else None
    )

    assert "lingea" not in [title for title, *_ in _articles(user.default_language_preferences)]


@allure.epic("User")
@allure.feature("Language Preferences")
@pytest.mark.django_db
def test_serbian_preferences_copied_for_a_russian_reader_get_lingea(db_init):
    user = new_user("copy-ru")
    serbian = user.default_language_preferences
    german = LanguagePreferences.get_or_create_language_preferences(
        user, Language.objects.get(google_code="de")
    )
    german.user_language = Language.objects.get(google_code="ru")
    german.save()
    user.default_language_preferences = german
    user.save()
    serbian.delete()

    copied = LanguagePreferences.get_or_create_language_preferences(
        user, Language.objects.get(google_code="sr")
    )

    assert [title for title, *_ in _articles(copied)] == [
        "Article",
        "In depth",
        "Sentence",
        "glosbe",
        "lingea",
    ]
    assert "lingea" not in [title for title, *_ in _articles(german)]


@allure.epic("User")
@allure.feature("Language Preferences")
@pytest.mark.django_db
def test_lingea_is_not_added_twice(db_init):
    user = new_user("twice", language=Language.objects.get(google_code="ru"))
    preferences = user.default_language_preferences
    preferences.lexical_articles.filter(title="lingea").update(title="my lingea")

    add_language_pair_articles(preferences)

    assert [title for title, *_ in _articles(preferences)][-1] == "my lingea"
    assert len(_articles(preferences)) == 5


@allure.epic("User")
@allure.feature("Language Preferences")
@pytest.mark.django_db
def test_an_unknown_dictionary_does_not_validate(db_init):
    user = new_user("unknown")
    preferences = user.default_language_preferences
    article = LexicalArticle(
        language_preferences=preferences,
        type="Dictionary",
        title="Old",
        parameters={"dictionary": "MyMemoryTranslator"},
    )

    with pytest.raises(ValidationError, match="Unknown dictionary 'MyMemoryTranslator'"):
        article.full_clean()
    preferences.inline_translation_parameters = {"dictionary": "GoogleTranslator"}
    with pytest.raises(ValidationError, match="Unknown dictionary 'GoogleTranslator'"):
        preferences.save()
    for dictionary in AVAILABLE_TRANSLATORS:
        article.parameters = {"dictionary": dictionary}
        article.full_clean()


@allure.epic("User")
@allure.feature("Language Preferences")
@pytest.mark.django_db
def test_other_languages_copied_from_serbian_for_a_russian_reader_have_no_lingea(db_init):
    user = new_user("en-ru", language=Language.objects.get(google_code="ru"))

    english = LanguagePreferences.get_or_create_language_preferences(
        user, Language.objects.get(google_code="en")
    )

    assert [title for title, *_ in _articles(english)] == [
        "Article",
        "In depth",
        "Sentence",
        "glosbe",
    ]
    assert _articles(user.default_language_preferences)[-1] == LINGEA

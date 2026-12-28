"""The menu of the settings and the settings of one book language."""

from typing import Any

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, Max, Q
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from lexiflux.anki import accounts, instant
from lexiflux.auth import api_login_required
from lexiflux.custom_user import get_custom_user
from lexiflux.language.ai_keys import NONE, key_rows
from lexiflux.language.ai_models import DEFAULT_AI_MODEL, editor_models, validate_knobs
from lexiflux.language.translation import (
    AVAILABLE_TRANSLATORS,
    Translator,
    TranslatorError,
    get_translator,
)
from lexiflux.language_preferences_default import create_default_language_preferences
from lexiflux.models import (
    LEXICAL_ARTICLE_PARAMETERS,
    Book,
    CustomUser,
    LanguagePreferences,
    LexicalArticle,
    LexicalArticleType,
)
from lexiflux.views.json_api import json_object, refusal
from lexiflux.views.library_views import find_language, language_choices

TITLE_LIMIT = LexicalArticle._meta.get_field("title").max_length or 0  # noqa: SLF001
DECK_LIMIT = LanguagePreferences._meta.get_field("anki_deck").max_length or 0  # noqa: SLF001


class Wrong(Exception):  # noqa: N818
    """The value of a field that cannot be saved; the message is for the reader."""

    def __init__(self, message: str, field: str) -> None:
        super().__init__(message)
        self.field = field


def old_address(request: HttpRequest, to: str) -> HttpResponse:
    """The pages that the settings screens replaced: bookmarks and texts still lead to them."""
    language = request.GET.get("language")
    if to == "settings" and language and find_language(language):
        return redirect("language_settings", language)
    return redirect(to)


@require_GET
@api_login_required
def overview(request: HttpRequest) -> JsonResponse:
    user = get_custom_user(request)
    if not user.default_language_preferences:
        user.default_language_preferences = create_default_language_preferences(user)
        user.save()
    preferences = (
        LanguagePreferences.objects.filter(user=user)
        .select_related("language", "user_language")
        .annotate(article_count=Count("lexical_articles"))
        .order_by("language__name")
    )
    keys = key_rows(user.id)
    return JsonResponse(
        {
            "languages": [
                {
                    "code": item.language_id,
                    "name": item.language.name,
                    "user_language": item.user_language and item.user_language.name,
                    "articles": item.article_count,
                }
                for item in preferences
            ],
            "all_languages": language_choices(),
            "last_language": user.default_language_preferences.language_id,
            "keys": {
                "set": sum(key["source"] != NONE for key in keys),
                "total": len(keys),
            },
        },
    )


def _article(article: LexicalArticle) -> dict[str, Any]:
    return {
        "id": article.pk,
        "title": article.title,
        "type": article.type,
        "parameters": article.parameters,
    }


def _settings(user: CustomUser, preferences: LanguagePreferences) -> JsonResponse:
    return JsonResponse(
        {
            "code": preferences.language_id,
            "name": preferences.language.name,
            "user_language": preferences.user_language_id,
            "inline": preferences.inline_translation,
            "articles": [_article(article) for article in preferences.get_lexical_articles()],
            "anki_connected": accounts.login_of(user) is not None,
            "anki_instant": preferences.anki_instant,
            "anki_deck": instant.deck_of(preferences),
            "kept_because": _kept_because(user, preferences),
            "languages": language_choices(),
            "types": LexicalArticleType.values,
            "models": editor_models(),
            "default_model": DEFAULT_AI_MODEL,
            "translators": Translator.available_translators(),
        },
    )


def _kept_because(user: CustomUser, preferences: LanguagePreferences) -> str:
    """Why the language cannot be deleted; empty when it can."""
    books = Book.objects.filter(language=preferences.language)
    if not user.is_superuser:
        books = books.filter(Q(owner=user) | Q(shared_with=user) | Q(public=True))
    if books.exists():
        # The app makes settings for the language of every book.
        return (
            f"{preferences.language.name} can be deleted when the library has no books in it, "
            "archived ones included."
        )
    if not user.language_preferences.exclude(pk=preferences.pk).exists():
        return "The only language cannot be deleted."
    return ""


def _delete(user: CustomUser, code: str) -> JsonResponse:
    """Only the settings: the looked up words and their exports stay."""
    preferences = _own_preferences(user, code)
    # None: deleted already, the app asks again when the answer was lost.
    if preferences is not None:
        if reason := _kept_because(user, preferences):
            return refusal(reason)
        with transaction.atomic():
            if user.default_language_preferences_id == preferences.pk:
                others = user.language_preferences.exclude(pk=preferences.pk)
                user.default_language_preferences = others.order_by("language__name").first()
                user.save()
            preferences.delete()
    default = user.default_language_preferences
    return JsonResponse({"last_language": default and default.language_id})


@require_http_methods(["GET", "PUT", "DELETE"])
@api_login_required
def language_settings(request: HttpRequest, code: str) -> JsonResponse:
    """PUT takes only what changes."""
    user = get_custom_user(request)
    language = find_language(code)
    if language is None:
        return refusal("There is no such language", status=404)
    if request.method == "DELETE":
        return _delete(user, code)
    preferences = LanguagePreferences.get_or_create_language_preferences(user, language)
    if request.method == "PUT":
        try:
            _change(preferences, json_object(request))
        except Wrong as wrong:
            return refusal(str(wrong), wrong.field)
    if user.default_language_preferences != preferences:
        # A new language starts with the settings that were open last.
        user.default_language_preferences = preferences
        user.save()
    return _settings(user, preferences)


def _change(preferences: LanguagePreferences, data: dict[str, Any]) -> None:
    if "user_language" in data:
        user_language = find_language(data["user_language"])
        if user_language is None:
            raise Wrong("Unknown language", "user_language")
        preferences.user_language = user_language
    if "inline" in data:
        inline = data["inline"] if isinstance(data["inline"], dict) else {}
        article_type = inline.get("type")
        if article_type == LexicalArticleType.SITE:
            raise Wrong("A Site cannot be the inline translation", "type")
        preferences.inline_translation_parameters = _parameters(
            article_type,
            inline.get("parameters"),
            preferences,
        )
        preferences.inline_translation_type = article_type
    if "anki_instant" in data:
        preferences.anki_instant = data["anki_instant"] is True
    if "anki_deck" in data:
        deck = str(data["anki_deck"] or "").strip()
        if len(deck) > DECK_LIMIT:
            raise Wrong(f"At most {DECK_LIMIT} characters", "anki_deck")
        preferences.anki_deck = "" if deck == f"Lexiflux - {preferences.language.name}" else deck
    preferences.save()


def _parameters(
    article_type: Any,
    given: Any,
    preferences: LanguagePreferences,
) -> dict[str, Any]:
    """The checked parameters, only those that the type has."""
    if article_type not in LexicalArticleType.values:
        raise Wrong("Unknown kind of article", "type")
    given = given if isinstance(given, dict) else {}
    parameters = {
        name: value
        for name in LEXICAL_ARTICLE_PARAMETERS[article_type]
        # An empty knob means the model default, so it is not stored.
        if (value := given.get(name)) or name not in ("effort", "tier")
    }
    if article_type == LexicalArticleType.DICTIONARY:
        _check_dictionary(parameters["dictionary"], preferences)
    elif article_type == LexicalArticleType.SITE:
        parameters["window"] = parameters["window"] is not False
        parameters["url"] = str(parameters["url"] or "").strip()
        if not parameters["url"]:
            raise Wrong("Enter the address of the website", "url")
    else:
        if article_type == LexicalArticleType.AI:
            parameters["prompt"] = str(parameters["prompt"] or "")
            if not parameters["prompt"].strip():
                raise Wrong("Enter what to ask the AI", "prompt")
        _check_model(parameters)
    return parameters


def _check_model(parameters: dict[str, Any]) -> None:
    effort, tier = parameters.get("effort"), parameters.get("tier")
    for field, knobs in (("model", {}), ("effort", {"effort": effort}), ("tier", {"tier": tier})):
        try:
            validate_knobs(str(parameters["model"] or ""), **knobs)
        except ValueError as error:
            raise Wrong(str(error), field) from error


def _check_dictionary(name: Any, preferences: LanguagePreferences) -> None:
    if not name:
        raise Wrong("Please select a dictionary", "dictionary")
    if not preferences.user_language:
        raise Wrong("Please set your user language", "dictionary")
    if not isinstance(name, str) or name not in AVAILABLE_TRANSLATORS:
        raise Wrong(f"Unknown dictionary {name}", "dictionary")
    language, user_language = preferences.language.name, preferences.user_language.name
    try:
        # Constructing checks the language pair; a test translation would spend a pool call.
        get_translator(name, language, user_language)
    except TranslatorError as error:
        if error.kind != TranslatorError.UNSUPPORTED:
            raise
        label = AVAILABLE_TRANSLATORS[name][1]
        raise Wrong(
            f"{label} cannot translate from {language} to {user_language}",
            "dictionary",
        ) from error


def _own_preferences(user: CustomUser, code: str) -> LanguagePreferences | None:
    return (
        LanguagePreferences.objects.filter(user=user, language_id=code)
        .select_related("language", "user_language")
        .first()
    )


def _no_settings() -> JsonResponse:
    return refusal("There are no settings for this language", status=404)


def _fill(article: LexicalArticle, data: dict[str, Any]) -> None:
    """Checks what was entered and saves it."""
    title = str(data.get("title") or "").strip()
    if not title:
        raise Wrong("Enter a name for the button", "title")
    if len(title) > TITLE_LIMIT:
        raise Wrong(f"At most {TITLE_LIMIT} characters", "title")
    preferences = article.language_preferences
    article.parameters = _parameters(data.get("type"), data.get("parameters"), preferences)
    article.type, article.title = data["type"], title
    try:
        with transaction.atomic():
            article.save()
    except ValidationError as error:
        raise Wrong(" ".join(error.messages), "type") from error
    except IntegrityError as error:
        raise Wrong("An article with this title already exists", "title") from error


@require_POST
@api_login_required
def add_article(request: HttpRequest, code: str) -> JsonResponse:
    preferences = _own_preferences(get_custom_user(request), code)
    if preferences is None:
        return _no_settings()
    data = json_object(request)
    last = preferences.lexical_articles.aggregate(Max("order"))["order__max"]
    article = LexicalArticle(
        language_preferences=preferences,
        order=0 if last is None else last + 1,
    )
    try:
        _fill(article, data)
    except Wrong as wrong:
        same = preferences.lexical_articles.filter(title=article.title, type=article.type).first()
        # Added already: the app sends it again when the answer was lost.
        if same is None or same.parameters != article.parameters:
            return refusal(str(wrong), wrong.field)
        article = same
    return JsonResponse({"article": _article(article)})


@require_http_methods(["PUT", "DELETE"])
@api_login_required
def change_article(request: HttpRequest, code: str, article_id: int) -> JsonResponse:
    article = LexicalArticle.objects.filter(
        pk=article_id,
        language_preferences__user=get_custom_user(request),
        language_preferences__language_id=code,
    ).first()
    if article is None:
        return refusal("There is no such article", status=404)
    if request.method == "DELETE":
        article.delete()
        return JsonResponse({"deleted": True})
    try:
        _fill(article, json_object(request))
    except Wrong as wrong:
        return refusal(str(wrong), wrong.field)
    return JsonResponse({"article": _article(article)})


@require_http_methods(["PUT"])
@api_login_required
def article_order(request: HttpRequest, code: str) -> JsonResponse:
    """Takes the whole order, so that repeating it changes nothing."""
    preferences = _own_preferences(get_custom_user(request), code)
    if preferences is None:
        return _no_settings()
    ids = json_object(request).get("articles")
    if not isinstance(ids, list) or not all(isinstance(item, int) for item in ids):
        return refusal("`articles` must be a list of articles")
    place = {article_id: index for index, article_id in enumerate(ids)}
    articles = list(preferences.get_lexical_articles())
    if unknown := place.keys() - {article.pk for article in articles}:
        return refusal(f"There is no such article: {', '.join(map(str, unknown))}")
    # An article added meanwhile on another device goes to the end.
    articles.sort(key=lambda article: place.get(article.pk, len(place)))
    for order, article in enumerate(articles):
        article.order = order
    LexicalArticle.objects.bulk_update(articles, ["order"])
    return JsonResponse({"articles": [_article(article) for article in articles]})


@require_POST
@api_login_required
def use_everywhere(request: HttpRequest, code: str) -> JsonResponse:
    """All other languages get the settings of this one, except where their cards go."""
    user = get_custom_user(request)
    source = _own_preferences(user, code)
    if source is None:
        return _no_settings()
    with transaction.atomic():
        for preferences in user.language_preferences.exclude(pk=source.pk):
            preferences.take_settings_of(source)
        user.default_language_preferences = source
        user.save()
    return JsonResponse({"languages": user.language_preferences.count()})

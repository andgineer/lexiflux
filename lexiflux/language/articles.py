"""What an article shows: a site, a dictionary entry or an AI answer."""

import html
import logging
import urllib.parse
from collections.abc import Iterator
from typing import Any

from django.template.loader import render_to_string

from lexiflux.language.llm import (
    ArticleError,
    ArticleRequest,
    generate_article,
    stream_article,
)
from lexiflux.language.term_context import TermContext
from lexiflux.language.translation import (
    AVAILABLE_TRANSLATORS,
    HtmlTranslation,
    Term,
    TranslatorError,
    get_translator,
)
from lexiflux.language.wiktionary import serbian_latin
from lexiflux.language_preferences_default import LINGEA_LANGUAGES
from lexiflux.models import BookPage, CustomUser, LanguagePreferences

logger = logging.getLogger(__name__)


def _generic_error_text(exc: Exception) -> str:
    # The exception text may carry secrets or internals; the traceback goes to the log instead.
    return f"An error occurred ({type(exc).__name__}). Please retry later."


def languages_error(book_page: BookPage, language_preferences: LanguagePreferences) -> str | None:
    if not book_page.book.language:
        return "Error: Book language is not set"
    if not language_preferences.user_language:
        return "Error: User language is not set"
    return None


def _site_link(
    article_params: dict[str, Any],
    context: TermContext,
    book_page: BookPage,
    language_preferences: LanguagePreferences,
) -> dict[str, Any]:
    url = article_params.get("url", "")
    user_language = language_preferences.user_language
    lingea_language = LINGEA_LANGUAGES.get(user_language.google_code)
    if lingea_language is None and "{toLangLingea}" in url:
        return {"article": f"Lingea has no {user_language.name}–Serbian dictionary", "error": True}
    return {
        "url": url.format(
            term=urllib.parse.quote(context.word),
            termLatin=urllib.parse.quote(serbian_latin(context.word)),
            lang=book_page.book.language.name.lower(),
            langCode=book_page.book.language.google_code,
            toLang=user_language.name.lower(),
            toLangCode=user_language.google_code,
            toLangLingea=lingea_language,
        ),
        "window": article_params.get("window", True),
    }


def _dictionary_article(
    article_params: dict[str, Any],
    context: TermContext,
    book_page: BookPage,
    language_preferences: LanguagePreferences,
    user: CustomUser,
) -> str | HtmlTranslation:
    translator = get_translator(
        article_params["dictionary"],
        book_page.book.language.name,
        language_preferences.user_language.name,
    )
    result = translator.translate(Term(context.word, context.passage, user))
    if isinstance(result, HtmlTranslation):
        return result
    if not isinstance(result, str) or not result.strip():
        raise TranslatorError(TranslatorError.NOT_FOUND)
    return result


def _dictionary_error(exc: Exception, translator_name: str) -> tuple[str, str]:
    if isinstance(exc, ArticleError):
        return exc.kind, exc.html
    kind = exc.kind if isinstance(exc, TranslatorError) else ArticleError.GENERIC
    label = AVAILABLE_TRANSLATORS.get(translator_name, (None, translator_name or "Translator"))[1]
    if isinstance(exc, TranslatorError) and exc.service:
        label = exc.service
    html_text = render_to_string(
        "translator-error.html",
        {"kind": kind, "label": label, "error_type": type(exc).__name__},
    ).strip()
    return kind, html_text


def _safe_dictionary_article(
    article_params: dict[str, Any],
    context: TermContext,
    book_page: BookPage,
    language_preferences: LanguagePreferences,
    user: CustomUser,
) -> dict[str, Any]:
    try:
        article = _dictionary_article(
            article_params,
            context,
            book_page,
            language_preferences,
            user,
        )
    except Exception as e:  # noqa: BLE001
        if isinstance(e, TranslatorError):
            logger.warning("Dictionary article failed: %s", e)
        elif not isinstance(e, ArticleError):  # llm_error has logged an ArticleError
            logger.exception("Dictionary article failed")
        kind, html_text = _dictionary_error(e, article_params.get("dictionary", ""))
        return {"article": html_text, "error": True, "kind": kind}
    if isinstance(article, HtmlTranslation):
        return {"article": str(article.html), "html": True, "translation": article.translation}
    # Lines below the first are dictionary alternatives, not the translation to remember.
    return {"article": article, "translation": article.strip().split("\n", 1)[0]}


def get_lexical_article(  # noqa: PLR0913
    article_name: str,
    article_params: dict[str, Any],
    context: TermContext,
    book_page: BookPage,
    language_preferences: LanguagePreferences,
    user: CustomUser,
) -> dict[str, Any]:
    """Get the lexical article.

    Return {"article": str, "error": bool} dictionary.
    """
    if error := languages_error(book_page, language_preferences):
        return {"article": error, "error": True}

    if article_name == "Site":
        return _site_link(article_params, context, book_page, language_preferences)

    if article_name == "Dictionary":
        return _safe_dictionary_article(
            article_params,
            context,
            book_page,
            language_preferences,
            user,
        )

    try:
        article = generate_article(
            article_request(
                article_name,
                article_params,
                context,
                book_page.book.language.name,
                language_preferences.user_language.name,
                user,
            ),
        )
        return {"article": article}
    except ArticleError as e:
        return {"article": e.html, "error": True}
    except Exception as e:  # noqa: BLE001
        logger.exception("Lexical article failed")
        return {"article": _generic_error_text(e), "error": True}


def article_request(  # noqa: PLR0913
    article_type: str,
    article_params: dict[str, Any],
    context: TermContext,
    text_language: str,
    user_language: str,
    user: CustomUser,
) -> ArticleRequest:
    return ArticleRequest(
        article_type=article_type,
        model=article_params.get("model", ""),
        effort=article_params.get("effort") or None,
        tier=article_params.get("tier") or None,
        prompt=article_params.get("prompt"),
        word=context.word,
        sentence=context.sentence,
        text_language=text_language,
        user_language=user_language,
        user=user,
    )


def _error_event(message: str) -> dict[str, str]:
    return {
        "event": "error",
        "kind": ArticleError.GENERIC,
        "html": f'<div class="alert alert-danger" role="alert">{html.escape(message)}</div>',
    }


def article_events(  # noqa: PLR0913
    article_type: str,
    article_params: dict[str, Any],
    context: TermContext,
    book_page: BookPage,
    language_preferences: LanguagePreferences,
    user: CustomUser,
) -> Iterator[dict[str, Any]]:
    if error := languages_error(book_page, language_preferences):
        yield _error_event(error)
    elif article_type == "Site":
        link = _site_link(article_params, context, book_page, language_preferences)
        yield _error_event(link["article"]) if link.get("error") else {"event": "site", **link}
    elif article_type == "Dictionary":
        result = _safe_dictionary_article(
            article_params,
            context,
            book_page,
            language_preferences,
            user,
        )
        if result.get("error"):
            yield {"event": "error", "kind": result["kind"], "html": result["article"]}
        elif result.get("html"):
            yield {"event": "delta", "text": result["article"]}
        else:
            yield {"event": "delta", "text": html.escape(result["article"]).replace("\n", "<br>")}
    else:
        req = article_request(
            article_type,
            article_params,
            context,
            book_page.book.language.name,
            language_preferences.user_language.name,
            user,
        )
        for event in stream_article(req):
            yield event.to_dict()
    yield {"event": "done"}

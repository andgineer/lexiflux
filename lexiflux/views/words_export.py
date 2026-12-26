"""Exporting words to Anki or other cards learning apps."""

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from django.db.models import QuerySet
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.utils import timezone
from django.utils.timezone import is_naive, make_aware
from django.views.decorators.http import require_GET, require_http_methods

from lexiflux.anki import accounts
from lexiflux.anki.anki_connect import export_words_to_anki_connect
from lexiflux.anki.anki_file import export_words_to_anki_file
from lexiflux.anki.csv_file import export_words_to_csv_file
from lexiflux.auth import api_login_required
from lexiflux.background import KEEP_SECONDS, Jobs
from lexiflux.custom_user import get_custom_user
from lexiflux.models import (
    CustomUser,
    Language,
    LanguageGroup,
    LanguagePreferences,
    TranslationHistory,
    WordsExport,
)
from lexiflux.views.json_api import json_object, refusal

logger = logging.getLogger(__name__)

JOBS = Jobs(keep_results_seconds=KEEP_SECONDS)


@dataclass
class Selection:
    """A language or a group of languages learned as one."""

    id: str
    name: str
    languages: list[Language]
    # Names the exported file and brings the deck and the format of the last export.
    main: Language

    def words(self, user: CustomUser) -> QuerySet[TranslationHistory]:
        return TranslationHistory.objects.filter(user=user, source_language__in=self.languages)


def preferred_language(user: CustomUser, languages: list[Language]) -> Language:
    """The language whose settings were open last, if it is one of these."""
    preferences = user.default_language_preferences
    if preferences and preferences.language in languages:
        return preferences.language
    return languages[0]


def _group(user: CustomUser, group: LanguageGroup) -> Selection:
    languages = list(group.languages.all())
    return Selection(str(group.pk), group.name, languages, preferred_language(user, languages))


def selections(user: CustomUser) -> list[Selection]:
    """What the reader has looked words up in: groups first, then languages."""
    groups = LanguageGroup.objects.filter(languages__translation_history__user=user).distinct()
    languages = Language.objects.filter(translation_history__user=user).distinct()
    found = [_group(user, group) for group in groups.order_by("name")]
    codes = dict.fromkeys(
        [
            *languages.order_by("name"),
            *(language for group in found for language in group.languages),
        ],
    )
    return found + [
        Selection(language.google_code, language.name, [language], language) for language in codes
    ]


def find_selection(user: CustomUser, selected: Any) -> Selection | None:
    if isinstance(selected, str) and selected.isdigit():
        group = LanguageGroup.objects.filter(pk=int(selected)).first()
        return group and _group(user, group)
    language = Language.objects.filter(google_code=str(selected or "")).first()
    return language and Selection(language.google_code, language.name, [language], language)


def _default(user: CustomUser, found: list[Selection]) -> Selection:
    """The preferred language, or the group that it is in."""
    languages = [item.main for item in found if not item.id.isdigit()]
    preferred = preferred_language(user, languages)
    return next(item for item in found if preferred in item.languages)


def _instant_anki(user: CustomUser, languages: Iterable[Language]) -> list[str]:
    """The languages whose new words become cards without an export."""
    if accounts.login_of(user) is None:
        return []
    off = LanguagePreferences.objects.filter(user=user, anki_instant=False)
    codes = set(off.values_list("language_id", flat=True))
    return [language.name for language in languages if language.google_code not in codes]


def _since(value: Any) -> datetime:
    since = datetime.fromisoformat(value if isinstance(value, str) else "")
    return make_aware(since) if is_naive(since) else since


@require_GET
@api_login_required
def export_options(request: HttpRequest) -> JsonResponse:
    """What can be exported, and how the `language` was exported the last time."""
    user = get_custom_user(request)
    found = selections(user)
    if not found:
        return JsonResponse({"selections": []})
    selected = request.GET.get("language")
    selection = next((item for item in found if item.id == selected), None)
    if selection is None:
        if selected:
            return refusal("There are no words in this language", "language", status=404)
        selection = _default(user, found)
    last = (
        WordsExport.objects.filter(user=user, language__in=selection.languages)
        .order_by("-export_datetime")
        .first()
    )
    year_start = make_aware(datetime(timezone.now().year, 1, 1))  # noqa: DTZ001
    since = last.export_datetime if last else year_start
    return JsonResponse(
        {
            "selections": [
                {"id": item.id, "name": item.name, "group": item.id.isdigit()} for item in found
            ],
            "selected": selection.id,
            "since": since,
            "exported_before": last is not None,
            "words": selection.words(user).filter(last_lookup__gte=since).count(),
            "deck": WordsExport.get_default_deck_name(user, selection.main),
            "decks": WordsExport.get_previous_deck_names(user),
            "method": WordsExport.get_last_export_format(user, selection.main),
            "instant_anki": _instant_anki(user, selection.languages),
            "work": _told(user),
        },
    )


@require_GET
@api_login_required
def word_count(request: HttpRequest) -> JsonResponse:
    user = get_custom_user(request)
    selection = find_selection(user, request.GET.get("language"))
    if selection is None:
        return refusal("Language not found", "language", status=404)
    try:
        since = _since(request.GET.get("since"))
    except ValueError:
        return refusal("Enter a date and a time", "since")
    return JsonResponse({"words": selection.words(user).filter(last_lookup__gte=since).count()})


@require_http_methods(["GET", "POST"])
@api_login_required
def export_words(request: HttpRequest) -> JsonResponse:
    """POST starts it, GET tells of it, or of the last one. A repeated `id` is the same export."""
    if request.method == "POST":
        return _start(request)
    user, export_id = get_custom_user(request), request.GET.get("id", "")
    answer: dict[str, Any] = {"work": _told(user, export_id)}
    if export_id and answer["work"] and answer["work"]["id"] != export_id:
        done = WordsExport.objects.filter(user=user, details__id=export_id).first()
        if done:
            answer["was_done"] = done.export_format
    return JsonResponse(answer)


def _start(request: HttpRequest) -> JsonResponse:  # noqa: PLR0911
    user = get_custom_user(request)
    data = json_object(request)
    selection = find_selection(user, data.get("language"))
    if selection is None:
        return refusal("Language not found", "language", status=404)
    method = data.get("method")
    if method not in ("ankiConnect", "ankiFile", "csvFile"):
        return refusal("Invalid export method", "method")
    deck = str(data.get("deck") or "").strip()
    if not deck and method != "csvFile":
        return refusal("Enter the name of the deck", "deck")
    try:
        since = _since(data.get("since"))
    except ValueError:
        return refusal("Enter a date and a time", "since")

    export_id = str(data.get("id") or "")
    if not export_id:
        return refusal("The export needs an `id`")
    if not selection.words(user).filter(last_lookup__gte=since).exists():
        return refusal("No words to export")

    def work() -> dict[str, Any]:
        return _export(user, selection, since=since, method=method, deck=deck, export_id=export_id)

    JOBS.start(user.pk, export_id, "export", work)
    return JsonResponse({"work": _told(user, export_id)})


def _told(user: CustomUser, export_id: str = "") -> dict[str, Any] | None:
    job = JOBS.get(user.pk, export_id) or JOBS.last(user.pk)
    return job and {
        "id": job.id,
        "state": job.state,
        "error": job.error,
        "words": job.result.get("words"),
        "skipped": job.result.get("skipped"),
        "name": job.result.get("name"),
    }


def _export(  # noqa: PLR0913
    user: CustomUser,
    selection: Selection,
    *,
    since: datetime,
    method: str,
    deck: str,
    export_id: str,
) -> dict[str, Any]:
    # Asked for again after a restart of the server.
    done = WordsExport.objects.filter(user=user, details__id=export_id).first()
    # The next export starts here: the reader looks words up while this one is made.
    until = done.export_datetime if done else timezone.now()
    words = selection.words(user).filter(last_lookup__gte=since, last_lookup__lt=until)
    count = done.word_count if done else words.count()
    details = done.details if done else {"format": method, "id": export_id}
    result: dict[str, Any] = {}
    if method == "ankiConnect":
        if "skipped" not in details:
            taken = export_words_to_anki_connect(selection.main, words, deck)
            details["skipped"], count = count - taken, taken
        result = {"skipped": details["skipped"]}
    elif method == "ankiFile":
        file, name = export_words_to_anki_file(selection.main, words, deck)
        result = {"file": file.read(), "name": name, "type": "application/octet-stream"}
    else:
        file, name = export_words_to_csv_file(selection.main, words)
        result = {"file": file.read(), "name": name, "type": "text/csv"}
    if done is None:
        for language in selection.languages:
            WordsExport.objects.create(
                user=user,
                language=language,
                export_datetime=until,
                word_count=count,
                details=details,
                deck_name=deck,
                export_format=method,
            )
        logger.info("Exported %d words of %s with %s", count, selection.name, method)
    return {**result, "words": count}


@require_http_methods(["DELETE"])
@api_login_required
def forget_export(request: HttpRequest, export_id: str) -> JsonResponse:
    """The app told the reader of its end, and has its file."""
    JOBS.forget(get_custom_user(request).pk, export_id)
    return JsonResponse({})


@require_GET
@api_login_required
def export_file(request: HttpRequest, export_id: str) -> HttpResponse:
    job = JOBS.get(get_custom_user(request).pk, export_id)
    if job is None or "file" not in job.result:
        return refusal("No such export", status=404)
    return HttpResponse(
        job.result["file"],
        content_type=job.result["type"],
        headers={"Content-Disposition": f'attachment; filename="{job.result["name"]}"'},
    )

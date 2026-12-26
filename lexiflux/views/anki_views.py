"""The reader's AnkiWeb login and the state of their collection."""

from collections.abc import Callable
from typing import Any

from django.http import HttpRequest, JsonResponse
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_GET, require_POST

from lexiflux.anki import accounts, instant
from lexiflux.auth import api_login_required
from lexiflux.background import WORKING, Jobs
from lexiflux.custom_user import get_custom_user
from lexiflux.models import AnkiWebConnection, CustomUser, LanguagePreferences
from lexiflux.views.json_api import json_object

JOBS = Jobs()


def _sync(login: accounts.Login) -> dict[str, Any]:
    state, status, error = accounts.status_of(login.account)
    return {
        "state": state,
        "error": error,
        "write_error": instant.write_errors.get(login.account),
        "last": status
        and {
            "at": status.last_sync_at,
            "result": status.last_result,
            "error": status.sync_error,
            "waiting": status.unsynced_changes,
            "one_way": status.full_sync_required,
            "newer_on_ankiweb": status.ankiweb_newer,
        },
    }


def _answer(user: CustomUser) -> JsonResponse:
    job = JOBS.last(user.pk)
    login = accounts.login_of(user)
    # Asking for the state would open the collection that the job is closing.
    is_busy = job is not None and job.state == WORKING
    preferences = LanguagePreferences.objects.filter(user=user).select_related("language")
    return JsonResponse(
        {
            "login": login and login.username,
            "own": login is not None and login.source == AnkiWebConnection.OWN,
            "sync": _sync(login) if login and not is_busy else None,
            "languages": [
                {
                    "code": item.language_id,
                    "name": item.language.name,
                    "instant": item.anki_instant,
                    "deck": instant.deck_of(item),
                }
                for item in preferences.order_by("language__name")
            ],
            "work": job
            and {
                "id": job.id,
                "kind": job.kind,
                "state": job.state,
                "error": job.error,
                "warning": job.result.get("warning"),
            },
        },
    )


@require_GET
@api_login_required
def anki_state(request: HttpRequest) -> JsonResponse:
    return _answer(get_custom_user(request))


def _start(
    request: HttpRequest,
    kind: str,
    work: Callable[[CustomUser, dict[str, Any]], str | None],
) -> JsonResponse:
    """The answer to `anki_state` tells of the end of the `work`, which may return a warning."""
    user = get_custom_user(request)
    data = json_object(request)
    job_id = str(data.get("id") or "")
    if not job_id:
        raise ValueError("The request needs an `id`")
    JOBS.start(user.pk, job_id, kind, lambda: {"warning": work(user, data)})
    return _answer(user)


@sensitive_variables()
def _connect(user: CustomUser, data: dict[str, Any]) -> str | None:
    error = accounts.connect(
        user,
        str(data.get("username") or ""),
        str(data.get("password") or ""),
    )
    return error and f"The last sync of the previous account failed: {error}"


def _disconnect(user: CustomUser, _data: dict[str, Any]) -> str | None:
    error = accounts.disconnect(user)
    return error and f"Disconnected, but the last sync failed: {error}"


def _take_copy(user: CustomUser, _data: dict[str, Any]) -> str | None:
    """Only when a one-way sync is due: asked for twice, it must not throw newer notes away."""
    login = accounts.login_of(user)
    if login is None:
        raise ValueError("Nothing was taken: AnkiWeb is not connected.")
    if not accounts.needs_ankiweb_copy(login.account):
        raise ValueError("Nothing was taken: AnkiWeb does not ask for a one-way sync now.")
    accounts.take_ankiweb_copy(login.account)
    return None


@require_POST
@api_login_required
@sensitive_variables()
def anki_connect(request: HttpRequest) -> JsonResponse:
    return _start(request, "connect", _connect)


@require_POST
@api_login_required
def anki_disconnect(request: HttpRequest) -> JsonResponse:
    return _start(request, "disconnect", _disconnect)


@require_POST
@api_login_required
def anki_take_copy(request: HttpRequest) -> JsonResponse:
    return _start(request, "take-copy", _take_copy)

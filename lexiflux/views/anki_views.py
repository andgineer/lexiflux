"""The Anki page: the reader's AnkiWeb login and the state of their collection."""

from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_POST

from lexiflux.anki import accounts
from lexiflux.auth import smart_login_required
from lexiflux.custom_user import get_custom_user
from lexiflux.models import AnkiWebConnection


@smart_login_required  # type: ignore
def anki_page(request: HttpRequest) -> HttpResponse:
    user = get_custom_user(request)
    login = accounts.login_of(user)
    context: dict = {
        "login": login,
        "own": login is not None and login.source == AnkiWebConnection.OWN,
        "server_login": accounts.environment_credentials() is not None,
    }
    if login is not None:
        state, status, error = accounts.status_of(login.account)
        context.update({"state": state, "status": status, "error": error})
    return render(request, "anki.html", context)


@smart_login_required
@require_POST  # type: ignore
@sensitive_post_parameters("password")
@sensitive_variables("password")
def anki_connect(request: HttpRequest) -> HttpResponse:
    user = get_custom_user(request)
    password = request.POST.get("password", "")
    try:
        left_error = accounts.connect(user, request.POST.get("username", ""), password)
    except accounts.ConnectError as exc:
        messages.error(request, str(exc))
        return redirect("anki")
    messages.success(request, "Connected to AnkiWeb.")
    if left_error:
        messages.warning(request, f"The last sync of the previous account failed: {left_error}")
    return redirect("anki")


@smart_login_required
@require_POST  # type: ignore
def anki_disconnect(request: HttpRequest) -> HttpResponse:
    error = accounts.disconnect(get_custom_user(request))
    if error:
        messages.warning(request, f"Disconnected, but the last sync failed: {error}")
    else:
        messages.success(request, "Disconnected from AnkiWeb.")
    return redirect("anki")


@smart_login_required
@require_POST  # type: ignore
def anki_take_copy(request: HttpRequest) -> HttpResponse:
    login = accounts.login_of(get_custom_user(request))
    if login is not None:
        accounts.take_ankiweb_copy(login.account)
        messages.info(request, "Taking AnkiWeb's copy of your collection.")
    return redirect("anki")

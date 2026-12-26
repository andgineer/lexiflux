"""The AI keys that users set for themselves. Their values never go back to the browser."""

from django.http import HttpRequest, JsonResponse
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_GET, require_http_methods

from lexiflux.auth import api_login_required
from lexiflux.custom_user import get_custom_user
from lexiflux.language.ai_keys import ai_keys, key_rows
from lexiflux.language.broker import refresh_keys, serves_server_keys
from lexiflux.language.key_store import clear_own_key, save_own_key
from lexiflux.views.json_api import json_object, refusal


@require_GET
@api_login_required
def ai_key_list(request: HttpRequest) -> JsonResponse:
    user = get_custom_user(request)
    return JsonResponse({"keys": key_rows(user.id), "server_keys": serves_server_keys()})


@require_http_methods(["POST", "DELETE"])
@api_login_required
@sensitive_variables("data", "value")
def ai_key_api(request: HttpRequest, ref: str) -> JsonResponse:
    user = get_custom_user(request)
    if ref not in {key.ref for key in ai_keys()}:
        return refusal(f"Unknown key {ref}", status=404)
    if request.method == "DELETE":
        clear_own_key(user, ref)
    else:
        value = json_object(request).get("key")
        value = value.strip() if isinstance(value, str) else ""
        if not value:
            return refusal("Enter a key to save", "key")
        save_own_key(user, ref, value)
    refresh_keys()
    (row,) = key_rows(user.id, {ref})
    return JsonResponse({"key": row})

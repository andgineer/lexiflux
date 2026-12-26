"""The language the reader speaks, asked at the first run and changed later."""

import json

from django.db import transaction
from django.http import HttpRequest, JsonResponse
from django.views.decorators.http import require_http_methods

from lexiflux.auth import api_login_required
from lexiflux.custom_user import get_custom_user
from lexiflux.language_preferences_default import add_language_pair_articles
from lexiflux.models import LanguagePreferences
from lexiflux.views.library_views import find_language, language_choices


@require_http_methods(["GET", "PUT"])
@api_login_required
def my_language(request: HttpRequest) -> JsonResponse:
    user = get_custom_user(request)
    if request.method == "PUT":
        try:
            data = json.loads(request.body)
        except ValueError:
            data = None
        code = data.get("language") if isinstance(data, dict) else None
        language = find_language(code)
        if language is None:
            message = "Unknown language" if code else "Choose your language"
            return JsonResponse({"error": message, "fields": {"language": message}}, status=400)

        with transaction.atomic():
            is_first = user.language_id is None
            user.language = language
            user.save()
            preferences = LanguagePreferences.objects.filter(user=user)
            if is_first or data.get("everywhere") is True:
                preferences.update(user_language=language)
            if is_first:
                # These were created before the user had a language.
                for item in preferences:
                    add_language_pair_articles(item)
    return JsonResponse({"language": user.language_id, "languages": language_choices()})

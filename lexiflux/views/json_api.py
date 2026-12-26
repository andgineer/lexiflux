"""What the JSON endpoints of the app have in common."""

import json
from typing import Any

from django.http import HttpRequest, JsonResponse


def json_object(request: HttpRequest) -> dict[str, Any]:
    """The middleware answers a `ValueError` with 400 and its text."""
    try:
        data = json.loads(request.body)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise ValueError("The request is not a JSON object")  # noqa: TRY004
    return data


def refusal(error: str, field: str | None = None, status: int = 400) -> JsonResponse:
    """What is wrong, and next to which field the app shows it."""
    fields = {"fields": {field: error}} if field else {}
    return JsonResponse({"error": error, **fields}, status=status)

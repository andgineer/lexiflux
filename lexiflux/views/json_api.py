"""What the JSON endpoints of the app have in common."""

import json
from collections.abc import Iterator
from typing import Any

from django.http import HttpRequest, JsonResponse, StreamingHttpResponse

NDJSON_CONTENT_TYPE = "application/x-ndjson"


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


def _ndjson_line(event: dict[str, Any]) -> bytes:
    return (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8")


def ndjson_response(events: Iterator[dict[str, Any]]) -> StreamingHttpResponse:
    response = StreamingHttpResponse(
        (_ndjson_line(event) for event in events),
        content_type=NDJSON_CONTENT_TYPE,
    )
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"
    return response

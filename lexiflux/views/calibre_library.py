"""The local Calibre library used by Book Chat in single-user mode."""

import sqlite3
from pathlib import Path

from django.http import HttpRequest, JsonResponse
from django.views.decorators.http import require_http_methods

from lexiflux.auth import api_login_required
from lexiflux.language.book_chat import calibre, catalog_export, catalog_index, look_inside
from lexiflux.views.json_api import json_object, refusal


def _save(request: HttpRequest) -> JsonResponse | None:
    value = json_object(request).get("folder", False)
    folder = None
    if value is not None:
        if not isinstance(value, str) or not Path(value.strip()).is_absolute():
            return refusal("Enter the full path to your Calibre library.", "folder")
        folder = Path(value.strip())
        if calibre.record_count(folder) is None:
            return refusal("Choose a Calibre folder with a readable metadata.db.", "folder")
    try:
        calibre.save_folder(folder)
    except OSError:
        return refusal("Could not save the library location.", status=500)

    return None


def _export(request: HttpRequest, data: dict, current: Path | None) -> JsonResponse:
    key = data.get("id")
    if (
        current is None
        or request.content_type != "application/json"
        or data.get("folder") != str(current)
        or type(key) is not int
        or not 0 < key < 2**63
        or not isinstance(data.get("token"), str)
    ):
        return refusal("Check the selected library and book.")
    try:
        if data["action"] == "convert":
            catalog_export.CONVERTER.start(current, key, data["token"])
            return JsonResponse({"started": key}, status=202)
        warning = catalog_export.export_ocr(current, key, data["token"])
    except (calibre.CalibreReadError, OSError) as exc:
        return refusal(str(exc))
    return JsonResponse({"added": key, "warning": warning})


def _choices(current: Path | None) -> JsonResponse:
    if not current:
        return refusal("Select a Calibre library first.")
    try:
        return JsonResponse(
            {"folder": str(current), "books": catalog_export.candidates(current)},
        )
    except (OSError, sqlite3.Error):
        return refusal("Could not read the library. Quit Calibre and retry.")


def _action(request: HttpRequest, current: Path | None) -> JsonResponse | None:
    data = json_object(request)
    action = data.get("action")
    if action in ("export", "convert"):
        return _export(request, data, current)
    if action not in catalog_index.ACTIONS or current is None:
        return refusal("Select a Calibre library and a valid action.")
    if action == "retry":
        key = data.get("id")
        if (
            type(key) is not int
            or not 0 < key < 2**63
            or data.get("folder") != str(current)
            or not catalog_index.WORKER.request(current, action, key)
        ):
            return refusal("The book or library has changed. Check the connection and retry.")
    else:
        catalog_index.WORKER.request(current, action)
    return None


@require_http_methods(["GET", "PUT", "POST"])
@api_login_required
def library(request: HttpRequest) -> JsonResponse:
    if not calibre.available():
        return refusal("Calibre is available in single-user mode only.", status=403)
    if request.method == "PUT" and (error := _save(request)):
        return error
    custom = calibre.custom_folder()
    detected = calibre.detected_folder()
    current = custom or detected
    if request.method == "GET" and request.GET.get("exports"):
        return _choices(current)
    if request.method == "POST":
        try:
            if response := _action(request, current):
                return response
        except sqlite3.OperationalError as exc:
            if getattr(exc, "sqlite_errorcode", None) not in (
                sqlite3.SQLITE_BUSY,
                sqlite3.SQLITE_LOCKED,
            ):
                raise
            return refusal("The catalog is busy. Please retry in a moment.", status=503)
    else:
        catalog_index.WORKER.start()
        if request.method == "PUT":
            catalog_index.WORKER.wake.set()
    brief = request.method == "GET" and bool(request.GET.get("brief"))
    return _status(custom, detected, brief)


def _status(custom: Path | None, detected: Path | None, brief: bool) -> JsonResponse:
    current = custom or detected
    result = {
        "custom": str(custom) if custom else None,
        "detected": str(detected) if detected else None,
        "count": calibre.record_count(current) if current else None,
        "index": catalog_index.status(current, brief=brief) if current else None,
    }
    if not brief:
        if current and (job := catalog_export.CONVERTER.status(current)):
            result["conversion"] = job
        result["activity"] = look_inside.JOBS.activity(current) if current else []
    return JsonResponse(result)

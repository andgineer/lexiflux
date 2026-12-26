import io
import json
import logging
import os
import tempfile
import zipfile
from collections.abc import Callable
from pathlib import Path
from uuid import UUID

from django.conf import settings as django_settings
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import UploadedFile
from django.core.validators import URLValidator
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.http import require_GET, require_POST
from requests import RequestException

from lexiflux.auth import api_login_required, smart_login_required
from lexiflux.custom_user import get_custom_user
from lexiflux.ebook.book_loader_base import BookLoaderBase
from lexiflux.ebook.book_loader_epub import BookLoaderEpub
from lexiflux.ebook.book_loader_html import BookLoaderHtml
from lexiflux.ebook.book_loader_plain_text import BookLoaderPlainText
from lexiflux.ebook.book_loader_url import BookLoaderURL, CleaningLevel
from lexiflux.ebook.import_jobs import JOBS, BookImportError
from lexiflux.models import APIToken, Book, CustomUser

logger = logging.getLogger(__name__)

Created = Callable[[BookLoaderBase], Book]


@require_POST
@api_login_required
def import_book(request: HttpRequest) -> JsonResponse:
    """Start an import; its end is told by `import_state`."""
    user = get_custom_user(request)
    try:
        job_id = UUID(request.POST.get("id", ""))
    except ValueError:
        return JsonResponse({"error": "`id` must be a UUID"}, status=400)
    job = JOBS.get(user.pk, job_id)
    if job is None:
        try:
            field, work = _import_work(request, user, job_id)
        except BookImportError as error:
            return JsonResponse(
                {"error": str(error), "fields": {error.field: str(error)}},
                status=400,
            )
        job = JOBS.start(user.pk, job_id, field, work)
    return JsonResponse(job.to_dict())


@require_GET
@api_login_required
def import_state(request: HttpRequest, job_id: UUID) -> JsonResponse:
    job = JOBS.get(get_custom_user(request).pk, job_id)
    if job is None:
        return JsonResponse({"error": "No such import"}, status=404)
    return JsonResponse(job.to_dict())


def _import_work(
    request: HttpRequest,
    user: CustomUser,
    job_id: UUID,
) -> tuple[str, Callable[[], Book]]:
    """The field and the rest of the work, that takes long. Refuses at once what it can."""
    import_type = request.POST.get("importType", "file")

    def created(loader: BookLoaderBase) -> Book:
        return _created(loader, user, job_id)

    if import_type == "file":
        return "file", _file_work(request, created)
    if import_type == "url":
        return "url", _url_work(request, created)
    if import_type == "paste":
        return "pasted_content", _paste_work(request, created)
    raise BookImportError(f"Unknown import type: {import_type}", "importType")


def _file_work(request: HttpRequest, created: Created) -> Callable[[], Book]:
    file = request.FILES.get("file")
    if not file or not file.name:
        raise BookImportError("No file provided", "file")
    loaders: dict[str, type[BookLoaderBase]] = {
        "txt": BookLoaderPlainText,
        "html": BookLoaderHtml,
        "epub": BookLoaderEpub,
    }
    loader = loaders.get(file.name.rsplit(".", maxsplit=1)[-1].lower())
    if loader is None:
        raise BookImportError(f"Unsupported file format for {file.name}", "file")
    return _uploaded_work(file, loader, file.name, created)


def _paste_work(request: HttpRequest, created: Created) -> Callable[[], Book]:
    # Sent as a file: Django refuses long texts in ordinary fields.
    pasted = request.FILES.get("pasted_content")
    if not pasted or not pasted.read().strip():
        raise BookImportError("Choose a file, or paste a link or text", "pasted_content")
    if request.POST.get("paste_format") == "html":
        return _uploaded_work(pasted, BookLoaderHtml, "pasted_content.html", created)
    return _uploaded_work(pasted, BookLoaderPlainText, "pasted_text.txt", created)


def _uploaded_work(
    upload: UploadedFile,
    loader: type[BookLoaderBase],
    filename: str,
    created: Created,
) -> Callable[[], Book]:
    # Django removes the upload when the request ends. An unused folder goes with its object.
    folder = tempfile.TemporaryDirectory(prefix="lexiflux-import-")
    path = Path(folder.name) / "book"
    with path.open("wb") as copy:
        for chunk in upload.chunks():
            copy.write(chunk)

    def work() -> Book:
        with folder:
            return created(loader(str(path), original_filename=filename))

    return work


def _url_work(request: HttpRequest, created: Created) -> Callable[[], Book]:
    url = request.POST.get("url", "").strip()
    if not url:
        raise BookImportError("No URL provided", "url")
    try:
        URLValidator(schemes=["http", "https"])(url)
    except ValidationError as error:
        raise BookImportError("Invalid URL format", "url") from error
    cleaning_level = request.POST.get("cleaning_level", CleaningLevel.MODERATE.value)
    if cleaning_level not in [level.value for level in CleaningLevel]:
        raise BookImportError(f"Unknown cleaning level: {cleaning_level}", "cleaning_level")

    def work() -> Book:
        try:
            loader = BookLoaderURL(url, cleaning_level=cleaning_level)
        except RequestException as error:
            raise BookImportError(f"The page could not be loaded: {error}", "url") from error
        return created(loader)

    return work


def _created(loader: BookLoaderBase, user: CustomUser, job_id: UUID) -> Book:
    try:
        # Not by email: a user without one would give the book to everybody.
        book = loader.create(None)
        book.owner = user
        book.public = False
        book.import_id = job_id
        book.save()
    except Exception:
        if loader.book is not None:
            loader.book.delete()
        raise
    return book


@smart_login_required
@require_GET  # type: ignore
def download_calibre_plugin(request: HttpRequest) -> HttpResponse:
    """Generate and download Calibre plugin with API token."""
    user = get_custom_user(request)

    # Get the calibre_plugin directory path
    calibre_plugin_dir = os.path.join(
        django_settings.BASE_DIR,
        "lexiflux",
        "calibre_plugin",
    )

    # Ensure the directory exists
    if not os.path.exists(calibre_plugin_dir):
        raise ValueError(
            "Calibre plugin directory not found. "
            "Please create the calibre_plugin directory with the plugin files.",
        )

    # Get server URL from request
    server_url = request.build_absolute_uri("/")[:-1]  # Remove trailing slash

    # Generate API token for this user
    api_token_obj = APIToken.generate_for_user(user, name="Calibre Plugin")
    api_token = api_token_obj.token

    logger.info(f"Generated Calibre plugin token for user {user.email}")

    # Create ZIP file in memory
    zip_buffer = io.BytesIO()

    with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zip_file:
        # Walk through the calibre_plugin directory
        for root, _dirs, files in os.walk(calibre_plugin_dir):
            for file in files:
                file_path = os.path.join(root, file)
                # Calculate relative path for ZIP
                arcname = os.path.relpath(file_path, calibre_plugin_dir)

                # Read file content
                with open(file_path, "rb") as f:
                    content = f.read()

                # If it's __init__.py, set server-specific defaults
                if file == "__init__.py":
                    # Constants for replacement - must match exactly what's in __init__.py
                    default_server_url_placeholder = (
                        "'server_url': 'https://your-lexiflux-server.com'"
                    )
                    default_api_token_placeholder = "'api_token': ''"  #  noqa: S105

                    content_str = content.decode("utf-8")
                    # Replace default server URL with actual server URL
                    content_str = content_str.replace(
                        default_server_url_placeholder,
                        f"'server_url': '{server_url}'",
                    )
                    # Set the API token as default if provided
                    if api_token:
                        content_str = content_str.replace(
                            default_api_token_placeholder,
                            f"'api_token': '{api_token}'",
                        )
                    content = content_str.encode("utf-8")

                # Add file to ZIP
                zip_file.writestr(arcname, content)

        # Ensure plugin-import-name file exists
        import_name_file = "plugin-import-name-lexiflux.txt"
        if import_name_file not in [
            f for _, _, files in os.walk(calibre_plugin_dir) for f in files
        ]:
            # Create empty file if it doesn't exist
            zip_file.writestr(import_name_file, "")

    zip_buffer.seek(0)

    response = HttpResponse(zip_buffer.getvalue(), content_type="application/zip")
    response["Content-Disposition"] = 'attachment; filename="Lexiflux_Calibre_Plugin.zip"'
    return response


@require_POST
@api_login_required
def generate_api_token(request: HttpRequest) -> JsonResponse:
    """Generate a new API token for the user, removing old ones with the same name."""
    user = get_custom_user(request)
    try:
        data = json.loads(request.body)
        name = data.get("name", "API Token")

        # Remove existing tokens with the same name for this user
        old_tokens_count = APIToken.objects.filter(user=user, name=name).count()
        APIToken.objects.filter(user=user, name=name).delete()

        # Generate new token
        api_token_obj = APIToken.generate_for_user(user, name=name)

        logger.info(
            f"Generated new API token '{name}' for user {user.email}, "
            f"removed {old_tokens_count} old tokens",
        )

        return JsonResponse(
            {
                "success": True,
                "token": api_token_obj.token,
                "name": name,
                "replaced_count": old_tokens_count,
            },
        )

    except Exception as e:  # noqa: BLE001
        logger.error(f"Error generating API token: {e}")
        return JsonResponse(
            {
                "success": False,
                "error": "Failed to generate token",
            },
            status=500,
        )

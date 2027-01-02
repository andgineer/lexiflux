"""Views for Calibre Smart Device integration."""

import base64
import json
import logging
import tempfile
import uuid
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from django.http import HttpRequest, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from lexiflux.ebook.private_import import LOADERS, create_private_book
from lexiflux.language.book_chat import lexicon
from lexiflux.language.book_chat.calibre import LANGUAGE_CODES, source_ids
from lexiflux.models import APIToken, Author, Book, CustomUser, Language

logger = logging.getLogger(__name__)

# Calibre Smart Device Protocol constants
DEVICE_NAME = "Lexiflux"
DEVICE_VERSION = "1.0.0"
PREFERRED_FORMATS = ["epub", "html", "txt"]


def _get_authenticated_user(request: HttpRequest) -> CustomUser | None:
    """Get authenticated user from request. Always requires valid token."""
    # For Calibre uploads, we ALWAYS require token authentication
    # skip_auth does NOT bypass API authentication

    auth_header = request.META.get("HTTP_AUTHORIZATION", "")
    if not auth_header.startswith("Bearer "):
        logger.warning("No Bearer token provided for Calibre upload")
        return None

    token = auth_header[7:]  # Remove 'Bearer ' prefix

    # Validate token against database
    try:
        api_token = APIToken.objects.select_related("user").get(
            token=token,
            is_active=True,
        )

        # Update last used timestamp
        api_token.touch()

        logger.info(f"Calibre upload authenticated for user {api_token.user.email}")
        return api_token.user

    except APIToken.DoesNotExist:
        logger.error(f"Invalid or inactive API token: {token[:10]}...")
        return None


@csrf_exempt  # type: ignore[arg-type]
@require_GET  # type: ignore[arg-type]
def calibre_handshake(request: HttpRequest) -> JsonResponse:
    """Handle Calibre device discovery handshake."""
    try:
        # Parse query parameters for device discovery
        stage = request.GET.get("stage", "1")

        if stage == "1":
            # Initial handshake - return device capabilities
            response_data = {
                "stage": 1,
                "device_name": DEVICE_NAME,
                "device_version": DEVICE_VERSION,
                "preferred_formats": PREFERRED_FORMATS,
                "can_stream_books": True,
                "can_receive_books": True,
                "supports_cover_upload": False,
                "supports_annotations": False,
                "password_required": False,  # TODO: Add password support if needed
            }
            logger.info(f"Calibre handshake stage 1: {response_data}")
            return JsonResponse(response_data)

        if stage == "2":
            # Confirm connection
            response_data = {
                "stage": 2,
                "device_name": DEVICE_NAME,
                "status": "connected",
                "session_id": str(uuid.uuid4()),
            }
            logger.info(f"Calibre handshake stage 2: {response_data}")
            return JsonResponse(response_data)

        return JsonResponse({"error": "Invalid handshake stage"}, status=400)

    except Exception as e:  # noqa: BLE001
        logger.error(f"Error in Calibre handshake: {e}")
        return JsonResponse({"error": str(e)}, status=500)


@csrf_exempt  # type: ignore[arg-type]
@require_POST  # type: ignore[arg-type]
def calibre_upload_book(request: HttpRequest) -> JsonResponse:
    """Handle book upload from Calibre."""
    try:
        # Check authentication
        user = _get_authenticated_user(request)
        if user is None:
            return JsonResponse({"error": "Authentication required"}, status=401)

        # Handle both form data and JSON uploads
        if request.content_type and "multipart/form-data" in request.content_type:
            # Standard file upload
            return _handle_file_upload(request, user)
        # JSON-based chunked upload
        return _handle_json_upload(request, user)

    except Exception as e:  # noqa: BLE001
        logger.error(f"Error uploading book from Calibre: {e}")
        return JsonResponse({"error": str(e)}, status=500)


def _handle_file_upload(request: HttpRequest, user: CustomUser) -> JsonResponse:
    """Handle standard file upload from Calibre."""
    file = request.FILES.get("book_file")
    if not file:
        return JsonResponse({"error": "No file provided"}, status=400)

    # Get metadata from form data
    metadata_json = request.POST.get("metadata", "{}")
    try:
        metadata = json.loads(metadata_json)
    except json.JSONDecodeError:
        metadata = {}

    filename = file.name or "uploaded_book.epub"
    book = _import_book(filename, file.chunks(), metadata, user)

    logger.info(f"Successfully imported book from Calibre: {book.title}")
    return JsonResponse(
        {
            "status": "success",
            "book_id": book.id,
            "book_code": book.code,
            "title": book.title,
            "message": f"Book '{book.title}' imported successfully",
        },
    )


def _handle_json_upload(request: HttpRequest, user: CustomUser) -> JsonResponse:
    """Handle JSON-based chunked upload from Calibre."""
    try:
        data = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON"}, status=400)

    opcode = data.get("opcode")

    if opcode == "UPLOAD_BOOK":
        # Handle book upload with metadata
        book_data = data.get("book_data", {})
        filename = book_data.get("filename", "unknown.epub")
        file_content = book_data.get("content")  # Base64 encoded content
        metadata = data.get("metadata", {})

        if not file_content:
            return JsonResponse({"error": "No book content provided"}, status=400)

        try:
            decoded_content = base64.b64decode(file_content)
        except Exception as e:  # noqa: BLE001
            return JsonResponse({"error": f"Invalid base64 content: {e}"}, status=400)

        book = _import_book(filename, [decoded_content], metadata, user)

        logger.info(f"Successfully imported book from Calibre JSON: {book.title}")
        return JsonResponse(
            {
                "opcode": "UPLOAD_BOOK_RESPONSE",
                "status": "success",
                "book_id": book.id,
                "book_code": book.code,
                "title": book.title,
                "message": f"Book '{book.title}' imported successfully",
            },
        )

    return JsonResponse({"error": f"Unknown opcode: {opcode}"}, status=400)


def _import_book(
    filename: str,
    content: Iterable[bytes],
    metadata: dict[str, Any],
    user: CustomUser,
) -> Book:
    file_extension = filename.rsplit(".", maxsplit=1)[-1].lower()
    loader_class = LOADERS.get(file_extension)
    if loader_class is None:
        raise ValueError(f"Unsupported file format: {file_extension}")

    with tempfile.TemporaryDirectory(prefix="lexiflux-calibre-") as folder:
        path = Path(folder) / "book"
        with path.open("wb") as copy:
            copy.writelines(content)
        loader = loader_class(str(path), original_filename=filename)
        return create_private_book(loader, user, lambda book: _finish_import(book, metadata))


def _finish_import(book: Book, metadata: dict[str, Any]) -> None:
    """Save Calibre metadata and make the edition available on the next Library refresh."""
    if title := metadata.get("title"):
        book.title = title
    if authors := metadata.get("authors"):
        name = authors[0] if isinstance(authors, list) else authors
        book.author, created = Author.objects.get_or_create(name=name, defaults={"name": name})
        if created:
            logger.info("Created new author: %s", name)
    if language := metadata.get("language"):
        try:
            book.language = Language.objects.get(google_code=LANGUAGE_CODES.get(language, language))
        except Language.DoesNotExist:
            logger.warning("Language %s not found in database", language)

    book.calibre_library_uuid, book.calibre_book_uuid = source_ids(
        metadata.get("library_uuid"),
        metadata.get("book_uuid"),
    )
    book.save()
    if not book.calibre_book_uuid:
        # Older plugins lack provenance. Refresh only reads existing edition digests.
        try:
            lexicon.index_import(book)
        except Exception:  # noqa: BLE001
            logger.exception("Could not index Calibre import %s for discovery", book.pk)


@csrf_exempt  # type: ignore[arg-type]
@require_GET  # type: ignore[arg-type]
def calibre_status(request: HttpRequest) -> JsonResponse:
    """Return Calibre device status with authentication check."""
    try:
        # Check authentication if token is provided
        auth_header = request.META.get("HTTP_AUTHORIZATION", "")
        authenticated_user = None

        if auth_header.startswith("Bearer "):
            authenticated_user = _get_authenticated_user(request)
            if authenticated_user is None:
                return JsonResponse({"error": "Invalid or expired token"}, status=401)

        # Get basic status information
        book_count = Book.objects.count()
        user_count = CustomUser.objects.count()

        status_data = {
            "device_name": DEVICE_NAME,
            "device_version": DEVICE_VERSION,
            "status": "ready",
            "book_count": book_count,
            "user_count": user_count,
            "preferred_formats": PREFERRED_FORMATS,
            "authenticated": authenticated_user is not None,
            "user_email": authenticated_user.email if authenticated_user else None,
            "timestamp": str(uuid.uuid4()),  # Simple timestamp/session marker
        }

        return JsonResponse(status_data)

    except Exception as e:  # noqa: BLE001
        logger.error(f"Error getting Calibre status: {e}")
        return JsonResponse({"error": str(e)}, status=500)

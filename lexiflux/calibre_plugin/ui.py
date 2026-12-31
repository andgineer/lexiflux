"""Send selected books from Calibre to Lexiflux."""

import json
import mimetypes
import os
import ssl
from dataclasses import dataclass
from tempfile import TemporaryDirectory
from threading import Event
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4

from calibre.ebooks.conversion.config import sort_formats_by_preference
from calibre.ebooks.conversion.plumber import supported_input_formats
from calibre.gui2 import I, error_dialog, open_url, question_dialog
from calibre.gui2.actions import InterfaceAction
from calibre.utils.config import prefs
from calibre.utils.ipc.simple_worker import WorkerError, fork_job
from PyQt5.Qt import (
    QDialog, QHBoxLayout, QIcon, QLabel, QPlainTextEdit, QPixmap, QProgressBar,
    QPushButton, Qt, QThread, QUrl, QVBoxLayout,
)
from PyQt5.QtCore import pyqtSignal


DIRECT_FORMATS = ("EPUB", "HTML", "TXT")


@dataclass
class SelectedBook:
    book_id: int
    title: str
    fmt: str = ""
    problem: str = ""

    @property
    def needs_conversion(self):
        return bool(self.fmt) and self.fmt not in DIRECT_FORMATS


def selected_formats(db, book_ids):
    # Recipes are instructions for downloading news, not stored books.
    convertible = {fmt.upper() for fmt in supported_input_formats()} - {
        "RECIPE", "DOWNLOADED_RECIPE",
    }
    preferred = sort_formats_by_preference(sorted(convertible), prefs["input_format_order"])
    format_order = [*DIRECT_FORMATS, *preferred]
    books = []
    for book_id in book_ids:
        book = SelectedBook(book_id, f"Book ID {book_id}")
        try:
            book.title = db.field_for("title", book_id) or book.title
            formats = db.formats(book_id)
            book.fmt = next((fmt for fmt in format_order if fmt in formats), "")
            if not book.fmt:
                book.problem = (
                    f"Calibre cannot convert {', '.join(formats)} to EPUB."
                    if formats else "No book file in Calibre."
                )
        except Exception as exc:
            book.problem = str(exc)
        books.append(book)
    return books


def upload_book(server_url, api_token, source, metadata):
    """Upload one file and return its reader code, if supplied by the server."""
    boundary = uuid4().hex
    filename = os.path.basename(source.name).replace('"', '_').replace("\r", "_").replace("\n", "_")
    mime_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    fields = [
        f"--{boundary}",
        'Content-Disposition: form-data; name="metadata"',
        "",
        json.dumps(metadata),
        f"--{boundary}",
        f'Content-Disposition: form-data; name="book_file"; filename="{filename}"',
        f"Content-Type: {mime_type}",
        "",
        "",
    ]
    body = b"\r\n".join(field.encode() for field in fields) + source.read()
    body += f"\r\n--{boundary}--\r\n".encode()
    url = server_url.rstrip("/") + "/calibre/upload/"
    request = Request(url, data=body, headers={
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "Authorization": f"Bearer {api_token}",
    })
    context = None
    if urlsplit(url).scheme == "https" and urlsplit(url).hostname in {"localhost", "127.0.0.1"}:
        # Local development servers may use a self-signed certificate.
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    try:
        with urlopen(request, timeout=30, context=context) as response:
            result = json.load(response)
    except HTTPError as exc:
        with exc:
            try:
                detail = json.load(exc).get("error") or exc.reason
            except (ValueError, AttributeError):
                detail = exc.reason
        if exc.code in (404, 405):
            detail = f"{detail}. Check the server URL in the Send to Lexiflux plugin settings."
        raise ValueError(f"HTTP {exc.code}: {detail}") from exc
    if result.get("status") != "success":
        raise ValueError(result.get("error") or "Lexiflux did not confirm the import.")
    return result.get("book_code")


class UploadThread(QThread):
    progress_update = pyqtSignal(str, int)

    def __init__(self, db, books, convert, server_url, api_token):
        super().__init__()
        self.db = db
        self.books = books
        self.convert = convert
        self.server_url = server_url
        self.api_token = api_token
        self.cancelled = Event()
        self.sent = {}
        self.errors = []

    def run(self):
        for index, book in enumerate(self.books):
            if self.cancelled.is_set():
                break
            try:
                if book.problem:
                    raise ValueError(book.problem)
                if book.needs_conversion and not self.convert:
                    raise ValueError("EPUB conversion skipped.")
                if book.needs_conversion:
                    self.progress_update.emit(f"Converting {book.title} to EPUB…", index)
                    with TemporaryDirectory() as directory:
                        source = os.path.join(directory, "source." + book.fmt.lower())
                        self.db.copy_format_to(book.book_id, book.fmt, source)
                        path = os.path.join(directory, "book.epub")
                        fork_job(
                            "calibre.gui2.convert.gui_conversion", "gui_convert",
                            args=(source, path, []), abort=self.cancelled, no_output=True,
                        )
                        if self.cancelled.is_set():
                            break
                        with open(path, "rb") as epub:
                            self.send(book, epub, index)
                else:
                    source = self.db.format(book.book_id, book.fmt, as_file=True)
                    if source is None:
                        raise ValueError(f"The {book.fmt} file is missing from the library.")
                    with source:
                        self.send(book, source, index)
            except WorkerError as exc:
                trace = (exc.orig_tb or str(exc)).strip().splitlines()
                self.errors.append(f"{book.title} — EPUB conversion failed: {trace[-1]}")
            except Exception as exc:
                self.errors.append(f"{book.title} — {exc}")
            self.progress_update.emit("", index + 1)

    def send(self, book, source, index):
        metadata = self.db.get_metadata(book.book_id)
        fields = {
            "library_uuid": str(getattr(self.db, "library_id", "") or ""),
            "book_uuid": str(getattr(metadata, "uuid", "") or ""),
            "title": metadata.title,
            "authors": list(metadata.authors or []),
            "language": str(metadata.language) if metadata.language else "en",
            "series": metadata.series,
            "series_index": metadata.series_index,
            "tags": list(metadata.tags or []),
            "publisher": metadata.publisher,
            "published": str(metadata.pubdate) if metadata.pubdate else None,
            "identifier": metadata.isbn or None,
        }
        if not self.cancelled.is_set():
            self.progress_update.emit(f"Sending {book.title}…", index)
            self.sent[book.book_id] = upload_book(self.server_url, self.api_token, source, fields)


class UploadDialog(QDialog):
    def __init__(self, parent, book_ids, server_url, api_token):
        super().__init__(parent)
        self.db = parent.current_db.new_api
        self.book_ids = book_ids
        self.server_url = server_url.rstrip("/")
        self.api_token = api_token
        self.sent = {}
        self.upload_thread = None
        self.setWindowTitle("Send to Lexiflux")
        self.resize(500, 160)
        layout = QVBoxLayout(self)
        self.status_label = QLabel()
        self.status_label.setTextFormat(Qt.PlainText)
        layout.addWidget(self.status_label)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, len(book_ids))
        layout.addWidget(self.progress_bar)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.hide()
        layout.addWidget(self.details)

        buttons = QHBoxLayout()
        self.open_button = QPushButton("Open in Lexiflux")
        self.open_button.clicked.connect(self.open_reader)
        self.open_button.hide()
        buttons.addWidget(self.open_button)
        self.retry_button = QPushButton("Retry remaining")
        self.retry_button.clicked.connect(self.start_upload)
        self.retry_button.hide()
        buttons.addWidget(self.retry_button)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.clicked.connect(self.cancel_upload)
        buttons.addWidget(self.cancel_button)
        self.close_button = QPushButton("Close")
        self.close_button.clicked.connect(self.accept)
        buttons.addWidget(self.close_button)
        layout.addLayout(buttons)

    def start_upload(self):
        pending = [book_id for book_id in self.book_ids if book_id not in self.sent]
        books = selected_formats(self.db, pending)
        to_convert = [book for book in books if book.needs_conversion]
        convert = False
        if to_convert:
            convert = question_dialog(
                self if self.isVisible() else self.parent(),
                "Convert to EPUB?",
                f"Send temporary EPUB copies of {len(to_convert)} selected "
                f"{'book' if len(to_convert) == 1 else 'books'}?",
                det_msg="\n".join(f"{book.title} ({book.fmt})" for book in to_convert),
                yes_text="Convert and send", no_text="Skip conversion",
            )
        self.retry_button.hide()
        self.close_button.hide()
        self.details.hide()
        self.cancel_button.show()
        self.cancel_button.setEnabled(True)
        self.status_label.setText("Sending books…")
        self.progress_bar.setRange(0, len(books))
        self.progress_bar.setValue(0)
        self.progress_bar.show()
        self.upload_thread = UploadThread(self.db, books, convert, self.server_url, self.api_token)
        self.upload_thread.progress_update.connect(self.update_progress)
        self.upload_thread.finished.connect(self.upload_finished)
        self.upload_thread.start()

    def update_progress(self, message, index):
        if message and not self.upload_thread.cancelled.is_set():
            self.status_label.setText(message)
        self.progress_bar.setValue(index)

    def cancel_upload(self):
        self.upload_thread.cancelled.set()
        self.cancel_button.setEnabled(False)
        self.status_label.setText("Cancelling…")

    def upload_finished(self):
        worker = self.upload_thread
        self.upload_thread = None
        self.sent.update(worker.sent)
        total = len(self.book_ids)
        summary = f"Sent {len(self.sent)} of {total}."
        if worker.cancelled.is_set() and len(self.sent) < total:
            summary = f"Cancelled. {summary}"
        self.status_label.setText(summary)
        self.progress_bar.hide()
        self.cancel_button.hide()
        self.close_button.show()
        self.retry_button.setVisible(len(self.sent) < total)
        self.open_button.setVisible(total == 1 and bool(self.sent.get(self.book_ids[0])))
        if worker.errors:
            self.details.setPlainText("\n".join(worker.errors))
            self.details.show()

    def open_reader(self):
        query = urlencode({"book-code": self.sent[self.book_ids[0]]})
        open_url(QUrl(f"{self.server_url}/reader?{query}"))

    def reject(self):
        # Escape and the window close button must keep a running worker alive.
        if self.upload_thread is not None:
            self.cancel_upload()
        else:
            super().reject()


class InterfacePlugin(InterfaceAction):
    """Main plugin interface for Calibre."""

    name = "Send to Lexiflux"

    # Toolbar action specification
    action_spec = (
        "Send to Lexiflux",  # Text
        None,  # Icon (loaded in genesis)
        "Send selected books to Lexiflux server",  # Tooltip
        "Ctrl+Shift+L",  # Keyboard shortcut
    )

    # Plugin behavior
    dont_add_to = frozenset()  # Show in all menus
    action_type = "current"  # Act on selected books

    def genesis(self):
        """Initialize plugin when loaded."""
        # Try to load icon
        icon = self._get_icon()
        if icon:
            self.qaction.setIcon(icon)

        # Connect action
        self.qaction.triggered.connect(self.send_books)

        # Load settings
        self.load_settings()

    def _get_icon(self):
        """Load plugin icon."""
        try:
            # Try to load from plugin resources
            from calibre_plugins.lexiflux import get_resources

            pixmap = QPixmap()
            pixmap.loadFromData(get_resources("images/icon.png"))
            if not pixmap.isNull():
                return QIcon(pixmap)
        except:
            pass

        # Return default icon
        return QIcon(I("forward.png"))  # Calibre's built-in forward icon

    def location_selected(self, loc):
        """Enable/disable based on current location."""
        # Only enable when viewing library (not device view)
        enabled = loc == "library"
        self.qaction.setEnabled(enabled)

    def load_settings(self):
        """Load plugin settings."""
        from calibre_plugins.lexiflux import LexifluxPlugin

        settings = LexifluxPlugin.connection_settings()
        self.server_url = settings["server_url"]
        self.api_token = settings["api_token"]

    def apply_settings(self):
        """Apply new settings."""
        self.load_settings()

    def send_books(self):
        """Send selected books to Lexiflux."""
        # Get selected books
        rows = self.gui.library_view.selectionModel().selectedRows()
        if not rows:
            return error_dialog(
                self.gui,
                "No Selection",
                "Please select one or more books to send to Lexiflux.",
                show=True,
            )

        # Check configuration - just check if URL exists and is valid
        if not self.server_url or not self.server_url.startswith(('http://', 'https://')):
            return error_dialog(
                self.gui,
                "Configuration Required",
                "Please configure the Lexiflux server URL in plugin preferences.\n"
                "Current URL: " + (self.server_url if self.server_url else "Not set"),
                show=True,
            )

        # Get book IDs
        book_ids = [self.gui.library_view.model().id(row) for row in rows]

        # Show upload dialog
        dialog = UploadDialog(self.gui, book_ids, self.server_url, self.api_token)
        dialog.start_upload()
        dialog.exec_()

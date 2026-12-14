"""Run inside calibre-debug. The invoking pytest supplies a private plugin and library."""

import io
import sys
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from calibre.customize.zipplugin import loader
from calibre.db.legacy import LibraryDatabase
from calibre.ebooks.metadata.book.base import Metadata
from calibre.gui2 import Application
from calibre.utils.config import JSONConfig
from qt.core import QWidget

app = Application([], headless=True)
plugin_file, library_dir = sys.argv[-2:]
plugin = loader.load(plugin_file)
from calibre_plugins.lexiflux import ui

parent = QWidget()
parent.current_db = LibraryDatabase(library_dir)
db = parent.current_db.new_api
epub = Path(__file__).with_name("genius.epub").read_bytes()


def add(title, **formats):
    book_id = db.create_book_entry(Metadata(title, ["Test Author"]))
    for fmt, contents in formats.items():
        db.add_format(book_id, fmt, io.BytesIO(contents), run_hooks=False)
    return book_id


# calibre-debug uses optimized Python, so use unittest assertions.
case = TestCase()


def finish(dialog):
    case.assertTrue(dialog.upload_thread.wait(45000), "Upload did not finish")
    app.processEvents()
    case.assertIsNone(dialog.upload_thread)


# Simulate upgrading a plugin whose saved connection belongs to an old server.
legacy = JSONConfig("plugins/lexiflux")
with legacy:
    legacy["server_url"] = "http://localhost:8000"
    legacy["api_token"] = "stale-test-token"

# Invoke the normal selection action. Intercept only the blocking dialog loop.
single = add("Single", EPUB=epub, RTF=b"unused")
parent.library_view = SimpleNamespace(
    selectionModel=lambda: SimpleNamespace(selectedRows=lambda: [0]),
    model=lambda: SimpleNamespace(id=lambda row: single),
)
action = plugin(plugin_file).load_actual_plugin(parent)
action.load_settings()
case.assertEqual(action.server_url, plugin.default_prefs["server_url"])
widget = plugin(plugin_file).config_widget()
case.assertEqual(widget.server_url.text(), action.server_url)
widget.test_connection()
case.assertIn("successful", widget.status_label.text())
dialogs = []
with (
    patch.object(ui.UploadDialog, "exec_", lambda dialog: dialogs.append(dialog)),
    patch.object(ui, "question_dialog") as prompt,
):
    action.send_books()
    dialog = dialogs.pop()
    finish(dialog)
    case.assertTrue(dialog.sent.get(single), dialog.details.toPlainText())
    prompt.assert_not_called()
    case.assertFalse(dialog.open_button.isHidden())
    with patch.object(ui, "open_url") as open_url:
        dialog.open_button.click()
        print(open_url.call_args.args[0].toString())

# Declining conversion still sends direct formats and explains every remaining book.
direct = add("Direct", EPUB=epub)
rich = add("Rich text", RTF=br"{\rtf1\ansi A temporary book for reading in Lexiflux.}")
empty = add("Empty")
unsupported = add("Unsupported", XYZ=b"unconvertible")
dialog = ui.UploadDialog(parent, [direct, rich, empty, unsupported], action.server_url, action.api_token)
with patch.object(ui, "question_dialog", return_value=False) as prompt:
    dialog.start_upload()
    finish(dialog)
    prompt.assert_called_once()
case.assertEqual(list(dialog.sent), [direct], dialog.details.toPlainText())
details = dialog.details.toPlainText()
case.assertIn("Rich text — EPUB conversion skipped", details)
case.assertIn("Empty — No book file", details)
case.assertIn("Unsupported — Calibre cannot convert XYZ", details)
case.assertTrue(dialog.open_button.isHidden())
case.assertTrue(dialog.progress_bar.isHidden())

# Retry sends only the remaining books and does not store an EPUB in Calibre.
with patch.object(ui, "question_dialog", return_value=True) as prompt:
    dialog.retry_button.click()
    finish(dialog)
    prompt.assert_called_once()
case.assertEqual(set(dialog.sent), {direct, rich}, dialog.details.toPlainText())
case.assertEqual(db.formats(rich), ("RTF",))
case.assertTrue(dialog.open_button.isHidden())

# Surface the server's authentication error next to the failed title.
dialog = ui.UploadDialog(parent, [single], action.server_url, "expired-test-token")
dialog.start_upload()
finish(dialog)
case.assertIn("Single — HTTP 401: Authentication required", dialog.details.toPlainText())
case.assertTrue(dialog.open_button.isHidden())

# A broken convertible file reports the Calibre error without reaching the uploader.
broken = add("Damaged", DOCX=b"damaged file")
dialog = ui.UploadDialog(parent, [broken], action.server_url, action.api_token)
with patch.object(ui, "question_dialog", return_value=True), patch.object(ui, "upload_book") as upload:
    dialog.start_upload()
    finish(dialog)
    upload.assert_not_called()
case.assertRegex(dialog.details.toPlainText(), r"Damaged — EPUB conversion failed: .+")

# Closing the progress dialog during conversion cancels the job and discards its temporary files.
started = Event()
conversion_files = []


def wait_for_cancel(module, function, args, abort, **kwargs):
    conversion_files.extend(map(Path, args[:2]))
    started.set()
    case.assertTrue(abort.wait(5))


dialog = ui.UploadDialog(parent, [rich], action.server_url, action.api_token)
with (
    patch.object(ui, "question_dialog", return_value=True),
    patch.object(ui, "fork_job", side_effect=wait_for_cancel),
    patch.object(ui, "upload_book") as upload,
):
    dialog.start_upload()
    case.assertTrue(started.wait(5))
    dialog.reject()
    finish(dialog)
    upload.assert_not_called()
case.assertIn("Cancelled", dialog.status_label.text())
case.assertFalse(any(path.exists() for path in conversion_files))

# Manual settings persist until the next personal download supplies a new token.
widget.server_url.setText("https://example.invalid")
widget.api_token.setText("manual-test-token")
widget.save_settings()
action.load_settings()
case.assertEqual(action.server_url, "https://example.invalid")
case.assertTrue(action.api_token == "manual-test-token")
with patch.dict(plugin.default_prefs, api_token="new-test-token"):
    widget = plugin(plugin_file).config_widget()
    action.load_settings()
    case.assertEqual(widget.server_url.text(), plugin.default_prefs["server_url"])
    case.assertTrue(action.api_token == "new-test-token")
    widget.api_token.clear()
    widget.test_connection()
    case.assertIn("valid Lexiflux API token", widget.status_label.text())

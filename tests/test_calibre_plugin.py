"""Exercise the distributed plugin with a real Calibre installation and Lexiflux server."""

import os
import shutil
import sqlite3
from uuid import UUID
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from django.urls import reverse

from lexiflux.models import Book

CALIBRE_DEBUG = (
    shutil.which("calibre-debug") or "/Applications/calibre.app/Contents/MacOS/calibre-debug"
)


@pytest.mark.skipif(not Path(CALIBRE_DEBUG).is_file(), reason="Calibre desktop is not installed")
@pytest.mark.django_db(transaction=True)
def test_send_selected_books(client, approved_user, live_server, tmp_path):
    approved_user.email = "reader@example.invalid"
    approved_user.save()
    client.force_login(approved_user)
    host = f"127.0.0.1:{urlsplit(live_server.url).port}"
    download = client.get(reverse("download_calibre_plugin"), HTTP_HOST=host)
    assert download.status_code == 200
    plugin = tmp_path / "plugin.zip"
    plugin.write_bytes(download.content)

    runner = Path(__file__).parent / "resources" / "calibre_send.py"
    result = subprocess.run(
        [CALIBRE_DEBUG, str(runner), str(plugin), str(tmp_path / "library")],
        cwd=tmp_path,
        env={
            **os.environ,
            "CALIBRE_CONFIG_DIRECTORY": str(tmp_path / "config"),
            "QT_QPA_PLATFORM": "offscreen",
        },
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    books = Book.objects.filter(owner=approved_user).order_by("title")
    assert list(books.values_list("title", flat=True)) == ["Direct", "Rich text", "Single"]
    assert all(book.pages.exists() for book in books)
    with sqlite3.connect(
        (tmp_path / "library" / "metadata.db").as_uri() + "?mode=ro", uri=True
    ) as db:
        library_uuid = UUID(db.execute("SELECT uuid FROM library_id").fetchone()[0])
        uuids = dict(db.execute("SELECT title,uuid FROM books"))
    for book in books:
        assert book.calibre_library_uuid == library_uuid
        assert book.calibre_book_uuid == UUID(uuids[book.title])
    single = books.get(title="Single")
    assert f"http://{host}/reader?book-code={single.code}" in result.stdout

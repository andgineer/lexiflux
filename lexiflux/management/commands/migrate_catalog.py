"""Convert cached Calibre passage vectors without downloading a model."""

import sqlite3
from typing import Any

from django.core.files import locks
from django.core.management.base import BaseCommand, CommandError

from lexiflux.language.book_chat import calibre, catalog_migration, catalog_store


class Command(BaseCommand):  # type: ignore
    help = "Convert Calibre passage vectors to INT8. The worker fills missing word counts."

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ARG002
        if not calibre.available() or not (folder := calibre.library_dir()):
            raise CommandError("Connect a Calibre library in single-user mode first")
        path = catalog_store.active_path(folder)
        if not path.is_file():
            raise CommandError("Sync the catalog first")
        with (path.parent / "worker.lock").open("ab") as handle:
            if not locks.lock(handle, locks.LOCK_EX | locks.LOCK_NB):
                raise CommandError("Pause indexing and retry")
            try:
                with catalog_store.connect(folder) as db:
                    catalog_migration.convert_passages(db)
            except (ValueError, sqlite3.Error) as error:
                raise CommandError(str(error)) from error
        self.stdout.write(f"Active INT8 catalog size {path.stat().st_size:,} bytes")

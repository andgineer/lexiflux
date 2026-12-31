"""Offline opt-in. The default worker keeps the current vector precision."""

from argparse import ArgumentParser
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from lexiflux.language.book_chat import calibre, catalog_migration


class Command(BaseCommand):  # type: ignore
    help = "Backfill words and convert cached passage batches, or restore the previous catalog."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--bits", type=int, choices=(16, 8), default=16)
        parser.add_argument("--rollback", action="store_true")

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ARG002
        if not calibre.available() or not (folder := calibre.library_dir()):
            raise CommandError("Connect a Calibre library in single-user mode first")
        try:
            path = catalog_migration.migrate(folder, options["bits"], rollback=options["rollback"])
        except ValueError as error:
            raise CommandError(str(error)) from error
        self.stdout.write(f"Active catalog size {path.stat().st_size:,} bytes")

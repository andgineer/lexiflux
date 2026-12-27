"""Lexiflux app config."""

import logging
import os
import sys
from typing import Any

from django.apps import AppConfig
from django.conf import settings as django_settings

from lexiflux import __version__

logger = logging.getLogger()


class LexifluxConfig(AppConfig):  # type: ignore
    """Lexiflux app config."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "lexiflux"

    def ready(self) -> None:
        """Run when the app is ready."""
        from django.db.backends.signals import (  # noqa: PLC0415
            connection_created,
        )

        connection_created.connect(self.on_db_connection, dispatch_uid="validate")
        # The autoreloader starts the server twice, the second time with RUN_MAIN.
        if (
            django_settings.DOWNLOAD_MISSING_APP
            and "runserver" in sys.argv
            and not os.environ.get("RUN_MAIN")
        ):
            self.install_missing_app()

    @staticmethod
    def install_missing_app() -> None:
        from lexiflux import app_release  # noqa: PLC0415

        try:
            if app_release.install_missing():
                logger.info("The missing app is installed.")
        except (app_release.AppReleaseError, OSError) as exc:
            logger.error("%s Start again to try again.", exc)

    def on_db_connection(self, sender: Any, connection: Any, **kwargs: Any) -> None:  # noqa: ARG002
        """Run when the database connection is created."""
        from lexiflux.lexiflux_settings import settings  # noqa: PLC0415

        try:
            settings.lexiflux.validate()
        except ValueError as e:
            logger.error(f"\n\nLexiflux fail to start:\n{e}")
            raise SystemExit(1) from e
        logger.info(f"Lexiflux {__version__} is ready.")

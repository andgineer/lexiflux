"""ASGI config for core project.

It exposes the ASGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/4.2/howto/deployment/asgi/
"""

import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "lexiflux.environments")

application = get_asgi_application()

# Models and settings are available only after Django has initialized.
from lexiflux.language.book_chat import catalog_index  # noqa: E402

catalog_index.WORKER.start()

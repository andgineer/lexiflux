"""WSGI config for core project.

It exposes the WSGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/4.2/howto/deployment/wsgi/
"""

import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "lexiflux.environments")

application = get_wsgi_application()

# Models and settings are available only after Django has initialized.
from lexiflux.language.book_chat import catalog_index  # noqa: E402

catalog_index.WORKER.start()

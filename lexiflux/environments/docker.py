"""
Docker local development settings for Lexiflux.

These settings are for running Lexiflux in a local Docker container:
- SQLite database (stored in container/volume)
- Debug mode disabled for production-like behavior
- Auto-login enabled for convenience
- SECRET_KEY from DJANGO_SECRET_KEY, else the one generated on the first start next to the database
- The server's AI keys from the container environment (docker run --env-file)
- llmbroker state in .llmbroker/ next to the database
"""

import os

from .base import *  # noqa: F401,F403

# Debug mode for simple static file serving
DEBUG = True


def _secret_key() -> str:
    if secret := os.environ.get("DJANGO_SECRET_KEY"):
        return secret
    try:
        return (BASE_DIR / ".secret_key").read_text(encoding="utf-8").strip()  # noqa: F405
    except FileNotFoundError:
        # The image build: docker/start.sh creates the file on the container's first start.
        return ""


SECRET_KEY = _secret_key()

# An HTTPS proxy in front of the container; else the changes sent through it are refused.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

# After `./manage update` of a version that did not bring the app itself.
DOWNLOAD_MISSING_APP = True

# Default to allow all hosts, but replace if LEXIFLUX_ALLOWED_HOSTS is set (comma-separated)
if lexiflux_allowed_hosts := os.environ.get("LEXIFLUX_ALLOWED_HOSTS"):
    ALLOWED_HOSTS = [host.strip() for host in lexiflux_allowed_hosts.split(",") if host.strip()]
else:
    ALLOWED_HOSTS = ["*"]

LLMBROKER_DATASOURCE = None
LLMBROKER_HOME = BASE_DIR / ".llmbroker"  # noqa: F405

# Database - SQLite for local Docker (can be mounted as volume)
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",  # noqa: F405
        "OPTIONS": {
            "timeout": 20,  # Increase timeout to 20 seconds (default is 5)
            "init_command": (
                "PRAGMA journal_mode=WAL;"  # Write-Ahead Logging for better concurrency
                "PRAGMA synchronous=NORMAL;"  # Faster writes, still safe
                "PRAGMA busy_timeout=20000;"  # 20 second busy timeout
                "PRAGMA temp_store=MEMORY;"  # Use memory for temp tables
                "PRAGMA cache_size=-64000;"  # 64MB cache (negative = KB)
            ),
        },
    },
}

# Additional security headers for production-like behavior
SECURE_BROWSER_XSS_FILTER = True
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"

# Override ALLOWED_HOSTS to allow all hosts during testing
import atexit
import os
import tempfile
from pathlib import Path

os.environ.setdefault("LEXIFLUX_ENV", "local")
from lexiflux.environments import *

ALLOWED_HOSTS = ["*"]

# Never the repo's .llmbroker nor the machine-wide llmbroker cache.
LLMBROKER_HOME = Path(tempfile.mkdtemp(prefix="lexiflux-llmbroker-"))
# Also for llmbroker calls made without home=, which fall back to $LLMBROKER_HOME.
os.environ["LLMBROKER_HOME"] = str(LLMBROKER_HOME)

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "{asctime} {levelname} {module} {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "level": "INFO",
            "class": "logging.StreamHandler",
            "formatter": "verbose",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": "INFO",
    },
    "loggers": {
        "django": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
        "django.server": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
    },
}

SESSION_ENGINE = "django.contrib.sessions.backends.cache"

# A thread writing the history would race the test's transaction.
HISTORY_TRANSLATION_IN_BACKGROUND = False

# In memory, a thread that meets another one's write fails at once; on a file it waits, as in the app.
_test_db = tempfile.TemporaryDirectory(prefix="lexiflux-tests-")
atexit.register(_test_db.cleanup)
DATABASES["default"]["TEST"] = {"NAME": f"{_test_db.name}/db.sqlite3"}  # noqa: F405

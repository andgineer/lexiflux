"""The version: of the Git checkout, or else of the release whose built app is here."""

import re
import subprocess
from pathlib import Path

UNKNOWN = "0.0.0"
PACKAGE = Path(__file__).resolve().parent
# In the app, because it is all that an older `./manage update` adds to the code from Git.
RELEASE_FILE = PACKAGE / "static" / "lexiflux" / "app" / "release.txt"
DESCRIBE = (
    "git",
    "describe",
    "--dirty",
    "--tags",
    "--long",
    "--abbrev=7",
    "--match",
    "v[0-9]*.[0-9]*.[0-9]*",
)
DESCRIPTION = re.compile(
    r"v(?P<tag>\d+\.\d+\.\d+)-(?P<distance>\d+)-(?P<commit>g[0-9a-f]+)(?P<dirty>-dirty)?",
)


def checkout_version(checkout: Path) -> str | None:
    """None outside a checkout and without a release tag, as in a shallow clone."""
    if not (checkout / ".git").exists():
        return None
    try:
        result = subprocess.run(  # noqa: S603
            DESCRIBE,
            cwd=checkout,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    found = DESCRIPTION.fullmatch(result.stdout.strip())
    if not found:
        return None
    if found["distance"] == "0" and not found["dirty"]:
        return found["tag"]
    return f"{found['tag']}+{found['commit']}{'.dirty' if found['dirty'] else ''}"


def release_version(release_file: Path) -> str | None:
    try:
        return release_file.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def current_version() -> str:
    return checkout_version(PACKAGE.parent) or release_version(RELEASE_FILE) or UNKNOWN


__version__ = current_version()

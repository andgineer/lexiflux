"""Where the version comes from."""

import subprocess

import allure
import pytest

from lexiflux import __about__ as about

pytestmark = [allure.epic("Deployment"), allure.feature("Version")]


def _git(folder, *args):
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.org", "-c", "commit.gpgsign=false")
    return subprocess.run(
        ["git", *identity, *args], cwd=folder, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def folder(tmp_path, monkeypatch):
    """The code without Git, with the app of the release 1.0.0."""
    monkeypatch.setattr(about, "PACKAGE", tmp_path / "lexiflux")
    monkeypatch.setattr(about, "RELEASE_FILE", tmp_path / "release.txt")
    about.RELEASE_FILE.write_text("1.0.0\n")
    return tmp_path


@pytest.fixture
def checkout(folder):
    _git(folder, "init", "-q")
    (folder / "code.py").write_text("")
    _git(folder, "add", ".")
    _git(folder, "commit", "-qm", "work")
    for tag in ("v1.2.3", "v1.9", "9.9.9"):
        _git(folder, "-c", "tag.gpgsign=false", "tag", tag)
    return folder


def test_a_checkout_has_the_version_of_its_tag(checkout):
    assert about.current_version() == "1.2.3"

    (checkout / "code.py").write_text("changed = True\n")
    released = _git(checkout, "rev-parse", "--short=7", "HEAD")
    assert about.current_version() == f"1.2.3+g{released}.dirty"

    _git(checkout, "commit", "-qam", "next")
    following = _git(checkout, "rev-parse", "--short=7", "HEAD")
    assert about.current_version() == f"1.2.3+g{following}"


def test_without_a_checkout_it_is_the_release_of_the_app(folder):
    assert about.current_version() == "1.0.0"


def test_the_git_of_an_outer_folder_is_not_asked(checkout, monkeypatch):
    inner = checkout / "server"
    inner.mkdir()
    monkeypatch.setattr(about, "PACKAGE", inner / "lexiflux")
    assert about.current_version() == "1.0.0"


def test_nothing_known(folder):
    about.RELEASE_FILE.unlink()
    assert about.current_version() == about.UNKNOWN

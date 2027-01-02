"""The built app that `./manage update` takes from the release."""

import time
import contextlib
import io
import tarfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import allure
import pytest
from django.apps import apps
from django.core.management import call_command

from lexiflux import app_release
from lexiflux.__about__ import UNKNOWN
from lexiflux.management.commands import update

pytestmark = [allure.epic("Deployment"), allure.feature("Update")]

OLD = {"index.html": "old page", "sw.js": "old worker", "assets/index-1.js": "old code"}
NEW = {"index.html": "new page", "sw.js": "new worker", "assets/index-2.js": "new code"}
NEWER_TAG = "v999.0.0"
CURRENT = "2.13.0"


def packed(files, folder="app/", links=()):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, target in links:
            link = tarfile.TarInfo(name)
            link.type, link.linkname = tarfile.SYMTYPE, target
            archive.addfile(link)
        for name, text in files.items():
            member = tarfile.TarInfo(folder + name)
            member.size = len(text)
            archive.addfile(member, io.BytesIO(text.encode()))
    return buffer.getvalue()


class Release:
    """What the fake server answers; the addresses it was asked for."""

    def __init__(self):
        self.status = 200
        self.body = packed(NEW)
        self.promised = None
        self.pause = 0
        self.asked = []


@pytest.fixture
def release(monkeypatch):
    release = Release()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            release.asked.append(self.path)
            self.send_response(release.status)
            self.send_header("Content-Length", str(release.promised or len(release.body)))
            self.end_headers()
            if not release.pause:
                self.wfile.write(release.body)
                return
            with contextlib.suppress(OSError):
                for byte in release.body:
                    self.wfile.write(bytes([byte]))
                    time.sleep(release.pause)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(
        app_release, "ARCHIVE_URL", f"http://127.0.0.1:{server.server_port}/{{tag}}/app.tar.gz"
    )
    monkeypatch.setattr(
        app_release, "LATEST_ARCHIVE_URL", f"http://127.0.0.1:{server.server_port}/latest"
    )
    use_version(monkeypatch, CURRENT)
    yield release
    server.shutdown()
    server.server_close()
    thread.join()


def use_version(monkeypatch, version):
    monkeypatch.setattr(app_release, "__version__", version)
    monkeypatch.setattr(update, "__version__", version)


@pytest.fixture
def server_dir(tmp_path, monkeypatch, settings):
    """A container's folder with the old version."""
    folder = tmp_path / "server"
    settings.WEBAPP_DIR = folder / "lexiflux" / "static" / "app"
    write(settings.WEBAPP_DIR, OLD)
    (folder / "lexiflux" / "code.py").write_text("old")
    monkeypatch.setattr(update, "SERVER_DIR", str(folder))
    monkeypatch.setattr(update, "TEMP_DIR", str(tmp_path / "clone"))
    return folder


@pytest.fixture
def git(monkeypatch, tmp_path, server_dir):
    """Git and pip that only pretend; the commands asked for."""
    commands = []
    git = {"tag": NEWER_TAG, "clone": 0, "commands": commands}

    def run(self, command):
        commands.append(command)
        if command.startswith("git ls-remote"):
            return f"abc\trefs/tags/{git['tag']}\n", "", 0
        if command.startswith("git clone"):
            if git["clone"] == 0:
                write(tmp_path / "clone", {"manage": "", "requirements.txt": ""})
                write(tmp_path / "clone" / "lexiflux", {"code.py": "new"})
            return "", "no route", git["clone"]
        return "", "", 0

    monkeypatch.setattr(update.Command, "run_command", run)
    monkeypatch.setattr(update, "call_command", lambda name: commands.append(name))
    return git


def write(folder, files):
    for name, text in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def files_in(folder):
    folder = Path(folder)
    return {
        str(path.relative_to(folder)): path.read_text()
        for path in folder.rglob("*")
        if path.is_file()
    }


def code(server_dir):
    return (server_dir / "lexiflux" / "code.py").read_text()


def test_an_update_brings_the_app_of_its_tag(release, git, server_dir, settings, capsys):
    call_command("update")

    assert release.asked == [f"/{NEWER_TAG}/app.tar.gz"]
    assert files_in(settings.WEBAPP_DIR) == NEW
    assert [path.name for path in settings.WEBAPP_DIR.parent.iterdir()] == ["app"]
    assert code(server_dir) == "new"
    assert git["commands"][-1] == "migrate"
    assert f"Successfully updated to version {NEWER_TAG}" in capsys.readouterr().out


def broken(release, how):
    if how == "not there yet":
        release.status = 404
    elif how == "server error":
        release.status = 500
    elif how == "cut off":
        release.promised = len(release.body) + 100
    elif how == "part of the archive":
        release.body = release.body[: len(release.body) // 2]
    elif how == "not an archive":
        release.body = b"<html>Sign in to the Wi-Fi</html>"
    elif how == "without a page":
        release.body = packed({"sw.js": "new worker"})
    elif how == "out of its folder":
        release.body = packed({**NEW, "../../../escaped": "x"})
    elif how == "through a link":
        release.body = packed(NEW, links=[("app", "/")])


HOW = [
    ("not there yet", "has no app yet"),
    ("server error", "not downloaded"),
    ("cut off", "not downloaded"),
    ("part of the archive", "is broken"),
    ("not an archive", "is broken"),
    ("without a page", "is not complete"),
    ("out of its folder", "is broken"),
    ("through a link", "is broken"),
]


@pytest.mark.parametrize("how, message", HOW)
def test_without_the_whole_app_nothing_is_updated(
    release, git, server_dir, settings, capsys, how, message
):
    broken(release, how)
    call_command("update")

    said = capsys.readouterr().err
    assert message in said and "Nothing was updated." in said
    assert files_in(settings.WEBAPP_DIR) == OLD
    assert [path.name for path in settings.WEBAPP_DIR.parent.iterdir()] == ["app"]
    assert code(server_dir) == "old"
    assert len(git["commands"]) == 1


def test_a_slow_download_ends_in_time(release, git, settings, capsys, monkeypatch):
    monkeypatch.setattr(app_release, "TIMEOUT_SECONDS", 0.5)
    release.pause = 0.05
    started = time.monotonic()
    call_command("update")

    assert time.monotonic() - started < 3
    assert "not finished in 0.5 seconds" in capsys.readouterr().err
    assert files_in(settings.WEBAPP_DIR) == OLD


def test_without_the_sources_the_app_stays_too(release, git, server_dir, settings, capsys):
    git["clone"] = 1
    call_command("update")

    assert "Error cloning repository" in capsys.readouterr().err
    assert (files_in(settings.WEBAPP_DIR), code(server_dir)) == (OLD, "old")


class TestCurrentVersion:
    @pytest.fixture(autouse=True)
    def current(self, git):
        git["tag"] = f"v{CURRENT}"

    @pytest.mark.parametrize("version", [CURRENT, f"{CURRENT}+gabcdef0"])
    def test_the_missing_app_is_installed(self, release, settings, capsys, monkeypatch, version):
        use_version(monkeypatch, version)
        (settings.WEBAPP_DIR / "index.html").unlink()
        call_command("update")

        assert release.asked == [f"/v{CURRENT}/app.tar.gz"]
        assert files_in(settings.WEBAPP_DIR) == NEW
        assert "Already at the latest" in capsys.readouterr().out

    def test_a_failure_is_told(self, release, settings, capsys):
        (settings.WEBAPP_DIR / "index.html").unlink()
        release.status = 404
        call_command("update")

        said = capsys.readouterr()
        assert "has no app yet" in said.err
        assert "Already at the latest" not in said.out

    def test_an_app_that_is_there_is_left_alone(self, release, settings):
        call_command("update")
        assert release.asked == []
        assert files_in(settings.WEBAPP_DIR) == OLD


class TestStart:
    """The update of a version that knew nothing of the app ends with a restart."""

    @pytest.fixture(autouse=True)
    def container(self, server_dir, settings, monkeypatch):
        settings.DOWNLOAD_MISSING_APP = True
        monkeypatch.setattr("sys.argv", ["./manage", "runserver", "0.0.0.0:8000"])
        monkeypatch.delenv("RUN_MAIN", raising=False)
        for path in settings.WEBAPP_DIR.glob("*.*"):
            path.unlink()

    def start(self):
        apps.get_app_config("lexiflux").ready()

    def test_the_server_takes_the_missing_app(self, release, settings):
        self.start()
        assert files_in(settings.WEBAPP_DIR) == NEW

    def test_code_without_a_version_takes_the_latest_app(self, release, settings, monkeypatch):
        use_version(monkeypatch, UNKNOWN)
        self.start()
        assert release.asked == ["/latest"]
        assert files_in(settings.WEBAPP_DIR) == NEW

    def test_a_failure_does_not_stop_the_server(self, release):
        release.status = 404
        self.start()
        assert len(release.asked) == 1

    @pytest.mark.parametrize("case", ["migrate", "reloaded", "not in Docker"])
    def test_not_otherwise(self, release, settings, monkeypatch, case):
        if case == "migrate":
            monkeypatch.setattr("sys.argv", ["./manage", "migrate"])
        elif case == "reloaded":
            monkeypatch.setenv("RUN_MAIN", "true")
        else:
            settings.DOWNLOAD_MISSING_APP = False
        self.start()
        assert release.asked == []

import os

# Bind Django test server to all network interfaces so Selenium Hub could connect from Docker.
# For unknown reasons that does not work in pytest.ini so should be here
# https://github.com/pytest-dev/pytest-django/issues/300
# strange that DJANGO_SETTINGS_MODULE can be set in pytest.ini
os.environ["DJANGO_LIVE_TEST_SERVER_ADDRESS"] = "0.0.0.0"

os.environ["LEXIFLUX_SKIP_AUTH"] = "false"
os.environ["LEXIFLUX_ENV_NAME"] = "test"

from pytest_django.live_server_helper import LiveServer
from django.db.backends.base.base import BaseDatabaseWrapper
from django.test.testcases import LiveServerThread
from wsgiref.simple_server import WSGIServer  # Non-threaded server


from urllib.parse import urlparse
import platform
from datetime import timedelta
import itertools
import select
import socket

import httpx
import pytest
import requests
import simplemma
from unittest.mock import mock_open, patch, MagicMock

from ebooklib import epub, ITEM_DOCUMENT
from lexiflux.ebook.book_loader_base import BookLoaderBase, MetadataField
from lexiflux.ebook.book_loader_plain_text import BookLoaderPlainText
from lexiflux.language.wiktionary import LEMMATISER_LANGUAGES

from lexiflux.ebook.book_loader_epub import BookLoaderEpub
from lexiflux.language.google_languages import populate_languages

from django.contrib.auth import get_user_model
import django.utils.timezone
from lexiflux.models import (
    LexicalArticle,
    Author,
    Language,
    Book,
    BookPage,
    LanguageGroup,
    TranslationHistory,
    LanguagePreferences,
)

import subprocess
import time
import allure
from selenium.common.exceptions import WebDriverException
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.firefox.options import Options as FirefoxOptions
from selenium.webdriver.edge.options import Options as EdgeOptions
from selenium.webdriver.chrome.options import Options
from tests.webdriver_augmented import WebDriverAugmented, DjangoLiveServer
import urllib3.exceptions
import logging


log = logging.getLogger()

CHROME_BROWSER_NAME = "Chrome"
FIREFOX_BROWSER_NAME = "Firefox"
EDGE_BROWSER_NAME = "Edge"

WEBDRIVER_HOST = "http://localhost:4444/wd/hub"

test_browsers = [
    CHROME_BROWSER_NAME,
    FIREFOX_BROWSER_NAME,
    EDGE_BROWSER_NAME,
]
browser_options = {
    CHROME_BROWSER_NAME: ChromeOptions,
    FIREFOX_BROWSER_NAME: FirefoxOptions,
    EDGE_BROWSER_NAME: EdgeOptions,
}


def pytest_addoption(parser):
    parser.addoption(
        "--use-llm",
        action="store_true",
        help="Use real LLM (chatGPT) so tests will spend money",
    )


def is_docker_compose_running(service_name: str) -> bool:
    """Check if a Docker service is running."""
    try:
        result = subprocess.run(
            ["docker", "compose", "ps", "-q", service_name],
            stdout=subprocess.PIPE,
            text=True,
            check=True,
        )
        # If the service is running, it will return its container ID thanks to the '-q' flag
        return result.stdout.strip() != ""
    except subprocess.CalledProcessError as e:
        print(f"Failed to check docker-compose service `{service_name}` status: {e}")
        return False


def start_docker_compose():
    """Starts the docker-compose services and logs output directly."""
    try:
        result = subprocess.run(
            ["docker", "compose", "up", "-d"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=True,
        )
        print("Docker Compose started successfully.")
        print(result.stdout)
    except subprocess.CalledProcessError as e:
        print("Failed to start Docker Compose.")
        print(e.stdout)
        print(e.stderr)
        raise RuntimeError("Docker Compose failed to start") from e


_close_if_unusable_or_obsolete = BaseDatabaseWrapper.close_if_unusable_or_obsolete


def _close_outside_transactions(connection):
    """Background work done in the test's own thread must not end the transaction of the test."""
    if not connection.in_atomic_block:
        _close_if_unusable_or_obsolete(connection)


BaseDatabaseWrapper.close_if_unusable_or_obsolete = _close_outside_transactions


@pytest.fixture(scope="session")
def with_selenium():
    """Start Selenium Grid using Testcontainers if not already running."""
    service_name = "hub"
    if not is_docker_compose_running(service_name):
        start_docker_compose()
    yield


def get_options(browser: str) -> Options:
    options = browser_options[browser]()
    options.add_argument("--ignore-certificate-errors")
    options.add_argument("--disable-client-side-phishing-detection")
    options.add_argument("--no-sandbox")
    options.add_argument("--headless")
    return options


def get_web_driver(
    browser_name: str, django_server: DjangoLiveServer, retry_interval=2, timeout=60
) -> WebDriverAugmented:
    """
    Creates remote web driver (located on selenium host) for desired browser.
    """
    FAIL_HELP = f"""
    Fail to connect to selenium webdriver remote host {WEBDRIVER_HOST}.

    To run local selenium hub from tests_e2e folder: 
        docker compose up -d
    """
    end_time = time.time() + timeout
    while True:
        try:
            webdrv = WebDriverAugmented(
                django_server=django_server,
                command_executor=WEBDRIVER_HOST,
                options=get_options(browser_name),
            )
            webdrv.browser_name = browser_name
            webdrv.page_timer.start()
            return webdrv
        except urllib3.exceptions.ProtocolError as e:
            if time.time() >= end_time:
                pytest.exit(f"{FAIL_HELP}\n\n{e}\n")
            print(f"Connection failed: {e}. Retrying in {retry_interval} seconds...")
            time.sleep(retry_interval)
        except WebDriverException as e:
            pytest.exit(f"{FAIL_HELP}:\n\n{e}\n")
        except (
            urllib3.exceptions.ReadTimeoutError,
            urllib3.exceptions.NewConnectionError,
            urllib3.exceptions.MaxRetryError,
        ) as e:
            pytest.exit(f"{FAIL_HELP}:\n\n{e}\n")


@pytest.fixture(scope="function", params=test_browsers, ids=lambda x: f"Browser: {x}")
def browser(request, with_selenium, django_server: DjangoLiveServer) -> WebDriverAugmented:
    """
    Returns all browsers to test with
    """
    webdrv = get_web_driver(request.param, django_server)
    request.addfinalizer(lambda *args: webdrv.quit())
    webdrv.maximize_window()
    yield webdrv


def get_docker_host_ip():
    """Get the IP address of the host accessible from within Docker containers.

    So we can test servers running on the host machine from the Selenium Hub.
    """
    if platform.system() == "Darwin":
        return "host.docker.internal"
    elif platform.system() == "Linux":
        return get_linux_docker_host_ip()
    else:
        raise RuntimeError("Unsupported platform")


def get_linux_docker_host_ip():
    """Determine the IP address accessible from within Docker containers on Linux.

    Get the default gateway address.
    """
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 1))  # Use a temporary connection to an external IP
            host_ip = s.getsockname()[0]
        return host_ip
    except socket.error as e:
        raise RuntimeError(f"Failed to determine host IP address: {e}") from e


@pytest.fixture
def django_server(live_server: LiveServer) -> DjangoLiveServer:
    port = urlparse(live_server.url).port
    yield DjangoLiveServer(
        docker_url=f"http://{get_docker_host_ip()}:{port}", host_url=f"http://0.0.0.0:{port}"
    )


@pytest.fixture(scope="session", autouse=True)
def use_non_threaded_server():
    """Replace Django's threaded server with a non-threaded version.

    Prevents SQLite database locks in threads spawned by Ajax requests.
    """

    class NonThreadedWSGIServer(WSGIServer):
        def __init__(self, *args, **kwargs):
            # Extract the parameters Django's server expects but our parent doesn't
            self.connections_override = kwargs.pop("connections_override", None)
            self.allow_reuse_address = kwargs.pop("allow_reuse_address", True)
            super().__init__(*args, **kwargs)
            self.silent_connections = []

        def serve_forever(self, poll_interval=0.02):
            super().serve_forever(poll_interval)

        def process_request(self, request, client_address):
            # Browsers open spare connections and leave them idle: reading one would block the rest.
            self.silent_connections.append((request, client_address))
            self.service_actions()

        def service_actions(self):
            """Process each request in the same thread."""
            if not self.silent_connections:
                return
            ready = select.select([request for request, _ in self.silent_connections], [], [], 0)[0]
            for connection in [c for c in self.silent_connections if c[0] in ready]:
                self.silent_connections.remove(connection)
                try:
                    self.finish_request(*connection)
                except Exception:
                    self.handle_error(*connection)
                finally:
                    self.shutdown_request(connection[0])

        def server_close(self):
            super().server_close()
            for request, _ in self.silent_connections:
                self.shutdown_request(request)
            self.silent_connections.clear()

    original_server_class = LiveServerThread.server_class
    LiveServerThread.server_class = NonThreadedWSGIServer

    yield

    LiveServerThread.server_class = original_server_class


def pytest_configure(config):
    """Register custom markers."""
    config.addinivalue_line(
        "markers", "skip_js_errors: mark test to skip JavaScript error checking"
    )


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item):
    """Hook that runs during test execution to check JS errors."""
    outcome = yield
    try:
        if "browser" not in item.fixturenames or item.get_closest_marker("playwright"):
            return

        web_driver = item.funcargs["browser"]
        skip_js_errors = bool(item.get_closest_marker("skip_js_errors"))

        if web_driver.browser_name != FIREFOX_BROWSER_NAME:
            js_logs = web_driver.get_log("browser")
            log_entries = [f"{entry['level']}: {entry['message']}" for entry in js_logs]
            allure.attach(
                "\n".join(log_entries),
                name="js console log:",
                attachment_type=allure.attachment_type.TEXT,
            )
            if not skip_js_errors and not WebDriverAugmented.check_js_log(js_logs):
                pytest.fail("Critical JavaScript errors detected in browser console")
    except Exception:
        log.exception("Failed to check js log")


@pytest.hookimpl(tryfirst=True, hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    if rep.when == "call" and rep.failed:
        try:
            if "browser" in item.fixturenames and not item.get_closest_marker("playwright"):
                web_driver = item.funcargs["browser"]
            else:
                return
            allure.attach(
                web_driver.get_screenshot_as_png(),
                name="post-mortem screenshot",
                attachment_type=allure.attachment_type.PNG,
            )
        except Exception as e:
            print(f"Fail to attach browser artifacts: {e}")


@pytest.fixture(
    scope="function",
    params=[
        "\n\nCHAPTER VII.\nA Mad Tea-Party\n\n",
        "\n\nCHAPTER I\n\n",
        "\n\nCHAPTER Two\n\n",
        "\n\nCHAPTER Third\n\n",
        "\n\nCHAPTER four. FALL\n\n",
        "\n\nCHAPTER twenty two. WINTER\n\n",
        "\n\nCHAPTER last inline\nunderline\n\n",
        "\n\nI. A SCANDAL IN BOHEMIA\n \n",
        "\n\nV.\nПет наранчиних сjеменки\n\n",
    ],
)
def chapter_pattern(request):
    return request.param


@pytest.fixture(
    scope="function",
    params=[
        "\ncorrespondent could be.\n\n",
    ],
)
def wrong_chapter_pattern(request):
    return request.param


@pytest.fixture
def book_plain_text():
    # Create a sample data string
    sample_data = " ".join([f"Word{i}" for i in range(1, 1000)])

    # Convert sample data to bytes with an encoding, e.g., UTF-8
    sample_data_bytes = sample_data.encode("utf-8")

    # Custom mock open function to handle different modes
    def custom_open(file, mode="r", encoding=None):
        if "b" in mode:
            return mock_open(read_data=sample_data_bytes).return_value
        else:
            # Decode the data if a specific encoding is provided
            decoded_data = sample_data_bytes.decode(encoding)
            return mock_open(read_data=decoded_data).return_value

    with patch("builtins.open", new_callable=lambda: custom_open):
        return BookLoaderPlainText("dummy_path")


@pytest.fixture
def book_epub(db_init):
    # Create a mock EPUB book
    mock_book = MagicMock(spec=epub.EpubBook)

    # Create mock EPUB items (pages)
    mock_items = [
        MagicMock(
            spec=epub.EpubHtml,
            get_content=lambda: (f"Page {i} " + " ".join([f"word{j}" for j in range(200)])).encode(
                "utf-8"
            ),
            get_type=lambda: ITEM_DOCUMENT,
            file_name=f"page_{i}.xhtml",
            get_name=lambda: f"page_{i}.xhtml",
            get_id=lambda: f"item_{i}",
        )
        for i in range(20)  # 20 pages
    ]

    # Set up the mock book to return our mock items
    mock_book.get_items.return_value = mock_items
    mock_book.spine = [(f"item_{i}",) for i in range(len(mock_items))]
    mock_book.get_item_with_id = lambda id: mock_items[int(id.split("_")[1])]

    # Mock the toc attribute
    mock_book.toc = [
        MagicMock(spec=epub.Link, title=f"Chapter {i}", href=f"page_{i}.xhtml") for i in range(5)
    ]

    # Mock other necessary attributes and methods
    mock_book.get_metadata.return_value = [("", "Sample Title")]

    # Patch read_epub to return our mock book
    with patch("lexiflux.ebook.book_loader_epub.read_epub", return_value=mock_book):
        loader = BookLoaderEpub("dummy_path")
        loader.detect_meta()  # This will set up the epub attribute
        return loader


@pytest.fixture(autouse=True)
def no_real_llm_calls():
    from lexiflux.language.llm import clear_cache

    clear_cache()
    with (
        patch(
            "lexiflux.language.llm.llms_for",
            side_effect=RuntimeError("a test reached the real LLM broker; patch llms_for"),
        ),
        patch(
            "lexiflux.language.broker.get_broker",
            side_effect=RuntimeError("a test reached the real LLM broker; patch get_broker"),
        ),
    ):
        yield
    clear_cache()


@pytest.fixture
def server_keys(tmp_path, monkeypatch):
    """The server's AI keys: none until the test sets one, never the developer's own."""
    monkeypatch.setattr("lexiflux.language.broker.env_file", lambda: tmp_path / ".env")
    for name in list(os.environ):
        if name.endswith("_API_KEY"):
            monkeypatch.delenv(name)
    return lambda ref, value: monkeypatch.setenv(ref, value)


@pytest.fixture
def speech_platform(monkeypatch):
    """A host where phrase-gym's speech runs, whatever machine the tests are on."""
    from lexiflux.speech import worker  # noqa: PLC0415

    monkeypatch.setattr(worker, "supported_platform", lambda: True)


@pytest.fixture
def single_user(monkeypatch):
    """Single-user mode, the only one where the server's own keys serve the reader."""
    from lexiflux.lexiflux_settings import settings as lexiflux_settings  # noqa: PLC0415

    monkeypatch.setattr(lexiflux_settings.lexiflux, "skip_auth", True)


@pytest.fixture
def multi_user(monkeypatch, single_user):  # noqa: ARG001 - set up first so this overrides it.
    """Multi-user mode, overriding a module that runs in single-user mode."""
    from lexiflux.lexiflux_settings import settings as lexiflux_settings  # noqa: PLC0415

    monkeypatch.setattr(lexiflux_settings.lexiflux, "skip_auth", False)


@pytest.fixture(scope="session")
def loaded_lemmatisers() -> None:
    """Load the lemmatiser data ahead: its first load is timed within a lookup's 2.8 s."""
    for language in LEMMATISER_LANGUAGES.values():
        simplemma.lemmatize("word", lang=language, low_memory=True)


@pytest.hookimpl(tryfirst=True)
def pytest_pyfunc_call(pyfuncitem):
    """Run a coroutine test in its own loop on its own thread.

    Playwright's sync API keeps a loop marked as running on the main thread for the session.
    """
    import asyncio  # noqa: PLC0415
    import inspect  # noqa: PLC0415
    import threading  # noqa: PLC0415

    if not inspect.iscoroutinefunction(pyfuncitem.obj):
        return None
    kwargs = {name: pyfuncitem.funcargs[name] for name in pyfuncitem._fixtureinfo.argnames}
    failure: list[BaseException] = []

    def run() -> None:
        try:
            asyncio.run(pyfuncitem.obj(**kwargs))
        except BaseException as exc:  # noqa: BLE001 - re-raised on the test's thread.
            failure.append(exc)

    thread = threading.Thread(target=run, name=f"test-{pyfuncitem.name}")
    thread.start()
    thread.join()
    if failure:
        raise failure[0]
    return True


def _loopback(endpoint: str | None) -> bool:
    from urllib.parse import urlparse  # noqa: PLC0415

    host = urlparse(endpoint or "https://sync.ankiweb.net/").hostname
    return host in {"127.0.0.1", "localhost", "::1"}


@pytest.fixture(autouse=True)
def no_real_ankiweb(request, tmp_path, monkeypatch):
    """Tests never reach AnkiWeb, never read the developer's login, never touch the real .anki."""
    from lexiflux.anki import loop, registry  # noqa: PLC0415
    from lexiflux.anki.store import PylibSyncBackend  # noqa: PLC0415

    monkeypatch.setattr(registry, "ANKI_HOME", tmp_path / ".anki")
    if not request.node.get_closest_marker("real_anki"):
        from lexiflux.anki import accounts  # noqa: PLC0415

        monkeypatch.setattr(accounts, "anki_env_file", lambda: tmp_path / "no-such.env")
        for name in ("LEXIFLUX_ANKIWEB_USER", "LEXIFLUX_ANKIWEB_PASSWORD"):
            monkeypatch.delenv(name, raising=False)

        def refuse(name, endpoint_of):
            original = getattr(PylibSyncBackend, name)

            def guarded(self, collection, *args):
                endpoint = endpoint_of(args)
                if not _loopback(endpoint):
                    raise RuntimeError(f"a test reached AnkiWeb ({endpoint}); use a fake backend")
                return original(self, collection, *args)

            monkeypatch.setattr(PylibSyncBackend, name, guarded)

        refuse("login", lambda args: args[2])
        for name in ("sync_collection", "sync_status", "full_download", "full_upload"):
            refuse(name, lambda args: args[0].endpoint)
    yield
    if registry._entries:
        try:
            if loop._loop is not None:
                loop.run(registry.close_all(), timeout=30)
        finally:
            registry._entries.clear()


@pytest.fixture(autouse=True)
def no_real_speech(request, tmp_path, monkeypatch):
    """Tests never download, never run a program outside tmp_path, never touch the real .speech
    or phrase-gym's folders; the speech worker is drained after each test."""
    from pathlib import Path  # noqa: PLC0415

    from lexiflux.speech import (  # noqa: PLC0415
        paths,
        piper_runtime,
        piper_speech,
        private_python,
        qwen_runtime,
        qwen_speech,
        voice_download,
        worker,
    )
    from lexiflux.speech.piper_speech import PiperSpeech  # noqa: PLC0415
    from lexiflux.speech.speech_routing import SpeechRouter  # noqa: PLC0415

    monkeypatch.setattr(paths, "SPEECH_HOME", tmp_path / ".speech")
    # The real E5 runtime is built from the private Python and downloads its model.
    if not any(
        request.node.get_closest_marker(name)
        for name in ("real_tts", "real_e5", "book_chat_benchmark")
    ):
        monkeypatch.setattr(paths, "speech_env_file", lambda: tmp_path / "no-such.env")
        monkeypatch.setattr(paths, "phrase_gym_dir", lambda: None)
        for name in (paths.SHARED_CACHE_ENV, paths.SHARED_DATA_ENV):
            monkeypatch.delenv(name, raising=False)
        # A macOS tmp_path makes the espeak data path longer than Piper's 159 bytes.
        monkeypatch.setattr(piper_runtime, "ESPEAK_PATH_LIMIT", 4_096)

        async def fake_speech_python() -> Path:
            return tmp_path / "speech-python" / "bin" / "python3.13"

        monkeypatch.setattr(private_python, "speech_python", fake_speech_python)

        def refuse_download(url, *_args, **_kwargs):
            raise RuntimeError(f"a test reached the network ({url}); use a fake fetch")

        monkeypatch.setattr(voice_download.HTTPS_ONLY, "open", refuse_download)
        allowed = tmp_path.resolve()

        def guard(module, name):
            original = getattr(module, name)

            async def guarded(program, *args, **kwargs):
                if not Path(program).resolve().is_relative_to(allowed):
                    raise RuntimeError(f"a test ran {program}; use a program inside tmp_path")
                return await original(program, *args, **kwargs)

            monkeypatch.setattr(module, name, guarded)

        guard(qwen_runtime, "_run")
        for module in (piper_runtime, piper_speech, qwen_speech, private_python):
            guard(module, "run_bounded")
        # Without fake voices: a test that wants recordings installs its own router.
        monkeypatch.setattr(
            worker,
            "router_factory",
            lambda: SpeechRouter(PiperSpeech(None, fake=True, fake_voices=())),
        )
    yield
    drained = worker.WORKER.drain(60)
    worker.WORKER.clear()
    if not drained:
        pytest.fail("the speech worker still had jobs 60 s after the test")


@pytest.fixture(autouse=True)
def no_real_meaning_search(request, tmp_path, monkeypatch, no_real_speech):
    """Hashed n-grams stand in for the E5 runtime; builds run only when a test asks for them."""
    from pathlib import Path  # noqa: PLC0415

    from lexiflux.language.book_chat.meaning import index, runtime  # noqa: PLC0415
    from tests.meaning_fakes import HashingEmbedder  # noqa: PLC0415

    if request.node.get_closest_marker("real_e5") or request.node.get_closest_marker(
        "book_chat_benchmark"
    ):
        yield
        return
    monkeypatch.setattr(index, "BUILDER", index.IndexBuilder(autostart=False))
    monkeypatch.setattr(index, "embedder_factory", HashingEmbedder)
    monkeypatch.setattr(runtime, "supported", lambda: True)
    allowed = tmp_path.resolve()
    original = runtime.run_bounded

    async def guarded(program, *args, **kwargs):
        if not Path(program).resolve().is_relative_to(allowed):
            raise RuntimeError(f"a test ran {program}; use a program inside tmp_path")
        return await original(program, *args, **kwargs)

    monkeypatch.setattr(runtime, "run_bounded", guarded)
    yield


@pytest.fixture(autouse=True)
def no_real_calibre(request, tmp_path, monkeypatch):
    """Tests never read the developer's Calibre library or run Calibre's converter."""
    from pathlib import Path  # noqa: PLC0415

    from lexiflux.language.book_chat import calibre, look_inside  # noqa: PLC0415

    from lexiflux.language.book_chat import catalog_index  # noqa: PLC0415

    monkeypatch.setattr(catalog_index, "WORKER", catalog_index.Scheduler(autostart=False))
    monkeypatch.setattr(calibre, "FOLDER_FILE", tmp_path / "override" / "library")
    if request.node.get_closest_marker("real_calibre"):
        yield
        return
    monkeypatch.setattr(calibre, "config_file", lambda: tmp_path / "no-calibre-config")
    monkeypatch.setattr(calibre, "converter", lambda: None)
    monkeypatch.setattr(look_inside, "JOBS", look_inside.Jobs(autostart=False))
    allowed = tmp_path.resolve()
    original = calibre.run_converter

    def guarded(program, source, target):
        if not Path(program).resolve().is_relative_to(allowed):
            raise RuntimeError(f"a test ran {program}; use a converter inside tmp_path")
        return original(program, source, target)

    monkeypatch.setattr(calibre, "run_converter", guarded)
    yield


@pytest.fixture(autouse=True)
def fresh_jobs(monkeypatch):
    """The jobs live as long as the process, and the next test may have the same user id."""
    from lexiflux.background import Jobs  # noqa: PLC0415
    from lexiflux.views import anki_views, words_export  # noqa: PLC0415

    monkeypatch.setattr(anki_views, "JOBS", Jobs())
    monkeypatch.setattr(words_export, "JOBS", Jobs(keep_results_seconds=60))


@pytest.fixture
def jobs_in_the_request(fresh_jobs, monkeypatch):
    from lexiflux.views import anki_views, words_export  # noqa: PLC0415

    for views in (anki_views, words_export):
        monkeypatch.setattr(views.JOBS, "in_background", False)


@pytest.fixture(autouse=True)
def no_real_kaikki_calls():
    def refuse(request: httpx.Request) -> httpx.Response:
        raise RuntimeError(f"a test reached kaikki.org ({request.url}); use tests.kaikki.Kaikki")

    client = httpx.Client(transport=httpx.MockTransport(refuse))
    with patch("lexiflux.language.wiktionary.http_client", return_value=client):
        yield


@pytest.fixture(autouse=True)
def no_real_wikipedia_calls(monkeypatch):
    """Tests never reach Wikipedia."""
    from lexiflux.language.book_chat import wikipedia  # noqa: PLC0415

    reached: list[str] = []

    def refuse(outgoing: httpx.Request) -> httpx.Response:
        # Raised on the search's own thread, where it would only read as a failed search.
        reached.append(str(outgoing.url))
        raise RuntimeError(f"a test reached Wikipedia ({outgoing.url}); use the `wiki` fixture")

    monkeypatch.setattr(
        wikipedia,
        "http_client",
        lambda: httpx.Client(transport=httpx.MockTransport(refuse)),
    )
    yield reached
    if reached:
        pytest.fail(f"a test reached Wikipedia: {reached}; use the `wiki` fixture")


@pytest.fixture
def wiki(monkeypatch, no_real_wikipedia_calls):
    """A fake Wikipedia; set `.script` to choose its replies."""
    from lexiflux.language.book_chat import wikipedia  # noqa: PLC0415
    from tests.wikipedia import FakeWikipedia  # noqa: PLC0415

    fake = FakeWikipedia()
    monkeypatch.setattr(wikipedia, "http_client", fake.client)
    return fake


@pytest.fixture(autouse=True)
def mock_detect_language():
    mock_detector = MagicMock()
    mock_detector.detect.side_effect = itertools.cycle(["en", "en", "fr"])

    with patch("lexiflux.ebook.book_loader_base.language_detector", return_value=mock_detector):
        yield mock_detector.detect


@pytest.fixture
def book_processor_mock(db_init):
    """Fixture to create a real BookLoaderBase instance with mocked detect_language."""

    class TestBookLoader(BookLoaderBase):
        def detect_meta(self):
            return (
                {
                    MetadataField.TITLE: "Test Book",
                    MetadataField.AUTHOR: "Test Author",
                    MetadataField.LANGUAGE: "English",
                },
                0,
                100,
            )

        def load_text(self) -> str:
            return "This is a test book content."

        def get_random_words(self, words_num=15):
            return "Sample random words for language detection"

        def pages(self):
            yield "Page 1 content"
            yield "Page 2 content"

    with patch.object(BookLoaderBase, "detect_language", return_value="English"):
        book_processor = TestBookLoader("dummy_path")
        return book_processor


USER_PASSWORD = "12345"


@pytest.fixture
def db_init(db):
    """Fixture to populate the database with languages."""
    populate_languages()


@pytest.fixture
def user(db_init):
    return get_user_model().objects.create_user(username="testuser", password=USER_PASSWORD)


@pytest.fixture
def approved_user(user, language):
    user.is_approved = True
    user.language = language
    user.save()
    return user


@pytest.fixture
def user_preferences(language):
    user = get_user_model().objects.create_user(username="testuser2", password=USER_PASSWORD)
    user.is_approved = True
    user.language = language
    user.save()
    return user


@pytest.fixture
def author(db_init):
    return Author.objects.create(name="Lewis Carroll")


@pytest.fixture
def book(db_init, user, author):
    language = Language.objects.get(name="English")
    book = Book.objects.create(
        title="Alice in Wonderland",
        author=author,
        language=language,
        code="some-book-code",
        owner=user,
    )

    for i in range(1, 6):
        BookPage.objects.create(book=book, number=i, content=f"Content of page {i}")

    return book


@pytest.fixture
def translation_history(book, approved_user, language):
    return TranslationHistory.objects.create(
        user=approved_user,
        book=book,
        term="apple",
        translation="pomme",
        context=f"{TranslationHistory.CONTEXT_MARK}before__{TranslationHistory.CONTEXT_MARK}__after{TranslationHistory.CONTEXT_MARK}",
        source_language=language,
        target_language=language,
        first_lookup=django.utils.timezone.now() - timedelta(minutes=1),
    )


@pytest.fixture
def language(db_init):
    return Language.objects.get(name="English")


@pytest.fixture
def language_group(db_init):
    group = LanguageGroup.objects.create(name="Test Group")
    group.languages.add(Language.objects.get(name="English"))
    group.languages.add(Language.objects.get(name="French"))
    return group


@pytest.fixture
def user_with_translations(approved_user, book, language, translation_history):
    user_language, _ = Language.objects.get_or_create(name="User Language", google_code="ul")
    language_preferences = LanguagePreferences.objects.create(
        user=approved_user,
        language=language,
        user_language=user_language,
        inline_translation_type="Translate",
        inline_translation_parameters={"model": "default_model"},
    )
    approved_user.default_language_preferences = language_preferences
    approved_user.save()
    return approved_user


@pytest.fixture
def book_epub_loader(db_init):
    return BookLoaderEpub("tests/resources/genius.epub")


def html_response(html: str | bytes, content_type: str = "text/html") -> requests.Response:
    """A fetched page as requests builds it: raw bytes plus the headers the server sent."""
    response = requests.Response()
    response.status_code = 200
    response._content = html.encode() if isinstance(html, str) else html
    response.headers["content-type"] = content_type
    response.encoding = requests.utils.get_encoding_from_headers(response.headers)
    return response


def create_temp_file(content, encoding, tmpdir):
    """Helper function to create a temporary file"""
    file_path = tmpdir.join("test_file.txt")
    with open(file_path, "w", encoding=encoding) as f:
        f.write(content)
    return file_path


def article_id(book, number: int) -> int:
    """Of the article in this place, from 1, of the book's language, or an id that no article has."""
    articles = LexicalArticle.objects.filter(language_preferences__language=book.language)
    return dict(enumerate(articles.order_by("order").values_list("pk", flat=True), 1)).get(
        number, 99999
    )

"""The popup's pronunciation: /pronounce and the speech worker's play jobs."""

import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import allure
import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from lexiflux.anki.store import WordKey
from lexiflux.models import Language
from lexiflux.speech import recording_cache, worker
from lexiflux.speech.speech_routing import SpeechRouter
from lexiflux.speech.voice_provisioning import PINNED_VOICES
from tests.conftest import USER_PASSWORD
from tests.speech_fakes import PIPER_AUDIO, FakeVoice

pytestmark = [allure.epic("Pages endpoints"), allure.feature("Pronunciation")]

ACCOUNT = "reader@example.com"


@pytest.fixture
def voices(monkeypatch):
    state = SimpleNamespace(calls=[], routers=0)
    state.piper = FakeVoice("Piper", state.calls)

    def factory() -> SpeechRouter:
        state.routers += 1
        return SpeechRouter(state.piper, None)

    monkeypatch.setattr(worker, "router_factory", factory)
    monkeypatch.setattr(worker, "supported_platform", lambda: True)
    return state


@pytest.fixture
def gate(voices):
    event = threading.Event()
    voices.piper.speak_gate = event
    yield event
    event.set()


def syntheses(state) -> list[tuple[str, str]]:
    return [call for call in state.calls if not call[0].endswith("setup")]


def wait_until(condition) -> None:
    deadline = time.monotonic() + 30
    while not condition():
        assert time.monotonic() < deadline, "the speech worker never got there"
        time.sleep(0.01)


def params(book, word_ids="0") -> dict[str, str]:
    return {
        "lexical-article": "0",
        "book-code": book.code,
        "book-page-number": "1",
        "word-ids": word_ids,
    }


def voiceless_language() -> Language:
    language = Language.objects.get(google_code="am")
    assert language.google_code not in PINNED_VOICES
    return language


class Speaking(threading.Thread):
    def __init__(self, term: str, timeout: float = 30) -> None:
        super().__init__(daemon=True)
        self.term = term
        self.timeout = timeout
        self.audio: bytes | None = None

    def run(self) -> None:
        self.audio = worker.WORKER.speak_now("en", self.term, self.timeout)

    def queued(self) -> bool:
        with worker.WORKER._idle:
            return ("", "en", self.term) in worker.WORKER._keys


@pytest.mark.django_db
def test_pronounce_answers_the_recording_and_makes_it_once(client, user, book, voices):
    client.force_login(user)

    first = client.get(reverse("pronounce"), params(book))
    second = client.get(reverse("pronounce"), params(book))

    for response in (first, second):
        assert response.status_code == 200
        assert response["Content-Type"] == "audio/wav"
        assert response["Cache-Control"] == "private, max-age=86400"
        assert response.content == PIPER_AUDIO
    assert syntheses(voices) == [("Piper", "Content")]


@pytest.mark.django_db
def test_pronounce_is_404_for_a_language_without_a_voice(client, user, book, voices):
    book.language = voiceless_language()
    book.save()
    client.force_login(user)

    response = client.get(reverse("pronounce"), params(book))

    assert response.status_code == 404
    assert voices.routers == 0


@pytest.mark.django_db
def test_pronounce_is_503_when_the_recording_is_not_ready(
    client, user, book, voices, gate, monkeypatch
):
    monkeypatch.setattr(worker, "PLAY_WAIT_SECONDS", 0.2)
    client.force_login(user)

    response = client.get(reverse("pronounce"), params(book))

    assert response.status_code == 503
    assert response.content == b""


@pytest.mark.django_db
@pytest.mark.parametrize(("public", "status"), [(False, 403), (True, 200)])
@patch("lexiflux.views.lexical_views.get_translator")
def test_pronounce_checks_the_book_can_be_read_like_translate(
    mock_get_translator, public, status, client, user, book, voices
):
    mock_get_translator.return_value.translate.return_value = "translation"
    book.public = public
    book.save()
    client.force_login(
        get_user_model().objects.create_user(
            username="reader", email=ACCOUNT, password=USER_PASSWORD, is_approved=True
        )
    )

    translated = client.get(reverse("translate"), params(book))
    pronounced = client.get(reverse("pronounce"), params(book))

    assert translated.status_code == pronounced.status_code == status
    if status == 403:
        assert voices.routers == 0
        assert PIPER_AUDIO not in pronounced.content


@pytest.mark.django_db
@patch("lexiflux.views.lexical_views.get_translator")
def test_translate_says_whether_the_word_can_be_pronounced(
    mock_get_translator, client, user, book, voices
):
    mock_get_translator.return_value.translate.return_value = "translation"
    client.force_login(user)

    english = client.get(reverse("translate"), params(book)).json()
    book.language = voiceless_language()
    book.save()
    voiceless = client.get(reverse("translate"), params(book)).json()

    assert english["pronounce"] is True
    assert voiceless["pronounce"] is False


def test_a_play_press_goes_ahead_of_the_anki_backlog(voices, gate):
    for term in ("one", "two", "three"):
        worker.WORKER.queue(ACCOUNT, WordKey("en", term))
    wait_until(lambda: ("Piper", "one") in voices.calls)

    press = Speaking("play")
    press.start()
    wait_until(press.queued)
    gate.set()
    press.join(30)

    assert press.audio == PIPER_AUDIO
    assert worker.WORKER.drain(30)
    assert syntheses(voices) == [
        ("Piper", "one"),
        ("Piper", "play"),
        ("Piper", "two"),
        ("Piper", "three"),
    ]


def test_a_play_press_waits_for_the_running_anki_recording_of_the_word(voices, gate):
    worker.WORKER.queue(ACCOUNT, WordKey("en", "window"))
    wait_until(lambda: ("Piper", "window") in voices.calls)

    press = Speaking("window")
    press.start()
    wait_until(press.queued)
    gate.set()
    press.join(30)

    assert press.audio == PIPER_AUDIO
    assert worker.WORKER.drain(30)
    assert syntheses(voices) == [("Piper", "window")]


def test_a_play_press_that_times_out_still_caches_the_recording(voices, gate):
    assert worker.WORKER.speak_now("en", "late", 0.2) is None

    gate.set()
    assert worker.WORKER.drain(30)

    assert recording_cache.read("en", "late") == PIPER_AUDIO
    assert syntheses(voices) == [("Piper", "late")]


def test_retries_while_recording_make_one_synthesis(voices, gate):
    assert worker.WORKER.speak_now("en", "late", 0.2) is None
    wait_until(lambda: ("Piper", "late") in voices.calls)
    assert worker.WORKER.speak_now("en", "late", 0.2) is None
    assert worker.WORKER.speak_now("en", "late", 0.2) is None
    gate.set()

    assert worker.WORKER.speak_now("en", "late", 5) == PIPER_AUDIO
    # Queued last, so the drain also waits for any second "late" job queued by the retries.
    worker.WORKER.queue("", WordKey("en", "next"))
    assert worker.WORKER.drain(30)
    assert syntheses(voices) == [("Piper", "late"), ("Piper", "next")]

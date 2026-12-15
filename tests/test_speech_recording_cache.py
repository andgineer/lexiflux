import unicodedata

import allure

from lexiflux.speech import recording_cache

pytestmark = [allure.epic("Instant Anki"), allure.feature("Pronunciation")]


def test_composed_and_decomposed_text_share_one_recording():
    composed = unicodedata.normalize("NFC", "café")
    decomposed = unicodedata.normalize("NFD", "café")
    assert composed != decomposed

    assert recording_cache.cache_path("fr", composed) == recording_cache.cache_path(
        "fr", decomposed
    )
    recording_cache.write("fr", decomposed, b"RIFF audio")
    assert recording_cache.read("fr", composed) == b"RIFF audio"


def test_a_failed_write_caches_nothing_and_leaves_no_temporary_file(monkeypatch):
    def refuse(*_args):
        raise OSError("disk full")

    monkeypatch.setattr(recording_cache.os, "replace", refuse)
    recording_cache.write("en", "window", b"RIFF audio")

    assert recording_cache.read("en", "window") is None
    assert list(recording_cache.cache_path("en", "window").parent.iterdir()) == []


def test_a_missing_recording_reads_as_none():
    assert recording_cache.read("en", "never recorded") is None

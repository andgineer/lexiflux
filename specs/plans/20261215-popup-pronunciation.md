# Play button in the inline popup, one recording cache for the popup and Anki

## Overview

The inline popup gets a play button that speaks the looked-up word or phrase with the same
voice the Anki cards use (Qwen Aiden for English on an Apple silicon Mac with macOS 14+, Piper
for the other 54 catalog languages and as English's fallback). Languages without a pinned voice,
and platforms speech does not cover, get no button.

Every recording, whoever asks for it, is made by the one speech worker and kept in a
throwaway folder cache, one file per (language, looked-up text). The popup plays from the cache;
Instant Anki takes its recording from the cache. So a word is synthesized once whether it was
first heard in the popup or first written to cards, and the cache can be deleted at any time:
cards keep their own copy inside the collection, and anything missing is recorded again.

With the Anki option on, recording starts at the moment of lookup, not after the cards are
written (today it waits for the store to open and the notes to be written, which on the first
lookup of a session can include downloading the collection). A play press then waits for that
recording. With the Anki option off, the play press starts the recording.

Measured on this Mac (2026-12-15, warm, one process per job as today): Piper French 0.95–1.17 s
for a word or a three-word phrase; Qwen English 4.45–6.05 s. Recordings are 19–47 KB.

## Decisions (agreed 2026-12-15)

- Cache: a plain folder of WAV files in lexiflux's own speech folder; no diskcache, no DuckDB,
  no database table. No size limit (about 35 MB per 1,000 words).
- A play press goes to the front of the worker's queue.
- Recording for Anki starts at lookup when the word's Anki row has no recording yet.
- Cache keys are shared by all users: the key is the language and the NFC looked-up text, and
  the voice does not depend on the user.

## Stages

| Stage | The reader gets | Depends on |
|---|---|---|
| 1. Recording cache in the worker | Nothing visible: Anki recordings go through the cache; a re-queued word after a lost hand-off costs no second synthesis | — |
| 2. Recording at lookup | Anki cards get their audio about as soon as the word is spoken, without waiting for the store to open | 1 |
| 3. Pronounce endpoint | `/pronounce` returns the recording of a looked-up word, waiting for it if needed | 1 |
| 4. Play button | The popup's play button; spinner while waiting; a short message when not ready | 3 |
| 5. Specs, docs | `specs/inline-translation.md`, `specs/anki.md`, `docs/src/{en,ru}/anki.md` and the reading docs | 1–4 |

Gate for every stage: `invoke pre`, `python -m pytest tests`, after `invoke buildjs`
`python -m pytest -m playwright tests`, `npm test` (never `invoke test` / `invoke selenium`).

## Stage 1. The recording cache

New module `lexiflux/speech/recording_cache.py`:

- `recordings_dir() -> Path`: `paths.SPEECH_HOME / "recordings"` (beside `cache/`, `data/`, `tmp/`;
  the test fixture `no_real_speech` already redirects `SPEECH_HOME` to `tmp_path`).
- `cache_path(language: str, term: str) -> Path`: `recordings_dir() / language /
  f"{sha256(nfc(term).encode()).hexdigest()}.wav"`. The text is hashed so any text is a safe file
  name; `nfc` from `lexiflux.anki.store` (move it to `lexiflux/speech/` or a small shared module if
  importing the store from speech is a cycle; `worker.py` already imports `lexiflux.anki.store`,
  so it is not).
- `read(language, term) -> bytes | None`: `None` on a missing file or any `OSError`.
- `write(language, term, audio: bytes) -> None`: mkdir parents, write to
  `<name>.<pid>.<thread id>.tmp` in the same folder, `os.replace` onto the final name. An
  `OSError` is logged at warning and swallowed: the cache never fails a recording.

`lexiflux/speech/worker.py` changes:

- `SpeechWorker._jobs` becomes a `collections.deque[Job]` guarded by the existing
  `threading.Condition` (`_idle`); `_run` waits on the condition for a job. `queue()` appends;
  new `queue_first()` appends left.
- `Job` stays `(account, language, term)`; a play job uses `account = ""` (no hand-off).
- `_process(job)`:
  1. `audio = recording_cache.read(language, term)`;
  2. if `None`: `audio = asyncio.run(record(router_factory(), language, term))`, then
     `recording_cache.write(language, term, audio)`;
  3. if `account`: `loop.run(_hand_off(account, WordKey(language, term), audio), ...)` as today.
- `Recorder.wanted` / `Recorder.queue` are unchanged, so the store's `_queue_recording` and
  `_queue_unrecorded` passes now get cache hits for free.

Tests (`tests/test_speech_cards.py`, using the existing `voices` fixture and `Account` helper):

- `test_a_cached_recording_reaches_the_cards_without_synthesis`: write a file with
  `recording_cache.write("en", "window", QWEN_AUDIO)`, `account.add("window")`, `drain()`; notes
  carry the sound, the media file has those bytes, `voices.calls` has no synthesis.
- `test_a_recording_is_cached_once_made`: `account.add("table")`, `drain()`;
  `recording_cache.read("en", "table") == QWEN_AUDIO`.
- `test_a_lost_hand_off_costs_no_second_synthesis`: the store is closed when the first job
  finishes (the existing "no open Anki collection" path), reopen, `settle()`: one synthesis in
  `voices.calls`, the notes carry the sound.
- `test_an_unwritable_cache_still_records`: `recordings_dir()` is a file, not a folder; the
  cards still get their recording.
- `tests/test_speech_recording_cache.py`: key is NFC-stable (`"é"` composed vs decomposed give
  one path); a write leaves no `.tmp` behind; read of a missing file is `None`.

## Stage 2. Recording at lookup

`lexiflux/anki/instant.py`, `remember()`: after the `transaction.atomic()` block, when the
word's row has `recording == ""` and `worker.has_voice(key.language)`, call
`worker.WORKER.queue(login.account, key)`.

The row exists before the job ends (it was saved in the same request), so `_hand_off` →
`store.add_recording` sets `recording` on a row with `note_ids is None`, and the later
`write_word` writes the notes with the sound. If the store is not open yet, the hand-off is
discarded as today, and the `write_word` that the same lookup triggers queues the word again;
that job is a cache hit. `remember()` is also called by `after_history_translation`; the queue
deduplicates, and a row that already has a recording is not queued.

`instant.py` importing `lexiflux.speech.worker` is the reverse of `worker` → `anki.registry`;
import inside the function if it cycles.

Tests (`tests/test_instant_anki.py`):

- `test_lookup_queues_the_recording_before_the_cards`: with a gated fake voice and a store
  whose open is gated, a lookup queues the job (worker's `_keys` holds it) before the store
  opens; after both gates open and `settle()`, the notes carry the sound and there was one
  synthesis.
- `test_lookup_of_a_recorded_word_queues_nothing`: row with `recording` set → no job.
- `test_lookup_with_anki_off_queues_nothing`.

## Stage 3. Pronounce endpoint

`lexiflux/speech/worker.py`:

- `SpeechWorker.speak_now(language, term, timeout: float) -> bytes | None`: return the cache
  file if present; otherwise `queue_first(("", language, term))` (unless the same play job is
  already queued or running) and wait on `_idle` until the play key leaves `_keys` or the
  timeout passes, then return `recording_cache.read(...)`. `None` means not ready (still
  setting up, e.g. the first Qwen download or the private Python install) or failed.
- `PLAY_WAIT_SECONDS = 60`.

`lexiflux/views/lexical_views.py`:

- `translate()` adds `"pronounce": worker.has_voice(book.language_id)` to the JSON response,
  including error responses (`False` there).
- New view `pronounce(request, params: TranslateGetParams)`, `@smart_login_required` like
  `translate`: the same book permission check (`Book.get_if_can_be_read`), the same term
  (`term_context(book_page, ids).word`, NFC); 404 JSON when the language has no voice;
  `HttpResponse(audio, content_type="audio/wav")` with `Cache-Control: private, max-age=86400`;
  503 JSON `{"error": "Pronunciation is not ready yet. Please try again in a minute."}` when
  `speak_now` returns `None`.
- `lexiflux/urls.py`: `path("pronounce", ..., name="pronounce")`.

The request thread blocks for up to 60 s; the server is `runserver` (threaded) everywhere.

Tests (`tests/test_view_pronounce.py`, with the fake voices from `tests/speech_fakes.py`):

- returns the fake WAV for an English word; a second call makes no new synthesis;
- 404 for a language without a pinned voice;
- the book permission check: another user's private book → the same answer as `translate`;
- `translate` returns `pronounce: true` for English, `false` for a language without a voice;
- a play press jumps ahead: queue three Anki jobs behind a gated voice, call `speak_now` in a
  thread, release the gate: the play text is synthesized second (after the job already running),
  not fourth;
- a play press while the same word's Anki job is running waits for it and makes no second
  synthesis;
- `speak_now` with a gate never released and `timeout=0.2` returns `None`, and the job still
  caches the recording once released.

## Stage 4. Play button

`lexiflux/viewport/translate.ts`:

- `TranslationResponse` gets `pronounce?: boolean`.
- `updateTranslationSpan`: when `data.pronounce`, add a small `button.btn.btn-link.p-0.ms-1`
  with a speaker icon (`bi-volume-up`; Bootstrap Icons is loaded by `reader.html`) and
  `aria-label="Play pronunciation"` to the translation text div. The button carries the
  request's word ids (the span's `params`).
- Click: stop propagation (the popup must not close or re-translate), swap the icon for
  `spinner-border-sm`, `fetch('/pronounce?' + params)`; on 200 play the blob through one
  module-level `Audio` element (a new press stops the previous sound); on 503 show the server's
  message as a `title` tooltip on the button and restore the icon; on any other failure restore
  the icon. Repeat presses replay the already-fetched blob URL without a request.

Tests:

- Jest (`tests/js/`, next to the existing translate tests): the button appears only with
  `pronounce: true`; a click fetches `/pronounce` with the word ids once, and a second click
  reuses the blob.
- Playwright (`tests/e2e_playwright/test_playwright_inline_popup.py`, fake voices): an English
  word's popup shows the button; clicking it makes one `/pronounce` request answered with
  `audio/wav`; a language without a voice shows no button.

## Stage 5. Specs and docs

- `specs/inline-translation.md`: new section "Pronunciation": the button, which languages, it
  speaks the looked-up text, waits for a recording in progress, goes ahead of the Anki backlog,
  measured waits, "not ready" after a minute.
- `specs/anki.md`, "Pronunciation": recordings start at lookup; they come from a throwaway
  recording cache shared with the popup; losing the cache loses nothing on the cards.
- `docs/src/en/anki.md` and `docs/src/ru/anki.md` "Pronunciation", and the reading page docs
  where the popup is described: the play button.
- `CLAUDE.md` Architecture: one line on the recording cache under Instant Anki.

## Risks

- A word first recorded while Qwen was failing keeps its Piper recording in the cache and on
  its cards; deleting the cache folder records it again for the popup (cards keep the old one).
- A play press on a fresh install for English waits for the 3.1 GB Qwen download; it answers
  "not ready" after 60 s and the recording appears later.
- In multi-user mode any reader can make the server synthesize any looked-up text of a book
  they can read; one worker, one job at a time, bounds the cost.

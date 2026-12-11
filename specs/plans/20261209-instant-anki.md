# Instant Anki (issue #119), and the server's keys for single-user deploys only

## Overview

Today a looked-up word reaches Anki only through the Words Export page: the reader picks a
method (AnkiConnect, an Anki file, CSV) and exports the words remembered since the last export.
AnkiConnect works only while Anki desktop runs on the same machine as the lexiflux server, so on
a cloud deployment (Koyeb) the only route is downloading a file and importing it by hand.

echo-words already solves this in production (`../echo-words/spec/decision-spaced-repetition.md`,
verified end to end on 2026-08-17): its `AnkiStore` (`../echo-words/src/echo_words/anki.py`) keeps a
server-side Anki collection with Anki's own Python library (`anki` on PyPI, no Anki window, no
AnkiConnect) and syncs it with AnkiWeb. **This plan ports that store into lexiflux and changes only
what lexiflux needs differently**; it does not design sync, bootstrap, auth or note-type handling
anew. Every word the reader looks up becomes cards and reaches AnkiDroid / AnkiMobile / Anki desktop
with their next sync, with the word's pronunciation on the cards. The pronunciation comes from
phrase-gym's speech code (`../phrase-gym/src/phrase_gym/coach/`), ported the same way: Qwen3-TTS with
the Aiden voice for English on Apple silicon Macs, Piper elsewhere and for German. The Words Export page
stays, for other spaced-repetition apps and for readers who prefer batch export.

It also fixes a rule the AI keys break today: secrets from the server's environment or `.env`
serve single-user deploys only. In multi-user mode no user spends the server's AI keys (free pool
included) or its AnkiWeb login; every user brings their own on the AI Keys and Anki pages.

## Stages

Seven stages, each one commit (or a few) that leaves main green and delivers something the reader
can see. Each is reviewed on its own before the next starts.

| Stage | The reader gets | Depends on |
|---|---|---|
| 1. Server's keys for single-user only | In multi-user mode no user spends the server's AI keys; AI Keys page and alerts say so | — |
| 2. Ported Anki store | echo-words' `AnkiStore` running in lexiflux, one per AnkiWeb account, with its tests ported; no UI yet | — |
| 3. Anki page | Connect AnkiWeb (UI or `.env`), see where the login comes from, disconnect, sync status | 2 |
| 4. Instant cards | Every remembered lookup becomes three cards in the language's deck and reaches the phone; per-language switch and deck name | 3 |
| 5. Pronunciation on cards | The word's pronunciation plays on its cards: Qwen Aiden for English on an Apple silicon Mac, Piper for English elsewhere and for German; other languages get cards without audio | 4 |
| 6. Words exported earlier | A word already exported to Anki and looked up again updates its old cards instead of adding a second set | 4 |
| 7. Export page, spec, docs, close | The export page says when Instant Anki is on; `specs/anki.md`, docs, Koyeb doc; real AnkiWeb smoke; push, CI, close #119 | 1–6 |

Gate for every stage: `invoke pre`, `python -m pytest tests`, `python -m pytest -m playwright tests`
after `invoke buildjs`, `npm test` (never `invoke test` / `invoke selenium` from sessions). Push to main
after each stage and wait for CI before starting the next.

## What is ported as is, what changes

Ported from `../echo-words/src/echo_words/anki.py` with its behavior unchanged:

- `SyncBackend` protocol and `PylibSyncBackend` (181-278): the only network boundary; tests replace it
- Bootstrap of a fresh collection by download, with the `bootstrap.pending` marker written before
  `Collection()` creates the file, so a crash or failed download is retried (`open`, 569-601)
- First sync and later syncs (`_sync_blocking`, 796-817): on bootstrap a download or full-sync answer
  downloads; after bootstrap any full-sync answer raises `FullSyncRequiredError`, surfaced on the status
  page and never resolved automatically (`_sync_loop`, 670-696; test "a required full sync is surfaced
  and never auto-resolved", tests/test_anki.py:1491)
- Debounced sync: requests coalesced into ticks (`schedule_sync`, `_sync_loop`, `SYNC_INTERVAL_SECONDS`
  = 5 min), failure retried on the next tick, sync never affects adding a card
- Auth: login once, key and endpoint persisted, reused; a changed username (or configured endpoint, which
  lexiflux does not have) invalidates it; an
  AUTH error discards the key and logs in once more (`_sync_with_auth_retry`, `_resolve_auth`,
  `_load_auth`, `_save_auth`, `_follow_endpoint`, 786-952). Changed for lexiflux (row below): once AnkiWeb
  rejects a login, no further attempt until the credentials change
- Note type check (`_ensure_note_type`, 962-995): an existing note type with other fields or templates
  raises `MisconfiguredNoteTypeError` and nothing is added; lexiflux never changes the fields
- `status()` (752-784): enabled, last result, last sync time, unsynced changes, full sync required
- Injected `clock` and `sleep` (543-567), so tests drive the debounce without real timers
- The corresponding tests from `../echo-words/tests/test_anki.py` (bootstrap 1083-1097, debounce and
  auth 1146-1237 (of 1191's parametrized cases only the changed-username one; the two configured-endpoint
  cases are dropped, lexiflux has no configured endpoint; its expected login count is measured on the ported
  store and asserted exactly), transient failure 1412, status 1465-1490, full sync 1491, note type 412, errors 1515, media name 888,  equal slugs 984,
  a cancelled add finishes before the collection closes 1530, `_full_transfer` reopens the collection
  even when it fails 1568),
  adapted to lexiflux's note shape; 412, 888, 984, 1515 and 1530 use echo-words' sync-off `local_settings`
  and are rewritten to open through the fake backend's bootstrap. Not ported: 1131, 1440 and 1452, which test echo-words' sync-off mode;
  lexiflux has no such mode (a user without AnkiWeb has no store). Every ported store, second stores
  included, gets echo-words' `FakeClock` (otherwise the post-open sync waits a real 300 s). 1097, 1146 and 1191
  count the sync scheduled at the end of `open()`: the store's word write takes the store lock as its first await, as
  echo-words' `add_note` does (`anki.py:616-627`), with its persistence inside the locked blocking function.
  Measured with that order (scratchpad `r46/test_last.py`): 1146's first store, the bootstrap, then the
  post-open sync after one interval carrying "one", then one more sync after another interval carrying "two"
  (3 auths, delays [300, 300]); 1146's second store exactly one sync, the post-open one, which waits for the
  add holding the lock and carries it, no delay, persisted key, no login (echo-words' own assertion unchanged); 1097's established store no bootstrap and no login, then after `wait_for_sync()` exactly one sync
  with the persisted key. The exact counts and delays follow from these sequences and are asserted exactly,
  not loosened. 1412 and 1491 bootstrap on a "no changes" answer, which sets the empty-account flag: in 1491
  the add comes before the second sync, so the full-sync answer meets a collection holding a Lexiflux note
  and raises

Changed for lexiflux. Each row is a change echo-words' code cannot avoid in lexiflux; everything else is
ported unchanged, asyncio included:

| echo-words | lexiflux | Why |
|---|---|---|
| asyncio inside FastAPI's event loop | the same asyncio code on one event loop running in its own daemon thread per process, Django threads calling it with `asyncio.run_coroutine_threadsafe(...).result()`, the pattern llmbroker's synchronous `Broker` uses (`llmbroker/sync.py:44,80,409`) | Django `runserver` has no event loop; the store's code, locks and debounce stay as they are |
| one store, credentials from `ECHOWORDS_ANKIWEB_*` | one store per AnkiWeb account in a process-wide registry, opened lazily on that loop. An AnkiWeb account is connected to at most one lexiflux user at a time: connecting an account another user holds is refused ("this AnkiWeb account is connected to another lexiflux user"). Credentials from the user's own login, else `LEXIFLUX_ANKIWEB_*` in single-user mode | multi-user; one owner per account keeps one key, one deck setting and one translation source per collection |
| auth persisted to `anki-sync.json`; on an AUTH error it logs in again with the configured password, and `status()` logs in whenever no key is held | key and endpoint persisted encrypted in lexiflux's database, per user. Environment login: re-login as echo-words, but once AnkiWeb rejects the password no further login until the environment's values change (the rejected username and a hash of the password kept in memory: one attempt per process start at most). UI login: the password is not kept, so an AUTH error drops the key and the page shows "log in again". `status()` never logs in | the UI password is never stored; a wrong password must not be retried on every tick and page view |
| the account changes only by editing the server's config | each AnkiWeb account has its own folder (below), so connecting another account opens another collection: nothing is deleted, and switching back finds the old one. Before a disconnect or a switch, the store of the account being left runs one immediate sync, then is closed. A followed endpoint changes nothing | an AnkiWeb account is identified by its login e-mail, which is unique |
| data dir `settings.data_dir / "anki"` | `BASE_DIR / ".anki" / <account id>/` (collection, `bootstrap.pending`), where the account id is the first 16 hex digits of the SHA-256 of the lowercased AnkiWeb username | next to `db.sqlite3` and `.llmbroker/`; the folder is tied to its account by its name, so a database reset or a deleted user leaves a folder that still belongs to the right account |
| `EchoWords` note type (6 fields, 4 templates), audio | "Lexiflux Translation Model": fields `("Front", "Back")`, templates `("Card 1",)` as `get_anki_model_config` makes it; `_ensure_note_type` checks exactly those; three notes per word as the export makes them; the word's recording is stored with echo-words' `_add_media` (1043-1056, file name `lexiflux-<lang>-<slug>-<hash>.wav` with the slug cut on whole characters (never splitting a multibyte one) so the whole name stays within Anki's 120-byte media-name limit, keeping `-<hash>.wav` (an uncut long phrase's name exceeds the file system's 255 bytes and the staging write fails, checked on 26.8.1), the language code added because one account holds several languages and Anki renames a second file of the same name with other bytes (checked on 26.8.1)) and referenced by a `[sound:<file>]` tag appended, after a space, at the end of the field that shows the word (word-first Front, blank-note Back, translation-first Back); every shape rule compares fields with `[sound:…]` tags stripped (`_trash_replaced_media` / `_media_is_orphaned` not ported: lexiflux never removes a note or replaces a word's recording, so nothing would call them); media sync as echo-words (`sync_media=True`, full transfers pass `server_media_usn`); `_refresh_templates` not ported | instant and exported cards look the same, the recording sits in a field the existing note type already has; lexiflux never changes an existing note type |
| a word always adds a note; `replace_note` deletes and re-adds | before any add (a new word, a pending word, the re-write after a bootstrap) the store looks for the word's notes in the Lexiflux note types by the term (the shape rules of "Words already exported") and reuses what it finds, except a note already recorded on another state row of the account (from Stage 4 on: two languages may share an Instant Anki deck), so a crash between adding a note and recording its id never duplicates it; a word's three note ids are recorded; a later translation updates their fields in place (`update_note`, no schema change); a recorded note missing from the collection was deleted by the reader and is not re-added | the history updates a translation seconds after the lookup; review history must survive that |
| the reader submits a word and sees a failed add | the write runs in the background after the popup answered, so a word is first recorded as pending (its state row without note ids) and the store writes all pending words after each successful open or sync and when the note type becomes usable again | otherwise a word looked up while AnkiWeb is unreachable at the first open, or while the note type is misconfigured, would never become a card |
| a bootstrap or later "upload" answer raises `FullSyncRequiredError`; `status()` counts it as a required one-way sync | an "upload" answer uploads only while this collection is the one bootstrapped from an empty account: a per-account flag set by every bootstrap to whether its answer was "no changes" (a download bootstrap clears it), cleared after the first successful upload. While it is set and the local collection holds no Lexiflux notes, a "download" answer (another device uploaded first) downloads and clears it, losing nothing. `status()` does not count an upload answer as a one-way sync while the flag is set. Any other upload answer raises `FullSyncRequiredError` as in echo-words (checked against `anki.syncserver`: an empty account reports no changes on the first sync and asks for an upload after the first note; it also asks for an upload after another device emptied the account and forced it, which must not bring the emptied notes back) | the owner's decision: a brand-new AnkiWeb account works without a manual first sync |
| the collection lives on a persistent disk; a one-way sync is resolved by the operator | a fresh bootstrap (Koyeb redeploy, "Take AnkiWeb's copy" on the Anki page, which deletes the local collection file, keeping its media, and bootstraps) is followed by a re-write from the fields stored on the rows: a row that never reached AnkiWeb gets its missing notes added again (if they cannot be added, e.g. the note type is misconfigured in AnkiWeb's copy, its note ids are cleared so it is pending again and the pass adds them once it can); a row that reached AnkiWeb and changed since gets its present notes updated, never a missing one re-added (the reader deleted it). A row that reached AnkiWeb and did not change is left alone. The re-write never waits for media. "Take AnkiWeb's copy" deletes only the collection file and its `-wal`/`-shm`, keeping `collection.media/` and `collection.media.db2`, so Anki's own media database uploads recordings AnkiWeb never had during the bootstrap (checked on `anki.syncserver`: a never-synced `.wav` reached the server with no re-recording); lexiflux does not track which recordings reached AnkiWeb; Anki's media database does. `bootstrap.pending` is removed only after the re-write, so a crash in between bootstraps and re-writes again | Koyeb's disk is ephemeral; the reader resolves a one-way sync on the Anki page, not on a server console |
| the last successful sync is kept in memory | each state row carries three marks, all tied to note writes in the collection, never to writes of the row itself: "reached AnkiWeb" (its notes were included in a successful sync at least once), "changed since" (its notes were written after the last successful sync) and "notes behind" (the row's stored fields are newer than its notes: an update that could not run). After every successful sync (the debounced loop, `sync_now()`, the upload into an empty account; not the bootstrap), rows whose notes were last written before that sync started get "reached AnkiWeb" and lose "changed since"; a pending row (no notes yet) never gets "reached AnkiWeb"; "notes behind" is cleared only by a successful note update | the re-write rule above needs to know, per word, whether AnkiWeb already had its notes |
| auth file `anki-sync.json` holds key, endpoint and username next to the collection | key and endpoint stored encrypted in the database (per user connection); the folder name carries the account | the password-derived key stays out of the disk, like the AI keys |
| the store's state lives in files and memory | the store reads and writes lexiflux state (auth, the empty-account flag, state rows and their sync marks) through one persistence interface with synchronous methods, each wrapped like `_outside_requests` (`lexiflux/language/broker.py:39-44`), which closes the thread's connection. The blocking functions that run on executor threads (`_sync_blocking`, `_sync_status_blocking`, the add and update functions) call it directly, as echo-words calls `_load_auth` / `_save_auth` there; coroutines call it through `asyncio.to_thread` | Django refuses ORM calls on a thread with a running event loop (`SynchronousOnlyOperation`); PostgreSQL connections of executor threads must be closed; a blocking function cannot await back into the loop |
| `open()` never schedules a sync; `status()` waits for the store's lock | after every `open()`, one sync is scheduled unconditionally, as the last step of `open()`, after its pass over pending words (so the order, and the ported tests' sync counts, never depend on how long that pass awaits) (echo-words' loop runs it at once, or 5 minutes after a bootstrap, since `open()` sets `_last_sync_at` then, `anki.py:593`); it also uploads media a stop cut off, which Anki itself still marks as pending in its media database while its `sync_status` already answers "no changes" (checked on anki 26.8.1); the store opens in the background on the loop, never inside a page request (the Anki page shows "preparing" until it is open); the page asks `status()` with a 2 s timeout, cancels the future when it expires (safe: `_to_thread_uncancellable` lets the blocking call finish) and shows the last known state (a sync or download may hold the lock) ; a connected user's store is opened in the background on their first request of any page after a start, not only on a lookup | changes left unsynced by a restart reach the phone as soon as the reader opens lexiflux again; a bootstrap download can take long |
| `close()` cancels the pending sync; syncs always wait out the debounce | `sync_now()`: takes the store's lock and syncs once without the debounce. `release_store` (disconnect, switching to another account) always calls it, then closes. At process exit, as echo-words, nothing syncs: an `atexit` handler registered when the loop thread starts (not llmbroker's finalizer, which skips exit, `sync.py:421`) closes the collections (`collection.close()` directly on the loop thread under the lock, since the executor is already shut down then; an unclean stop such as `docker stop` loses nothing, Anki commits every operation), and words and recordings left unsynced go out after the next start's `open()`, which the first page request triggers | leaving an account must not strand its last words on the server |
| `status()` reports unsynced changes from Anki's `sync_status` | "unsynced" is Anki's answer or any state row of the account that has not reached AnkiWeb or changed since; the Anki page uses this | checked on `anki.syncserver`: after a bootstrap from an empty account, `sync_status` keeps answering "no changes" while Lexiflux notes are local; only `sync_collection` asks for the upload |
| echo-words' `close()` closes at once; a media sync started by `sync_collection(sync_media=True)` runs in the background and is cancelled by the close | `release_store` and "Take AnkiWeb's copy" first wait, at most 60 s, until `media_sync_status().active` is false (an exception from it, which pylib raises after a failed media sync, ends the wait); nothing else polls `media_sync_status()` (it reports a failure only once, `collection.py:1173-1175`) | checked on `anki.syncserver` with anki 26.8.1: an immediate close after a sync leaves the server without the .wav while the note carries its `[sound:]` tag; waiting first uploads it |

## Decisions

| Topic | Decision |
|---|---|
| Route | echo-words' store, ported (above). AnkiConnect stays only as an export method on the Words Export page |
| What is added | Every lookup the vocabulary history remembers (`specs/inline-translation.md`, Vocabulary history), from the moment the reader is connected to AnkiWeb and Instant Anki is on for that book language. No backfill; the Words Export page covers older history |
| Trigger | Automatic, no button, as echo-words adds every submitted word |
| Translation on the card | The history entry's translation, read from the database when the card is written. A later LLM translation, a new lookup in another passage, or a lookup with another user language updates the word's notes in place |
| Card shapes | The three notes per word the export makes (word → translation; sentence with a blank; translation → word). An entry whose context has no term marks gets the plain sentence on the blank note |
| Anki state per word | Its own table, one row per AnkiWeb account, book language and term (NFC-normalized, so the same word from an NFC and an NFD book is one row), with the lexiflux user who wrote it (nullable, cleared when the user is deleted) and no link to a book or a history entry (deleting a book deletes its history entries; the popup's save of an entry must not overwrite it): pending or written, with the "reached AnkiWeb", "changed since" and "notes behind" marks; the recording's file name as `_add_media` returned it (empty = "no recording yet"); the three note ids; the three rendered field pairs and the deck as last written, so pending and re-written notes are built from the row without the history; when the notes were added and last written. Switching to another AnkiWeb account starts from that account's rows |
| Deleted cards stay deleted | A note of a row that reached AnkiWeb, missing from the collection, was deleted by the reader and is never re-added, also when the word's translation changes later. Notes of rows that never reached AnkiWeb are added again after a fresh bootstrap: AnkiWeb never had them, so the reader cannot have deleted them |
| Full sync | As echo-words: after bootstrap, a full-sync answer other than "upload" keeps raising on every tick (echo-words' `_sync_loop` retries every 5 minutes, `anki.py:670-696`) and shows "AnkiWeb needs a one-way sync" on the Anki page; it is never resolved automatically, so lexiflux never overwrites the reader's reviews. The page offers "Take AnkiWeb's copy": the local collection file is deleted (its media folder and media database kept) and bootstrapped from AnkiWeb, followed by the same re-write as any fresh bootstrap |
| Words already exported | On the first write of a word (its state row is pending, without note ids), notes of any Lexiflux note type (name starting "Lexiflux Translation Model", fields Front and Back; file imports add copies with a `+` suffix) are taken over instead of adding new ones, each shape matched by the term: word-first Front equals the term, Back does not start with `<term><br><br>`, and the term is inside the sentence after `<br><br>` (an exported translation-first note of another word whose translation equals this term has Front equal to it); blank note Back starts with `<term> (`; translation-first Back starts with `<term><br><br>`. Each tier has one deck clause, `(did:<id1>,<id2>,…)`, and the "any deck" tier one exclusion, `-(did:<id1>,<id2>,…)` (ids from `collection.decks.id_for_name`, each expanded with `collection.decks.deck_and_child_ids` because `did:` excludes child decks; names the collection does not have skipped; an included-deck tier whose decks are all missing is skipped, never run without its deck clause; the "any deck" tier runs even with no exclusions; `(did:A) (did:B)` matches nothing), never a deck name in the query: an unescaped name with `"` breaks the search, `_` and `*` widen it, and a bare `did:`/`-did:` mis-combines with the other clauses because Anki expands it to an unparenthesised `c.did in (…) or c.odid in (…)` (`did:D "Front:b"` returns every note of D; checked on 26.8.1). The Python re-check also confirms the note type's name starts with "Lexiflux Translation Model" and its fields are Front and Back. Search order: the language's Instant Anki deck, then decks named in the reader's exports of that language (or its groups), then any deck except decks named in another language's exports or set as another language's Instant Anki deck; in that tier a note is taken over only when no other language of the reader has a history entry with that term (a renamed export deck is unknown to lexiflux, so German "fast" in a deck renamed "Deutsch" would otherwise be overwritten by English "fast"). A note fills at most one shape. Cognates are recognized from the notes, not from the current translation: a note whose Front (tags stripped) equals the term and whose Back starts with `<term><br><br>` can only be this word's export with a translation equal to the term ("Hotel" → "Hotel"), so such notes fill word-first (oldest) and then translation-first, whatever the word's current translation is (it may have changed since the export, "Berlin" → "Berlin (city)"). The translation-first match also needs Front ≠ term and the term inside the sentence after `<br><br>` (a word-first note of another word whose translation equals this term has the same Back prefix). Every shape match is an exact, case-sensitive comparison in Python after Anki's search (tags stripped): Anki's field search ignores case for ASCII letters only (`Front:haus` finds `Haus`, `Front:über*` misses `Über`), and lexiflux keeps `Haus` and `haus` as different words; the search for the word-first note is `("Front:<term>" OR "Front:<term> [sound:*")` (a whole-field match misses a Front carrying a recording; checked on anki 26.8.1), the Back searches are prefix searches, the term escaped as echo-words does (`_query_value`, then `_SEARCH_WILDCARDS`, `anki.py:1108,1089`) plus `:` → `\:` (a phrase lookup may contain `"`, `\`, `re:` or `nc:`; checked on anki 26.8.1); a search or write that fails anyway fails only that word, and the pass goes on; "tags stripped" removes ` [sound:…]` with the space before it. Both sides of every comparison are NFC-normalized (`unicodedata.normalize("NFC", …)`): Anki stores fields in NFC and its search matches both forms, while lexiflux keeps a book's term as written, NFD in some EPUBs. A deck named in exports of more than one language (the export page defaults a new language's deck to the last deck used for any language, `models.py:1018-1022`) yields a take-over only when no other of those languages has a history entry with that term; otherwise new notes are added. A note already recorded for another word or language is never taken. Several matches for one shape: the most recently modified. A taken-over note (already matched to this word by the exact term check) carrying any `[sound:lexiflux-<lang>-…]` tag gives the row that file name as written (not recomputed: Anki cuts media names to 120 bytes, dropping a long phrase's hash, checked on 26.8.1) before anything is written, and no recording is queued (the tag is kept even when the file is not local yet, e.g. while a bootstrap's media still downloads), so a take-over never strips a recording. A taken-over note stays in its deck |
| Pronunciation | The word (or phrase) the reader looked up is spoken on its cards: the recording is made once, queued by the card write (after any take-over) when the row still has no recording file name, or by the pass over words without a recording, never from the request, added to them when ready, and reused when the translation changes (the term is the same). phrase-gym's speech router decides the voice: English → Qwen3-TTS Aiden when the server runs on an Apple silicon Mac with macOS 14+, otherwise Piper (`en_US-ljspeech-medium`); German → Piper (`de_DE-thorsten-medium`); a Qwen failure falls back to Piper as in phrase-gym. Languages phrase-gym has no voice for get cards without audio; adding a language is adding a pinned Piper voice to the ported list |
| Speech files shared with phrase-gym | lexiflux writes only inside its own folder `BASE_DIR / ".speech"` (`cache/` for the Qwen model and Piper voices, `data/` for runtimes, the private Python and lexiflux's voice file), in phrase-gym's layout. `LEXIFLUX_SPEECH_CACHE` and `LEXIFLUX_SPEECH_DATA` (environment, then `.env`, blank = unset) name phrase-gym's folders, e.g. `~/Library/Caches/io.github.andgineer.Phrase-Gym-Coach` and `~/Library/Application Support/io.github.andgineer.Phrase-Gym-Coach`, as **read-only** sources: a model, voice or runtime found there and passing phrase-gym's pinned checks is used in place, never copied; one missing there, or failing the checks, is provisioned into lexiflux's own folder. lexiflux never creates, changes or deletes anything in a shared folder. The only write outside lexiflux's folders is macOS's own Metal shader cache (`com.apple.metal` in the per-user system cache), written by any GPU work when Qwen runs, as in phrase-gym; it is the operating system's, unavoidable for Qwen on the GPU |
| Speech in Docker | Qwen needs macOS (MLX on Apple's GPU), so a Docker container, which is Linux, always uses Piper. The container downloads its Piper runtime and voices (about 60 MB per voice) once into its own `.speech`, kept by `docker start`; no host folder is mounted |
| Speech failure | Before asking the router, lexiflux checks for a pinned voice for the book language (phrase-gym's `PINNED_VOICES`; English and German): without one the cards get no audio and never wait (the router would otherwise send e.g. French down the Qwen path and fail). The same pre-check requires a platform phrase-gym's pinned wheels cover (onnxruntime for Python 3.13: macOS 14+ on arm64, glibc Linux x86_64/aarch64, Windows x86_64; phrase-gym's `docs/src/en/piper-voice.md:59-61`): on an Intel Mac or an older macOS every language counts as without a voice, so no job is queued and nothing is installed again and again. With a voice, cards are written at once without audio (the row has no recording file name yet); one speech worker records words one at a time and adds each recording to the word's notes when ready. A failed provisioning or synthesis leaves the name empty, and the pass over pending words after each successful open or sync queues such rows again. Cards never wait for speech |
| Python | lexiflux's own Python is unchanged (3.12 and 3.13 in CI, `python:3.12` in Docker). The speech runtimes are separate environments on CPython 3.13, because phrase-gym's pinned wheel hashes are for 3.13 (`piper_wheels.py:1-2`, `qwen_wheels.json`); they never depend on lexiflux's version. When `LEXIFLUX_SPEECH_DATA` points at phrase-gym's data folder, its installed runtimes (`qwen-mlx-audio-0.5.9`, `piper-1.8.0`, each with its own `bin/python3.13`) are used as they are, nothing installed. Otherwise lexiflux builds them into its own `.speech/data` from a private CPython 3.13 that it installs on first need with `UV_PYTHON_INSTALL_DIR=<lexiflux speech data>/python uv python install 3.13 --no-bin --no-registry --no-cache` (about 50 MB, checked on this Mac): `--no-bin` stops uv linking `python3.13` into `~/.local/bin`, `--no-registry` stops it registering in the Windows registry, `--no-cache` keeps its download out of uv's user cache; nothing outside `.speech` is written, `uv` coming from the `uv` package on PyPI (wheels for macOS and manylinux x86_64/aarch64), a lexiflux dependency |
| Note type | New notes use "Lexiflux Translation Model": reused when its fields are exactly Front, Back and its templates exactly "Card 1", created when absent; otherwise the Anki page reports it and nothing is written (echo-words' `MisconfiguredNoteTypeError`); words wait as pending |
| Deck | One deck per book language. Default `Lexiflux - <language>` (the export's format); editable per language. New notes go to the current deck; updates never move notes |
| Before connecting | The Anki page and the docs say: sync every device with AnkiWeb before connecting. A phone with never-synced cards meets a one-way sync choice after lexiflux uploads into an empty account |
| AnkiWeb login in the UI | E-mail and password on the Anki page; the connect view logs in through `PylibSyncBackend.login` on a throwaway collection in a temp dir under `.anki/`, the folder created first since no store has made it on a first connect (pylib's login needs an open collection) and stores the key and endpoint encrypted. The password is never stored. The endpoint is updated from sync answers (`_follow_endpoint`). Disconnect releases the account's store (one immediate sync, the Anki page says if it failed; then closed) and clears the key; the account's folder and state rows stay for a later reconnect. A rejected key shows "log in again" |
| AnkiWeb login from the server's environment | `LEXIFLUX_ANKIWEB_USER` and `LEXIFLUX_ANKIWEB_PASSWORD`: the real environment first, then `.env` next to the app; with Docker, `docker run --env-file .env` passes the host's `.env` as container env. Blank = unset. A login entered in the UI wins. Single-user mode only. The key obtained with them is stored like a UI login, marked as coming from the environment, dropped when the environment's username changes, and never used in multi-user mode (a row left from an earlier single-user run counts as not connected) |
| Status of the login | The Anki page says where the login comes from: the reader's own (AnkiWeb username), the server's environment (username shown, password never), or none. Disconnect applies only to the reader's own login |
| Per language | An on/off switch per book language, on by default once AnkiWeb is connected |
| Sync status | The Anki page shows echo-words' `status()`: last result and time, unsynced changes, full sync required, the last error in plain words |
| Export page | Unchanged. When Instant Anki is on for the selected language, or a language of a selected group, the page says so above the Anki methods, naming those languages |
| No manual steps | Nothing to run: dependency installed with the app, migration applied at start |
| Server's keys (AI and Anki) | Secrets from the server's environment or `.env` serve single-user deploys only, the free pool's keys included. In multi-user mode a user without their own key gets the no-key alert linking to the AI Keys page, for the popup's LLM translation and the background history translation as for paid models |

## Context

- Single-user mode: `settings.lexiflux.skip_auth`, built once at import (`lexiflux/lexiflux_settings.py:111-115`)
  by `EnvironmentVars.from_environment()`, forced off when `is_running_in_cloud()` detects AWS, GAE, GCP or
  Azure (27-36, 62-66); Koyeb is not detected and is multi-user because `LEXIFLUX_SKIP_AUTH` is unset
  there. The test suite runs in multi-user mode (`tests/conftest.py:9` sets `LEXIFLUX_SKIP_AUTH=false`)
- Server secrets: `lexiflux/language/broker.py`: `env_file()` = `.env` in `BASE_DIR`; `server_refs()` reads
  `parse_env_file(env_file().read_text(...))` (`parse_env_file` takes text, llmbroker
  `standalone/secrets.py:14`); `KeySecrets.resolve` (53-68) serves unscoped refs, `refs()` (70-72) adds
  `server_refs()`. llmbroker 1.12.1 `for_scope` (`broker/broker.py:249`) has no switch for the fallback; a
  scoped ring falls back through `self._shared.resolve(ref)` (`broker/keyring.py:78`) into
  `KeySecrets.resolve`. `llms_for` (broker.py:115) is the only entry point
  (`lexiflux/language/llm.py:232,243,270,280,299`)
- Everything that shows or relies on "the server's key": `lexiflux/language/ai_keys.py:103-108`,
  `lexiflux/views/ai_keys_views.py:20,43`, `llm.py:368`, `lexiflux/templates/llm-error.html:5,7,20,29-30`,
  `lexiflux/templates/ai-keys.html:16-17`, `lexiflux/templates/ai-keys-vue.js:32,37`,
  `specs/ai-articles.md:81,89,91,106` (`ai_keys.py:58-67` is the pool key list, not a server-key display). Tests that expect the server's key in multi-user mode:
  `tests/test_ai_keys.py:122-137`, `tests/test_view_ai_keys.py:57`,
  `tests/test_llm.py:281,290,378,390,427,458`, `tests/test_llm_translation.py:154`,
  `tests/e2e_playwright/test_playwright_ai_keys.py:20,49,88`, `tests/test_broker.py:181,199` (through their own
  `server_env` fixture, 139-146), the opt-in `test_playwright_real_pool.py`
- Docker: `docker/start.sh:10` runs `manage runserver`; `lexiflux/environments/docker.py` keeps `db.sqlite3`
  and `.llmbroker` in `BASE_DIR`; documented run with `--env-file .env` (`docs/src/en/docker.md:40-46`); the
  backup section already warns that `--env-file` keys are in the backup (77-78). The image copies only
  `lexiflux`, `requirements.txt`, `manage`. Koyeb: runserver (`deploy/koyeb/KOYEB_DEPLOYMENT.md:43`), its own
  Python buildpack (42), PostgreSQL, ephemeral disk
- App start-up code (`lexiflux/apps.py:19`) also runs in `migrate`, `shell`, tests and the reloader parent:
  stores open lazily on first use, never at start-up
- Encryption: `lexiflux/language/key_store.py:21-23` `_fernet()` with the salt hard-coded; gets a salt parameter
- Existing Anki code: `lexiflux/anki/anki_common.py` (word-first 27, blank note 33-36, translation-first 42),
  `anki_connect.py`, `anki_file.py` (random note type id 21), `csv_file.py`; `lexiflux/views/words_export.py`
  (deck name typed by the reader 237, language groups 104-110); `WordsExport.get_default_deck_name`
  (`lexiflux/models.py:1008-1024`, not reused as is)
- History: `TranslationHistory` (`book` CASCADE, `lexiflux/models.py:920`); `_remember` (full `save()`,
  `lexiflux/views/lexical_views.py:357`) and `_history_from_llm` (`.update()` at 378, can match no rows);
  `in_background` runs synchronously in tests (`tests/django_settings.py:53`)
- Test guards to copy: `no_real_kaikki_calls`, `server_keys` (`tests/conftest.py:411-418`; `no_real_kaikki_calls` at 431)
- phrase-gym speech (`../phrase-gym/src/phrase_gym/coach/`): `speech_backend.py` (`Speak`, `SpeechBackend`),
  `speech_routing.py` (`SpeechRouter`, `configured_speech`), `qwen_speech.py` (Aiden, 24 kHz, delivery
  instruction, token budget), `qwen_generate.py` (runs in the private runtime), `qwen_runtime.py` (private
  venv with pinned `mlx-audio` 0.5.9 wheels from `qwen_wheels.json`, 39 wheels, 104 MB), `qwen_model.py`
  (`mlx-community/Qwen3-TTS-12Hz-1.7B-CustomVoice-8bit` at a pinned revision, 3.1 GB, verified files from
  `qwen_model_files.json`), `piper_speech.py`, `piper_runtime.py` (piper-tts 1.8.0 private venv),
  `piper_wheels.py`, `voice_provisioning.py` (pinned voices from `rhasspy/piper-voices` v1.0.0),
  `voice_download.py`, `voice_file.py`, `bounded_process.py`, `paths.py`; the `CoachSpeechBackend` literal from `contracts/coach_contracts.py:11` (imported by `speech_routing.py:8`; lexiflux always passes `"auto"`), `contracts/reference_wav.py`,
  `contracts/languages.py` (`en`, `de`). Tests: `tests/test_qwen_assets.py`, `test_qwen_generate.py`,
  `test_qwen_speech.py`, `test_piper_runtime.py`, `test_coach_speech_routing.py` (its router behaviour only,
  rewritten against lexiflux's speech worker: an automatic Qwen failure at setup or synthesis falls back to
  Piper without a second preparation, unavailable speech can be retried, a Qwen installer failure then a retry;
  not its FastAPI/Coach-worker scaffolding, `fastapi` is not a lexiflux dependency), `test_speech.py`,
  `test_voice_download.py`, `test_voice_provisioning.py` (its provisioning cases only: it also imports the
  worker, agents and Coach client, not ported), with the helpers `tests/fake_piper.py` and `tests/executables.py`. Rules:
  `specs/decision-external-preparation-agent.md` "Reference speech"
- `anki==26.8.1`, the version echo-words pins (`../echo-words/pyproject.toml:21`) and the reviewers' `anki.syncserver`
  checks ran on: `cp310-abi3` wheels for manylinux_2_35 x86_64 and aarch64, macOS 12 arm64 and x86_64,
  Windows. Pulls in `protobuf>=6,<8`, `orjson`, `requests[socks]`, `decorator`, `markdown`, `distro` (Linux),
  `typing-extensions` (`distro` is Linux-only, so `uv pip compile` on macOS leaves it out; harmless: anki uses
  it only in `plat_desc()`, which catches the ImportError). CI: ubuntu-latest and macos-latest, Python 3.12 and 3.13. `invoke reqs` always
  upgrades (`tasks.py:205-214`); recompile with `uv pip compile requirements.in --output-file=requirements.txt`,
  `uv pip compile requirements.dev.in --output-file=requirements.dev.txt`,
  `uv pip compile requirements.koyeb.in --output-file=requirements.koyeb.txt`

## Stage 1 — The server's keys for single-user deploys only

- [ ] `KeySecrets.resolve`: in multi-user mode an unscoped ref raises `KeyError`; `refs()` leaves out
  `server_refs()`. Single-user mode unchanged. Confirm with a grep that every broker call goes through
  `llms_for`
- [ ] `ai_keys.py` `key_rows`: no server source in multi-user mode; a key the user has not entered is "none"
- [ ] AI Keys page and error alerts (files above): in multi-user mode no mention of the server's key; the alert
  says "your key" and links to the page
- [ ] Test fixtures: a `single_user` fixture that patches `settings.lexiflux.skip_auth` to true; `server_keys`
  tests that expect the server's key (list above) use it; their "server source" assertions become
  single-user cases, plus multi-user counterparts expecting no server source. The opt-in real-pool
  Playwright smoke uses `single_user`
- [ ] Tests: multi-user mode with the server's keys set and none of the user's → the free pool (popup and
  background history translation) and a paid model both give the no-key alert, the server's key never
  sent; `EnvironmentVars.from_environment()` with `LEXIFLUX_SKIP_AUTH=true` and `WEBSITE_INSTANCE_ID` set
  returns multi-user
- [ ] `specs/ai-articles.md` "Keys" (81, 89, 91, 106), `CLAUDE.md` keys line, `docs/src/{en,ru}` AI keys pages

Done when: a multi-user run with keys in `.env` gives a new user the no-key alert in the popup and the
sidebar, and the single-user run works as today.

## Stage 2 — Ported Anki store

- [ ] Dependency: `anki==26.8.1` in `requirements.in` and `requirements.koyeb.in`; recompile the three files
  with the commands above; the diff adds only anki and its dependencies. Import `anki` only inside
  `lexiflux/anki/store.py`, which nothing imports at start-up
- [ ] Docker: `import anki` in the built image
- [ ] `lexiflux/anki/store.py`: echo-words' `AnkiStore` and helpers copied, then changed only per the
  "Changed for lexiflux" rows: one persistence interface passed in by the caller (credentials, auth, the
  empty-account flag, state rows with their note ids, stored fields and sync marks), implemented in memory for the Stage 2 tests and with the
  Django models in Stages 3 and 4, lexiflux note type and shapes, media as echo-words, update in place, an
  immediate `sync_now()`,
  upload on an upload answer only after a bootstrap from an empty account, `status()` without that answer, pending words, re-write after a fresh
  bootstrap. asyncio kept. Same function names and structure, so the two compare side by side.
- [ ] The ported `SyncBackend` protocol gains `media_sync_status(collection)` (a lexiflux change: the wait
  before release and "Take AnkiWeb's copy" must be testable on the fake); `PylibSyncBackend` passes it
  through to `collection.media_sync_status()`
- [ ] `lexiflux/anki/loop.py`: one asyncio loop on a daemon thread per process, started lazily, as
  `llmbroker/sync.py` does; `run(coro)` for Django code
- [ ] Per-account registry on that loop: `store_for(account)` opens lazily, one instance per AnkiWeb account
  per process. echo-words opens once at start-up, so its `open()` (569-588) does not guard overlapping
  opens; lexiflux opens on concurrent first requests, so the registry keeps one open task per account that
  every caller awaits (a second `Collection()` on the same file raises "Anki already open", checked on
  26.8.1), and a per-account registry lock serializes `store_for`, `release_store` and "Take AnkiWeb's
  copy": each awaits any open in flight first. A failed open is not cached: the next `store_for` (every
  Anki page view included) tries again, and the page shows its error instead of "preparing"; `release_store(account)` (disconnect, switch) runs `sync_now()` and
  closes it, after waiting (at most 60 s) for the running media sync to finish. At process exit the collections are closed with `collection.close()` called directly on the
  loop thread under the lock (the default executor is already shut down then: `_to_thread_uncancellable`
  raises `cannot schedule new futures after shutdown`, as llmbroker notes at `sync.py:420`)
- [ ] Async tests as in echo-words: anyio's pytest plugin (`pytestmark = pytest.mark.anyio`,
  `../echo-words/tests/test_anki.py:44`) with its `anyio_backend` fixture copied from echo-words'
  conftest; anyio is already installed through httpx
- [ ] Ported tests in `tests/test_anki_store.py` (list above) on the fake backend and a temp dir, plus:
  after a bootstrap from an empty account the upload answer uploads, marks the rows synced and the status
  shows no one-way sync; an upload answer after another device emptied the account raises
  `FullSyncRequiredError`, uploads nothing and `status()` reports a full sync required (as after the 1491
  scenario); a word looked up and the
  store released at once → `sync_now()` ran and the fake
  backend received the note; update in place keeps the note id and its
  review state; a deleted recorded note is not re-added; a word recorded while the bootstrap fails or the
  note type is misconfigured is written after the next successful open; after a fresh bootstrap, a
  missing note of a row that never reached AnkiWeb is re-added from the row's stored fields (also after its
  book and history were deleted); a row that reached AnkiWeb, whose note the reader then deleted and whose
  translation then changed, gets nothing re-added after a fresh bootstrap; with no sync ever successful, every
  missing note is re-added; `sync_now()` and the upload set the marks like the loop does; the bootstrap
  marks nothing; a download bootstrap after an earlier empty-account bootstrap clears the flag, so a later
  upload answer raises `FullSyncRequiredError`; release waits (the fake scripts `media_sync_status` active → inactive, and active → raises) for the media sync before closing; an empty-account bootstrap followed by another device's upload → download, flag cleared; a sync saves auth through the persistence
  interface from the executor thread; a crash after adding a note and before recording its id, then
  reopen → no duplicate; a rejected environment password is not tried again until it changes;
  `status()` never logs in; a crash between bootstrap and re-write
  re-does both; two accounts get two folders and never share notes; a sync is scheduled
  after every `open()`; a word looked up, the process killed, a new process started and a page
  requested → the word reaches the fake backend; two Django threads calling one account's store through the loop
  do not collide; two concurrent first requests open once; a disconnect while the store is
  "preparing", with a lookup's write waiting on that open, leaves no open collection and a reconnect succeeds; a lookup during "Take AnkiWeb's copy"
  does not reopen the old file; a failed first open is retried by the next Anki page view
- [ ] `ANKI_HOME = BASE_DIR / ".anki"` (no env var) defined here for the registry; `.anki/` in `.gitignore` and
  `.dockerignore`
- [ ] Autouse fixture in `tests/conftest.py`, like `no_real_kaikki_calls`: `PylibSyncBackend` refuses any endpoint that is not loopback,
  `LEXIFLUX_ANKIWEB_*` cleared, an Anki-specific `.env` hook pointing at a missing file (except for `real_anki`; a small `anki_env_file` fixture points it at `tmp_path/.env` for the Stage 3 credential tests), `ANKI_HOME` at a not-yet-existing `tmp_path / ".anki"` (test: a first connect with no `.anki/` succeeds) (`broker.env_file` is not redirected globally: the
  opt-in real free-pool smoke reads the pool keys from the real `.env`; the Anki credential tests use
  `anki_env_file`; `server_keys`, `tests/conftest.py:414`, stays for the AI-key tests); the
  registry closed after each test, so no debounce task outlives it; tests inject echo-words' `clock` and
  `sleep`. Tests marked `real_anki` (Stage 7) opt out of the backend refusal, the credential clearing and the Anki
  `.env` hook only; `ANKI_HOME` redirection and closing the registry after the test still apply

Done when: the ported tests pass on Linux and macOS CI.

## Stage 3 — Anki page

- [ ] `key_store._fernet(salt)`; AI keys keep `"lexiflux.ai-keys"`, Anki uses `"lexiflux.ankiweb"`
- [ ] Models: AnkiWeb account (lowercased username, unique; bootstrapped from an empty account flag);
  per-user connection (the account, unique: one user per account; encrypted key and endpoint; source: own /
  environment). Auto-generated migration, checked on PostgreSQL too
- [ ] Disconnect or switch to another account → `release_store` of the account being left (one immediate
  sync, the page says if it failed); the new account opens its own folder
- [ ] Django persistence implementation (synchronous methods, connection closed after each like
  `_outside_requests`; called directly from the store's blocking functions, through `asyncio.to_thread` from
  coroutines); tests touching it use `django_db(transaction=True)`
- [ ] Credentials: the user's own login, else (single-user mode only) the environment pair read with
  `os.environ`, then `parse_env_file(broker.env_file().read_text(encoding="utf-8"))` (`OSError` = no file,
  blank = unset), through that Anki `.env` hook (which defaults to `broker.env_file()`), so the fixtures reach it; a Stage 3 test reads the pair from `tmp_path/.env`
- [ ] Anki page (navbar link next to Words Export), following the AI Keys page: connect form (wrong password
  and network errors in plain words), disconnect, login source, the store's `status()`, the misconfigured
  note type message, "AnkiWeb needs a one-way sync" with "Take AnkiWeb's copy"
- [ ] Tests: in the one-way sync state the page shows "AnkiWeb needs a one-way sync"; connect stores only key and endpoint (password absent from the database and the logs);
  disconnect; other users' connection invisible; environment login used in single-user mode when the user
  has none, ignored when blank, ignored in multi-user mode, overridden by the UI login; the developer's
  real `.env` is never read; "Take AnkiWeb's copy" deletes the collection file only (media folder and media database kept), bootstraps (and, from Stage 4, re-writes);
  disconnect stops the sync; a new account (empty or with cards) never receives or loses the old account's
  notes; switching back to the first account finds its collection (and, from Stage 4, its state rows; the Django persistence returns no rows until then); a followed endpoint
  changes nothing; environment ↔ UI login with the same username uses the same folder (and state rows, from Stage 4); the page shows the last known state when `status()` times out; a UI login's rejected key shows "log in again" without a login attempt; an environment-sourced
  connection row is ignored in multi-user mode; connecting an AnkiWeb account another lexiflux user holds is
  refused; opening the page never runs the bootstrap in the request

Done when: on a scratch server the page connects with the owner's AnkiWeb account, bootstraps the
collection and shows the last sync.

## Stage 4 — Instant cards

- [ ] Models: per-user per-language Instant Anki switch (on by default) and deck name (default
  `Lexiflux - <language>`); Anki state table as in the Decisions row "Anki state per word" (AnkiWeb account,
  book language, term unique; the user who wrote it; pending or written; "reached AnkiWeb", "changed
  since" and "notes behind"; the recording's file name (empty = "no recording yet"); three note ids; stored fields and deck; added at, last written at). `TranslationHistory`
  unchanged. Migration
- [ ] Anki page: per-language switch and deck name
- [ ] In the request, create the word's state row as pending if absent (without note ids, with the rendered
  fields and the deck from the language's Instant Anki setting); an existing row keeps its note ids and marks,
  only its stored fields are refreshed; then write it (inside the store's lock, re-reading the history row and
  refreshing the stored fields): pending → look for the word's existing notes (shape rules,
  the language's Instant Anki deck; Stage 6 widens the search to exported notes) and reuse them, never a
  note recorded on another state row (test: English and German set to the same deck, "Hand" looked up in German
  then in English → six notes, German's fields and recording untouched), add the
  missing ones to the current deck (a row with no note ids takes the language's current deck setting when
  written and stores it; the re-write of words AnkiWeb never had keeps the stored deck; test: deck changed
  while a word waits on a misconfigured note type, type fixed → the word goes to the new deck); written → update the fields of the recorded notes that exist, never move them, never
  re-add a missing one; an update that cannot run (store not open, note type misconfigured) refreshes the
  row's stored fields and sets "notes behind", which a sync does not clear. Pending words and "notes
  behind" rows are also written after each successful open or sync
- [ ] Wiring: after `_remember`, and after `_history_from_llm` only when its update count is 1: when the user
  is connected and the switch is on for the language, schedule the write (which checks the connection again under the registry lock and never opens a store for an account no longer connected; the word stays pending for the next connect) with `in_background`; the popup
  never waits
- [ ] Tests: a lookup adds three notes; a repeat lookup and a later pool translation update them in place;
  book deleted and word looked up again → same notes; a note the reader deleted is not re-added; a fresh
  bootstrap re-adds only notes of rows that never reached AnkiWeb; deck renamed → new words in the new deck,
  old notes stay; switched-off language or disconnected user → nothing; `_history_from_llm` matching no row
  → nothing; context without marks; note type misconfigured, an update fails, a sync succeeds, the note
  type is fixed → the pass updates the notes; a sync starting while a row is still pending does not mark
  it "reached AnkiWeb"; a `_remember` save racing the write leaves the state row intact

Done when (with words never exported earlier, since take-over comes in Stage 6): a word looked up on a scratch server reaches the owner's phone after its next sync, and a card
deleted there stays deleted after the word is looked up again.

## Stage 5 — Pronunciation on cards

- [ ] First, before porting the rest (installing with lexiflux's changes: pip `--no-cache-dir`, `TMPDIR` under `.speech`, the private 3.13 from
  uv with `--no-cache`; with `ORT_DISABLE_TELEMETRY=1`, checking nothing appears under `/root` or `/tmp`): in the Docker image, phrase-gym's Piper runtime and German voice
  installed into `.speech` synthesize a word through the ported `PiperSpeech` (`piper_speech.py:118` treats any
  stderr output as failure, and onnxruntime may warn about GPU discovery in a container); if it fails, stop
  and bring the output to the owner
- [ ] Base interpreter for the speech runtimes (Decisions, "Python"): `uv` added to `requirements.in`; a
  `speech_python()` that returns the private CPython 3.13 from `uv python find --managed-python --system --no-cache 3.13`
  with `UV_PYTHON_INSTALL_DIR` at lexiflux's own `.speech/data/python` (never a shared folder; checked with
  uv 0.11.7: without `--system` an active or nearby virtualenv is returned, without `--no-cache` uv writes
  `~/.cache/uv`), always running the `uv` of the installed dependency (`uv.find_uv_bin()`, never one found on PATH),
  installing it there on first need with `uv python install
  3.13 --no-bin --no-registry --no-cache`. Changes to the ported code, the only places phrase-gym
  uses its own interpreter: `qwen_runtime.py:118` and `piper_runtime.py:66` build from `speech_python()`;
  `piper_runtime.py:31` (espeak data path) uses the runtime's Python version, not the app's;
  `supports_qwen` (`qwen_runtime.py:31`) drops the check on the app's version (macOS 14+ on arm64 only).
  An existing runtime under `LEXIFLUX_SPEECH_DATA` is used without building anything
- [ ] `lexiflux/speech/`: phrase-gym's speech modules listed in Context copied with their names and structure,
  changed only where lexiflux differs: `paths.py` gives lexiflux's own writable `BASE_DIR / ".speech" /
  "cache"` and `"data"` (`.speech/` in `.gitignore` and `.dockerignore`) instead of phrase-gym's per-user
  Coach folders, plus the read-only shared folders from `LEXIFLUX_SPEECH_CACHE` / `LEXIFLUX_SPEECH_DATA`;
  the Qwen model, each Piper voice and each runtime is looked up in the shared folder first and used there
  when it passes phrase-gym's checks, otherwise provisioned into lexiflux's own folder; the pip installs of
  the runtimes get `--no-cache-dir` (phrase-gym's pip still writes pip's user cache, and its `--isolated`
  ignores `PIP_NO_CACHE_DIR`); lexiflux's voice file is always in its own folder; the
  temporary folders of `QwenSpeech.synthesize` and `PiperSpeech.synthesize` (`qwen_speech.py:57`,
  `piper_speech.py:87`) get `dir=` under `.speech/`, created (`mkdir(parents=True, exist_ok=True)`) just before
  `TemporaryDirectory(dir=…)` (it raises `FileNotFoundError` on a missing folder, and with shared runtimes no
  build step creates it), and both uv calls (install and find; `--no-cache` makes uv use a temporary directory) and every subprocess step of both runtime builds (venv, whose ensurepip
  unpacks into a temp folder, pip install, pip check, Qwen's verify) run with `TMPDIR=<lexiflux .speech>/tmp`,
  set in the ported `qwen_runtime._run` and `piper_runtime.run_step` themselves, which, like the uv step, first create that
  folder (Python's `tempfile` silently falls back to `/tmp` when `TMPDIR` does not exist; checked) (`qwen_runtime._run` passes
  only PATH and LANG, `qwen_runtime.py:42`), so nothing goes to the system temp folder; at
  every `provide_voice` (each job), an entry whose runtime or voice no longer passes
  phrase-gym's checks (a shared file removed or moved by phrase-gym or a cache cleaner) is dropped and
  resolved again: shared folder first, else provisioned into lexiflux's own folder (the ported
  `VoiceProvisioner.provide` otherwise returns without fetching, `voice_provisioning.py:113-121`); the language type covers lexiflux language
  codes, with voices for `en` and `de` as in phrase-gym; no Coach settings: the router always uses the
  default choice (Qwen for English where supported, else Piper)
- [ ] One speech worker, as phrase-gym's (`worker.py:150`, one card at a time, `asyncio.run` per job): a single
  daemon thread taking jobs from a queue keyed by (AnkiWeb account, book language, term), a key already
  queued or running is not queued again. Each job runs the router's `provide_voice` and synthesis with
  `asyncio.run` on that thread, so phrase-gym's synchronous downloads and hashing, its Qwen-to-Piper
  fallback and its voice-file writes all happen one at a time exactly as in phrase-gym; no speech locks.
  Every job asks the router for its voice (`provide_voice`) and then synthesizes, exactly as phrase-gym does
  for every card (`worker.py:100`); nothing is kept between jobs, so a failed setup, a Qwen-to-Piper fallback
  or a removed shared file is simply resolved again by the next job. The cost is phrase-gym's own: Qwen's
  setup re-verifies the 3.1 GB model, about 2 s per English word, off the card path. At every job the Qwen runtime and
  model folders and the Piper runtime and voice folders are chosen anew: phrase-gym's folder only when it
  exists and passes phrase-gym's checks, else lexiflux's own; only lexiflux's own folders are ever handed to
  the ported Qwen runtime and model classes and to the Piper voice provisioner as places they may create
  into (phrase-gym's `QwenModel` recreates a missing folder it was given, `qwen_model.py:30-44`; checked). A
  key stays "running" until its job ends: the store received the recording, the hand-off was discarded,
  or provisioning, synthesis or the hand-off raised (the worker catches any exception, not only phrase-gym's
  `EXPECTED_FAILURES`, logs it, releases the key and takes the next job, so a database error in the hand-off,
  e.g. SQLite's "database is locked", never kills the one worker thread); the store discards a recording for a row that already has a
  file name
- [ ] Card writing (Stage 4) never waits for speech: the notes are written at once and a job is queued for a
  language with a pinned voice when the row has no recording file name. Every note write (add, update,
  re-write) appends `[sound:<the row's stored file name>]` when the row has one; the stored fields never
  hold the tag. When the job's recording is ready, the store adds it with `_add_media` (its bytes written first into
  `_add_media`'s staging folder under `.anki/<account>/`, never the system temp folder), stores the returned
  file name on the row together with the "notes behind" mark in one database write (so a crash before the
  note update is healed by the pass, which rewrites the notes), and updates the notes in place under the store's lock. The job carries only its
  (account, language, term) key and the audio bytes; it hands the recording to the store through the Anki
  loop after `asyncio.run` returns, only to a store that is already open (otherwise the recording is
  discarded and the row keeps its empty file name, so the pass after the account's next open queues it
  again; a hand-off never opens a store, so a disconnect or switch is never undone). The store's persistence does every database read and write (Django
  refuses ORM calls on a thread with a running loop). A recording whose note update cannot run (note type
  misconfigured) sets "notes behind", like a translation update, so the pass adds the tag once it can. A later translation keeps the same recording. The pass over pending words after each
  successful open or sync queues a job for every row without a recording file name whose language has a voice and which is pending or
  still has at least one of its recorded notes (a word whose notes the reader deleted is not recorded). The recording's note
  update calls `schedule_sync()` like every note write (echo-words' add does, `anki.py:616-649`): after an idle
  stretch the add's own sync runs at once, before the recording is ready, so the recording goes out on the
  next tick
- [ ] Ported tests (`tests/test_speech_*.py`) from the phrase-gym test files listed in Context, plus: a word's
  cards carry its recording after its job ran; a translation change keeps the recording; a language without a pinned voice (French) gets
  cards without audio at once and never calls the router; a provisioning blocking its thread (a synchronous fake `fetch` waiting on a `threading.Event`) delays
  neither `status()` nor any card write; a dictionary lookup followed by the LLM update before the
  recording is ready gives one synthesis and notes carrying the LLM translation; a failed provisioning is retried by the next job of that language in the same process and its recording is
  added; Qwen setup failing once and then working gives the second English word Qwen; with shared runtime
  and voices and no `.speech/tmp`, a German word is synthesized and its recording added; a pass running
  between a synthesis and its hand-off does not record the word twice; a synthesis failure leaves the cards without audio and a later success in the same process adds
  the recording; a shared voice removed while lexiflux runs is provisioned into lexiflux's own folder by
  the next job; English and German "Hand" in one
  account each play their own recording after a translation update; after "Take AnkiWeb's copy" a
  never-reached row's re-added notes carry the tag;
  the crash-recovery search finds a word's notes with audio on (tags stripped); database reset, the word
  looked up again → the taken-over notes keep their tag and no synthesis runs, also for a phrase whose file
  name Anki shortened; a phrase of about 250 characters looked up → its cards carry a recording whose name is
  at most 120 bytes and ends with the hash, also for a long Cyrillic phrase; against a local `anki.syncserver` started by the test (the
  `anki` package ships it; no network; its environment `SYNC_BASE=<tmp_path>/srv` (else it writes `~/.syncserver`), `SYNC_HOST=127.0.0.1`
  (else it listens on all interfaces), `SYNC_PORT=<free port>` (pytest-xdist may run in parallel),
  `SYNC_USER1=user:pw`, the test waiting until it listens; the stored key and
  endpoint seeded through the persistence interface from `sync_login(user, pw, "http://127.0.0.1:<port>/")`): a recording whose media upload a close cut off is uploaded by the
  sync after the next `open()`, and after "Take AnkiWeb's copy" a never-reached row's recording reaches the
  server without being recorded again; a word's three notes share
  one recording file; against that syncserver, released right after a lookup with a recording → the
  server has the `.wav`; with lexiflux on
  Python 3.12 the runtimes are built from the private 3.13 (faked in tests); with `LEXIFLUX_SPEECH_DATA` at a
  folder holding installed runtimes, nothing is built or installed. Tests never download:
  phrase-gym's fakes (`PiperSpeech(fake=True)`) and an autouse guard on the points looked up at call
  time (`voice_download.HTTPS_ONLY.open` raises; `qwen_runtime._run`, `piper_runtime.run_bounded`, `piper_speech.run_bounded`, `qwen_speech.run_bounded` and the private-Python `uv`
  steps refuse any program outside the test's own `tmp_path`, so phrase-gym's `test_speech.py` fake Piper
  programs, the shared-runtime German synthesis test and the TMPDIR venv-step test still run), because phrase-gym captures `download`, `install_runtime` and `run_step` as default
  arguments when defined, so patching `voice_download.download` stops nothing. Tests: two lookups at once synthesize
  one at a time; an English job then a German job both keep their voice entries in lexiflux's voice file; after an English
  word used the shared Qwen model, the shared folder removed → the next English word provisions into
  `.speech` (faked fetch) and the shared folder is not recreated; a disconnect while a recording job runs
  → no collection open afterwards, and after a reconnect the word gets its recording; a recording arriving
  while the note type is misconfigured → once it is fixed, the pass adds the tag; last sync more than 5
  minutes ago → lookup → the add's sync runs before the recording is handed over → the hand-off schedules a
  sync → after the next tick the fake backend has the tag and the `.wav`; a hand-off whose persistence raises
  `OperationalError` → the next queued word still gets its recording, and the failed word is recorded after
  the next pass
- [ ] Tests: with `LEXIFLUX_SPEECH_CACHE` pointing at a folder holding a verified model and voices, nothing is
  downloaded; a shared folder whose file fails verification is left untouched and the file is provisioned into
  lexiflux's own folder; with the shared folders made read-only (`chmod -R a-w` on a temp copy) everything
  works and nothing in them changes; blank variables mean no shared folder; a voice file pointing at a removed shared runtime and
  voice → the next provisioning installs into `.speech` and synthesis works. A test of the private-Python
  step checks the install carries `--no-bin --no-registry --no-cache`, the find carries `--managed-python
  --system --no-cache`, both with `UV_PYTHON_INSTALL_DIR` and `TMPDIR` inside `.speech`, and `TMPDIR` set on the venv step, its folder existing then and a temp file of that step landing inside it; with `VIRTUAL_ENV` set the find still
  carries those flags. These tests use a fake `uv` inside `tmp_path` that records its arguments and
  environment (the guard refuses the real one); uv's real behaviour with `VIRTUAL_ENV` set was checked
  by hand on uv 0.11.7
- [ ] The ported `PiperSpeech.synthesize` environment (PATH, LANG) also gets `ORT_DISABLE_TELEMETRY=1`:
  onnxruntime 1.31.0 otherwise persists a telemetry device id under the home folder
  (`~/Library/Application Support/Microsoft/DeveloperTools/.onnxruntime/` on macOS, `/root/...` in Docker)
  even with HOME unset, and prints a warning on stderr where it cannot, which `piper_speech.py:118` counts
  as failure (checked with phrase-gym's runtime). Tests: the synthesis environment carries the variable;
  on an Intel Mac platform (faked) an English lookup never calls the router. An autouse fixture in `tests/conftest.py`
  for every test (from this stage on), like the Anki one: lexiflux's speech folder (a module constant, like
  `ANKI_HOME`) at `tmp_path`; `piper_runtime.ESPEAK_PATH_LIMIT` raised to 4096 as phrase-gym's
  `roomy_espeak_limit` does (a macOS pytest `tmp_path` makes the espeak path about 200 bytes, over the 159
  limit; only the ported limit test sets 159 back); `speech_python()` faked to an interpreter path inside
  `tmp_path` (only the private-Python step tests use the real one, with the guarded `uv`); both shared-folder variables cleared and their `.env` lookup returning nothing;
  phrase-gym's fake router installed by default; the autouse fixtures create nothing in `tmp_path` (the
  faked interpreter path need not exist: ported `test_piper_runtime.py:63,109,129,137` assert its exact contents); after the test, the worker drained with a timeout that
  fails the test and its queued and running keys cleared. `real_tts` tests opt out; the test blocking a job on a `threading.Event` sets it in a `finally`
- [ ] `invoke runssl` and `invoke runcloud` (`tasks.py:179-194`) pass `--reloader-type stat` to `runserver_plus`:
  its default picks werkzeug's watchdog reloader when `watchdog` is installed (it is, via mkdocs), which
  watches every `sys.path` folder recursively, the repo root included, so building a runtime under
  `.speech/` would restart the server mid-build, again and again (checked; an exclude pattern does not stop
  it, the stat reloader does). `invoke run` and Docker use Django's StatReloader, which watches only
  imported modules. Test: the `runssl` and `runcloud` task bodies run with invoke's `MockContext`, and each
  command contains `--reloader-type stat`
- [ ] Opt-in real smoke (`-m real_tts`, `LEXIFLUX_REAL_TTS=1`, registered in `pytest.ini`): Piper speaks an
  English and a German word; on an Apple silicon Mac, Qwen speaks an English word. On the owner's Mac it runs
  with `LEXIFLUX_SPEECH_CACHE` / `LEXIFLUX_SPEECH_DATA` at phrase-gym's folders, so phrase-gym's installed
  runtimes and 3.1 GB model are used and nothing is downloaded. The Piper part records the presence and
  modification times of the real home's `Microsoft/DeveloperTools/.onnxruntime` folder before and requires
  them unchanged after (Piper gets its own environment without HOME, so an empty temp HOME proves nothing)

Done when (with words never exported earlier): on the owner's Mac, with the two variables pointing at phrase-gym's folders and nothing
downloaded, a looked-up English word's card plays Aiden on the phone and a German word's card plays Piper;
in Docker, a German word's card plays Piper.

## Stage 6 — Words exported earlier

- [ ] Take-over on the first write of a word (pending, no note ids), per the Decisions row "Words already exported"
- [ ] Tests: two files from `export_words_to_anki_file` (two note types, the second with a `+` suffix,
  different deck names) and one AnkiConnect-shaped set imported into a temp collection; words from each
  looked up → no new notes, fields updated; a word whose translation changed since the export → still
  taken over; only the word-first note exported → taken over, the other two added; the same spelling in
  two languages → each language takes its own deck's notes, never the other's; only the other language has
  exported notes of that spelling → nothing taken, three new notes; German and English exported into one
  deck, English "Hand" looked up while German history has "Hand" → three new notes, the German ones
  untouched; a word in NFD form takes over its exported notes; phrases containing `"`, `\` and `re:` take
  over theirs; a cognate exported, its translation changed, looked up again → no new notes; a deck name
  containing `"`, `_` and `*` → searches neither fail nor widen; German "fast" exported, its deck renamed,
  English "fast" looked up → three new notes, the German ones untouched; the same with the German notes moved
  into a subdeck of their export deck; a word exported into two decks of its language → taken over; a filtered (Custom Study) deck holding cards
  of the other language's "Hand" notes, plus a Basic and a Cloze note in the export deck → no take-over of
  those notes and no failure

Done when: a word exported earlier and looked up again shows no duplicate in Anki.

## Stage 7 — Export page, spec, docs, close

- [ ] Words Export page: the notice for the selected language or group, naming the languages
- [ ] `specs/anki.md` with the Decisions (decisions only) and the risks, linked from
  `specs/inline-translation.md` Vocabulary history; `CLAUDE.md` architecture line
- [ ] `docs/src/{en,ru}`: connecting AnkiWeb in the UI or with `LEXIFLUX_ANKIWEB_USER` /
  `LEXIFLUX_ANKIWEB_PASSWORD` (single-user only; Docker via `--env-file .env`); what is added; deleted cards
  stay deleted; "AnkiWeb needs a one-way sync"; pronunciation (Qwen Aiden for English on an Apple silicon
  Mac, a one-time 3.1 GB download that needs about 4 MB/s (phrase-gym gives each file 10 minutes; slower links
  keep Piper for English and every English word retries the download), or none with `LEXIFLUX_SPEECH_CACHE` / `LEXIFLUX_SPEECH_DATA` pointing at
  phrase-gym's folders; Piper elsewhere and for German; no audio when lexiflux runs directly on an Intel Mac or macOS before 14 (in Docker, Piper works), which phrase-gym's pinned speech
  packages do not cover; other languages without audio; Docker uses Piper and downloads
  its voices once into the container; lexiflux never writes into phrase-gym's folders); `LEXIFLUX_ANKIWEB_PASSWORD` in
  `.env` unquoted and without ` #` (`docker run --env-file` passes values literally); the export page stays. Docker backup: add the AnkiWeb login
  to the existing sentence about keys in the backup (docker.md:77-78)
- [ ] `deploy/koyeb/KOYEB_DEPLOYMENT.md`: `.anki/` is lost on redeploy and rebuilt from AnkiWeb, outbound
  HTTPS to `*.ankiweb.net`, the environment login and the server's AI keys are ignored in multi-user mode
- [ ] Register `real_anki` in `pytest.ini` `markers` next to `real_llm` and `real_net`
- [ ] Opt-in real smoke (`-m real_anki`, `LEXIFLUX_REAL_ANKI=1`, skipped otherwise; opts out of the autouse
  fixture's backend refusal, credential clearing and Anki `.env` hook only, reads the real `.env` login (nothing redirects it), keeps `ANKI_HOME` at a temp dir per store (the
  dev server may hold the real `.anki/<account>` collection: "Anki already open"), and uses `single_user`, reading the pair from `.env`): connect, add one word into a
  throwaway deck (the word a unique nonce, `lexiflux-smoke-<uuid4 hex>`, so no exported note is taken over, in a language
  without a pinned voice such as French, so no recording reaches the owner's AnkiWeb media),
  sync, bootstrap a second store from AnkiWeb and find the notes; before deleting, assert every note id to
  delete was created after the test started and sits in the throwaway deck; delete only those, remove the
  throwaway deck, sync. Second
  case on an empty AnkiWeb account (a second pair, `LEXIFLUX_REAL_ANKI_EMPTY_USER` / `LEXIFLUX_REAL_ANKI_EMPTY_PASSWORD` from the
  environment, then `.env`, skipped when absent, and skipped with "the second AnkiWeb
  account is no longer empty; give a brand-new account" when its first sync does not answer "no changes":
  deleting the notes never makes an account empty again, checked on `anki.syncserver`; the docs call that
  pair single-use): first sync no changes, the sync
  after the first word uploads, a second store downloads the notes
- [ ] Push to main, wait for CI, close #119

## Risks

- **AnkiWeb terms of service** allow only the official clients; echo-words accepted the risk for one user.
  A public multi-user server holding strangers' AnkiWeb keys from one IP is a bigger exposure (each key is
  full access to that person's collection). Fallback: Anki's self-hosted sync server as the endpoint
- **A deleted `.anki` folder**: notes are re-written from the rows, but recordings of words AnkiWeb never
  had are gone; the re-written notes carry the tag of a file that no longer exists and stay silent (lexiflux
  does not track which recordings reached AnkiWeb; only deleting `.anki` by hand causes this locally)
- **Ephemeral Koyeb disk**: each fresh instance bootstraps every connected account's collection again; large
  collections cost time and memory then, and every bootstrap downloads all of the account's media, other
  decks' images and audio included (checked on `anki.syncserver`). Koyeb has no active deploy; not measured
- **A one-way sync forced from another device** (the reader picks "upload" on the phone): AnkiWeb loses the
  notes lexiflux wrote since the phone last synced; lexiflux shows "AnkiWeb needs a one-way sync", and
  "Take AnkiWeb's copy" re-adds only notes of rows that never reached AnkiWeb; notes that had reached it and
  were dropped by the phone's upload count as deleted
- **A phone with never-synced cards when lexiflux uploads into an empty account** meets a one-way sync
  choice: "download" drops the phone's unsynced cards, "upload" drops lexiflux's notes. Mitigated by the
  "sync every device first" line on the Anki page and in the docs
- **Speech downloads**: Qwen needs 3.1 GB once per machine (Mac only, none when phrase-gym's folders are
  shared); phrase-gym's 600 s per-file deadline (`voice_download.py:15`) means below about 4 MB/s the 2.4 GB
  model file never finishes, English stays on Piper and each English word retries the download (phrase-gym's
  behaviour, ported as is, documented); a fresh Docker container installs a private Python 3.13 (about 50 MB) and Piper's runtime once,
  and words looked up meanwhile get cards without audio, recorded later
- **pylib upgrades**: pinned; echo-words found the used API unchanged from 23.12 to 26.08
- **Accidental lookups become cards**: as with today's export; deleted cards stay deleted
- **Multi-user users lose the operator's keys, free pool included**: intended

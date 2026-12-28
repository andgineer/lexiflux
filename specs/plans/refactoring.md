# Lexiflux refactoring plan

Use one stage per implementation session. Start at 01 and proceed in order. The
[review and rationale](../refactoring-rationale.md) uses the same stage numbers.
The baseline is `3ce5147aa`. Always work from current main.

## Instructions for every stage

1. Read AGENTS.md, the assigned stage, its rationale and the linked feature spec.
   Fetch origin, inspect status and fast-forward main if needed. Preserve unrelated
   work. Check the previous stage's final commit and successful checks before starting.
2. For a fix, reproduce it in a failing regression test first. For a move, capture
   current behavior in passing tests first. Keep the application usable at every
   stage boundary. Update callers, fixtures and mocks in the same stage. Keep public
   imports, routes, payloads and stored data compatible unless the stage says otherwise.
3. Run the named tests and relevant neighboring suites. Python names below refer
   to `tests/test_<name>.py`, frontend names to `webapp/tests/<name>.test.ts`.
   Use the activated environment and the repository commands below. Inspect any
   automatic formatting changes. For UI work verify narrow and wide layouts.
4. Review the diff and stage only this stage's files. Commit as
   `Refactor NN - <specific change>`. Fetch again. If main advanced, integrate
   safely and repeat affected checks. Push this stage alone with
   `git push origin HEAD:main`. Never force-push.
5. Record the pushed SHA. Wait for **CI**, **Node.js CI**, **static source code
   checks** and **docs** on that exact main push. Use GitHub Actions or the
   commands below. Check all four conclusions. Missing, queued, skipped, cancelled
   or failed runs do not establish success. A downstream release job or manual
   deployment is outside this gate.
6. On failure, inspect the logs, fix this stage and push a follow-up. Restart the
   gate for the new SHA. If blocked, report the failing check and stop. After green
   CI report stage, SHA, tests, run links and the next stage number. **Stop there.**
   The next session receives that handoff. No separate progress-only push.

```sh
# Local checks. Run the full affected stack before pushing.
inv pre
python -m pytest tests -q
npm --prefix webapp test
npm --prefix webapp run build

# After pushing. Repeat the listing until all expected workflows have appeared.
sha=$(git rev-parse HEAD)
gh run list --branch main --event push --commit "$sha" --json databaseId,workflowName,headSha,status,conclusion,url
# For each pending run, substitute the numeric ID from the listing.
gh run watch RUN_ID --exit-status
gh run view RUN_ID --log-failed
```

Use `python manage.py makemigrations --check --dry-run` for model changes. Test
new migrations on a fresh test database and an upgrade fixture. Keep remote
services faked in regression tests. Never change CI, release versions or test
expectations just to get a green run.

## 01. Keep Calibre uploads private

In `lexiflux/views/calibre_views.py`, retain the authenticated token's user through
both upload paths. Set owner and private visibility explicitly before final save,
as in `import_views._created`. Keep the status response and intentional public CLI
imports unchanged. Test real tokens with normal and blank emails through multipart
and JSON. Reload the book and verify ownership and denial to another user.
Run `view_calibre`, `view_import` and `calibre_plugin`.

## 02. Resolve authors consistently

Extract the library editor's deterministic first matching name or create behavior.
Use it in `views/library_views.py`, `ebook/book_loader_base.py`, Calibre metadata
and `language/book_chat/look_inside.py`. Preserve spelling and the first-author
rule. Keep existing duplicate rows and their book associations. Test duplicate
names in detected and supplied metadata, and creation for an unknown name.
Run `view_library`, `book_base_import`, `view_calibre` and `book_chat_other_books`.

## 03. Collapse the two Calibre import implementations

Keep separate request decoding and response envelopes. Share one loader lookup
with `views/import_views.py` and one Calibre path for create, metadata and save.
Use scoped temporary resources for bytes and memory uploads. Leave Django-owned
files to Django. Roll back Calibre database writes on failure. Preserve the web
import job and CLI contracts. In `view_calibre` compare both transports for TXT,
HTML and EPUB. Inject loader and post-create failures and assert cleanup of files,
books, pages and images. Run `view_import` and `calibre_plugin` too.

## 04. Make image references unambiguous

In `ebook/book_loader_url.py` allocate a stable, unique name per distinct resolved
source within a book, after sanitization. Reuse names for repeated sources. Use
the same mapping for placeholders, saved images and final URLs. In
`views/reader_views.py` prefer exact paths and allow basename fallback only for
a unique match. Handle ambiguous legacy rows without an exception or guessing.
Keep text readable and retain access checks. Avoid loading blobs for name lookup.
Test same basenames, query variants, repeated sources, legacy duplicates, nested
EPUB paths, page rendering, offline chunks and direct image serving. Run
`book_url_import_images`, `view_reader`, `view_page` and `app`.

## 05. Open saved books independently of downloads

Read [offline reading](../offline.md). In `webapp/src/stores/library.ts` expose
list readiness independently of refresh and download completion. Update
`views/ReaderView.vue` to proceed when the requested cached entry is available.
On a cache miss await an authoritative list before redirecting. Preserve identity
checks, revocation, offline retries and resume ordering. Add a `stores` test
that blocks another kept book's text request until the cached page opens. Cover
a slow list, unknown code, offline restart and changed user. Run `books`,
`stores`, `firstLoad` and `reader/reading`.

## 06. Serialize Anki credential replacement

Read [Anki](../anki.md). In `lexiflux/anki/accounts.py`, `registry.py` and
`store.py`, coordinate same-account replacement with opening and active sync.
Complete login before replacing credentials. Serialize persisted and in-memory
key replacement with the account's existing synchronization boundary. Prevent
a stale success or rejection from saving or deleting a newer key. Preserve
failed-login recovery, account switching and environment credentials.
Use the fake backend in `anki_accounts` to return two keys. Test idle and paused
in-flight sync, old-key rejection and the next sync after reopening. Run
`anki_store` and `instant_anki`. Never log credentials.

## 07. Freeze the rows for a new export

Read [Anki export rules](../anki.md). In `views/words_export.py` materialize the
selected rows and required related data once at the cutoff. Derive count and
output from the same collection. Adapt CSV, APKG and AnkiConnect input types
together. Keep network and file generation outside database locks. Preserve
group cutoffs and skipped counts. In `words_export` change an existing term
and add another after selection. Verify original values and count, and that
later lookups remain eligible. Run `anki` too. Stage 08 handles replay.

## 08. Replay completed exports without rebuilding them

Keep a short-lived durable copy of each completed CSV or APKG with owner, export
ID, original bytes, filename, type and expiry. Use an additive Django migration
with a unique owner/ID pair. Save one artifact and the group's history records
atomically. In `views/words_export.py` check completed IDs before revalidating
mutable selection or starting work. Replay the original result after process
restart. Preserve AnkiConnect's recorded result without resending notes.

Delete the artifact on acknowledgement. Enforce the original 15-minute limit
even across restarts and repeated requests. Arrange expiry cleanup, including
recovery after a stopped process. Keep export history. For an unavailable
completed file return a terminal, clear expiry response and ensure
`webapp/src/settings/wordsExport.ts` stops retrying it. Preserve supersession.
Test byte identity for both formats after another lookup and a job registry
reset, owner isolation, grouped exports, acknowledgement, expiry, legacy
history and no replay loop. Run `words_export` and frontend `settings`.

## 09. Validate lexical selections once

In `views/lexical_views.py` extract a shared resolver for readable book, page,
word IDs and context. Reuse it for inline lookup, pronunciation, article stream
and follow-up where applicable. Preserve each endpoint's response format,
permissions and version headers. Return a controlled client error for omitted,
empty, malformed or out-of-bounds selections before starting work. Test first
and last valid words and denied access. Run `view_translate`, `view_pronounce`,
`term_context` and `follow_up`.

## 10. Make history updates concurrency-safe

Read [inline translation](../inline-translation.md). Move history mutation and
enrichment out of `lexical_views.py`. Use atomic increments and conditional
updates or equivalent serialization supported by SQLite and PostgreSQL.
Preserve the winning translation, language, book and passage together. Keep
the late-answer guard. Trigger Anki and background work only for committed
data. Test overlapping lookups with controlled interleaving, a delayed LLM
answer and a rollback. Run `vocabulary_history`, `view_translate` and `instant_anki`.

## 11. Refresh only the changed book

Pass the changed book code from `webapp/src/stores/session.ts` to the library.
Update that book's metadata or own place through a keyed read in `books/books.ts`
or `places/place.ts`. Preserve other consumers of the change signal. Coalesce
bursts without dropping distinct codes or letting late reads win. Keep full
reconciliation at startup and recovery. With 100 saved places, assert one move
and one download notification each cause bounded reads independent of library
size. Check deletion, sorting, acknowledgement and quota eviction. Run
`stores`, `books`, `place` and `place.model`.

## 12. Share card formatting

Extract pure context parsing and three-card formatting in `lexiflux/anki/`.
Use the formatter in `instant.py` and `anki_common.py`. Reuse only context
parsing for `csv_file.py`. Preserve card order, markup, blanks, tags and
CSV columns. Adopt the instant fallback for incomplete legacy context.
Test parity of valid cards and safe fallback for each format. Run `anki`,
`instant_anki` and `words_export`.

## 13. Isolate the Anki backend

Move the sync protocol and pylib adapter from `anki/store.py` to a backend
module. Keep fakes injectable and existing imports usable. Leave sync scheduling,
locking, cancellation, login policy and collection lifetime in the store.
Run `anki_accounts` and `anki_store`, including full transfer and retry cases.

## 14. Extract Anki note policies

Move matching, classification and takeover selection into a focused module.
Separate note-field and media helpers from the store's coordination methods.
Keep all collection mutations under the existing lock. Preserve note IDs,
deck placement, scheduling, audio reuse and matches for non-Lexiflux notes.
Run `anki_takeover`, `anki_store`, `instant_anki` and the stage 06 regression.

## 15. Separate chat requests from presentation

Read [book chat](../book-chat.md). In `webapp/src/reader/bookChat.ts` extract
stream handling, status requests and look-inside polling from DOM rendering.
Expose conversation state and actions to the current UI. Retain spoiler limits,
request snapshots, cancellation and retry semantics. Test stop, unmount, stale
responses and switching books in `reader/bookChat`. Keep this stage visually
unchanged.

## 16. Give Vue ownership of chat turns

Render keyed turns, passages and offers in `reader/ChatPane.vue` and small child
components. Remove the corresponding HTML assembly, selector lookups and manual
listener rebinding from `bookChat.ts`. Preserve escaping, links, scroll behavior
and keyboard controls. In `reader/bookChat` verify progress preserves focus in
an older turn, each action fires once, and unmount stops updates. Run the Python
`book_chat` suite and check desktop and phone layouts.

## 17. Simplify the reader screen

Extract shared article-tab controls from `views/ReaderView.vue`, keeping responsive
layout decisions in the parent. Move book opening and disposal into a focused
composable. Keep one owner for each watcher and listener. Preserve deep links,
page jumps, menu focus, article state and place capture. Move styles with their
components. Run frontend `reader/`, `stores`, `firstLoad` and Python `app`.
Exercise direct reload, back/forward and narrow/wide transitions.

## 18. Separate place storage and sending

Read [reading point](../reading-point.md). In `webapp/src/places/place.ts` keep
the public Places API and one owner of sequence allocation and merge decisions.
Extract local copy and IndexedDB operations, then request/response handling.
Keep acknowledgement checks and the specified retry schedule unchanged.
Run `place`, `place.model`, `offlineWorker`, `stores` and Python `places`.
Exercise reload with unsent moves, storage failure, cross-device recovery and
the existing Chromium and WebKit reading tests.

## 19. Separate Wiktionary retrieval and display

In `lexiflux/language/wiktionary.py` move HTTP and cache operations together
and HTML rendering separately. Keep lookup, spelling and ranking independent
of presentation. Preserve public imports, cache format, request limits, escaping
and Serbian transliteration. Run `wiktionary` and `view_translate` with local
fixtures. Assert cache hits, misses, failure recovery and output parity.

## 20. Separate book chat search algorithms

In `language/book_chat/tools.py` move literal matching and semantic retrieval
into separate modules. Keep the tool registry, schemas and dispatch stable.
Share existing result types. Test identical hit order, passage IDs, spoiler
boundaries, unavailable indexes and other-book limits. Run `book_chat`,
`book_chat_meaning` and `book_chat_other_books`.

## 21. Split Django model declarations by domain

Turn `lexiflux/models.py` into a `lexiflux/models/` package. Group books and
pages, user and language settings, places, translation history and exports,
Anki and caches. Re-export existing names from `__init__.py`. Use lazy Django
relations where needed. Keep model names, app labels, tables, historical import
paths and migration state unchanged. No schema migration in this stage.
Verify Django checks, clean migration replay, zero migration drift and the full
Python suite. Rerun both frontend commands and confirm the stage 01–20
regressions remain green. Report any remaining large modules by responsibility.

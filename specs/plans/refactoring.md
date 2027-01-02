# Lexiflux refactoring plan

Goal: simpler code, one place for each rule, focused modules, and fixes for bugs a reader can
meet. Reasons, and what is deliberately left out, are in the
[rationale](../refactoring-rationale.md). Checked against `5fba37c95`; follow names, not line
numbers.

## Rules for every step

1. One step per session, in order. Work on `main` in this folder. Leave unrelated uncommitted
   changes alone and stage only this step's files.
2. A bug fix starts with a failing test. A move starts with its existing tests passing and
   changes no behavior: routes, payloads, stored data and the look of the screens stay the same.
3. Update callers, tests and mock paths to the new module. Do not leave re-exports behind, except
   in `lexiflux/models/__init__.py`.
4. Delete more than you add. No new base classes, registries, settings or tables. If a step seems
   to need one, stop and report.
5. Before the commit, run `npm --prefix webapp test`, `npm --prefix webapp run build` and, each
   after `source ./activate.sh &&`:
   - `invoke pre`
   - `python -m pytest tests`
   - `python -m pytest -m playwright tests` for steps 1, 5 and 6, after the build
6. Commit, push `main`, and wait until the CI, Node.js CI, static and docs workflows pass for that
   commit. Fix a failure before the next step.

## 1. Fix three bugs

**Pictures with similar names break a page.** `lookup_image_in_database` in
`views/reader_views.py` falls back to `filename__endswith=<basename>`, so `1.jpg` also matches
`11.jpg` and raises `MultipleObjectsReturned`.

- Look for the exact path, then a stored name equal to the basename, then one ending in
  `/<basename>`. Use the last only when it is the single match; otherwise leave the source alone.
  Select names only, never the image data.
- `serve_book_image` must not raise when a name is stored twice: serve the first row.
- In `ebook/book_loader_url.py`, give each distinct absolute URL its own file name within the book,
  by adding a number to a name already taken. The same URL used twice keeps one name and one row.
- Tests: `1.jpg` with `11.jpg`; `/a/logo.png` with `/b/logo.png`; the same picture twice; nested
  EPUB paths. Suites: `test_book_url_import_images`, `test_view_reader`, `test_view_page`,
  `test_app`.

**A saved book waits for the network.** `findBook` in `ReaderView.vue` awaits `library.open()`,
which also awaits the server's list and every pending download.

- In `stores/library.ts`, separate "what the device has" from the refresh. Open the book as soon as
  the device has it and refresh in the background.
- When the device does not have it, await only the server's list, never the downloads. Keep waiting
  while the list cannot be had, as now.
- If the list arrives later without the open book, go to the library, as now.
- Tests in `stores.test.ts` and the reader's Playwright tests: a saved book opens while the list
  request hangs, and while another book's download hangs; an unknown code still ends in the library;
  a revoked book still leaves the reader.

**Logging in to Anki again keeps the old key.** `accounts.connect` closes the open collection only
when the account changes. For the same account the open store keeps the old key and writes it back
after its next sync.

- Close the store for the same account too, and save the new key while the registry still holds that
  account's lock, so a status request cannot reopen the store with the old key in between. An
  optional callable run by `registry.release_store` after the close is enough.
- An error from the last sync with the old key is not reported for the same account.
- Tests in `test_anki_accounts`: the fake returns a second key; after the next sync the second key
  is stored; the same with a status request during the login. Also run `test_anki_store` and
  `test_instant_anki`.

## 2. One Calibre upload path

In `views/calibre_views.py` the multipart and JSON requests differ only in how they carry the bytes.

- Each handler decodes its request to a file name, content and metadata, then calls one import
  function. Response formats stay as they are.
- Use one table of loaders by extension, shared with `views/import_views.py`.
- Use a temporary folder that is always removed.
- Authenticate to a user, not an email. Set the owner and `public = False` as
  `import_views._created` does, and share its removal of a book whose import failed. This removes
  the ownerless book without separate code. Command-line imports keep their behavior.
- Keep `_finish_import` and its discovery indexing.
- Tests: both transports for TXT, HTML and EPUB; a failure after the book was created leaves no
  book and no file; a token of a user with a blank email gives a private, owned book. Suites:
  `test_view_calibre`, `test_view_import`, `test_calibre_plugin`.

## 3. Split `views/lexical_views.py`

- One function resolves book, page, word IDs and term context for the popup, pronunciation,
  articles and follow-ups. Missing, malformed or unknown word IDs give a 400. Each endpoint keeps
  its own response format and version header, and pronunciation does no translation work.
- Move remembering a lookup, its context and the later AI translation to
  `lexiflux/language/history.py`.
- Move the article dispatch (site, dictionary, AI) to `lexiflux/language/articles.py`.
- Move `ndjson_response` to `views/json_api.py`; the two chat views import it from there.
- The views keep only HTTP. Suites: `test_view_translate`, `test_view_pronounce`,
  `test_term_context`, `test_follow_up`, `test_vocabulary_history`, `test_instant_anki`,
  `test_book_chat`, `test_library_search`.

## 4. Split the Anki store and share the card text

Use the layout that echo-words already has, so code can still be ported between them.

- `anki/sync.py`: the `SyncBackend` protocol, `PylibSyncBackend`, request logging.
- `anki/notes.py`: note type, fields, sound tags, media, finding and classifying notes. Most of
  these are already plain functions at the end of `store.py`.
- `anki/store.py`: the collection, its lock, sync schedule, login and the order of writes. Nothing
  outside it changes a collection except functions it calls under its lock.
- Shared types and errors go to the lowest module that needs them, without import cycles.
- One function parses a remembered context, and one builds the three cards. `instant.py` and
  `anki_common.py` use both; `csv_file.py` uses the parser. All take instant Anki's fallback for a
  context without marks. Card text and CSV columns do not change.
- Suites: `test_anki`, `test_anki_store`, `test_anki_accounts`, `test_anki_takeover`,
  `test_instant_anki`, `test_words_export`, `test_speech_cards`.

## 5. Make the book chat a Vue component

`reader/bookChat.ts` builds HTML, finds elements by selector and rebinds listeners on every change.

- A composable holds turns, flags, requests, stop, retry, meaning-search status and Look inside. It
  knows nothing about the DOM.
- `ChatPane.vue` and a turn component render that state with keys. Delete the HTML assembly, the
  selector lookups and the listener rebinding.
- The server requests for meaning search and Look inside go to their own small module.
- Keep the class names that the Playwright tests use. Keep escaping, the hidden Wikipedia address
  when spoilers are off, and every rule in `specs/book-chat.md`.
- Port the tests of `reader/bookChat.test.ts` to the composable and the component. Add: progress in
  one turn does not take the focus from an earlier one; closing stops all polling.
- Do not merge it with `LibraryChat.vue`: their requests, results and rules differ.

## 6. Split the reader screen

- Components for the top bar, the bottom bar and the article panel, each with its own styles.
- One article-tab list for the three places that repeat it, with the differences as props.
- A composable for finding, opening and closing the book. Every watcher and listener has one owner
  that removes it.
- `ReaderView.vue` keeps the layout and connects the parts. Reading places do not change.
- Check by hand: reload in a book, Back and Forward, a link with a page number, turning a phone,
  narrow and wide windows.

## 7. Move the remaining mixed modules

Moves only, one commit each.

- `language/wiktionary.py`: downloads and the page cache to one module, HTML to another. Lookup and
  ranking stay. Suite: `test_wiktionary`.
- `models.py` becomes a package: books, languages and preferences, places, history and exports,
  Anki, indexes and caches. `__init__.py` re-exports every public name, including
  `normalize_for_search`, which a migration imports. `makemigrations --check --dry-run` must find
  nothing.
- **After [theme search](library-theme-search.md) is done or dropped**, because it rewrites the same
  code: split `book_chat/tools.py` into exact search, meaning search, other books and the tool list;
  split `book_chat/discovery.py` into collecting books, word lookup, and ranking. Plan the exact cut
  then, from the code that is left.

When all steps are done, delete this plan and its rationale.

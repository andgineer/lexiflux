# New lexiflux app: Vue 3, offline reading, reading point never lost

Design: the canvas "Lexiflux redesign: reader, menu, library, settings"
(https://claude.ai/artifact/4vrRsmoK3b9Q8CitnZXUzE).

The app is not used until all steps are done, so nothing is built for the old design, and the old
reader may be broken between steps.

1. Reading point: server and device parts, with their tests. No screens.
2. New reader and library, offline reading, browser tests of the reading point.
3. Add and edit book, settings.
4. Remove the old code.

## Decisions

- Vue 3, Pinia, Vite and vite-plugin-pwa, set up as in `../dinary/webapp`. No Bootstrap, no icon
  font, no web fonts loaded by default, nothing from other hosts.
- The app replaces screens step by step. Until its turn, a settings page stays the Django page it is.
- Every opened book is saved to the device by itself: text first, pictures on Wi-Fi where the
  browser tells the connection type, otherwise with "Save now" or when seen.
- Offline: library, saved books, page turns, contents, links, text size, Back/Forward, and
  translations and articles already opened on that device. Not offline: new translations and
  articles, chat, search in the book, adding and editing books, settings.
- First load at most 120 KB compressed; CI fails above it.

### Measured

| | Compressed |
|---|---|
| Current reader, first load | about 325 KB, 280 KB of it shared libraries and the icon font |
| One book page | 0.6–2.5 KB |
| Page text of the four books in the dev database, before word markup | 34–664 KB |
| Pictures of those books | 32–815 KB |
| Vue 3 runtime | 34 KB |

## Step 1: reading point

Order: `webapp/` with Vite, Vitest and TypeScript; `DevicePlace`, its migration, endpoints and
`place_cases.json`; `place.ts` (storage, history, sending) with the model test. New development
dependencies: `fast-check`, `fake-indexeddb`. The rules below that concern the screen (when the
place is captured, opening a book) are connected in step 2.

### What is guaranteed

The **reading point** of a book is the place on screen after the reader's last own move (page
turn, scroll, jump, Back/Forward) on any device.

1. After a move, reopening the book on that device opens that place, whatever happened in between:
   reload, killed browser, no connection, server error, expired login, app update.
2. Once the device reaches the server, the server has that place.
3. No place replaces another device's place. The newest one opens; the others stay one tap away.
4. Only the reader's own move changes the place. Opening a book, loading, rotating, resizing,
   changing the font, a late picture and a failed page load never do.

Not covered, because nothing could cover it: places not yet sent when the phone is lost, or when
its site data is deleted. The book menu therefore says when a place is not sent yet. A move is safe
once its IndexedDB transaction commits (2–4 ms measured); power loss inside that gap loses that one
move and leaves the previous place.

### Losses the old reader has

The old reader gets no fixes; each case is a test of the new one. Reproduced on 2026-12-24 in Chromium against the live test server, 900-word pages:

| Situation | On screen | Stored |
|---|---|---|
| Scrolling with the wheel (a finger scroll takes the same path: only the page buttons report) | word 420 | word 0 |
| The send fails once, then the connection returns | word 210 | word 0, never resent |
| An older send arrives after a newer one | word 414 | 414, then back to 210 |
| Next on the last screen of the last page | word 810 | page reloads at word 0, stored 0 |
| Opening `/reader?book-page-number=3` after reading 1:500 | page 3 | 3:500, page 1 forgotten |

### Storage on the device

Measured with SIGKILL on Chromium: a `localStorage` value was gone when the browser was killed 0,
0.5 and 2 s after the write (present after 8 s); IndexedDB kept it every time, with strict and with
relaxed durability. So IndexedDB is the store. `localStorage` is only a second, synchronous copy
for a page that is closed before the transaction commits.

- Database `lexiflux-places`, separate from any other data, so clearing saved books can never touch
  it. Store `places`, key `[userId, bookCode]`, `durability: "strict"`.
- Record: `v, userId, bookCode, deviceId, moveId, knownMoves, seq, page, word, scroll, movedAt, openedAt, history,
  current, ackedSeq`. `scroll` (0–1) is used only on a page without words (`word = -1`).
- `deviceId`: random UUID, stored in both places; restored from either. If both are lost, a new
  id is made and the old place stays listed as another device's.
- A move takes `seq = max(memory, localStorage) + 1`, writes `localStorage` synchronously, then
  IndexedDB. The IndexedDB transaction reads the stored record first; if its `seq` is not lower
  (another tab), the move is renumbered above it. A lower `seq` never overwrites a higher one.
- Reading takes the copy with the higher `seq` and repairs the other. An unreadable copy counts as
  absent, never as page 1.
- IndexedDB connection handling (reopen after a disconnect, `onclose`, `onversionchange`) is ported
  from dinary's `webapp/src/stores/queue.js`.
- `navigator.storage.persist()` is asked for on the first move.
- If both writes fail, the reader shows "This browser cannot save your place" and the place is sent
  at once. Never silent.

### When the place is captured

`place.ts` owns it; the new reader's `Viewport` calls it and never talks to the server about places.

- After a page turn or jump: once the new page is displayed. A page that fails to load leaves the
  old page and the old place.
- After scrolling: at the first scroll event, then at most every 250 ms while scrolling and once when
  it stops. Also on
  `visibilitychange` to hidden, `pagehide` and `freeze`.
- Scrolling counts only after input (`wheel`, `touchmove`, `pointerdown`, `keydown`) since the last
  scroll made by code. Restoring, resizing and font changes re-align to the stored word and write
  nothing.
- The word is the first one starting on screen; if none starts on screen (a tall picture), the last
  word above it.
- Page loads are numbered; an answer that is not for the latest request is dropped.
- Next on the last screen of the last page does nothing.
- A stored page or word that no longer exists opens the nearest earlier one and writes nothing.

### Jumps

Back/Forward history moves into the record, so it works offline. A jump first stores the exact
place being left as the current history entry, drops entries after it, then appends the target.
Back and Forward store the exact place being left in the same way. At most 100 entries, dropping
the oldest. Book chat's `saveExactPlace` becomes this rule.

### Sending

- Unsent means `seq > ackedSeq`. One request at a time per book; if the place moved meanwhile, the
  newest is sent next. Intermediate places need no sending.
- Triggers: every stored move, `online`, becoming visible, app start (every unsent book, not only the
  open one), and retries after 2, 4, 8, 16, then every 30 s while anything is unsent. Timeout 10 s.
  `navigator.onLine` never prevents an attempt. `pagehide` sends with `keepalive`.
- `ackedSeq` changes only on a JSON answer that names the same user, book and device and an
  accepted `seq`. A login page, a captive portal page, 401, 403, 404, 409, 5xx, a timeout and a
  connection error all leave the place unsent. No answer ever deletes a place.
- Every move has a random id. The record keeps the ids the server may hold: the acknowledged one,
  always, and this copy's latest others, sent or not (at most 100). A move renumbered between tabs gets a
  new id and knows both tabs' moves. When the server's row for this device holds a move that is not among
  them, this copy of the device is an old one (a restored phone backup, or a kill that lost the newest
  record): for this book it continues under a new device id, with its unsent move still unsent. The
  server's place stays as another device's, and the ordinary rules open, offer and list it. Nothing is
  compared by time or renumbered for this, and sending never waits for it.
- An answer or a read reporting a lower stored `seq` than `ackedSeq` (the server's database was
  recreated or restored) makes the place unsent again.

### Server

- New model `DevicePlace`: user, book, device, device name, move id, seq, page, word, scroll, history,
  current, read_at; unique on (user, book, device).
- `PUT /api/places/<book-code>/<device>`; body: `user, seq, move, known_moves, age_ms, opened_age_ms, page, word,
  scroll, history, current, device_name`. In one transaction with the row locked: a higher `seq`
  replaces the row if the row's move is among the known ones, anything else changes nothing. The answer
  always carries the stored `seq`, move id and place, and all devices' places.
- `read_at = server now − max(age_ms, 0)`, so a wrong phone clock does not matter. It is late by the
  upload time (at most the 10 s timeout); two devices moved within that gap may be ordered wrongly, and
  both places stay listed.
- `GET /api/places/<book-code>` returns all devices' places and writes nothing.
- `ReadingLoc` stays as the reader's current place for the library: recomputed in the same
  transaction from the place with the latest `read_at`. `last_access` is the later of `read_at` and
  the last opening.
- No CSRF token: a stale one would refuse the place. The endpoint is `csrf_exempt`, requires
  `Content-Type: application/json` and the header `X-Lexiflux: 1`, which another site cannot send
  without a CORS preflight. A session is still required; without one the answer is 401 JSON, not a
  redirect. A `user` that is not the signed-in one gets 409.
- Opening `/reader` with `book-page-number` counts as a jump, so the previous place stays in Back.
- The old reader's `/location`, `/jump`, `/jump_back`, `/jump_forward`, `/get_jump_status` and
  `/link_click`, and the `ReadingLoc` fields only they use, are deleted with it in step 2.

### Opening a book

1. Take this device's place, and the server's if it answers within 1 s.
2. Open the newest. If it is another device's, show "You stopped here on the computer, …" with
   "Go to page N, last read on this phone".
3. If the server answers later with a place newer than the one that was opened, only offer it, also when
   the reader has moved since. The text never moves by itself.
4. The book menu lists every device's place (canvas: "Every device keeps its place").

### Tests

They are the acceptance criterion: 1 and 2 for step 1, 3 for step 2. Step 2 is not done until all pass
and removing each rule in the last table makes its test fail.

#### 1. Model test (`webapp/tests/place.model.test.ts`, Vitest, fast-check and fake-indexeddb)

Random sequences of: move, scroll by code, jump, Back, Forward, close tab, kill with only IndexedDB
or only `localStorage` surviving, open in a second tab, go offline or online, send failing before or
after the server commits, answers delayed, duplicated or reordered, login page as the answer, 401,
409, 500, second device moves, clock set back or forward, server database recreated, other user signs in.

Checked after every step: reopening gives the last move of this device. Checked after the network
heals: the server has every device's last move, and the current place is the newest by true time
(clock changes between a move and its sending excepted: then it is still listed).

500 sequences in the normal run; `LEXIFLUX_PLACE_SOAK=1` runs 20,000 before a release. A failing seed is
added to the file as a fixed case.

The fake server runs the same transition table as the real one: `tests/resources/place_cases.json`
(stored row, request, expected row and answer) is run against both.

#### 2. Server (`tests/test_places.py`)

The shared cases; two simultaneous writes for one device and for two devices; GET and opening the reader
change nothing; 401 as JSON; 409; missing header; other reader's book; `ReadingLoc` recomputed.

#### 3. Real browser, real server, new reader (`tests/e2e_playwright/test_playwright_reading_point.py`)

Chromium and WebKit (the iPhone's engine) unless noted. Each ends by reopening the book and comparing the
top word, and by comparing the server's row.

- The five losses above; touch scrolling with momentum too.
- Reload, tab close and navigation away immediately after a move.
- SIGKILL of the browser 0, 100 and 2000 ms after the place is stored, offline (Chromium).
- Offline, read, close, reopen offline, then online: sent without any tap.
- Server stopped mid-request, after the commit but before the answer.
- Login expired while reading, then signing in again.
- Rotation, font size change, late picture and sidebar opening: place unchanged.
- Computer and phone (two contexts), in both orders of reading and of connecting.
- Two tabs of one book.
- Storage refused: the warning shows and the place is sent.
- The app starts and reads offline after a killed browser; an app update during offline reading keeps
  the place.

CI runs 1 in `js.yml`, 2 and 3 in `ci.yml`, which now also installs WebKit. No retries on these
tests: a flaky one is a lost place until proven otherwise.

#### Each rule has a test that fails without it

| Rule removed | Failing test |
|---|---|
| Capture on scroll | wheel and touch scroll |
| Input required for scroll capture | rotation, late picture |
| Synchronous copy | close immediately after a move |
| IndexedDB as the store | SIGKILL |
| Higher `seq` wins | reordered sends; two tabs |
| Strict check of the answer | login page as the answer |
| Retry | failed send |
| Row per device | computer and phone |
| Age instead of clock time | clock set back |
| Resend to a server that forgot | server database recreated |
| New device id for an old copy | restored phone backup |
| Renumbering | two tabs |
| Exact place stored before a jump | jump, then Back |

## Step 2: new reader and library

Built on step 1 from the start.

### Server

- `GET /api/boot`: user id, app version, reader settings, articles and translator per language.
- `GET /api/library`: all books with title, author, language, archived, place, last read, text version.
- Book pages carry no scripts: `render_page` removes `script`, `iframe`, `object`, `embed`, event handler
  attributes and `javascript:` links, because books can be shared and the app keeps data on the device.
- `GET /api/books/<code>/text`: title, contents, link targets (page and word, so links work offline),
  and per page the html from `render_page` and its `text_end_page`. `ETag` is the text version: a hash of
  the pages and the renderer version.
- These answer 401 JSON without a session; the app then opens the login page and keeps all local data.
- `/`, `/library` and `/reader` serve the built `index.html` with no user data in it. `/sw.js` is
  served from the root so that its scope is the whole site.
- `translate`, `translate/stream`, `translate/ask`, `book/ask` and `pronounce` stay as they are.

### Service worker

- Precaches the build. Answers navigation from the cache only for `/`, `/library`, `/reader`;
  everything else goes to the network. No API answer is cached here.
- A new version is used from the next start; it never reloads an open book.
- Where the browser has Background Sync (Chrome on Android), it sends unsent places after the app is
  closed, through the same sending code. iOS has none: there they are sent when the app is opened.

### Device data

- Database `lexiflux-books`: `books`, `pages` (key `[userId, book, page]`), `pictures`, `lookups`
  (key: user, book, page, word ids, article id and its settings). `lexiflux-places` stays separate.
- A book counts as saved only when all its pages are stored; an interrupted download continues.
- When space runs out, texts of the longest unopened books go first. Places never go. A place that
  IndexedDB refuses for lack of space frees a book and is written again.
- Signing out keeps places; another user never sees them.

### Reader

- `Viewport` takes its elements as arguments instead of looking them up by id at import; the
  `viewport` singleton and `window.goToPage`/`jump` go. `viewport.ts`, `translate.ts`,
  `TranslationSpanManager.ts`, `articleStream.ts`, `followUps.ts` and `bookChat.ts` move from
  `lexiflux/viewport/` to `webapp/` and are mounted by Vue components.
- The "You stopped here on the computer" notice, the list of every device's place and "not sent yet"
  in the book menu, as on the canvas.
- Pages come from the device if saved, else from `/page`.
- Opening Chat never requests an article. Tapping a word requests only the translation; an article is
  requested when its button is tapped. With an article already open, a newly tapped word loads that
  article, as now. With Chat open, no article loads.
- An article asked for offline waits and loads by itself when the connection returns.
- `specs/book-chat.md` and `specs/ai-articles.md` are updated: Book chat no longer depends on which tab
  was open before.

### Library

Continue reading, search by title and author, language filters, Archived, Saved mark, unsaved books
unavailable offline.

### Tests

- The reading point's browser tests (part 3 above).
- Opening Chat sends no article request, whatever was open before; tapping a word sends one translation
  request and nothing else.
- Offline: every page, link and contents entry of a saved book opens; an interrupted download is not
  shown as saved; full storage removes texts and never places.
- No request leaves for another host; first load within 120 KB.
- Existing Playwright tests move to the new selectors. Selenium tests of these screens are rewritten in
  Playwright. Jest tests move to Vitest.

### Old code removed in this step

The old reader and library templates, `reader.css`, the old place endpoints, and `jump_history` and
`current_jump` of `ReadingLoc`. With them go or change `tests/test_view_reader.py`,
`tests/test_read_history.py`, `tests/js/`, both `tests/test_book_*_import_integration.py` and
`test_playwright_book_chat.py`.

### Build

`invoke buildjs`, `docker/Dockerfile`, `js.yml` and the CI jobs that need the bundle build `webapp/`.
webpack, Jest and `bundle.js` are removed.

## Step 3: add and edit book, settings

Screens from the canvas, over the existing JSON endpoints where there are some: language page, article
editor, AI keys, Anki, export, my language. First-run language choice included. Server-rendered forms
and `user_modal` get JSON answers.

- An import runs on the server in the background and survives leaving the screen; its book remembers the
  import, so after a restart or a lost answer it is neither added twice nor reported as failed.
- The code of a deleted book is never given to another one: devices keep places by book code.
- The settings screens need a connection, so they are neither saved for offline use nor counted in the first
  load.

## Step 4: cleanup

Remove Bootstrap, HTMX, Vue 2, Sortable, the icon font and the old templates (login, signup and error
pages stay as plain templates with the app's CSS). Update `CLAUDE.md` and `README.md`; write
`specs/offline.md` and `specs/reading-point.md` (the guarantee and its rules); delete this plan.

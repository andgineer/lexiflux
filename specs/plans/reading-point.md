# Reading point: never lost

Comes before `vue-offline.md` and ships on its own in the current reader. The Vue reader then
reuses the same module and the same tests unchanged.

## What is guaranteed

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

## Losses in the current reader

Reproduced on 2026-12-24 in Chromium against the live test server, 900-word pages:

| Situation | On screen | Stored |
|---|---|---|
| Scrolling with the wheel (a finger scroll takes the same path: only the page buttons report) | word 420 | word 0 |
| The send fails once, then the connection returns | word 210 | word 0, never resent |
| An older send arrives after a newer one | word 414 | 414, then back to 210 |
| Next on the last screen of the last page | word 810 | page reloads at word 0, stored 0 |
| Opening `/reader?book-page-number=3` after reading 1:500 | page 3 | 3:500, page 1 forgotten |

## Storage on the device

Measured with SIGKILL on Chromium: a `localStorage` value was gone when the browser was killed 0,
0.5 and 2 s after the write (present after 8 s); IndexedDB kept it every time, with strict and with
relaxed durability. So IndexedDB is the store. `localStorage` is only a second, synchronous copy
for a page that is closed before the transaction commits.

- Database `lexiflux-places`, separate from any other data, so clearing saved books can never touch
  it. Store `places`, key `[userId, bookCode]`, `durability: "strict"`.
- Record: `v, userId, bookCode, deviceId, seq, page, word, scroll, movedAt, openedAt, history,
  current, ackedSeq`. `scroll` (0–1) is used only on a page without words (`word = -1`).
- `deviceId`: random UUID, stored in both places; restored from either.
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

## When the place is captured

`lexiflux/viewport/place.ts` owns it; `viewport.ts` calls it and no longer talks to the server
about places.

- After a page turn or jump: once the new page is displayed. A page that fails to load leaves the
  old page and the old place.
- After scrolling: at most every 250 ms while scrolling and once when it stops. Also on
  `visibilitychange` to hidden, `pagehide` and `freeze`.
- Scrolling counts only after input (`wheel`, `touchmove`, `pointerdown`, `keydown`) since the last
  scroll made by code. Restoring, resizing and font changes re-align to the stored word and write
  nothing.
- The word is the first one starting on screen; if none starts on screen (a tall picture), the last
  word above it.
- Page loads are numbered; an answer that is not for the latest request is dropped.
- Next on the last screen of the last page does nothing.
- A stored page or word that no longer exists opens the nearest earlier one and writes nothing.

## Jumps

Back/Forward history moves into the record, so it works offline. A jump first stores the exact
place being left as the current history entry, drops entries after it, then appends the target.
Back and Forward store the exact place being left in the same way. At most 100 entries, dropping
the oldest. Book chat's `saveExactPlace` becomes this rule.

## Sending

- Unsent means `seq > ackedSeq`. One request at a time per book; if the place moved meanwhile, the
  newest is sent next. Intermediate places need no sending.
- Triggers: every stored move, `online`, becoming visible, app start (every unsent book, not only the
  open one), and retries after 2, 4, 8, 16, then every 30 s while anything is unsent. Timeout 10 s.
  `navigator.onLine` never prevents an attempt. `pagehide` sends with `keepalive`.
- `ackedSeq` changes only on a JSON answer that names the same user, book and device and an
  accepted `seq`. A login page, a captive portal page, 401, 403, 404, 409, 5xx, a timeout and a
  connection error all leave the place unsent. No answer ever deletes a place.
- An answer reporting a higher stored `seq` for this device with a different place (a restored phone
  backup) makes the client renumber above it and resend.
- An answer or a read reporting a lower stored `seq` than `ackedSeq` (the server's database was
  recreated or restored) makes the place unsent again.

## Server

- New model `DevicePlace`: user, book, device, device name, seq, page, word, scroll, history,
  current, read_at; unique on (user, book, device).
- `PUT /api/places/<book-code>/<device>`; body: `user, seq, age_ms, opened_age_ms, page, word,
  scroll, history, current, device_name`. In one transaction with the row locked: a higher `seq`
  replaces the row, anything else changes nothing. The answer always carries the stored `seq` and
  place, and all devices' places.
- `read_at = server now − max(age_ms, 0)`, so a wrong phone clock does not matter.
- `GET /api/places/<book-code>` returns all devices' places and writes nothing.
- `ReadingLoc` stays as the reader's current place for the library: recomputed in the same
  transaction from the place with the latest `read_at`. `last_access` is the later of `read_at` and
  the last opening. `jump_history` and `current_jump` are removed from it.
- No CSRF token: a stale one would refuse the place. The endpoint is `csrf_exempt`, requires
  `Content-Type: application/json` and the header `X-Lexiflux: 1`, which another site cannot send
  without a CORS preflight. A session is still required; without one the answer is 401 JSON, not a
  redirect. A `user` that is not the signed-in one gets 409.
- Removed: `/location`, `/jump`, `/jump_back`, `/jump_forward`, `/get_jump_status`.
  `/link_click` only looks up the target. The `reader` view stops writing places, and
  `book-page-number` counts as a jump made by the page, so the previous place stays in Back.

## Opening a book

1. Take this device's place, and the server's if it answers within 1 s.
2. Open the newest. If it is another device's, show "You stopped here on the computer, …" with
   "Go to page N, last read on this phone".
3. If the server answers later with a newer place, only offer it. The text never moves by itself.
4. The book menu lists every device's place (canvas: "Every device keeps its place").

## Tests

They are the acceptance criterion: this phase is done when all pass, and when removing each rule in
the last table makes its test fail.

### 1. Model test (`tests/js/place.model.test.ts`, fast-check and fake-indexeddb)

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

### 2. Server (`tests/test_places.py`)

The shared cases; two simultaneous writes for one device and for two devices; GET and opening the reader
change nothing; 401 as JSON; 409; missing header; other reader's book; `ReadingLoc` recomputed.

### 3. Real browser and real server (`tests/e2e_playwright/test_playwright_reading_point.py`)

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

CI runs 1 in `js.yml`, 2 and 3 in `ci.yml`. No retries on these tests: a flaky one is a lost place
until proven otherwise.

### Each rule has a test that fails without it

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
| Renumbering | restored phone backup |
| Exact place stored before a jump | jump, then Back |

## Steps

1. `DevicePlace`, migration, endpoints, `place_cases.json`, server tests.
2. `place.ts`: storage, history, sending; model test against the fake server.
3. Connect `viewport.ts`, `main.ts`, `bookChat.ts`; remove the old endpoints and their tests
   (`tests/test_view_reader.py`, `tests/test_read_history.py`, `tests/js/viewport.test.ts`).
4. Browser tests. The notice and the menu list go into the current reader with plain markup.
5. `specs/reading-point.md` with the guarantee and its rules; delete this plan.

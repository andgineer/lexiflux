# Reading point

The **reading point** of a book is the place on the screen after the reader's last own move (page
turn, scroll, jump, Back or Forward) on any of their devices.

## The guarantee

1. After a move, reopening the book on that device opens that place, whatever happened in between:
   a reload, a killed browser, no connection, a server error, an expired login, an update of the app.
2. Once the device reaches the server, the server has that place.
3. No place replaces the place of another device. The newest one opens; the others stay one tap away.
4. Only the reader's own move changes the place. Opening a book, loading, rotating, resizing,
   changing the font, a late picture and a page that failed to load never do.

Each of these four has browser tests, and what they rest on has tests that fail without it. These tests are never retried: a flaky one is a
lost place until proven otherwise. Before a release the random sequences of moves, failures and
devices run in their long form.

### Not guaranteed

- Places not sent yet, when the phone is lost or the site's data is deleted. The book menu therefore
  says when a place is not sent yet.
- The last move, when the power goes within the few milliseconds before the browser confirms that it is
  stored. The place before it stays.
- The order of two devices read within the time one upload takes (at most 10 seconds), or when the
  clock of a device was changed between a move and its sending. Both places stay listed.

## What is stored on the device

- The place is stored on the device first, with every move, and sent to the server from there.
- IndexedDB is the store. Measured with a browser killed 0, 0.5 and 2 seconds after the write:
  localStorage had lost the value, IndexedDB had kept it. localStorage holds a second copy, written
  at once, for a page that is closed before the first one is stored.
- The places have a database of their own, so clearing saved books can never touch them. When there is
  no room for a place, a saved book is removed and the place is stored again.
- Each move of a device has a higher number than the one before, also between two tabs of a book. Of
  two copies the one with the higher number counts, and a lower one never overwrites it.
- A copy that cannot be read counts as absent, never as the first page.
- The browser is asked to keep the site's data at the first move.
- When neither copy can be written, the reader says “This browser cannot save your place” and the
  place is sent at once. Never silent.
- Signing out never deletes places, and another reader of the same browser never sees them.

## When the place is taken

- After a page turn or a jump: once the new page is shown. A page that fails to load leaves the old
  page and the old place.
- While scrolling: at the first movement, every quarter of a second and when it stops; also when the
  page is hidden or closed.
- Scrolling counts only when the reader touched, clicked, turned the wheel or pressed a key since the
  app itself last took the text elsewhere. It counts also when the text is put back in the middle of
  it, and when the browser tells of the scroll before the wheel or the finger. After a change of the size, of the font or of a picture the text returns
  to the stored word and nothing is stored.
- The place is the first word that starts on the screen, or the last one above it when none does. A
  page without words keeps how far it is scrolled.
- Next on the last screen of the last page does nothing.
- A stored page or word that the book no longer has opens the nearest earlier one and stores nothing.
- When the text of an open book changes, its page is shown anew at the same place, which is no move.

## Back and Forward

- The history is part of the place, so it works offline and is there on every reopening.
- A jump first stores the exact place that is left, then the target; what was ahead in the history is
  dropped. Back and Forward store the exact place that is left in the same way. The latest 100 places
  are kept.
- Opening a book at a given page counts as a jump, so the place before it stays in Back.

## Sending

- Only the newest place of a book is sent, one request at a time.
- It is sent after every move, when the connection returns, when the app is shown and, for all books,
  when it starts. While something is unsent it is tried again after 2, 4, 8 and 16 seconds, then every
  30 seconds. What the browser says about the connection never prevents an attempt. A page that is
  being closed still sends.
- Where the browser can send in the background, places go also after the app is closed. The iPhone
  cannot: there they go when the app is next opened.
- A place counts as sent only when the server's answer names the same reader, book, device and place.
  Anything else (a login page, the page of a hotel's Wi-Fi, a refusal, an error, silence) leaves it
  unsent. No answer ever deletes a place.
- When the server turns out to have an older place of this device than it once confirmed (its database was
  restored or made anew), the place is sent again.
- A device can come back with old data: a phone restored from a backup, or a browser that lost its last
  record. It is recognized because the server holds a move of the device that the device does not
  know. It then goes on as a new device for that book, and the server's place stays as another device's.
  Nothing is decided by comparing times, and sending never waits for this.

## The server

- It keeps one place per reader, book and device. A place is replaced only by a later one of the same
  device, and only when the device knows the stored one. Everything else changes nothing.
- Its answer always names the places of all the reader's devices.
- The time of reading is the server's own time minus the age that the device tells, so a wrong clock of a
  phone does not matter.
- Asking for places and opening the reader change no place.
- The library shows the place read last on any device.
- Places need a signed-in reader, and one reader's place is never taken for another's. They are not
  protected by the usual form token, because a stale one would refuse a place; another site cannot
  send them, because the request has a form that browsers let only our own pages send.

## Opening a book

1. The place of this device opens, or a newer one of another device if the server answers within a
   second.
2. When another device's place opened, the reader says where it comes from and offers this device's own
   place with one tap.
3. When the server answers later with a newer place, it is only offered. The text never moves by
   itself.
4. The book menu lists the place of every device.

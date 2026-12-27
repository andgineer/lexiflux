# Offline reading

lexiflux is one app in the browser: the library, the reader, adding and editing books, and the
settings. It opens and reads without a connection. The place in a book has its own rules in
`reading-point.md`.

## What works without a connection

- The library, the books saved on the device, page turns, contents, links inside a book, Back and
  Forward, the size and font of the text, and the translations and articles opened before on this
  device.
- Not without one: new translations and articles, chat, search in the book, adding and editing books,
  and settings. Each says that it needs a connection. A translation or an article asked for meanwhile
  loads by itself when the connection returns; the reader is never asked to try again.
- A change of the text's size or font is kept and sent later.
- In the library without a connection, books that are not saved are shown as unavailable, archived
  ones only if saved.
- The browser allows all this only over https or on localhost.

## Books on the device

- Every opened book is saved by itself, with no question: the text first, because it is small (34–664 KB
  for the books measured) and the pictures are not needed to read.
- Pictures follow by themselves on Wi-Fi or a cable, where the browser tells the kind of connection;
  otherwise with “Save now” or when they are seen.
- A book counts as saved only when all its pages are there. An interrupted download goes on where it
  stopped.
- When the text of a book changes on the server, or the way pages are prepared does, it is fetched
  anew; the old text stays readable until the new one is whole.
- When there is no room, the books not opened for the longest time go first, never one opened later than
  the book being saved. Pictures never push out a text. Places never go. When even that does not help,
  the reader is told that there is no room.
- A book that the reader can no longer open on the server is removed from the device.
- Translations and articles are kept only when complete, and shown only for the same text of the book and
  the same settings.

## Readers of one browser

- Signing out sends the unsent places if it can, removes the saved books and keeps the places.
- One reader never sees the books or places of another, also without a connection.
- An expired login opens the login page and deletes nothing.

## The app itself

- The app is saved on the first visit and opens from the device from then on. Answers of the server are
  never kept by that mechanism: what is kept of them is decided by the rules above.
- The page of the app has no data of any reader in it: it is saved, and served before it is known who
  asks. The data comes in separate answers, to a signed-in reader only.
- A new version is used once all tabs of the old one are closed. It never reloads an open book.
- The first load is at most 120 KB compressed; the build fails above it. All that is saved on the first
  visit counts.
- Every release carries the built app. An update in Docker takes it from there first, and without it
  updates nothing; a container that lacks the app takes it when it starts.
- The settings need a connection anyway, so their code is neither saved nor counted. Without a
  connection their address says so and waits.
- Signing in, signing up and the error pages are plain pages of the server with the app's look. The
  administration pages are Django's own.

## Nothing from other hosts, nothing that runs

- The app loads nothing from another host: no fonts, styles, scripts or frames. The browser is told to
  refuse them.
- Books are shared between readers and the app keeps data on the device, so the text of a book can
  run nothing. Only known harmless markup is let through; scripts, frames, event handlers and links
  that run code are removed. A picture opened by itself cannot run anything either.
- Links of a book to other sites and the sites of articles open in a separate window.

## Adding and editing books

- An import runs on the server. Once the server has the file, the text or the link, it survives closing
  the app and a lost connection. The library says how it ended.
- The device names the import and the book remembers it, so one asked for twice adds one book.
- When the server was restarted before the book was added, the library says that the server did not finish
  it and the reader adds it again.
- What was typed stays in its tab until it is saved, also over a reload and an expired login.
- The address code of a deleted book is never given to another one: devices keep places by it.

## Settings

- A choice is saved at once. Only what is typed as a whole (an article, a key, the AnkiWeb login) has a
  button. Changes are sent one by one in their order.
- A refused change is shown with its reason and does not stop the others. Settings are not copied to all
  languages after a change that was refused.
- Slow work (an Anki connection, an export of words) goes on at the server whatever becomes of the
  screen; its rules are in `anki.md`.

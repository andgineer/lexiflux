# Why refactor Lexiflux

Companion to the [plan](plans/refactoring.md). The goal is simpler code: each rule in one place,
modules with one job, and fixes for bugs a reader can really meet. A change that adds machinery for
a case that does not happen works against the goal.

## What the code shows

**Literal copying is rare.** A scan of the server and app code found 0.36% repeated lines. What is
worth merging is near-copies of one rule: the two Calibre uploads, resolving the selected words, the
text of Anki cards, and the article tabs.

**Several files mix jobs.** The book chat holds its state, requests and hand-built HTML together
inside an app that otherwise uses Vue. The reader screen mixes opening a book with four parts of
layout. The translation views hold HTTP, history and article rules. The Anki store holds sync,
scheduling and note matching. Length alone is not a reason to split a file.

## The bugs

- **Pictures with similar names.** Two pictures in one imported web page, such as `1.jpg` and
  `11.jpg`, are enough to make the page that shows them fail. Reproduced with the lookup itself.
- **Opening a saved book.** Reloading the reader waits for the server's list and for the unfinished
  downloads of other books, although the text is on the device. Found by reading the code. It goes
  against the purpose of [offline reading](offline.md).
- **Anki login.** A second login to the same account while sync still works is undone by the next
  sync. If AnkiWeb later refuses the old key, the reader has to log in once more. Found by reading
  the code.

A book uploaded from Calibre by a user with no email would be public. Accounts normally have an
email, so this needs no step of its own: the merged upload takes the user instead of the email.

## Left out on purpose

| Case | Why not |
|---|---|
| Repeating a finished export after a server restart gives the same file | It takes a restart before the file is fetched and a new lookup of the same words in between. Those words are in the next export, so nothing is lost. An exact repeat would need a table, stored files and their cleanup. |
| Words looked up while an export is made | They go to the next export. At worst the reported count is off. |
| Two authors with the same name | There are none in the library, and normal use does not create them. |
| Two simultaneous lookups of one word | The lookup counter is not read anywhere. The rest needs the same reader to look up the same word twice at the same moment. |
| Storage work on every page turn | It grows with the number of books opened, and there are only a few. Measure again when dozens are being read, or if turning pages feels slow. |
| Splitting the reading places | The file is long but has one job, and its rules depend on each other. A mistake there loses the [reading point](reading-point.md). |
| Sharing code between book chat and library chat | They look alike but have different requests, results and spoiler rules. |

## Order

Bugs come first because they are small and the later steps move the code around them. Calibre, the
translation views and Anki are independent of each other. The chat becomes a component before the
reader screen is split, because the screen wires the chat. Moves come last. The library search is
split only after [theme search](plans/library-theme-search.md), which replaces part of it.

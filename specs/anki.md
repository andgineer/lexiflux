# Instant Anki

Every word the vocabulary history remembers (`inline-translation.md`, Vocabulary history)
becomes cards in the reader's own Anki collection on AnkiWeb, with no button, the way
echo-words adds every submitted word. The export of words stays for exporting earlier
history and for readers who do not connect AnkiWeb.

## Route

lexiflux keeps its own copy of each connected AnkiWeb account's collection and syncs it with
AnkiWeb through Anki's own library, ported from echo-words' store. AnkiConnect remains only
a way to export words. AnkiWeb's terms allow only the official clients;
this is accepted for a reader's own server (see Risks).

## What is added

- Every remembered lookup, from the moment the reader is connected to AnkiWeb and Instant Anki
  is on for that book language. Nothing is backfilled: the export of words covers older history.
- Each word gets the three notes the export makes: word → translation, the sentence with a
  blank, translation → word. A context without the term's marks puts the plain sentence on the
  blank note, and in the sentence column of the CSV export.
- The translation is the history entry's, read when the card is written. A later LLM
  translation, a lookup in another passage or with another user language updates the word's
  notes in place; the notes keep their reviews and their deck.
- One deck per book language, `Lexiflux - <language>` unless the reader names another in
  the settings of that language. New notes go to the current deck; updates never move notes.
- Instant Anki can be switched off per book language; it is on by default once AnkiWeb is
  connected.
- The note type is "Lexiflux Translation Model" with the fields Front and Back and one
  template. An existing note type of that name with other fields or templates is reported on
  the Anki page and nothing is written until the reader fixes or deletes it in Anki; the
  words wait and are written then.
- The popup never waits for Anki: cards are written in the background, and a failure to write
  them never costs the reader the popup.

## One word, one set of notes

- lexiflux remembers, per AnkiWeb account, book language and word (Unicode-normalized, so the
  same word from differently encoded books is one), which notes it wrote and what they say.
  This state is independent of books and history entries: deleting a book or editing its
  history never loses it.
- **Deleted cards stay deleted.** A note that reached AnkiWeb and is gone from the collection
  was deleted by the reader and is never added again, also when the word's translation changes
  later. Notes that never reached AnkiWeb are added again after a fresh copy of the
  collection is taken from AnkiWeb: AnkiWeb never had them, so the reader cannot have deleted
  them.
- **Words exported earlier are taken over, not duplicated.** On a word's first write, notes
  of any Lexiflux note type the reader imported from an earlier export (file or AnkiConnect)
  are matched to the three shapes by the word itself, case-sensitively, and updated instead of
  adding new ones. The search looks in the language's Instant Anki deck, then in the decks the
  reader exported that language into, then in any deck except those of another language; in
  that last tier, and for a deck shared by several languages' exports, a note is taken only
  when no other language of the reader has looked up the same spelling. A note already
  belonging to another word or language is never taken. Words whose translation equals the
  word itself ("Hotel" → "Hotel") are recognized from the notes' shape, whatever the current
  translation. A taken-over note keeps its deck and its recording.

## Sync

- Every write schedules a sync; syncs are at most one per five minutes per account, and the
  first after an idle stretch runs at once. A failed sync is retried on the next tick.
- When AnkiWeb asks for a one-way sync, lexiflux never resolves it on its own, so it never
  overwrites the reader's reviews. The Anki page says "AnkiWeb needs a one-way sync" and offers
  "Take AnkiWeb's copy": the local collection is replaced by AnkiWeb's (recordings kept), and
  notes AnkiWeb never had are written again.
- The one exception is a brand-new, empty AnkiWeb account: lexiflux's first upload into it is
  its own to make.
- The Anki page shows the last sync, its result and time, whether changes wait for AnkiWeb,
  and the last error in plain words. Opening the page never waits for AnkiWeb: a collection
  still being prepared shows "Preparing" and the page refreshes itself.
- Connecting, disconnecting and taking AnkiWeb's copy may take minutes. They go on at the server
  whatever becomes of the page, only one of them at a time for a reader; other pages are answered
  meanwhile. The Anki page, also opened anew, waits and says how it ended. An export of words
  works the same way, and one asked for again after a lost answer is not a second export. Its
  file waits at the server until the app has it, at most 15 minutes.
- What was asked for on a device that lost its connection is never done over something newer from
  another device: the page says that it was not done.
- AnkiWeb's copy is taken only when AnkiWeb asks for a one-way sync at that moment; otherwise the
  page says that nothing was taken.
- An export takes the words looked up before it started; those looked up meanwhile are for the next
  one.
- Words wait for an export until one takes them, however old they are. Only languages and groups
  with waiting words are offered for an export.

## AnkiWeb login

- The reader enters their AnkiWeb e-mail and password on the Anki page. The password is used
  once to log in and never stored; only AnkiWeb's sync key is kept, encrypted. Wrong passwords
  and network errors are said in plain words.
- A single-user deploy may take the login from the server's environment
  (`LEXIFLUX_ANKIWEB_USER`, `LEXIFLUX_ANKIWEB_PASSWORD`; the real environment first, then
  `.env`; blank means unset; Docker passes `.env` with `--env-file`). The reader's own login
  wins. A password AnkiWeb rejected is not tried again until it changes, so AnkiWeb is never
  hammered with it.
- Multi-user mode never uses the server's login, also when a connection made earlier in
  single-user mode is left over: secrets of the server serve single-user deploys only (as the
  AI keys, `ai-articles.md`).
- One lexiflux user per AnkiWeb account; another user's attempt to connect the same account is
  refused without logging in.
- The page says where the login comes from: the reader's own (their AnkiWeb name), the
  server's (its name, never the password), or none. Disconnect applies to the reader's own
  login: it syncs once, says if that failed, and forgets the key; the account's collection and
  word state stay, so reconnecting continues where it stopped. Switching to another account
  starts from that account's own collection and state, and never moves notes between accounts.
- Before connecting, every device should be synced with AnkiWeb: a phone with cards it never
  synced meets a one-way sync choice after lexiflux uploads into an empty account. The page and
  the docs say so.

## Pronunciation

- The word or phrase the reader looked up is spoken on its cards. phrase-gym's speech code is
  ported and decides the voice. On an Apple silicon Mac with macOS 14 or later, English,
  German, Spanish, French, Italian, Portuguese, Russian (speaker Aiden), Korean (Sohee) and
  Chinese (Vivian) use Qwen3-TTS, and Serbian uses StyleTTS2 (the `businessman` voice), because
  Piper's Serbian stress and sounds are wrong. Every other language of phrase-gym's catalog (55
  languages, each with one pinned Piper voice), and every language on other hosts, uses Piper.
  A Qwen or StyleTTS2 failure falls back to Piper, so a word is never left silent.
  A voice is downloaded the first time a word of its language is recorded. Languages without a
  pinned voice get cards without audio.
- Cards never wait for speech: they are written at once, and one speech worker records words
  one at a time and adds each recording to the word's notes when it is ready. Recording starts
  at lookup, when the word has no recording yet and its language has a voice, without waiting
  for the collection to open or the notes to be written. The recording is made once per word
  and kept when the translation changes.
- Recordings come from a throwaway recording cache shared with the popup's play button
  (`inline-translation.md`, Pronunciation): one recording per language and looked-up text,
  shared by all users, so a word heard in the popup is not synthesized again for its cards, and
  a recording whose hand-off to the collection was lost costs no second synthesis. Losing the
  cache loses nothing on cards: they keep their own copy in the collection, and anything
  missing is recorded again. The popup's play presses go ahead of the cards' backlog; a press
  queued behind a card recording also waits while that recording is saved into the collection,
  which waits for an AnkiWeb sync or a card write in progress. A failed recording leaves the
  cards silent until a later pass records the word again; a word whose notes the reader deleted
  is not recorded.
- On a platform phrase-gym's pinned speech packages do not cover (an Intel Mac, macOS before
  14) no recording is attempted; in Docker, which is Linux, Piper works.
- Speech writes only into lexiflux's own folder; nothing goes into the user's caches, the
  system temp folder or phrase-gym's folders. The speech runtimes use their own private Python
  3.13; lexiflux's own Python is unchanged. On a Mac, lexiflux finds phrase-gym's folder by
  itself and uses its models, voices and runtimes in place, read-only, so what phrase-gym has
  already downloaded is not downloaded again. `LEXIFLUX_SPEECH_CACHE` (models and voices) and
  `LEXIFLUX_SPEECH_DATA` (runtimes) name other folders.
- In Docker the container downloads its Piper runtime and voices once into its own folder; no
  host folder is mounted.

## No manual steps

The dependency installs with the app and the migrations run at start. Nothing for the reader
to run.

## Risks

- **AnkiWeb terms of service** allow only the official clients. A public multi-user server
  holding strangers' AnkiWeb keys from one IP is a bigger exposure (each key is full access to
  that person's collection). Fallback: Anki's self-hosted sync server.
- **A deleted collection folder** re-writes notes from lexiflux's state, but recordings of
  words AnkiWeb never had are gone; their notes stay silent.
- **A server without a persistent disk** downloads every connected account's whole collection,
  media included, again on each fresh start.
- **A one-way sync forced from another device** ("upload" on the phone) drops the notes
  lexiflux wrote since the phone last synced; those that had reached AnkiWeb count as deleted.
- **A phone with never-synced cards when lexiflux uploads into an empty account**: "download"
  drops the phone's cards, "upload" drops lexiflux's. Mitigated by the "sync every device
  first" note.
- **Speech downloads**: Qwen needs 3.1 GB once per Mac and Serbian StyleTTS2 0.3 GB plus its
  runtime (none when phrase-gym already has them). Below about 4 MB/s the download never finishes within phrase-gym's per-file
  deadline, Qwen's languages stay on Piper and each of their words retries it. A fresh Docker container
  installs a private Python and Piper once; words looked up meanwhile get their audio later.
- **Anki library upgrades**: the version is pinned.
- **Accidental lookups become cards**, as with the export; deleted cards stay deleted.

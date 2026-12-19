# Anki

Lexiflux can put every word you look up straight into your Anki collection on AnkiWeb, so
the cards are on your phone after its next sync. Exporting words on the Words Export page still
works as before, for words you looked up earlier and for readers who do not connect AnkiWeb.

## Connect AnkiWeb

Open **Anki** in the menu and enter your AnkiWeb e-mail and password. The password is used
once to log in and is never stored; Lexiflux keeps only AnkiWeb's sync key.

Before connecting, sync every device with AnkiWeb. If your account is empty, Lexiflux uploads
its collection into it, and a phone holding cards it never synced would then have to choose
between its own copy and AnkiWeb's.

**Disconnect** syncs once more, tells you if that sync failed, and forgets the key. Your
cards stay; connecting again continues where you stopped. Connecting another AnkiWeb account
starts from that account's own cards.

### Login from the server's environment

On a server only you use (single-user mode), the login can come from the environment
instead: set `LEXIFLUX_ANKIWEB_USER` and `LEXIFLUX_ANKIWEB_PASSWORD`, in the environment or in
`.env` next to the app. With Docker, put them in `.env` and pass it with `--env-file .env`
(see [Docker](docker.md)); write the password without quotes and without ` #` after it, because
`--env-file` passes values literally. A login entered on the Anki page wins. A server with
several users never uses this login.

## What is added

Every word your vocabulary remembers becomes three cards: word → translation, the sentence
with a blank, and translation → word, in the deck `Lexiflux - <language>`. On the Anki page you
can rename a language's deck (new words go to the new deck; old cards stay where they are) or
switch Instant Anki off for a language.

- Looking a word up again, or a better translation arriving later, updates the word's cards in
  place; their review history stays.
- **Cards you delete stay deleted**, also when the word is looked up again.
- Words you exported earlier are found in your collection and updated, not added twice.
- The cards use the note type "Lexiflux Translation Model". If your collection has a note type
  of that name with other fields, the Anki page says so and the words wait until you fix or
  delete it in Anki.

The Anki page shows the last sync and whether changes are waiting for AnkiWeb.

### "AnkiWeb needs a one-way sync"

Sometimes AnkiWeb cannot merge two copies of a collection and asks to replace one with the
other. Lexiflux never does that on its own, so it never overwrites your reviews. The Anki page
then offers **Take AnkiWeb's copy**: Lexiflux replaces its copy with AnkiWeb's and adds back
only the cards AnkiWeb never had.

## Pronunciation

Words in 55 languages, Serbian, Ukrainian, Russian, German and French among them, are spoken on
their cards. Cards appear at once; the recording starts as soon as you look the word up and is
added a little later. The same recording plays from the button in the translation popup (see
[Inline translation](aimodels.md#inline-translation)), so a word is recorded only once.

- **English, German, Spanish, French, Italian, Portuguese, Russian, Korean and Chinese** use
  Qwen3-TTS when Lexiflux runs on an Apple silicon Mac with macOS 14 or later. One model serves
  them all: it downloads 3.1 GB once and needs about 4 MB/s. On a slower connection the download
  never finishes, these languages use Piper and every word tries the download again.
- **Serbian** on the same Macs uses StyleTTS2, which stresses words better than Piper. It
  downloads about 300 MB once, plus the software that runs it.
- **Every other language**, and all languages everywhere else, use Piper. Each Piper voice is about
  60 MB, downloaded once, the first time a word of its language is looked up.
- A language Piper has no voice for, such as Japanese or Amharic, gets cards without
  audio.
- Running Lexiflux directly on an Intel Mac or on macOS before 14 gives no audio; in Docker,
  Piper works.
- With Docker, the container downloads Piper and its voices once into itself; nothing on your
  computer is used or changed.

If [phrase-gym](https://github.com/andgineer/phrase-gym) already runs on your Mac, Lexiflux finds
its folder and uses the models and voices in it, so it does not download them again. It only reads
that folder and never writes into it. If yours are elsewhere, name the folders in the environment
or in `.env`: `LEXIFLUX_SPEECH_CACHE` for models and voices, `LEXIFLUX_SPEECH_DATA` for the
software that runs them.

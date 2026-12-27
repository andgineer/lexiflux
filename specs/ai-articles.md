# AI articles

AI articles are the articles in the reader's side panel, and optionally the inline translation, that an LLM
writes about the selected word or phrase. Every AI call goes through llmbroker; lexiflux
talks to no provider directly.

## Models

Every AI article names one of four models:

| Model | What it is | Measured on the deeper article (24 words) |
|---|---|---|
| Free pool | llmbroker's routed pool of free-tier models | short article: first text 0.8 s median, whole answer p90 3.6 s |
| GPT-6.2 Sol | OpenAI, direct | low effort, priority: 4.17/5, 0 serious errors, first text 0.55 s (p90 0.65 s), whole 6.5 s (p90 7.2 s), $0.013 per article |
| GPT-6 Luna | OpenAI, direct | low effort, priority: 3.83/5, 2 serious errors, first text 2.4 s (p90 3.4 s), whole 5.3 s, $0.001 per article |
| Claude Opus | Anthropic, direct | 4.38/5, 3 serious errors, 17.6 s to first text (p90 29.6 s), $0.058 per article |

The numbers come from echo-words' measurements of its "Подробнее" article
(`../echo-words/spec/decision-llm-backend.md`; the OpenAI rows on 2026-12-08, Opus on
2026-09-21).

- The default **Article** uses the free pool: it costs nothing and, once the pool has learned
  which of its models answer, text starts in about a second.
- Every other AI article defaults to **Sol at low reasoning effort on priority processing**.
  It makes no serious error in 24 answers, puts text on screen in about half a second and
  costs about a cent per article. At low effort GPT-6.2 Sol spends no reasoning tokens, so it
  starts as fast as without reasoning; GPT-6.2 refuses reasoning off altogether.
- OpenAI's flagship above Sol, GPT-6.2 Astra, is not offered: at low effort on priority it
  scored 4.38/5 with no serious errors, a lead over Sol that is within the noise (95% interval
  −0.04 to +0.50), while it starts later (0.93 s), finishes later (10.1 s) and costs four
  times as much ($0.050). A reading helper does not need it.
- **Luna** is offered as the cheap option and **Opus** as the most accurate one; both lose
  to Sol on the balance of quality, speed and price. Luna at low effort reasons before it
  answers, which is its 2.4 s start; without reasoning it starts in 0.29 s but makes 9 serious
  errors in 24 answers (3.42/5).
- Not offered, measured and beaten: the mid-size GPT (3.62/5, 13 serious errors), Sonnet
  (3.38/5, 17), Haiku (2.04/5, 53 serious errors, wrong-language forms and invented senses).
- Not offered, unmeasured: paid Gemini, Grok, DeepSeek, Mistral and local models (Ollama).
  Every offered option is one more set of knob defaults to measure and keep current, and a
  local model needs memory the hosted deployments do not have.
- A model that the llmbroker catalog no longer carries is not offered in the editor, and an
  article still set to it shows the retired-model message instead of failing.

### Free pool members

- Every free-pool call goes to llmbroker's "fast" selection of its curated free-tier list: a
  reader is waiting for each of these answers, and in echo-words' measurements the slow free
  models took over 30 s for a whole answer. When the fast models are busy, the call says so
  rather than falling back to a slow one.
- lexiflux names no free model. The free pool is exactly that selection, and every key it uses
  serves the pool; a key that serves only llmbroker's other free models is neither listed nor
  asked for. lexiflux names only the paid models it offers.
- llmbroker refreshes that list from its catalog once a day while lexiflux runs, so free models
  are renamed, replaced and dropped without a lexiflux release. A free model named in lexiflux
  silently stops matching: keeping it out then does nothing, and the model that replaced it joins
  the race unmeasured. Which free models race is llmbroker's call, as in echo-words.

### Reasoning effort and processing tier

Each AI article on a paid model has two knobs, with per-model defaults:

| Model | Default effort | Default tier |
|---|---|---|
| Sol | low | priority |
| Luna | low | priority |
| Opus | low | (not offered) |

- Knobs exist only where echo-words measured them: effort (none / low / medium / high) on
  OpenAI and Anthropic, processing tier (priority / standard) on OpenAI only. Sol offers no
  "none": GPT-6.2 refuses it.
- Priority processing costs about twice as much and answers about three times faster: Sol at
  low effort finishes a deeper article in 6.4 s on priority against 17.4 s (p90 27.0 s) on
  standard, and starts in 0.46 s against 0.89 s.
- Whether reasoning delays the first text depends on the model: Sol at low effort spends no
  reasoning tokens, Luna at low effort spends 200–800 and starts 2 s later.
- "Model default" sends nothing, and the provider decides.
- The free pool takes no knobs.
- An article with a knob its model's provider does not have, or a model that is not offered,
  cannot be saved.

## Keys

- Every user has an "AI keys" page, linked from the settings, in single-user and multi-user mode
  alike. In multi-user mode it is the only source of keys: a user's calls spend that user's own
  keys and nothing else. In single-user mode entering a key there is optional, key by key: for
  every key the user has not entered, the server's key is used.
- The server's keys (the environment and `.env`) belong to whoever runs the server and serve
  single-user mode only. In multi-user mode they are never used for, listed to or mentioned to
  any user, so a multi-user deploy cannot spend its operator's money on other people's calls.
- The page lists every key lexiflux can spend: the keys that serve the free pool and the keys
  of the paid models' providers. The list comes from llmbroker, and so does each key's hint: how
  to get the key, with its link, and the sign-up effort in plain words (such as "Free signup").
  llmbroker's other notes, such as its own rating of the provider, are not shown. lexiflux
  writes no provider instructions of its own.
- A user's key pays for that user's calls only. In single-user mode, for a key the user has not
  entered, a call spends the server's key: the environment first, then `.env` in the repository
  root; in Docker the container's environment variables. The server's keys are never shown.
- For each key the page says where a call's key comes from: the user's own, the server's (single-user
  mode only), or none. It reports what is stored and configured: the user's own key if they saved
  one, else the server's key if it serves this mode. The error alerts report the same and, in addition, a key
  llmbroker has withdrawn after its provider refused it: only llmbroker knows which keys it has
  withdrawn, and it tells that only through a failed call.
- Keys live in lexiflux's database, encrypted at rest with a key derived from Django's
  `SECRET_KEY`. A saved key never goes back to the browser: the page shows only that it is set
  and its last 4 characters; for a key of 8 characters or fewer, only that it is set. The user
  can replace or clear it. A key that can no longer be decrypted (a changed `SECRET_KEY`) counts
  as not set, and the user enters it again.
- The Docker image carries no `SECRET_KEY`: a container generates its own on the first start and
  keeps it with its database, so every later start decrypts the saved keys. A secret the
  operator sets for the container takes precedence.
- Saving or clearing a key takes effect on that user's next call, without a restart.
- A missing or refused key is explained in the article itself, links to the AI keys page and
  says whose key it was, the user's or (single-user mode only) the server's: for the pool, with the hint of every key
  that serves a pool model; for a paid model, with its provider's hint.
- A pool key refused by its provider is withdrawn until it is replaced. The call that meets the
  refusal learns from llmbroker only that no pool model answered and says "busy"; from the
  next call on, the no-key message names the refused key.

## Broker state

- One broker per process. Requests are attributed to the user in llmbroker's journal, but all
  users share the pool and its learned ordering.
- Locally and in Docker the broker keeps its state in lexiflux's own llmbroker home next to the
  database, not in the machine-wide llmbroker directory.
- On Koyeb it keeps its state in lexiflux's PostgreSQL. The pool learns which models answer
  fast; on a cold broker Groq gpt-oss-120b wrote 10 of 23 answers at 2.2/5 with first text p90
  14.5 s, while warm, Gemini wrote 20 of 24 with first text p90 1.6 s. Keeping the state across
  deploys keeps the pool warm.
- An llmbroker schema upgrade may drop that state; the pool then re-learns. No keys live there.

## What the model is given

- The prompt gets two plain values: the selected **word** (as it stands in the text) and its
  **sentence**. There are no in-text marks.
- A selection spanning several sentences gets all of them.
- A sentence shorter than 6 words is extended with the previous and the next sentence, where
  they exist.
- Prompts get language names, not language codes.

Why word + sentence (lexiflux's own bench, 24 words in English, German and Serbian, scored
blind on Gemini 3.5 Flash Lite): with echo-words' short-article rules, a marked passage scored
3.88/5 and word + sentence 3.58/5. The whole gap came from two cases the bench over-represents:
a sentence cut short at an abbreviation or dialogue line, and one word repeated in a sentence in
two senses. On the ordinary items word + sentence was as good or better (4.25 against 3.92, one
serious error against two). The short-sentence extension covers the first case; the second is
rare and accepted. The previous lexiflux prompt scored 3.17/5 with 15 serious errors.

## Prompts

- **AI dictionary** (the default Article) uses echo-words' short-article rules.
- **In depth** uses echo-words' extended prompt, bound to 4000 characters, plus one sentence
  that makes it head the whole unit (`make out`, `aufstehen`, `vratiti se`) rather than the
  selected piece.
- **Origin** gives an origin only where the model knows it and leaves it out otherwise.
- A custom AI article's prompt may use the word, the sentence and both language names.

## Opening an article

- Each article has a button in the reader. An article is requested only when its button is
  tapped; selecting words by itself requests only the inline translation.
- While an article is open, newly selected words load that same article. While Book chat is open,
  no article loads.
- The articles stay about the last selected words until other words are selected or the page is
  left. Closing the popup of the words closes neither the open article nor its questions.
- When the text of the book changed while it is open, its page is shown anew at its place before
  anything is asked about its words. That is not a move and stores no place.
- **Offline**: a complete article opened before on this device is shown from the device. Any other
  one says that it needs a connection and loads by itself when the connection is back; the reader
  is never asked to try again.
- When the articles or their settings change elsewhere while a book is open, a button still shows its
  own article, and a text by older settings is neither kept as one by the new nor shown for them.
- An article that failed or was cut off offers “Load again”.
- A Site article opens the site in a separate window, never inside the reader: nothing of another
  host loads into the reader's page. The panel keeps a button that opens the window. The window opens
  at once unless the article's settings leave that to the button.

## Streaming

- Articles stream into their panel as the model writes; the inline translation waits
  for the whole answer.
- The free pool asks two models at once and waits up to 25 s. The first to produce text
  streams into the panel; if the other finishes its whole answer first, that answer replaces
  the panel's text.
- Changing the selection aborts every running article; its provider call is cancelled when
  its next text arrives.
- A stream is never compressed, so text is not held back until the answer ends.
- An answer cut off mid-stream keeps its text and adds a notice that it was cut off.
- Only complete answers are cached, on the server and on the reader's device.

## Rendering

- Panels whose prompts lay the answer out with line breaks keep them.
- Markdown bold and italic in an answer are shown as bold and italic.

## Follow-up questions

Under every AI article that finished without an error stands a question field with a Send
button, as in any chat; Site and Dictionary panels have none, and neither has an article that
failed. Ported from echo-words' follow-up questions on word cards
(`../echo-words/spec/functional-description.md`, measured in
`../echo-words/spec/decision-llm-backend.md`).

- A question is about anything in that panel, answered in the user language: the model is given
  the selection, its sentence, the article's text as the reader sees it (markup removed, a table
  read row by row) under the panel's own title, the questions already answered in that panel in
  order, and the question. The page sends the article and the earlier turns with each question,
  so nothing about the conversation is kept on the server.
- The prompt is echo-words' minimal one: a tutor line, the material, the question, and two
  instructions: answer in the user language, in plain text. No rules about ambiguous
  references, scope or length; echo-words measured those and they bought nothing.
- Only the free pool answers, whatever model wrote the article: explaining what is already on
  screen is not worth a paid call. It races two models and waits up to 25 s, as the articles do.
- The question shows at once and the reply streams in under it, both as plain text; the
  exchanges stack above the field. One question is answered at a time per panel.
- A reply cut off by a lost connection or the provider, a question sent with no connection, and
  a pool that could not answer all leave the question in place, marked as such, with a Retry
  beside it that fills that same place. A pool failure shows the same alert an article would
  (busy, no keys), linking to the AI keys page. Only finished replies are given to the next
  question.
- A question longer than 1000 characters, or a panel and conversation that would make a prompt
  over 32 000 characters, is refused with its limit before any model is asked; the refusal shows
  under the field and the question goes back into it, ahead of anything typed there since.
- Without a connection the field is disabled and says “Needs a connection”; it works again by
  itself when the connection is back.
- The conversation belongs to the selection: a new selection or a page change ends every
  panel's conversation and cancels a reply on its way. Replies are not cached, and asking
  touches neither the article, its cache nor the translation history.

## Default articles

New users get:

| Title | Type | Model |
|---|---|---|
| Article | AI dictionary | free pool |
| In depth | In depth | Sol, low, priority |
| Sentence | Sentence | Sol, low, priority |
| glosbe | Site | — |

Serbian preferences also get a lingea Site article after glosbe when Lingea has a dictionary
from the user language. The inline translation is the LLM translation on the free pool
(`inline-translation.md`). A new AI article a user adds defaults to Sol, low, priority.

<script setup lang="ts">
import { nextTick, onScopeDispose, ref, useTemplateRef, watch } from "vue";
import { csrfToken, send, sendJson } from "../api";
import { readerUrl, safeCalibreUrl } from "../librarySearch";
import { readNdjson } from "../reader/articleStream";
import { useLibrary } from "../stores/library";
import { useSession } from "../stores/session";

import { storeToRefs } from "pinia";
import { useLibraryChat, type Results } from "../stores/libraryChat";

type Event =
  | ({ event: "answer"; text: string; coverage: string[]; validated: Results["cards"] } & Results)
  | { event: "progress"; text: string }
  | { event: "error"; kind: string }
  | { event: "done" };

const props = defineProps<{ visible: boolean; folder: string | null }>();
const emit = defineEmits<{ close: [] }>();
const session = useSession();
const library = useLibrary();
const url = "/api/library/ask";
const question = ref("");
const { conversation, turns } = storeToRefs(useLibraryChat());
const pending = ref("");
const progress = ref("");
const problem = ref("");
const needsModel = ref(false);
const validated = ref(false);
const input = useTemplateRef<HTMLTextAreaElement>("input");
const history = useTemplateRef<HTMLDivElement>("history");
let controller: AbortController | undefined;
let version = 0;

function stop() {
  version++;
  controller?.abort();
  controller = undefined;
  if (pending.value) {
    question.value = pending.value;
    pending.value = "";
    problem.value = "Stopped";
  }
}

function reset() {
  stop();
  turns.value = [];
  question.value = conversation.value = problem.value = "";
  needsModel.value = false;
  input.value?.focus();
}

function reconcile(cards: Results["cards"], redirects: Results["redirects"] = {}) {
  const byId = new Map(cards.map(card => [card.id, card]));
  for (const turn of turns.value) {
    // Resolve the original citations each time. Two copies can merge or separate.
    const ids = new Set(turn.citations.map(id => redirects[id] ?? id));
    turn.cards = [...ids].flatMap(id => byId.get(id) ?? []);
  }
  validated.value = true;
}

async function refresh() {
  if (!props.visible || !session.online || pending.value || !conversation.value) return;
  const request = ++version;
  void library.refresh();
  try {
    const result = await session.request(() => sendJson<Results>("POST", url, {
      conversation: conversation.value, refresh: true,
    }));
    if (request !== version) return;
    reconcile(result.cards, result.redirects);
    conversation.value = result.conversation;
    problem.value = "";
  } catch {
    if (request === version) problem.value = "Could not refresh results. Try again or start a new chat.";
  }
}

async function scrollDown() {
  await nextTick();
  if (history.value) history.value.scrollTop = history.value.scrollHeight;
}

async function ask() {
  if (!session.online || pending.value || !question.value.trim()) return;
  const request = ++version;
  controller = new AbortController();
  const { signal } = controller;
  pending.value = question.value.trim();
  question.value = problem.value = "";
  progress.value = "Asking…";
  needsModel.value = false;
  void scrollDown();
  try {
    const response = await session.request(() => send(url, {
      signal,
      method: "POST",
      headers: { "X-CSRFToken": csrfToken(), "Content-Type": "application/json" },
      body: JSON.stringify({ question: pending.value, conversation: conversation.value }),
    }));
    if (!response.ok || !response.body) {
      throw new Error(response.status === 400 ? "Check your question or start a new chat." : "");
    }
    let received = false;
    await readNdjson<Event>(response.body.getReader(), event => {
      if (request !== version) return;
      if (event.event === "progress") progress.value = event.text;
      if (event.event === "answer") {
        reconcile(event.validated, event.redirects);
        conversation.value = event.conversation;
        turns.value.push({
          question: pending.value,
          answer: event.text,
          citations: event.citations ?? event.cards.map(card => card.id),
          cards: event.cards,
          coverage: event.coverage,
        });
        received = true;
        pending.value = "";
        void scrollDown();
      }
      if (event.event === "error") {
        needsModel.value = ["auth", "missing_key", "no_keys"].includes(event.kind);
        problem.value = needsModel.value ? "Set up an AI model to ask Library." : "The model could not answer. Try again.";
      }
    });
    if (!received && !problem.value && request === version) problem.value = "The reply was interrupted.";
  } catch (err) {
    if (request === version) {
      problem.value = err instanceof Error && err.message.startsWith("Check your question")
        ? err.message : "No reply from the server. Try again.";
    }
  } finally {
    if (request === version) {
      controller = undefined;
      if (pending.value) question.value = pending.value;
      pending.value = "";
      void nextTick(() => input.value?.focus());
    }
  }
}

watch(() => props.visible, visible => {
  if (visible) {
    void nextTick(() => input.value?.focus());
    void refresh();
  }
}, { immediate: true });
watch(() => session.online, online => online ? void refresh() : stop());
watch(() => props.folder, (_, previous) => {
  validated.value = false;
  if (previous) stop();
  void refresh();
});
watch(() => session.boot?.user, reset);
window.addEventListener("focus", refresh);
onScopeDispose(() => {
  stop();
  window.removeEventListener("focus", refresh);
});
</script>

<template>
  <aside aria-label="Ask Library" @keydown.esc="emit('close')">
    <header>
      <h2>Ask Library</h2>
      <button type="button" @click="reset">New chat</button>
      <button type="button" aria-label="Close chat" @click="emit('close')">Close</button>
    </header>
    <div ref="history" class="history">
      <p v-if="!turns.length && !pending" class="intro">
        Ask about a plot, a character or an author. You can specify a language or collection.
      </p>
      <article v-for="(turn, index) in turns" :key="index">
        <p class="question">{{ turn.question }}</p>
        <p>{{ turn.answer }}</p>
        <section v-for="card in turn.cards" :key="card.id">
          <div class="badges">
            <b>{{ card.id }}</b>
            <span v-if="card.code">Lexiflux</span>
            <span v-if="card.calibre">Calibre</span>
            <small>{{ card.language }}</small>
          </div>
          <strong>{{ card.title }}</strong>
          <span>{{ card.author }}</span>
          <small>{{ card.evidence }}</small>
          <RouterLink v-if="validated && card.code" :to="readerUrl({ code: card.code })" class="button plain">
            Open in Lexiflux
          </RouterLink>
          <template v-else-if="validated && folder && card.calibre">
            <a v-if="session.online && safeCalibreUrl(card.calibre.url, card.calibre.id)"
              :href="card.calibre.url" class="button plain">Show in Calibre</a>
            <small>In the desktop toolbar, select <b>Send to Lexiflux</b>.</small>
            <details>
              <summary>Find manually</summary>
              <p class="copy">{{ card.calibre.library }} · ID {{ card.calibre.id }} · {{ card.title }} · {{ card.author }}</p>
            </details>
          </template>
        </section>
        <details v-if="turn.coverage.length">
          <summary>Search coverage</summary>
          <p v-for="line in turn.coverage" :key="line">{{ line }}</p>
        </details>
      </article>
      <template v-if="pending">
        <p class="question">{{ pending }}</p>
        <p role="status">{{ progress }}</p>
      </template>
      <button v-if="conversation && !pending && session.online" type="button" @click="refresh">Refresh results</button>
    </div>
    <form @submit.prevent="ask">
      <p v-if="problem" role="alert">
        {{ problem }} <RouterLink v-if="needsModel" to="/settings/ai-keys">AI keys</RouterLink>
      </p>
      <small v-if="!session.online">Ask Library needs a connection. Saved books are available offline.</small>
      <small v-else>
        All Lexiflux books, including Archived{{ folder ? ", and Calibre" : "" }}.
        <template v-if="session.boot?.single_user && !folder">Calibre disconnected.</template>
      </small>
      <textarea ref="input" v-model="question" aria-label="Ask Library" rows="2" maxlength="1000"
        placeholder="What would you like to read?" :disabled="!!pending || !session.online"
        @keydown.enter.exact.prevent="ask" />
      <button v-if="pending" type="button" class="button" @click="stop">Stop</button>
      <button v-else type="submit" class="button" :disabled="!session.online || !question.trim()">Ask</button>
    </form>
  </aside>
</template>

<style scoped>
aside {
  position: sticky;
  top: var(--library-header, 0px);
  display: flex;
  flex-direction: column;
  width: clamp(340px, 36vw, 520px);
  height: calc(100dvh - var(--library-header, 0px));
  background: var(--surface);
  border-left: 1px solid var(--line);
  overflow-wrap: anywhere;
}
header, .badges { display: flex; gap: 8px; align-items: center; }
header { padding: 10px 14px; border-bottom: 1px solid var(--line); }
h2 { margin: 0 auto 0 0; font-size: 20px; }
button:not(.button) { border: none; background: transparent; color: var(--link); min-height: 44px; cursor: pointer; }
.history { flex: 1; overflow: auto; padding: 12px 18px; overscroll-behavior: contain; }
article { margin-bottom: 24px; }
p { margin: 10px 0; white-space: pre-line; }
.question { background: var(--page); padding: 12px; border-radius: 12px; }
small, details, .intro { color: var(--muted); }
details { font-size: 14px; }
summary { cursor: pointer; }
.copy { user-select: all; }
section { display: grid; gap: 6px; border: 1px solid var(--border); border-radius: 14px; margin: 14px 0; padding: 14px; }
.badges { font-size: 14px; }
.badges span { border-radius: 6px; background: var(--page); padding: 2px 8px; }
form { display: grid; gap: 10px; padding: 14px 18px calc(16px + env(safe-area-inset-bottom)); border-top: 1px solid var(--line); }
textarea { resize: vertical; width: 100%; border-radius: 10px; border: 1px solid var(--border); padding: 10px; }
.button:disabled { background: var(--page); border-color: var(--line); }
@media (max-width: 799px) {
  aside { position: fixed; inset: 0; z-index: 5; width: 100%; height: 100dvh; border: 0; }
  header { padding: 8px 12px; }
  h2 { font-size: 18px; }
}
</style>

<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, useTemplateRef, watch } from "vue";
import { postForm } from "../api";
import { useSession } from "../stores/session";
import { pause, retryUnreachable } from "./connection";
import MenuShell from "./MenuShell.vue";
import { useConnection } from "./useConnection";

const MIN_CHARS = 3;
const TYPING_MS = 500;

interface Result {
  page: number;
  before: string;
  match: string;
  after: string;
}

const { code, page } = defineProps<{
  title: string;
  line: string;
  code: string;
  page: number;
}>();
const emit = defineEmits<{ close: []; go: [page: number] }>();

const session = useSession();
const connection = useConnection();
const field = useTemplateRef<HTMLInputElement>("field");
const more = useTemplateRef<HTMLElement>("more");
const query = ref("");
const wholeWords = ref(false);
const fromCurrent = ref(false);
const results = ref<Result[] | null>(null);
const nextPage = ref<number | null>(null);
const searching = ref(false);
const failed = ref(false);
let latest = new AbortController();

async function search(delay: number): Promise<void> {
  latest.abort();
  latest = new AbortController();
  results.value = null;
  nextPage.value = null;
  failed.value = false;
  searching.value = false;
  if (query.value.trim().length < MIN_CHARS) return;
  searching.value = true;
  const { signal } = latest;
  try {
    await pause(delay, signal);
    await ask(fromCurrent.value ? page : 1, signal);
  } catch {
    // Another search has begun.
  }
}

async function ask(from: number, signal: AbortSignal): Promise<void> {
  searching.value = true;
  nextPage.value = null;
  const fields = {
    "book-code": code,
    searchInput: query.value.trim(),
    start_page: String(from),
    ...(wholeWords.value && { "whole-words": "on" }),
  };
  try {
    const found = await retryUnreachable(
      connection,
      () =>
        session.request(() =>
          postForm<{ results: Result[]; next_page: number | null }>("/search/", fields),
        ),
      signal,
    );
    signal.throwIfAborted();
    results.value = [...(results.value ?? []), ...found.results];
    nextPage.value = found.next_page;
  } catch {
    signal.throwIfAborted();
    failed.value = true;
  }
  searching.value = false;
}

watch(query, () => void search(TYPING_MS));
watch([wholeWords, fromCurrent], () => void search(0));

const seen = new IntersectionObserver((entries) => {
  if (nextPage.value !== null && entries.some((entry) => entry.isIntersecting))
    void ask(nextPage.value, latest.signal).catch(() => {});
});
watch(more, (element, before) => {
  if (before) seen.unobserve(before);
  if (element) seen.observe(element);
});

onMounted(() => field.value?.focus());
onBeforeUnmount(() => {
  latest.abort();
  seen.disconnect();
});
</script>

<template>
  <MenuShell :title="title" :line="line" close-label="Close search" @close="emit('close')">
    <div class="ask">
      <input
        ref="field"
        v-model="query"
        type="search"
        aria-label="Search in book"
        :placeholder="session.online ? 'At least 3 characters' : 'Needs a connection'"
        :disabled="!session.online && !query"
      />
      <label><input v-model="wholeWords" type="checkbox" />Match whole words only</label>
      <label><input v-model="fromCurrent" type="checkbox" />Search from page {{ page }} on</label>
    </div>
    <ul v-if="results?.length" class="card" aria-label="Results">
      <li v-for="(result, index) in results" :key="index">
        <button type="button" class="row" @click="emit('go', result.page)">
          <span class="context"
            >{{ result.before }} <mark>{{ result.match }}</mark> {{ result.after }}</span
          >
          <span class="page">p. {{ result.page }}</span>
        </button>
      </li>
    </ul>
    <p v-else-if="results && nextPage === null && !searching" class="none">No results found.</p>
    <p v-if="searching" class="none" role="status">
      <span class="spinner"></span>
      {{ session.online ? "Searching…" : "Needs a connection. The search goes on when it is back." }}
    </p>
    <p v-if="failed" class="none" role="alert">The search failed.</p>
    <div v-if="nextPage !== null" ref="more" class="more"></div>
  </MenuShell>
</template>

<style scoped>
.ask {
  display: flex;
  flex-direction: column;
}

.ask > input {
  width: 100%;
  height: 48px;
  margin-bottom: 6px;
  padding: 0 14px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--surface);
  appearance: none;
}

label {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 44px;
  font-size: 15px;
}

label input {
  width: 20px;
  height: 20px;
  accent-color: var(--ink);
}

ul {
  margin: 0;
  padding: 0;
  list-style: none;
}

.context {
  flex: 1;
  min-width: 0;
  font-size: 15px;
  overflow-wrap: anywhere;
}

mark {
  border-radius: 4px;
  background: var(--accent);
  color: inherit;
}

.page {
  flex: none;
  color: var(--muted);
  font-size: 15px;
}

.none {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0;
  color: var(--muted);
}

.more {
  flex: none;
  height: 1px;
}
</style>

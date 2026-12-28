<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, reactive, ref, useId, watch } from "vue";
import { getJson, Refused, SignedOut } from "../api";
import FormField from "../components/FormField.vue";
import { untilHad } from "../reader/connection";
import { useConnection } from "../reader/useConnection";
import { useSession } from "../stores/session";
import { focusOnError } from "../useSending";
import ChoiceCard from "./ChoiceCard.vue";
import SettingsScreen from "./SettingsScreen.vue";
import { useAnswer } from "./useWork";
import { type Export, type Method, useWordsExport, wordsText } from "./wordsExport";

interface Options {
  /** Those with words waiting. Empty: only `looked_up` and `work` are in the answer. */
  selections: { id: string; name: string; group: boolean }[];
  selected: string;
  since: string;
  exported_before: boolean;
  words: number;
  deck: string;
  decks: string[];
  method: Method;
  /** There are words, but all were exported. */
  looked_up?: boolean;
  /** The last export, until the app has told of its end. */
  work: Export | null;
}

const METHODS: { value: Method; label: string; hint: string }[] = [
  { value: "ankiFile", label: "Anki file", hint: "Open it in Anki on any device" },
  { value: "ankiConnect", label: "Anki on this computer", hint: "Needs the AnkiConnect add-on" },
  { value: "csvFile", label: "CSV file", hint: "For a spreadsheet" },
];

const session = useSession();
const connection = useConnection();
const words = useWordsExport();
const decksId = useId();
const language = ref("");
const entered = reactive({ since: "", deck: "", method: "ankiFile" as Method });
/** What the reader changed stays when another language is chosen. */
const changed = reactive({ deck: false, method: false });
/** Null while it is counted, or when it cannot be. */
const count = ref<number | null>(null);
const { answer, refusal, closing, ask } = useAnswer<Options>(
  () => `/api/words-export${language.value ? `?language=${encodeURIComponent(language.value)}` : ""}`,
);
let counting = new AbortController();

words.forgetMessages();
void load().then(() => words.show(answer.value?.work ?? null));

const groups = computed(() => {
  const all = answer.value?.selections ?? [];
  return [
    { label: "Language groups", items: all.filter(({ group }) => group) },
    { label: "Languages", items: all.filter(({ group }) => !group) },
  ].filter(({ items }) => items.length);
});
const countText = computed(() => {
  if (count.value === null) return entered.since ? "Counting the words…" : "";
  return `${count.value ? wordsText(count.value) : "No words"} to export`;
});

async function load(): Promise<void> {
  counting.abort();
  count.value = null;
  if (!(await ask()) || !answer.value?.selections.length) return;
  const { selected, since, deck, method, words: number } = answer.value;
  language.value = selected;
  entered.since = localTime(since);
  if (!changed.deck) entered.deck = deck;
  if (!changed.method) entered.method = method;
  count.value = number;
}

/** For the field, that has neither a time zone nor seconds. */
function localTime(iso: string): string {
  const date = new Date(iso);
  return new Date(date.getTime() - date.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
}

/** The exact time of the last export unless the reader chose another one. */
function sinceIso(): string {
  if (!entered.since) return "";
  if (answer.value && entered.since === localTime(answer.value.since)) return answer.value.since;
  return new Date(entered.since).toISOString();
}

async function recount(): Promise<void> {
  counting.abort();
  counting = new AbortController();
  const { signal } = counting;
  count.value = null;
  if (!entered.since) return;
  const query = new URLSearchParams({ language: language.value, since: sinceIso() });
  try {
    const got = await untilHad(
      connection,
      () => session.request(() => getJson<{ words: number }>(`/api/word-count/?${query}`)),
      signal,
    );
    if (!signal.aborted) count.value = got.words;
  } catch (err) {
    if (!signal.aborted && !(err instanceof Refused || err instanceof SignedOut)) throw err;
  }
}

async function start(): Promise<void> {
  const order = {
    language: language.value,
    since: sinceIso(),
    deck: entered.deck,
    method: entered.method,
  };
  if (await words.start(order)) {
    // The next one starts from this one.
    if (!closing.aborted) await load();
  } else if (!closing.aborted) {
    await nextTick();
    void focusOnError();
  }
}

watch(
  () => words.isRunning,
  // It was started before the screen was left and opened again.
  (isRunning, was) => was && !isRunning && void load(),
);
onBeforeUnmount(() => counting.abort());
</script>

<template>
  <SettingsScreen title="Export words" up="/library">
    <p v-if="refusal" class="error" role="alert">{{ refusal }}</p>
    <p v-else-if="!answer" class="note" role="status">Loading your words…</p>
    <p v-else-if="!answer.selections.length">
      {{
        answer.looked_up
          ? "No words are waiting for export."
          : "Your translation history is empty. Please translate some words before exporting."
      }}
    </p>
    <form v-else class="form narrowed" novalidate @submit.prevent="start">
      <FormField v-slot="{ control }" label="Language" :error="words.fields.language">
        <select v-model="language" v-bind="control" :disabled="words.isRunning" @change="load">
          <template v-if="groups.length > 1">
            <optgroup v-for="group in groups" :key="group.label" :label="group.label">
              <option v-for="item in group.items" :key="item.id" :value="item.id">
                {{ item.name }}
              </option>
            </optgroup>
          </template>
          <template v-else>
            <option v-for="item in groups[0].items" :key="item.id" :value="item.id">
              {{ item.name }}
            </option>
          </template>
        </select>
        <small role="status">{{ countText }}</small>
      </FormField>
      <FormField v-slot="{ control }" label="Words since" :error="words.fields.since">
        <input
          v-model="entered.since"
          type="datetime-local"
          v-bind="control"
          :readonly="words.isRunning"
          @input="recount"
        />
        <small>
          {{
            answer.exported_before
              ? "Starts from your last export."
              : "Starts from your first word: nothing was exported yet."
          }}
        </small>
      </FormField>
      <ChoiceCard
        v-model="entered.method"
        label="Send to"
        :options="METHODS"
        :error="words.fields.method"
        :disabled="words.isRunning"
        @update:model-value="changed.method = true"
      />
      <FormField
        v-if="entered.method !== 'csvFile'"
        v-slot="{ control }"
        label="Deck"
        :error="words.fields.deck"
      >
        <input
          v-model="entered.deck"
          type="text"
          maxlength="255"
          autocomplete="off"
          :list="decksId"
          v-bind="control"
          :readonly="words.isRunning"
          @input="changed.deck = true"
        />
        <datalist :id="decksId">
          <option v-for="deck in answer.decks" :key="deck" :value="deck"></option>
        </datalist>
      </FormField>
      <p v-if="entered.method === 'ankiConnect'" class="note">
        <a href="https://apps.ankiweb.net/" target="_blank" rel="noopener">Anki</a> must be running on
        the computer of the Lexiflux server, with the
        <a href="https://ankiweb.net/shared/info/2055492159" target="_blank" rel="noopener"
          >AnkiConnect add-on</a
        >.
      </p>
      <button
        type="submit"
        class="button"
        :disabled="words.isRunning || !session.online || count === 0"
      >
        <span v-if="words.isRunning" class="spinner" aria-hidden="true"></span>{{
          words.isRunning ? "Exporting…" : "Export words"
        }}
      </button>
    </form>
    <p v-if="words.done" role="status">{{ words.done }}</p>
    <p v-if="words.message" class="error" role="alert">{{ words.message }}</p>
  </SettingsScreen>
</template>

<style scoped>
.wide .narrowed {
  max-width: 560px;
}
</style>

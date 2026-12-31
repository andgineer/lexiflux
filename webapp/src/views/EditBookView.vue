<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, reactive, ref, shallowRef, useTemplateRef, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { getJson, Refused, sendJson, SignedOut } from "../api";
import AuthorField from "../components/AuthorField.vue";
import FormField from "../components/FormField.vue";
import FormScreen from "../components/FormScreen.vue";
import { Draft } from "../draft";
import { untilHad } from "../reader/connection";
import { useConnection } from "../reader/useConnection";
import { useImports } from "../stores/imports";
import { useLibrary } from "../stores/library";
import { useSession } from "../stores/session";
import { useLeave } from "../useLeave";
import { useSending } from "../useSending";

interface Details {
  code: string;
  title: string;
  author: string;
  language: string | null;
  /** Null where the reader has no say in it. */
  public: boolean | null;
  archived: boolean | null;
  can_delete: boolean;
  languages: { code: string; name: string }[];
}

type Entered = Pick<Details, "title" | "author" | "language" | "public" | "archived">;

const route = useRoute();
const router = useRouter();
const session = useSession();
const library = useLibrary();
const connection = useConnection();
const leave = useLeave();
const { busy, message, fields, send } = useSending();

const url = `/api/books/${String(route.params.id)}`;
/** Straight after an import: the next step is to read the book. */
const isNew = "added" in route.query;
const book = shallowRef<Details | null>(null);
const missing = ref("");
const entered = reactive<Entered>({
  title: "",
  author: "",
  language: null,
  public: null,
  archived: null,
});
const draft = new Draft<Entered>(session.boot?.user, `edit-${String(route.params.id)}`);
const asking = ref(false);
const keepButton = useTemplateRef<HTMLElement>("keepButton");
const deleteButton = useTemplateRef<HTMLElement>("deleteButton");
const closing = new AbortController();

const canSend = computed(() => session.online && !busy.value);

watch(entered, () => {
  if (book.value) draft.keepChanges(entered, enteredOf(book.value));
});
if (isNew) useImports().dismiss();
void load();

function enteredOf({ title, author, language, public: isPublic, archived }: Details): Entered {
  return { title, author, language, public: isPublic, archived };
}

async function load(): Promise<void> {
  try {
    const ask = () => session.request(() => getJson<Details>(url));
    const answer = await untilHad(connection, ask, closing.signal);
    Object.assign(entered, enteredOf(answer), draft.read());
    book.value = answer;
  } catch (err) {
    if (err instanceof Refused) missing.value = err.fault.error ?? "This book cannot be edited now.";
    else if (!closing.signal.aborted && !(err instanceof SignedOut)) throw err;
  }
}

function searchUrl(text: string): string {
  return `https://www.goodreads.com/search?q=${encodeURIComponent(text.trim())}`;
}

/** The library and the settings of the book's language follow before the screen is left. */
async function save(): Promise<void> {
  if (!(await send(() => sendJson("PUT", url, entered)))) return;
  busy.value = true;
  await Promise.all([library.askList(), session.askBoot()]);
  // Closed meanwhile: the reader is somewhere else already.
  if (closing.signal.aborted) return;
  if (isNew) await router.replace({ path: "/reader", query: { "book-code": book.value?.code } });
  else leave();
}

async function ask(): Promise<void> {
  asking.value = true;
  await nextTick();
  keepButton.value?.focus();
}

async function keep(): Promise<void> {
  asking.value = false;
  await nextTick();
  deleteButton.value?.focus();
}

async function remove(): Promise<void> {
  const gone = await send(() =>
    sendJson("DELETE", url).catch((err: unknown) => {
      // Deleted already: the first answer was lost.
      if (!(err instanceof Refused && err.status === 404)) throw err;
    }),
  );
  if (!gone) return;
  busy.value = true;
  await library.askList();
  if (!closing.signal.aborted) await router.replace("/library");
}

onBeforeUnmount(() => {
  closing.abort();
  draft.drop();
});
</script>

<template>
  <FormScreen
    :title="isNew ? 'Book added' : 'Edit book'"
    :line="book?.code"
    offline="A book can be changed only with one."
  >
    <p v-if="missing" role="alert">
      {{ missing }}. <RouterLink to="/library">Back to the library</RouterLink>
    </p>
    <p v-else-if="!book" class="note" role="status">Loading the book…</p>
    <form v-else class="form" novalidate @submit.prevent="save">
      <p v-if="isNew">Check what was found in the book, then open it.</p>
      <div>
        <FormField v-slot="{ control }" label="Title" :error="fields.title">
          <input v-model="entered.title" v-bind="control" type="text" autocomplete="off" />
        </FormField>
        <a class="find" :href="searchUrl(entered.title)" target="_blank" rel="noopener">
          Find the title on Goodreads
        </a>
      </div>
      <div>
        <AuthorField v-model="entered.author" :error="fields.author" />
        <a class="find" :href="searchUrl(entered.author)" target="_blank" rel="noopener">
          Find the author on Goodreads
        </a>
      </div>
      <FormField v-slot="{ control }" label="Language" :error="fields.language">
        <select v-model="entered.language" v-bind="control">
          <option v-if="!book.language" :value="null">Choose the language</option>
          <option v-for="{ code, name } in book.languages" :key="code" :value="code">
            {{ name }}
          </option>
        </select>
      </FormField>

      <div v-if="book.public !== null || book.archived !== null" class="card">
        <label v-if="book.public !== null" class="row">
          <span class="what">Public<small>Every user of this server can read it</small></span>
          <input v-model="entered.public" class="switch" type="checkbox" role="switch" />
        </label>
        <label v-if="book.archived !== null" class="row">
          <span class="what">Archived<small>Find this book under Archived in the Library</small></span>
          <input v-model="entered.archived" class="switch" type="checkbox" role="switch" />
        </label>
      </div>

      <p v-if="message" class="error" role="alert">{{ message }}</p>
      <button type="submit" class="button" :disabled="!canSend">
        {{ isNew ? "Save and open" : "Save" }}
      </button>
      <template v-if="book.can_delete">
        <div v-if="asking" class="sure" role="group" aria-label="Delete the book">
          <p>Delete “{{ book.title }}”? You cannot undo this.</p>
          <div>
            <button ref="keepButton" type="button" class="button light" @click="keep">
              Keep it
            </button>
            <button type="button" class="button danger" :disabled="!canSend" @click="remove">
              Delete
            </button>
          </div>
        </div>
        <button
          v-else
          ref="deleteButton"
          type="button"
          class="button danger"
          :disabled="!canSend"
          @click="ask"
        >
          Delete book
        </button>
      </template>
    </form>
  </FormScreen>
</template>

<style scoped>
.sure {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 14px;
  border: 1px solid #d9a5a1;
  border-radius: 14px;
  background: var(--surface);
  overflow-wrap: anywhere;
}

.sure > div {
  display: flex;
  gap: 8px;
}

.sure .button {
  flex: 1;
}
</style>

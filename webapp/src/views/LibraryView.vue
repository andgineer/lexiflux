<script setup lang="ts">
import { computed, nextTick, ref, useTemplateRef } from "vue";
import AppIcon from "../components/AppIcon.vue";
import BookRow from "../components/BookRow.vue";
import ContinueCard from "../components/ContinueCard.vue";
import { type LibraryItem, useLibrary } from "../stores/library";
import { useSession } from "../stores/session";
import { useWide } from "../useWide";

const ALL = "All";
const ARCHIVED = "Archived";
const SETTINGS_URL = "/language-preferences/";
const KEEP_WAIT_MS = 500;

const session = useSession();
const library = useLibrary();
const wide = useWide();

const filter = ref(ALL);
const query = ref("");
const finding = ref(false);
const findField = useTemplateRef<HTMLInputElement>("findField");
const signOutFailed = ref(false);

document.title = "Library – Lexiflux";
void library.open();

const filters = computed(() => {
  const books = library.books ?? [];
  const languages = books.filter((book) => !book.archived).map((book) => book.languageName);
  const names = [...new Set(languages.filter((name) => name !== null))].sort();
  if (books.some((book) => book.archived)) return [ALL, ...names, ARCHIVED];
  return names.length > 1 ? [ALL, ...names] : [];
});

const rows = computed(() => {
  const words = query.value.trim().toLocaleLowerCase();
  return (library.books ?? []).filter(
    (book) => inFilter(book) && `${book.title} ${book.author}`.toLocaleLowerCase().includes(words),
  );
});

/** The book read last, of those that can be opened now. */
const current = computed(() =>
  library.books?.find(
    (book) => book.lastRead !== null && !book.archived && (session.online || book.saved),
  ),
);

function inFilter(book: LibraryItem): boolean {
  // Without a connection there are no filters, and nothing that can be read may be hidden.
  if (!session.online) return !book.archived || book.saved;
  // A filter whose last book is gone.
  const chosen = filters.value.includes(filter.value) ? filter.value : ALL;
  if (chosen === ARCHIVED) return book.archived;
  return !book.archived && (chosen === ALL || book.languageName === chosen);
}

async function toggleFind() {
  finding.value = !finding.value;
  query.value = "";
  await nextTick();
  findField.value?.focus();
}

function readerUrl(book: LibraryItem): string {
  return `/reader?book-code=${encodeURIComponent(book.code)}`;
}

/** Leaves for the reader's page only when the device knows that this book is to be kept. */
async function openBook(book: LibraryItem, event: MouseEvent) {
  const kept = library.opened(book.code);
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  await Promise.race([kept, new Promise((resolve) => setTimeout(resolve, KEEP_WAIT_MS))]);
  location.assign(readerUrl(book));
}

async function signOut() {
  signOutFailed.value = false;
  await session.signOut().catch(() => {
    signOutFailed.value = true;
  });
}
</script>

<template>
  <div :class="wide ? 'wide' : 'narrow'">
    <div class="top">
      <header v-if="wide">
        <strong>Lexiflux</strong>
        <RouterLink to="/library" class="tab chosen" aria-current="page">Library</RouterLink>
        <a v-if="session.online" class="tab" :href="SETTINGS_URL">Settings</a>
        <span v-else class="tab off">Settings</span>
      </header>
      <header v-else>
        <h1>Library</h1>
        <button
          type="button"
          class="icon-button"
          aria-label="Search your books"
          :aria-expanded="finding"
          @click="toggleFind"
        >
          <AppIcon name="search" />
        </button>
        <a v-if="session.online" class="icon-button" :href="SETTINGS_URL" aria-label="Settings">
          <AppIcon name="settings" />
        </a>
        <button v-else type="button" class="icon-button" aria-label="Settings" disabled>
          <AppIcon name="settings" />
        </button>
        <a v-if="session.online" class="button add" href="/library/add">
          <AppIcon name="add" :size="20" />Add
        </a>
      </header>
      <p v-if="!session.online" class="notice" role="status">
        No connection. Saved books open as usual.
      </p>
    </div>

    <main>
      <div class="side">
        <h1 v-if="wide">Library</h1>
        <p v-if="session.online && session.boot?.user_language === null" class="ask">
          Translations need to know which language you speak.
          <a href="/library/my-language">Choose your language</a>
        </p>
        <ContinueCard
          v-if="current"
          :book="current"
          :href="readerUrl(current)"
          @click="openBook(current, $event)"
        />
        <a v-if="wide && session.online" class="button" href="/library/add">
          <AppIcon name="add" :size="20" />Add book
        </a>
      </div>

      <div class="list">
        <div v-if="wide || finding" class="find">
          <input
            ref="findField"
            v-model="query"
            type="search"
            aria-label="Search your books"
            placeholder="Title or author"
          />
        </div>
        <div v-if="session.online && filters.length" class="filters">
          <button
            v-for="name in filters"
            :key="name"
            type="button"
            :aria-pressed="filter === name"
            @click="filter = name"
          >
            {{ name }}
          </button>
        </div>
        <ul v-if="rows.length" aria-label="Books">
          <BookRow
            v-for="book in rows"
            :key="book.code"
            :book="book"
            :href="readerUrl(book)"
            :online="session.online"
            @open="openBook(book, $event)"
          />
        </ul>
        <p v-else-if="library.books?.length" class="none">No books match.</p>
        <p v-else-if="library.books" class="none">No books yet.</p>
        <div v-else-if="library.failed" class="none" role="status">
          <p>The list of your books did not load.</p>
          <button type="button" class="button plain" @click="library.refresh">Try again</button>
        </div>

        <div v-if="session.online && !session.boot?.single_user" class="account">
          <span>{{ session.boot?.user_name }}</span>
          <button type="button" class="button plain" @click="signOut">Sign out</button>
          <span v-if="signOutFailed" role="alert">Not signed out: no answer from the server.</span>
        </div>
      </div>
    </main>
  </div>
</template>

<style scoped>
.top {
  position: sticky;
  z-index: 1;
  top: 0;
  background: var(--page);
}

header {
  display: flex;
  align-items: center;
  gap: 4px;
}

.narrow header {
  min-height: 60px;
  padding: 8px 8px 8px 18px;
}

.wide header {
  padding: 10px 24px;
  border-bottom: 1px solid var(--line);
  background: var(--surface);
}

strong {
  margin-right: 20px;
  font-family: var(--serif);
  font-size: 22px;
}

.tab {
  display: flex;
  align-items: center;
  min-height: 44px;
  padding: 0 14px;
  border-radius: 10px;
  color: var(--ink);
  font-weight: 600;
  text-decoration: none;
}

.tab.chosen {
  background: var(--accent);
}

.tab.off {
  color: var(--muted);
}

h1 {
  margin: 0;
  font-size: 30px;
  line-height: 36px;
  letter-spacing: -0.015em;
}

.narrow h1 {
  flex: 1;
  min-width: 0;
  font-size: 20px;
  line-height: 26px;
  letter-spacing: -0.01em;
}

.add {
  min-height: 44px;
  margin: 0 6px;
  padding: 0 14px;
}

.notice {
  margin: 0;
  padding: 10px 16px;
  background: var(--ink);
  color: #fff;
  font-size: 15px;
  line-height: 20px;
}

.wide .notice {
  padding: 10px 24px;
}

main {
  display: flex;
}

.narrow main {
  flex-direction: column;
  gap: 16px;
  padding: 6px 0 calc(24px + env(safe-area-inset-bottom));
}

.narrow .notice {
  margin-bottom: 10px;
}

.wide main {
  gap: 32px;
  align-items: flex-start;
  max-width: 1120px;
  margin: 0 auto;
  padding: 32px 16px;
}

.side,
.list {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.wide .side {
  flex: 1 1 300px;
  gap: 14px;
}

.wide .list {
  flex: 999 1 560px;
  gap: 14px;
}

.narrow .side {
  gap: 16px;
  padding: 0 16px;
}

.narrow .side:empty {
  display: none;
}

.narrow .list {
  gap: 16px;
}

.narrow .find {
  padding: 0 16px;
}

input {
  width: 100%;
  height: 48px;
  padding: 0 14px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--surface);
  appearance: none;
}

.filters {
  display: flex;
  gap: 8px;
}

.narrow .filters {
  padding: 2px 16px;
  overflow-x: auto;
}

.wide .filters {
  flex-wrap: wrap;
}

.filters button {
  flex: none;
  min-height: 44px;
  padding: 0 15px;
  border: 1px solid var(--border);
  border-radius: 22px;
  background: var(--surface);
  color: var(--ink);
  font-size: 15px;
  font-weight: 500;
  cursor: pointer;
}

.filters button[aria-pressed="true"] {
  background: var(--ink);
  color: #fff;
}

ul {
  margin: 0;
  padding: 0;
  border-top: 1px solid var(--line);
  list-style: none;
}

.ask {
  margin: 0;
  padding: 14px 16px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--surface);
}

.none {
  margin: 0;
  padding: 24px 16px;
  color: var(--muted);
}

.none p {
  margin: 0 0 12px;
}

.account {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: 8px 14px;
  padding: 0 16px;
  color: var(--muted);
}
</style>

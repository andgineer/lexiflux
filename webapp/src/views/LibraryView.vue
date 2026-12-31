<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, onMounted, onUnmounted, ref, useTemplateRef, watch } from "vue";
import { getJson } from "../api";
import { readerUrl } from "../librarySearch";
import { storeToRefs } from "pinia";
import { useLibraryChat } from "../stores/libraryChat";
import { useRoute, useRouter } from "vue-router";
import AppIcon from "../components/AppIcon.vue";
import BookRow from "../components/BookRow.vue";
import ContinueCard from "../components/ContinueCard.vue";
import ImportNotice from "../components/ImportNotice.vue";
import TopBar from "../components/TopBar.vue";
import { type LibraryItem, useLibrary } from "../stores/library";
import { useSession } from "../stores/session";
import { useWide } from "../useWide";

const ALL = "All";
const ARCHIVED = "Archived";

const router = useRouter();
const session = useSession();
const library = useLibrary();
const wide = useWide();
const top = useTemplateRef<HTMLElement>("top");
const topHeight = ref(0);
let headerObserver: ResizeObserver | undefined;
onMounted(() => {
  const header = top.value!;
  function measure() {
    topHeight.value = header.getBoundingClientRect().height;
  }
  measure();
  headerObserver = new ResizeObserver(measure);
  headerObserver.observe(header);
});
onUnmounted(() => headerObserver?.disconnect());
const route = useRoute();
const CalibreView = defineAsyncComponent(() => import("../settings/settings").then(m => m.CalibreView));
const LibraryChat = defineAsyncComponent(() => import("../components/LibraryChat.vue"));
const { chatting } = storeToRefs(useLibraryChat());
const opened = ref(chatting.value);
const available = computed(() => session.online && session.boot?.single_user);
const calibre = computed(() => available.value && route.path === "/library/calibre");
interface Status {
  custom: string | null;
  detected: string | null;
  count: number | null;
  index: { state: string; failed: number; indexed: number; total: number } | null;
}
const catalog = ref<Status>();
const indicator = computed(() => {
  const status = catalog.value?.index;
  if (!status || catalog.value?.count == null) return "";
  if (status.state === "failed") return "Error";
  if (status.state === "paused") return "Paused";
  if (status.state === "unavailable") return "Unavailable";
  if (status.state !== "ready") return status.total ? (status.indexed + status.failed) + "/" + status.total : "…";
  return status.failed ? String(status.failed) + (status.failed === 1 ? " error" : " errors") : "";
});

watch([available, () => route.path], ([online, path], _, cleanup) => {
  if (!online) {
    catalog.value = undefined;
    if (path === "/library/calibre") void router.replace("/library");
    return;
  }
  if (path === "/library/calibre") return;
  let active = true;
  let timer: number;
  async function poll() {
    const status = await session.request(() => getJson<Status>("/api/calibre?brief=1")).catch(() => undefined);
    if (!active) return;
    catalog.value = status;
    timer = window.setTimeout(poll, indicator.value.includes("/") ? 5000 : 30000);
  }
  void poll();
  cleanup(() => { active = false; window.clearTimeout(timer); });
}, { immediate: true });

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
  if (books.some((book) => book.archived)) return [ALL, ARCHIVED, ...names];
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

function openBook(book: LibraryItem, event: MouseEvent) {
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  void router.push(readerUrl(book));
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
    <div ref="top" class="top" :inert="chatting && !wide">
      <header v-if="!wide && !calibre">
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
        <RouterLink v-if="session.online" class="button add" to="/library/add">
          <AppIcon name="add" :size="20" />Add
        </RouterLink>
      </header>
      <TopBar :compact="!wide" />
      <p v-if="!session.online" class="no-connection" role="status">
        No connection. Saved books open as usual.
      </p>
    </div>

    <div class="workspace" :class="{ chatting }" :style="{ '--library-header': topHeight + 'px' }">
      <section class="collection" :inert="chatting && !wide">
        <nav class="sections" aria-label="Library">
          <RouterLink to="/library" :aria-current="!calibre ? 'page' : undefined">Books</RouterLink>
          <RouterLink v-if="available" to="/library/calibre" :aria-current="calibre ? 'page' : undefined">
            Calibre <small v-if="indicator" aria-hidden="true">{{ indicator }}</small>
          </RouterLink>
          <button type="button" class="button" :aria-expanded="chatting" @click="opened = true; chatting = !chatting">Ask Library</button>
        </nav>
        <main v-if="calibre" class="catalog">
          <h1>Calibre</h1>
          <CalibreView @status="catalog = $event" />
        </main>
        <main v-else>
          <div class="side">
            <h1 v-if="wide">Library</h1>
            <p v-if="session.online && session.boot?.user_language === null" class="ask">
              Translations need to know which language you speak.
              <RouterLink to="/library/my-language">Choose your language</RouterLink>
            </p>
            <ContinueCard
              v-if="current"
              :book="current"
              :href="readerUrl(current)"
              @click="openBook(current, $event)"
            />
            <RouterLink v-if="wide && session.online" class="button" to="/library/add">
              <AppIcon name="add" :size="20" />Add book
            </RouterLink>
            <ImportNotice />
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
      </section>
      <LibraryChat v-if="opened" v-show="chatting" :visible="chatting"
        :folder="catalog?.count != null ? catalog.custom ?? catalog.detected : null"
        @close="chatting = false" />
    </div>
  </div>
</template>

<style scoped>
.workspace { display: flex; align-items: flex-start; }
.collection { flex: 1; min-width: 0; }
.sections { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; margin: auto;
  padding: 12px 16px 8px; max-width: 1120px; }
.sections a { display: flex; gap: 5px; align-items: center; min-height: 44px; text-decoration: none;
  color: var(--muted); font-weight: 600; border-bottom: 3px solid transparent; }
.sections a[aria-current] { color: var(--ink); border-color: var(--ink); }
.sections small { font-size: 11px; color: var(--ink); background: var(--accent); padding: 2px 5px; border-radius: 6px; }
.sections button { margin-left: auto; min-height: 44px; padding: 0 12px; }
main.catalog { display: block; max-width: 600px; margin: auto; padding: 16px; }
.narrow .sections { padding: 6px 10px; gap: 8px; font-size: 15px; }
@media (min-width:800px) and (max-width:1120px) {
  .chatting main { flex-direction: column; }
  .chatting main .side, .chatting main .list { width: 100%; flex: auto; }
}

.top {
  position: sticky;
  z-index: 1;
  top: 0;
  background: var(--page);
}

.narrow header {
  display: flex;
  align-items: center;
  gap: 4px;
  min-height: 60px;
  padding: 8px 8px 8px 18px;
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

main {
  display: flex;
}

.narrow main {
  flex-direction: column;
  gap: 16px;
  padding: 6px 0 calc(24px + env(safe-area-inset-bottom));
}

.narrow .no-connection {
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

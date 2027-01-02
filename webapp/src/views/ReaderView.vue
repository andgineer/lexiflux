<script setup lang="ts">
import {
  computed,
  nextTick,
  onBeforeUnmount,
  onMounted,
  ref,
  shallowRef,
  useTemplateRef,
  watch,
} from "vue";
import { useRoute, useRouter } from "vue-router";
import "../assets/reader.css";
import type { Chapter, LookupKey, Page, Target } from "../books/types";
import AppIcon from "../components/AppIcon.vue";
import { momentText } from "../lastRead";
import { deviceName } from "../places/background";
import {
  BookChat,
  fetchLookInside,
  fetchMeaningStatus,
  retryMeaningSearch,
  startLookInside,
} from "../reader/bookChat";
import BookMenu, { type MenuPart } from "../reader/BookMenu.vue";
import ChatPane from "../reader/ChatPane.vue";
import { FollowUps } from "../reader/followUps";
import { Pictures, withoutPictures } from "../reader/pictures";
import { useReaderSettings } from "../reader/readerSettings";
import { useReading } from "../reader/reading";
import SearchMenu from "../reader/SearchMenu.vue";
import { handleClick, handleMouseUp } from "../reader/taps";
import { type Selection, Translate } from "../reader/translate";
import { untilHad } from "../reader/connection";
import { useConnection } from "../reader/useConnection";
import { Viewport } from "../reader/viewport";
import { chapterAt, useLibrary } from "../stores/library";
import { useSession } from "../stores/session";
import { settingsUrl } from "../settingsUrl";
import { useWide } from "../useWide";

const CHAT = "chat";
const SHOW_LOADING_MS = 300;

const route = useRoute();
const router = useRouter();
const session = useSession();
const library = useLibrary();
const wide = useWide();
const connection = useConnection();

const code = String(route.query["book-code"] ?? "");
const book = computed(() => library.books?.find((item) => item.code === code));
const language = computed(() => {
  const google = book.value?.language;
  return google ? session.boot?.languages[google] : undefined;
});
const articles = computed(() => language.value?.articles ?? []);
const settings = useReaderSettings(code);
const device = deviceName().toLowerCase();

const scroller = useTemplateRef<HTMLElement>("scroller");
const words = useTemplateRef<HTMLElement>("words");
const space = useTemplateRef<HTMLElement>("space");
const chatPane = useTemplateRef<{ root: HTMLElement }>("chatPane");

/** The open part of the panel: the chat or the id of an article. */
const tab = ref<string | null>(null);
const menu = ref<MenuPart | "search" | null>(null);
/** What opened the menu gets the focus back. */
let menuButton: HTMLElement | null = null;
/** The words whose popup is open. */
const selection = shallowRef<Selection | null>(null);
/** The words the articles are about. */
const subject = shallowRef<Selection | null>(null);
/** Of the text whose page is on the screen. */
let shownVersion: string | null = null;
const contents = shallowRef<Chapter[]>([]);
const slow = ref(false);

let viewport: Viewport;
let translate: Translate;
let followUps: FollowUps;
let chat: BookChat | null = null;
const contentElements = new Map<string, HTMLElement>();
const chatElements = new Map<string, HTMLElement>();
const closing = new AbortController();
const pictures = new Pictures((src, signal) =>
  untilHad(connection, () => session.books().picture(code, src), signal),
);

const reading = useReading({
  book: code,
  places: session.places(),
  pageCount: () => book.value?.pages ?? null,
  loadPage(number, signal) {
    const load = async () => {
      const page = await session.books().page(code, number);
      return { ...page, html: withoutPictures(page.html) } satisfies Page;
    };
    return untilHad(connection, load, signal);
  },
  linkTarget: (href) => session.books().linkTarget(code, href),
  onPageChange: () => translate.leavePage(),
  onShown({ version }) {
    shownVersion = version;
    pictures.show(words.value as HTMLElement);
  },
  onMoved: () => chat?.refresh(),
  onJumped: () => chat?.jumped(),
});
const { page, word, loading, canGoBack, canGoForward, notice, failed } = reading;

const chapter = computed(() => chapterAt(contents.value, { page: page.value, word: word.value }));
const progress = computed(() =>
  book.value ? Math.round(Math.min(Math.max((page.value / book.value.pages) * 100, 1), 100)) : 0,
);
const article = computed(() => (tab.value !== null && tab.value !== CHAT ? tab.value : null));
const showsArticles = computed(() => subject.value !== null || article.value !== null);
const sample = computed(() =>
  menu.value && page.value ? (words.value?.textContent ?? "").trim().slice(0, 200) : "",
);
const noticeText = computed(() => {
  if (!notice.value) return "";
  const { opened, place } = notice.value;
  const where = place.deviceName ? `the ${place.deviceName.toLowerCase()}` : "another device";
  const stopped = opened ? "stopped here" : `stopped on page ${place.page}`;
  return `You ${stopped} on ${where}, ${momentText(place.readAt)}.`;
});

/** False when the book got another text: its page is then shown anew. */
async function textIsCurrent(): Promise<boolean> {
  const version = await session
    .books()
    .version(code)
    .catch(() => null);
  // The first page may be shown before anything of the book is on the device.
  shownVersion ??= version;
  if (version === null || version === shownVersion) return true;
  void loadContents().catch(() => {});
  await reading.reload();
  return false;
}

function articleBy(id: string) {
  return articles.value.find((item) => String(item.id) === id);
}

/** The key of an answer kept on the device; null for an article that is not there any more. */
function lookupKey(id: string, onPage: number, ids: string): LookupKey | null {
  const user = language.value?.user_language;
  if (id === "0")
    return {
      page: onPage,
      words: ids,
      article: "translation",
      settings: [user, book.value?.language, language.value?.translator],
    };
  const chosen = articleBy(id);
  if (!chosen) return null;
  const { type, parameters } = chosen;
  return { page: onPage, words: ids, article: id, settings: [user, type, parameters] };
}

function mountParts(): void {
  viewport = new Viewport(
    {
      scroller: scroller.value as HTMLElement,
      words: words.value as HTMLElement,
      space: space.value as HTMLElement,
    },
    reading.scrolled,
    () => chat?.refresh(),
  );
  followUps = new FollowUps(connection, (id) => chatElements.get(id) ?? null);
  translate = new Translate({
    bookCode: code,
    page: () => page.value,
    viewport,
    connection,
    followUps,
    openArticle: () => article.value,
    content: (id) => contentElements.get(id) ?? null,
    async saved<T>(id: string, onPage: number, ids: string) {
      const key = lookupKey(id, onPage, ids);
      return key && session.books().lookup<T>(code, key);
    },
    save(id, onPage, ids, answer) {
      const key = lookupKey(id, onPage, ids);
      if (key) void session.books().saveLookup(code, key, answer).catch(() => {});
    },
    version: (id) =>
      (id === "0" ? language.value?.translator_version : articleBy(id)?.version) ?? null,
    onOldSettings: () => void session.askBoot(),
    onChange: selectionChanged,
    textIsCurrent,
  });
  chat = new BookChat((chatPane.value as { root: HTMLElement }).root, {
    connection,
    isOpen: () => tab.value === CHAT,
    bookCode: () => code,
    page: () => page.value,
    textEndPage: () => reading.textEndPage.value,
    visibleRange: () => viewport.visibleRange(),
    popupSelection: () => {
      const ids = translate.selection?.ids;
      return ids ? { first: ids[0], last: ids[ids.length - 1] } : null;
    },
    wordsUpTo: (last, count) => viewport.wordsUpTo(last, count),
    rangeText: (range) => viewport.rangeText(range),
    jump: (number, wordId) => reading.jump({ page: number, word: wordId }),
    back: async () => void (await reading.back()),
    textIsCurrent,
    meaningStatus: () => fetchMeaningStatus(connection, code),
    retryMeaning: () => retryMeaningSearch(connection, code),
    lookInside: (id, add) => startLookInside(connection, id, add),
    lookInsideStatus: (id) => fetchLookInside(connection, id),
  });
}

function selectionChanged(): void {
  selection.value = translate.selection;
  subject.value = translate.subject;
  // On a phone the panel takes the place of the text; on a computer it waits for the next word.
  if (!subject.value && article.value && !wide.value) tab.value = null;
  chat?.refresh();
}

/** Knows the book before it is opened; leaves when there is no such book. */
async function findBook(): Promise<boolean> {
  if (!library.books) {
    await library.openDevice();
    const listed = library.refresh();
    if (!book.value) await listed;
  }
  while (!book.value) {
    if (!library.failed) {
      const last = library.books?.find((item) => item.lastRead !== null);
      const known = code || !last ? "/library" : readerPath(last.code);
      await router.replace(known);
      return false;
    }
    await whenListed();
  }
  return true;
}

/** The library asks again by itself. */
function whenListed(): Promise<void> {
  const { signal } = closing;
  return new Promise((resolve, reject) => {
    const stop = watch(
      () => library.failed,
      (failed) => {
        if (failed) return;
        stop();
        resolve();
      },
    );
    signal.addEventListener("abort", () => {
      stop();
      reject(signal.reason);
    });
  });
}

function readerPath(bookCode: string) {
  return { path: "/reader", query: { "book-code": bookCode } };
}

async function openBook(): Promise<void> {
  if (!(await findBook())) return;
  void library.opened(code);
  const asked = Number(route.query["book-page-number"]);
  const target = Number.isInteger(asked) && asked > 0 ? asked : null;
  // Without them the text can still be read.
  void loadContents().catch(() => {});
  await nextTick();
  mountParts();
  // The address must not repeat the jump when the page is loaded anew.
  if (target !== null) watch(page, () => void router.replace(readerPath(code)), { once: true });
  await reading.open(viewport, target);
}

async function loadContents(): Promise<void> {
  const outline = await untilHad(connection, () => session.books().outline(code), closing.signal);
  contents.value = outline.contents;
}

function openTab(name: string): void {
  tab.value = tab.value === name && wide.value ? null : name;
}

function closePanel(): void {
  tab.value = null;
}

watch(tab, async (name) => {
  await nextTick();
  viewport?.fit();
  if (name && name !== CHAT) translate.openArticle(name);
  if (name && translate.popup) viewport.showBottom(translate.popup);
  if (name === CHAT) void chat?.checkMeaning();
  chat?.refresh();
});

// After the popup of the panel's word was moved by the panel: the marks on the screen changed.
watch([menu, wide, notice, () => session.online], async () => {
  await nextTick();
  viewport?.fit();
});

// Changed in another tab or on another device.
watch(
  () => articles.value.map(({ id, version }) => `${id} ${version}`),
  async (now, before) => {
    if (article.value && !articleBy(article.value)) tab.value = null;
    await nextTick();
    for (const item of now)
      if (!before.includes(item)) translate?.settingsChanged(item.split(" ")[0]);
  },
);

watch(settings.style, async () => {
  await nextTick();
  viewport?.realign();
  chat?.refresh();
});

watch(
  () => session.online,
  (online) => {
    chat?.setOnline(online);
    followUps?.setOnline(online);
  },
);

watch(menu, async (part) => {
  if (part !== null) return;
  await nextTick();
  menuButton?.focus();
});

watch(
  () => session.changes,
  () => void textIsCurrent(),
);

// The server's list came without the open book.
watch(book, (now, before) => {
  if (before && !now) void router.replace("/library");
});

let slowTimer: ReturnType<typeof setTimeout> | undefined;
watch(
  loading,
  (number) => {
    clearTimeout(slowTimer);
    slow.value = false;
    if (number !== null) slowTimer = setTimeout(() => (slow.value = true), SHOW_LOADING_MS);
  },
  { immediate: true },
);

watch(
  () => book.value?.title,
  (title) => {
    if (title) document.title = `${title} – Lexiflux`;
  },
  { immediate: true },
);

const links = {
  follow: (href: string) => void reading.followLink(href),
  openOutside: (url: string) => void window.open(url, "_blank", "noopener,noreferrer"),
};

let popupClosed = false;

function onMouseUp(event: MouseEvent): void {
  if (event.button !== 0) return;
  popupClosed = handleMouseUp(event, translate);
}

function onClick(event: MouseEvent): void {
  if (popupClosed) event.preventDefault();
  else handleClick(event, links);
  popupClosed = false;
}

function openMenu(part: MenuPart | "search", event: MouseEvent): void {
  menuButton = event.currentTarget as HTMLElement;
  menu.value = part;
}

function onKey(event: KeyboardEvent): void {
  if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey || menu.value) return;
  const target = event.target as Element;
  if (target.closest("input, textarea, select, .panel")) return;
  const onButton = target.closest("button, a") !== null;
  const { key } = event;
  if (key === "PageDown" || key === "ArrowRight" || (key === " " && !event.shiftKey && !onButton))
    void reading.next();
  else if (key === "PageUp" || key === "ArrowLeft" || (key === " " && !onButton))
    void reading.previous();
  else if (key === "Escape" && tab.value !== null) closePanel();
  else return;
  event.preventDefault();
}

async function jumpFromMenu(target: Target & { scroll?: number }): Promise<void> {
  menu.value = null;
  await reading.jump({ page: target.page, word: target.word, scroll: target.scroll });
}

/** The place this device had is what Back leads to after opening another device's. */
async function followNotice(): Promise<void> {
  const shown = notice.value;
  if (!shown) return;
  notice.value = null;
  if (shown.opened) await reading.back();
  else await reading.jump(shown.place);
}

function setElement(map: Map<string, HTMLElement>, id: string, element: unknown): void {
  if (element instanceof HTMLElement) map.set(id, element);
  else map.delete(id);
}

onMounted(() => {
  addEventListener("keydown", onKey);
  void openBook().catch(() => {});
});

onBeforeUnmount(() => {
  removeEventListener("keydown", onKey);
  closing.abort();
  clearTimeout(slowTimer);
  reading.close();
  if (!viewport) return;
  translate.leavePage();
  chat?.close();
  pictures.drop();
  viewport.destroy();
});
</script>

<template>
  <div class="reader" :class="wide ? 'wide' : 'narrow'">
    <div class="screen" :inert="menu !== null">
      <header v-if="wide" class="top">
        <RouterLink to="/library" class="library"><AppIcon name="back" />Library</RouterLink>
        <span class="line"></span>
        <button
          type="button"
          class="icon-button"
          aria-label="Back to previous place"
          :disabled="!canGoBack"
          @click="reading.back()"
        >
          <AppIcon name="undo" />
        </button>
        <button
          type="button"
          class="icon-button"
          aria-label="Forward"
          :disabled="!canGoForward"
          @click="reading.forward()"
        >
          <AppIcon name="redo" />
        </button>
        <button type="button" class="plain-button names" :disabled="!book" @click="openMenu('contents', $event)">
          <strong>{{ book?.title }}</strong>
          <span>{{ chapter }}</span>
          <AppIcon name="down" :size="18" />
        </button>
        <span class="gap"></span>
        <button type="button" class="plain-button" :disabled="!book" @click="openMenu('search', $event)">
          <AppIcon name="search" :size="20" />Search
        </button>
        <button type="button" class="plain-button" :disabled="!book" @click="openMenu('text', $event)">
          <AppIcon name="text" :size="20" />Text
        </button>
        <button
          type="button"
          class="icon-button"
          aria-label="Book menu"
          :disabled="!book"
          @click="openMenu('top', $event)"
        >
          <AppIcon name="more" />
        </button>
      </header>
      <header v-else class="top">
        <RouterLink to="/library" class="icon-button" aria-label="Library">
          <AppIcon name="back" />
        </RouterLink>
        <button type="button" class="plain-button names" :disabled="!book" @click="openMenu('top', $event)">
          <strong>{{ book?.title }}</strong>
          <span>{{ chapter }}</span>
        </button>
        <button
          type="button"
          class="icon-button"
          aria-label="Search in book"
          :disabled="!book"
          @click="openMenu('search', $event)"
        >
          <AppIcon name="search" />
        </button>
        <button
          type="button"
          class="icon-button"
          aria-label="Book menu"
          :disabled="!book"
          @click="openMenu('top', $event)"
        >
          <AppIcon name="more" />
        </button>
      </header>

      <p v-if="session.cannotSavePlace" class="warning" role="alert">
        This browser cannot save your place.
      </p>
      <p v-if="!session.online" class="offline" role="status">
        No connection.
        <template v-if="!session.cannotSavePlace">Your place is saved on this {{ device }}.</template>
      </p>
      <section v-if="notice" class="notice" role="status">
        <div>
          <p>{{ noticeText }}</p>
          <button type="button" class="icon-button" aria-label="Close" @click="notice = null">
            <AppIcon name="close" />
          </button>
        </div>
        <button v-if="notice.own" type="button" class="link" @click="followNotice">
          Go to page {{ notice.own.page }}, last read on this {{ device }}
        </button>
        <button v-else-if="!notice.opened" type="button" class="link" @click="followNotice">
          Go to page {{ notice.place.page }}
        </button>
      </section>

      <div class="body">
        <main>
          <!-- eslint-disable-next-line vuejs-accessibility/no-static-element-interactions -->
          <div
            id="book-page-scroller"
            ref="scroller"
            class="scroller"
            tabindex="0"
            aria-label="Text of the book"
            role="region"
            @mouseup="onMouseUp"
            @click="onClick"
          >
            <div
              id="words-container"
              ref="words"
              :lang="book?.language ?? undefined"
              :style="settings.style.value"
            ></div>
            <div ref="space"></div>
          </div>
          <p v-if="failed" class="wait" role="alert">
            This book cannot be opened now. <RouterLink to="/library">Back to the library</RouterLink>
          </p>
          <p v-else-if="slow && loading !== null" class="wait" role="status">
            <span class="spinner"></span>
            <template v-if="session.online">Page {{ loading }}…</template>
            <template v-else>Page {{ loading }} opens when the connection is back.</template>
          </p>
          <nav
            v-if="!wide && selection && !tab"
            class="bottom selected"
            aria-label="Selected word"
          >
            <!-- Its place is kept, so that the articles do not move under the finger. -->
            <button
              type="button"
              class="icon-button"
              :style="{ visibility: selection.canPlay ? 'visible' : 'hidden' }"
              aria-label="Play recording"
              @click="translate.playSelection()"
            >
              <span v-if="selection.waitingForSound" class="spinner"></span>
              <AppIcon v-else name="sound" />
            </button>
            <div class="tabs">
              <button
                v-for="item in articles"
                :key="item.id"
                type="button"
                class="tab"
                @click="openTab(String(item.id))"
              >
                {{ item.title }}
              </button>
            </div>
            <button
              type="button"
              class="send-button"
              aria-label="Chat about this word"
              @click="openTab(CHAT)"
            >
              <AppIcon name="chat" />
            </button>
          </nav>
          <nav v-else-if="wide || !tab" class="bottom" aria-label="Pages">
            <button
              id="prev-button"
              type="button"
              class="icon-button"
              aria-label="Previous page"
              @click="reading.previous()"
            >
              <AppIcon name="back" />
            </button>
            <button
              id="page-number"
              type="button"
              class="where"
              :aria-label="`Page ${page} of ${book?.pages}. Go to page`"
              :disabled="!page"
              @click="openMenu('page', $event)"
            >
              <span>{{ page ? `Page ${page} of ${book?.pages}` : "" }}</span>
              <span class="bar"><span :style="{ width: `${progress}%` }"></span></span>
            </button>
            <button
              id="next-button"
              type="button"
              class="icon-button"
              aria-label="Next page"
              @click="reading.next()"
            >
              <AppIcon name="forward" />
            </button>
            <button v-if="!wide" type="button" class="button chat-button" @click="openTab(CHAT)">
              <AppIcon name="chat" :size="20" />Chat
            </button>
          </nav>
        </main>

        <section v-show="tab" class="panel" aria-label="Reader panel">
          <div v-if="!wide" class="panel-tabs">
            <button
              type="button"
              class="tab"
              :class="{ chosen: tab === CHAT }"
              :aria-pressed="tab === CHAT"
              @click="openTab(CHAT)"
            >
              Chat
            </button>
            <div class="tabs">
              <template v-if="showsArticles">
                <button
                  v-for="item in articles"
                  :key="item.id"
                  type="button"
                  class="tab"
                  :class="{ chosen: tab === String(item.id) }"
                  :aria-pressed="tab === String(item.id)"
                  @click="openTab(String(item.id))"
                >
                  {{ item.title }}
                </button>
              </template>
            </div>
            <button type="button" class="icon-button" aria-label="Close panel" @click="closePanel">
              <AppIcon name="close" />
            </button>
          </div>
          <ChatPane v-show="tab === CHAT" ref="chatPane" />
          <div v-show="article" class="article">
            <div v-if="subject" class="about-word">
              <div>
                <h2 :lang="book?.language ?? undefined">{{ subject.text }}</h2>
                <p v-if="subject.translation">{{ subject.translation }}</p>
              </div>
              <button
                v-if="subject.canPlay"
                type="button"
                class="icon-button"
                aria-label="Play recording"
                @click="translate.playSelection()"
              >
                <span v-if="subject.waitingForSound" class="spinner"></span>
                <AppIcon v-else name="sound" />
              </button>
            </div>
            <p v-else class="none">Tap a word to see its articles.</p>
            <div
              v-for="(item, index) in articles"
              v-show="subject && tab === String(item.id)"
              :key="item.id"
              class="article-text"
            >
              <div
                :id="`lexical-content-${index + 1}`"
                :ref="(element) => setElement(contentElements, String(item.id), element)"
                class="lexical-content"
                :class="{ 'keep-line-breaks': item.keeps_line_breaks }"
              ></div>
              <div
                v-if="item.takes_follow_ups"
                :id="`lexical-chat-${index + 1}`"
                :ref="(element) => setElement(chatElements, String(item.id), element)"
                class="lexical-chat"
              ></div>
            </div>
          </div>
        </section>

        <nav v-if="wide" class="rail" aria-label="Reader panel tabs">
          <button
            type="button"
            :class="{ chosen: tab === CHAT }"
            :aria-pressed="tab === CHAT"
            @click="openTab(CHAT)"
          >
            <AppIcon name="chat" />Chat
          </button>
          <hr />
          <template v-if="showsArticles">
            <button
              v-for="item in articles"
              :key="item.id"
              type="button"
              :class="{ chosen: tab === String(item.id) }"
              :aria-pressed="tab === String(item.id)"
              @click="openTab(String(item.id))"
            >
              <AppIcon name="text" /><span>{{ item.title }}</span>
            </button>
          </template>
          <p v-else>Tap a word to see its articles.</p>
          <span class="gap"></span>
          <RouterLink v-if="session.online" :to="settingsUrl(book?.language)">
            <AppIcon name="settings" />Set up
          </RouterLink>
        </nav>
      </div>
    </div>

    <SearchMenu
      v-if="menu === 'search' && book"
      :title="book.title"
      :line="book.author"
      :code="code"
      :page="page"
      @close="menu = null"
      @go="jumpFromMenu({ page: $event, word: 0 })"
    />
    <BookMenu
      v-else-if="menu && menu !== 'search' && book"
      :book="book"
      :reading="reading"
      :contents="contents"
      :settings="settings"
      :sample="sample"
      :part="menu"
      @close="menu = null"
      @search="menu = 'search'"
      @back="(menu = null), reading.back()"
      @forward="(menu = null), reading.forward()"
      @jump="jumpFromMenu"
    />
  </div>
</template>

<style scoped>
.screen {
  display: flex;
  flex-direction: column;
  height: 100vh;
  height: 100dvh;
  overflow: hidden;
}

.top {
  display: flex;
  flex: none;
  align-items: center;
  padding: 6px 4px;
}

.wide .top {
  gap: 4px;
  padding: 8px 12px;
  border-bottom: 1px solid var(--line);
}

.library {
  display: flex;
  align-items: center;
  gap: 4px;
  min-height: 44px;
  padding: 0 12px 0 6px;
  color: var(--ink);
  font-weight: 600;
  text-decoration: none;
}

.line {
  width: 1px;
  height: 24px;
  background: var(--line);
}

.gap {
  flex: 1;
}

.plain-button {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 44px;
  padding: 0 12px;
  border: 0;
  background: transparent;
  cursor: pointer;
}

.names {
  min-width: 0;
  padding: 0 10px;
  text-align: left;
}

.narrow .names {
  flex: 1;
  flex-direction: column;
  align-items: stretch;
  justify-content: center;
  gap: 0;
  padding: 0;
}

.names > :is(strong, span) {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.names strong {
  font-weight: 600;
}

.names span,
.names svg {
  color: var(--muted);
}

.narrow .names strong {
  line-height: 20px;
}

.narrow .names span {
  font-size: 14px;
  line-height: 18px;
}

.offline,
.warning {
  flex: none;
  margin: 0;
  padding: 10px 16px;
  background: var(--ink);
  color: #fff;
  font-size: 15px;
  line-height: 20px;
}

.warning {
  background: #a5281b;
  font-weight: 600;
}

.notice {
  display: flex;
  flex: none;
  flex-direction: column;
  padding: 12px 8px 12px 16px;
  background: var(--accent);
}

.notice div {
  display: flex;
  align-items: center;
}

.notice p {
  flex: 1;
  margin: 0;
  line-height: 22px;
}

.link {
  align-self: flex-start;
  min-height: 44px;
  padding: 0;
  border: 0;
  background: transparent;
  font-weight: 600;
  text-align: left;
  text-decoration: underline;
  text-underline-offset: 4px;
  cursor: pointer;
}

.body {
  display: flex;
  flex: 1;
  min-height: 0;
}

.narrow .body {
  flex-direction: column;
}

main {
  position: relative;
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  background: var(--surface);
}

.scroller {
  flex: 1;
  min-height: 0;
  padding: 0 22px;
  overflow: hidden auto;
  overflow-anchor: none;
  /* Whatever style a book has, it stays in here. */
  contain: paint;
  outline-offset: -3px;
}

.wide .scroller {
  padding: 0 32px;
}

#words-container {
  padding: 10px 0 24px;
  line-height: 1.6;
}

.wide #words-container {
  padding: 36px 0;
  line-height: 1.65;
}

.wait {
  position: absolute;
  top: 16px;
  left: 50%;
  display: flex;
  align-items: center;
  gap: 8px;
  width: max-content;
  max-width: calc(100% - 32px);
  margin: 0;
  padding: 10px 16px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--page);
  transform: translateX(-50%);
}

.bottom {
  display: flex;
  flex: none;
  align-items: center;
  gap: 6px;
  padding: 8px 12px calc(14px + env(safe-area-inset-bottom));
  border-top: 1px solid var(--line);
}

.wide .bottom {
  gap: 12px;
  padding: 8px 16px;
}

.selected {
  gap: 0;
  padding-left: 6px;
}

.where {
  display: flex;
  flex: 1;
  flex-direction: column;
  justify-content: center;
  gap: 6px;
  min-width: 0;
  min-height: 48px;
  padding: 0;
  border: 0;
  background: transparent;
  font-size: 15px;
  cursor: pointer;
}

.wide .where {
  flex-direction: row;
  align-items: center;
  justify-content: flex-start;
  gap: 12px;
  white-space: nowrap;
}

.bar {
  width: 100%;
  height: 4px;
  border-radius: 2px;
  background: var(--line);
}

.bar span {
  display: block;
  min-width: 4px;
  height: 4px;
  border-radius: 2px;
  background: var(--link);
}

.chat-button {
  padding: 0 16px;
  border: 0;
}

.tabs {
  display: flex;
  flex: 1;
  gap: 2px;
  min-width: 0;
  overflow-x: auto;
}

.tab {
  flex: none;
  min-height: 44px;
  padding: 0 13px;
  border: 0;
  border-radius: 10px;
  background: transparent;
  font-size: 15px;
  font-weight: 600;
  white-space: nowrap;
  cursor: pointer;
}

.tab.chosen {
  background: var(--accent);
}

.panel {
  display: flex;
  flex-direction: column;
  min-height: 0;
  background: var(--surface);
}

.narrow .panel {
  flex: none;
  height: min(520px, 62%);
  border-top: 2px solid var(--ink);
}

.wide .panel {
  flex: 0 1 440px;
  min-width: 300px;
  border-left: 1px solid var(--line);
}

.panel-tabs {
  display: flex;
  flex: none;
  align-items: center;
  padding: 6px 4px 6px 10px;
  border-bottom: 1px solid var(--line);
}

.article {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 0;
  overflow-y: auto;
}

.about-word {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 16px 16px 12px;
}

.about-word > div {
  flex: 1;
  min-width: 0;
}

.about-word .icon-button {
  border: 1px solid var(--line);
}

h2 {
  margin: 0;
  font-family: var(--serif);
  font-size: 26px;
  line-height: 32px;
  overflow-wrap: anywhere;
}

.about-word p {
  margin: 0;
  color: var(--muted);
  font-size: 15px;
}

.none {
  margin: 0;
  padding: 16px;
  color: var(--muted);
}

.article-text {
  display: flex;
  flex: 1;
  flex-direction: column;
}

.lexical-content {
  padding: 0 16px 16px;
}

.rail {
  display: flex;
  flex: none;
  flex-direction: column;
  gap: 4px;
  padding: 10px 8px;
  overflow-y: auto;
  border-left: 1px solid var(--line);
}

.rail :is(button, a) {
  display: flex;
  flex: none;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 4px;
  width: 76px;
  min-height: 64px;
  padding: 4px;
  border: 0;
  border-radius: 12px;
  background: transparent;
  color: var(--ink);
  font-size: 14px;
  font-weight: 600;
  text-decoration: none;
  overflow-wrap: anywhere;
  cursor: pointer;
}

.rail .chosen {
  background: var(--accent);
}

.rail hr {
  width: 60px;
  height: 1px;
  margin: 6px 8px;
  border: 0;
  background: var(--line);
}

.rail p {
  width: 68px;
  margin: 4px;
  color: var(--muted);
  font-size: 14px;
  line-height: 18px;
}
</style>

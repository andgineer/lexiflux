<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, useTemplateRef } from "vue";
import AppIcon from "../components/AppIcon.vue";
import { momentText } from "../lastRead";
import { deviceName } from "../places/background";
import type { DevicePlace } from "../places/place";
import type { Chapter, Target } from "../books/types";
import type { LibraryItem } from "../stores/library";
import { useSession } from "../stores/session";
import { settingsUrl } from "../settingsUrl";
import { retryUnreachable } from "./connection";
import MenuShell from "./MenuShell.vue";
import type { useReaderSettings } from "./readerSettings";
import type { Reading } from "./reading";
import TextSettings from "./TextSettings.vue";
import { useConnection } from "./useConnection";

export type MenuPart = "top" | "contents" | "page" | "text";

const { book, reading, contents, part } = defineProps<{
  book: LibraryItem;
  reading: Reading;
  contents: Chapter[];
  settings: ReturnType<typeof useReaderSettings>;
  sample: string;
  /** Where the menu opens. */
  part: MenuPart;
}>();
const emit = defineEmits<{
  close: [];
  search: [];
  back: [];
  forward: [];
  jump: [target: Target & { scroll?: number }];
}>();

const session = useSession();
const connection = useConnection();
const device = deviceName().toLowerCase();
const places = shallowRef<DevicePlace[]>([]);
const missingPictures = ref<number | null>(null);
const savingPictures = ref(false);
const goTo = ref("");
const menu = useTemplateRef<HTMLElement>("menu");
const closing = new AbortController();

const unsent = computed(() => session.changes >= 0 && session.places().isUnsent(book.code));
const { canGoBack, canGoForward, page } = reading;

function isOwn(place: DevicePlace): boolean {
  return session.places().isOwn(book.code, place);
}

function momentOf(place: DevicePlace): string {
  const text = momentText(place.readAt);
  return text[0].toUpperCase() + text.slice(1);
}

async function countPictures(): Promise<void> {
  const text = await session.books().text(book.code);
  missingPictures.value = text?.pictures.length
    ? (await session.books().missingPictures(book.code)).length
    : null;
}

async function savePictures(): Promise<void> {
  savingPictures.value = true;
  try {
    const save = () => session.books().savePictures(book.code);
    missingPictures.value = await retryUnreachable(connection, save, closing.signal);
  } catch {
    // The menu is closed, or the pictures cannot be had: the count below says what is missing.
  }
  savingPictures.value = false;
}

function submitPage(): void {
  const number = Math.round(Number(goTo.value));
  if (!goTo.value.trim() || !Number.isFinite(number)) return;
  emit("jump", { page: Math.min(Math.max(number, 1), book.pages), word: 0 });
}

onMounted(async () => {
  void session.places().devices(book.code).then((all) => (places.value = all));
  void countPictures().catch(() => {});
  await nextTick();
  const opened = menu.value?.querySelector<HTMLElement>(`[data-part="${part}"]`);
  opened?.scrollIntoView({ block: part === "page" ? "center" : "start" });
  if (part === "page") opened?.querySelector("input")?.focus();
});
onBeforeUnmount(() => closing.abort());
</script>

<template>
  <MenuShell :title="book.title" :line="book.author" close-label="Close menu" @close="emit('close')">
    <div ref="menu" class="menu">
      <nav aria-label="Reading history">
        <button type="button" class="button light" :disabled="!canGoBack" @click="emit('back')">
          <AppIcon name="undo" :size="20" />Back
        </button>
        <button
          type="button"
          class="button light"
          :disabled="!canGoForward"
          @click="emit('forward')"
        >
          <AppIcon name="redo" :size="20" />Forward
        </button>
        <button type="button" class="button light" @click="emit('search')">
          <AppIcon name="search" :size="20" />Search
        </button>
      </nav>

      <section v-if="places.length" aria-labelledby="menu-places">
        <h2 id="menu-places">Where you stopped</h2>
        <div class="card">
          <button
            v-for="place in places"
            :key="`${place.device} ${place.moveId}`"
            type="button"
            class="row"
            @click="emit('jump', place)"
          >
            <span class="what">
              <span>{{ isOwn(place) ? `This ${device}` : place.deviceName || "Another device" }}</span>
              <small
                >{{ momentOf(place)
                }}<template v-if="isOwn(place) && unsent"> · not sent yet</template></small
              >
            </span>
            <strong>Page {{ place.page }}</strong>
            <AppIcon name="forward" :size="18" class="arrow" />
          </button>
        </div>
        <p class="note">Each device keeps its own place, so none replaces another.</p>
      </section>

      <section aria-labelledby="menu-device">
        <h2 id="menu-device">On this {{ device }}</h2>
        <div class="card">
          <div class="row">
            <AppIcon v-if="book.saved" name="check" />
            <span class="what">
              <template v-if="book.saved">
                <span>Text saved</span>
                <small>Opens with no connection</small>
              </template>
              <template v-else-if="book.noRoom">
                <span>Text not saved</span>
                <small>There is no room for it on this {{ device }}</small>
              </template>
              <template v-else>
                <span>Saving the text: {{ book.saving ?? 0 }}%</span>
                <small>{{ session.online ? "Goes on by itself" : "Goes on when the connection is back" }}</small>
              </template>
            </span>
          </div>
          <div v-if="missingPictures !== null" class="row">
            <AppIcon v-if="missingPictures === 0" name="check" />
            <span class="what" role="status">
              <span>{{ missingPictures === 0 ? "Pictures saved" : "Pictures" }}</span>
              <small v-if="missingPictures === 0">Shown with no connection</small>
              <small v-else-if="savingPictures && !session.online">
                Saving goes on when the connection is back
              </small>
              <small v-else-if="savingPictures">Saving…</small>
              <small v-else>Saved on Wi-Fi, or now</small>
            </span>
            <button
              v-if="missingPictures > 0"
              type="button"
              class="button light small"
              :disabled="savingPictures"
              @click="savePictures"
            >
              Save now
            </button>
          </div>
        </div>
      </section>

      <section v-if="contents.length" data-part="contents" aria-labelledby="menu-contents">
        <h2 id="menu-contents">Contents</h2>
        <div class="card">
          <button
            v-for="(chapter, index) in contents"
            :key="index"
            type="button"
            class="row"
            @click="emit('jump', { page: chapter.page, word: chapter.word })"
          >
            <span class="what" :lang="book.language ?? undefined">{{ chapter.title }}</span>
            <span class="page">p. {{ chapter.page }}</span>
            <AppIcon name="forward" :size="18" class="arrow" />
          </button>
        </div>
      </section>

      <form class="go" data-part="page" @submit.prevent="submitPage">
        <label>
          Go to page, 1 to {{ book.pages }}
          <input
            v-model="goTo"
            type="text"
            inputmode="numeric"
            autocomplete="off"
            enterkeyhint="go"
            :placeholder="String(page)"
          />
        </label>
        <button type="submit" class="button light">Go</button>
      </form>

      <TextSettings
        data-part="text"
        :settings="settings"
        :language="book.language"
        :sample="sample"
      />

      <div v-if="session.online" class="card">
        <RouterLink class="row" :to="`/library/edit/${book.id}`">
          <AppIcon name="edit" />
          <span class="what">Edit title, author, language</span>
          <AppIcon name="forward" :size="18" class="arrow" />
        </RouterLink>
        <RouterLink class="row" :to="settingsUrl(book.language)">
          <AppIcon name="settings" />
          <span class="what">Settings for {{ book.languageName ?? "your" }} books</span>
          <AppIcon name="forward" :size="18" class="arrow" />
        </RouterLink>
      </div>
    </div>
  </MenuShell>
</template>

<style scoped>
.menu {
  display: contents;
}

nav {
  display: flex;
  gap: 8px;
}

.button.light {
  border-color: var(--border);
  background: var(--surface);
  color: var(--ink);
}

.button.light:disabled {
  color: var(--muted);
  background: transparent;
}

nav .button {
  flex: 1;
  padding: 0 6px;
  font-size: 15px;
}

.button.small {
  min-height: 44px;
  padding: 0 12px;
  font-size: 15px;
}

section {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

h2 {
  margin: 0;
  padding: 0 4px;
  color: var(--muted);
  font-size: 15px;
  font-weight: 600;
  line-height: 20px;
}

.what {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
  font-weight: 500;
  line-height: 22px;
  overflow-wrap: anywhere;
}

small {
  color: var(--muted);
  font-size: 14px;
  font-weight: 400;
  line-height: 19px;
}

.row strong {
  font-weight: 600;
  white-space: nowrap;
}

.arrow {
  color: var(--muted);
}

.page {
  color: var(--muted);
  font-size: 15px;
}

.note {
  margin: 0;
  padding: 0 4px;
  color: var(--muted);
  font-size: 14px;
  line-height: 20px;
}

.go {
  display: flex;
  align-items: flex-end;
  gap: 8px;
}

.go label {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 6px;
  font-size: 15px;
  font-weight: 600;
}

.go input {
  width: 100%;
  height: 48px;
  padding: 0 12px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--surface);
  font-size: 16px;
  font-weight: 400;
}

.go .button {
  width: 72px;
}
</style>

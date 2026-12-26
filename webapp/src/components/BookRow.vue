<script setup lang="ts">
import { computed } from "vue";
import type { LibraryItem } from "../stores/library";
import { lastReadText } from "../lastRead";
import AppIcon from "./AppIcon.vue";

const { book, href, online } = defineProps<{ book: LibraryItem; href: string; online: boolean }>();
defineEmits<{ open: [event: MouseEvent] }>();

const readable = computed(() => online || book.saved);

const onDevice = computed(() => {
  if (book.saved) return "Saved";
  if (!online) return "Not saved, needs a connection";
  if (book.noRoom) return "Not saved, no room on this device";
  return book.saving === null ? null : `Saving ${book.saving}%`;
});

const details = computed(() =>
  [
    book.author,
    ...(online ? [book.languageName, lastReadText(book.lastRead)] : []),
    onDevice.value,
  ].filter(Boolean),
);
</script>

<template>
  <li :class="{ online, unavailable: !readable }">
    <component
      :is="readable ? 'a' : 'div'"
      class="book"
      :href="readable ? href : undefined"
      @click="readable && $emit('open', $event)"
    >
      <span class="text">
        <span class="title" :lang="book.language ?? undefined">{{ book.title }}</span>
        <span class="details">{{ details.join(" · ") }}</span>
      </span>
      <span class="progress">
        {{ book.percent }}%
        <span v-if="online" class="bar"><span :style="{ width: `${book.percent}%` }"></span></span>
      </span>
      <AppIcon v-if="!online && readable" class="arrow" name="forward" :size="18" />
      <span v-else-if="!online" class="arrow"></span>
    </component>
    <RouterLink
      v-if="online"
      class="icon-button"
      :to="`/library/edit/${book.id}`"
      :aria-label="`Edit ${book.title}`"
    >
      <AppIcon name="more" />
    </RouterLink>
  </li>
</template>

<style scoped>
li {
  display: flex;
  align-items: center;
  border-bottom: 1px solid var(--line);
  background: var(--surface);
}

li.online {
  padding-right: 4px;
}

li.unavailable {
  background: var(--page);
}

.book {
  display: flex;
  flex: 1;
  align-items: center;
  gap: 12px;
  min-width: 0;
  padding: 12px 16px;
  color: var(--ink);
  text-decoration: none;
}

.online .book {
  gap: 8px;
  padding-right: 0;
}

.unavailable .book {
  color: var(--muted);
}

.text {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
  overflow-wrap: anywhere;
}

.title {
  font: 19px/24px var(--serif);
}

.details {
  color: var(--muted);
  font-size: 14px;
  line-height: 19px;
}

.progress {
  flex: none;
  font-size: 14px;
}

.online .progress {
  display: flex;
  flex-direction: column;
  gap: 5px;
  align-items: flex-end;
  width: 54px;
}

.bar {
  width: 100%;
  height: 4px;
  border-radius: 2px;
  background: var(--line);
}

.bar > span {
  display: block;
  height: 4px;
  border-radius: 2px;
  background: var(--link);
}

.arrow {
  flex: none;
  width: 18px;
  color: var(--muted);
}
</style>

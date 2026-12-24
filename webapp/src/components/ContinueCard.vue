<script setup lang="ts">
import { computed } from "vue";
import type { LibraryItem } from "../stores/library";
import AppIcon from "./AppIcon.vue";

const { book } = defineProps<{ book: LibraryItem }>();

const where = computed(() => {
  const page = `page ${book.place?.page ?? 1} of ${book.pages}`;
  const chapter = book.place?.chapter;
  return chapter ? `${chapter}, ${page}` : page[0].toUpperCase() + page.slice(1);
});
</script>

<template>
  <a class="card">
    <span class="label">Continue reading</span>
    <span class="title" :lang="book.language ?? undefined">{{ book.title }}</span>
    <span class="where">
      <span>{{ where }}</span>
      <AppIcon name="forward" />
    </span>
  </a>
</template>

<style scoped>
.card {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 18px;
  border-radius: 16px;
  background: var(--accent);
  color: var(--ink);
  text-decoration: none;
}

.card:hover {
  color: var(--ink);
}

.label {
  font-size: 15px;
  font-weight: 600;
}

.title {
  font: 30px/36px var(--serif);
  overflow-wrap: anywhere;
}

.where {
  display: flex;
  align-items: center;
  gap: 4px;
  font-size: 15px;
}

.where > span {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
}
</style>

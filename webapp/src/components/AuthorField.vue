<script setup lang="ts">
import { onBeforeUnmount, ref, useTemplateRef } from "vue";
import { getJson } from "../api";
import { useSession } from "../stores/session";
import FormField from "./FormField.vue";

const ASK_AFTER_MS = 300;

defineProps<{ error?: string }>();
const author = defineModel<string>({ required: true });

const session = useSession();
const field = useTemplateRef<HTMLInputElement>("field");
const found = ref<{ authors: string[]; more: boolean } | null>(null);
let timer: ReturnType<typeof setTimeout> | undefined;
let last = 0;

function suggest(event: Event): void {
  clearTimeout(timer);
  const number = ++last;
  // The model still has the text before this event.
  const query = (event.target as HTMLInputElement).value.trim();
  if (!query) {
    found.value = null;
    return;
  }
  timer = setTimeout(async () => {
    const url = `/api/search-authors/?author=${encodeURIComponent(query)}`;
    const answer = await session
      .request(() => getJson<{ authors: string[]; more: boolean }>(url))
      // Only a help: the name can be typed without it.
      .catch(() => null);
    if (number === last) found.value = answer;
  }, ASK_AFTER_MS);
}

function choose(name: string): void {
  close();
  author.value = name;
  field.value?.focus();
}

function close(): void {
  clearTimeout(timer);
  last++;
  found.value = null;
}

onBeforeUnmount(close);
</script>

<template>
  <div class="field" @keydown.esc="close">
    <FormField v-slot="{ control }" label="Author" :error="error">
      <input
        ref="field"
        v-model="author"
        v-bind="control"
        type="text"
        autocomplete="off"
        @input="suggest"
      />
    </FormField>
    <ul v-if="found?.authors.length" class="card" aria-label="Known authors">
      <li v-for="name in found.authors" :key="name">
        <button type="button" class="row" @click="choose(name)">{{ name }}</button>
      </li>
    </ul>
    <p class="note" role="status">
      <template v-if="found?.more">And more: type further to see them.</template>
      <template v-else-if="found && !found.authors.length">No known author with this name.</template>
    </p>
  </div>
</template>

<style scoped>
ul {
  max-height: 232px;
  margin: 0;
  padding: 0;
  overflow-y: auto;
  list-style: none;
}

.row {
  min-height: 44px;
}

.note:empty {
  display: none;
}
</style>

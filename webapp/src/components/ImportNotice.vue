<script setup lang="ts">
import { useImports } from "../stores/imports";
import { useSession } from "../stores/session";
import AppIcon from "./AppIcon.vue";

const session = useSession();
const imports = useImports();
imports.resume();
</script>

<template>
  <p v-if="imports.running" class="import" role="status">
    <span>
      Adding {{ imports.running.name }}…
      <template v-if="!session.online">It goes on when the connection is back.</template>
    </span>
  </p>
  <p v-else-if="imports.added" class="import" role="status">
    <span>
      {{ imports.added.name }} is added.
      <RouterLink :to="`/library/edit/${imports.added.book}?added`">
        Check its title and author
      </RouterLink>
    </span>
    <button type="button" class="icon-button" aria-label="Dismiss" @click="imports.dismiss">
      <AppIcon name="close" />
    </button>
  </p>
  <p v-else-if="imports.failure" class="import" role="alert">
    <span>
      {{ imports.failure.name }} is not added. {{ imports.failure.error }}
      <RouterLink to="/library/add">Back to adding it</RouterLink>
    </span>
    <button type="button" class="icon-button" aria-label="Dismiss" @click="imports.dismiss">
      <AppIcon name="close" />
    </button>
  </p>
</template>

<style scoped>
.import {
  display: flex;
  align-items: center;
  margin: 0;
  padding: 8px 6px 8px 16px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--surface);
}

.import > span {
  flex: 1;
  min-width: 0;
  padding: 6px 0;
  overflow-wrap: anywhere;
}
</style>

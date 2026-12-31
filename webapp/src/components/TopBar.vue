<script setup lang="ts">
import { computed } from "vue";
import { useRoute } from "vue-router";
import { useLibrary } from "../stores/library";
import { useSession } from "../stores/session";
import { settingsUrl } from "../settingsUrl";

const route = useRoute();
const session = useSession();
const library = useLibrary();
defineProps<{ compact?: boolean }>();

const tabs = computed(() => [
  { label: "Library", path: "/library", chosen: route.path === "/" || route.path.startsWith("/library") },
  { label: "Export words", path: "/export", chosen: route.path === "/export" },
  { label: "Settings", path: "/settings", chosen: route.path.startsWith("/settings") },
  { label: "About", path: "/about", chosen: route.path === "/about" },
]);
</script>

<template>
  <nav aria-label="Main" :class="{ compact }">
    <strong v-if="!compact">Lexiflux</strong>
    <template v-for="{ path, label, chosen } in tabs" :key="path">
      <RouterLink
        v-if="session.online || path === '/library'"
        :to="path === '/settings' && !compact ? settingsUrl(library.books?.[0]?.language) : path"
        class="tab"
        :class="{ chosen }"
      >{{ label }}</RouterLink>
      <button v-else type="button" class="tab off" disabled>{{ label }}</button>
    </template>
  </nav>
</template>

<style scoped>
nav {
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 10px 24px;
  border-bottom: 1px solid var(--line);
  background: var(--surface);
}

.compact {
  justify-content: space-evenly;
  flex-wrap: wrap;
  gap: 0;
  padding: 0 4px;
}

.compact .tab {
  padding: 0 4px;
  font-size: 14px;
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
  border: none;
  background: transparent;
  color: var(--muted);
}
</style>

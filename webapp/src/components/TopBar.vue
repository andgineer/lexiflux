<script setup lang="ts">
import { useRoute } from "vue-router";
import { useLibrary } from "../stores/library";
import { useSession } from "../stores/session";
import { settingsUrl } from "../settingsUrl";

const route = useRoute();
const session = useSession();
const library = useLibrary();
const inSettings = route.path.startsWith("/settings");
</script>

<template>
  <header>
    <strong>Lexiflux</strong>
    <RouterLink to="/library" class="tab" :class="{ chosen: !inSettings }">Library</RouterLink>
    <RouterLink
      v-if="session.online"
      :to="settingsUrl(library.books?.[0]?.language)"
      class="tab"
      :class="{ chosen: inSettings }"
    >
      Settings
    </RouterLink>
    <span v-else class="tab off">Settings</span>
  </header>
</template>

<style scoped>
header {
  display: flex;
  align-items: center;
  gap: 4px;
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
</style>

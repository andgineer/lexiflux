<script setup lang="ts">
import { onBeforeUnmount, watch } from "vue";
import { RouterView, useRoute } from "vue-router";
import AppIcon from "../components/AppIcon.vue";
import TopBar from "../components/TopBar.vue";
import { useSession } from "../stores/session";
import { useWide } from "../useWide";
import { useOverview } from "./overview";

const route = useRoute();
const session = useSession();
const menu = useOverview();
const wide = useWide();

watch(() => route.path, menu.ask, { immediate: true });
onBeforeUnmount(menu.stop);

function isIn(address: string): boolean {
  return route.path === address || route.path.startsWith(`${address}/`);
}
</script>

<template>
  <div :class="{ wide }">
    <TopBar v-if="wide" />
    <p v-if="!session.online" class="no-connection" role="status">
      No connection. Settings can be changed only with one. What you entered stays here.
    </p>
    <div class="columns">
      <nav v-if="wide" aria-label="Settings">
        <h2>Languages you read</h2>
        <RouterLink
          v-for="{ code, name } in menu.overview?.languages"
          :key="code"
          :to="`/settings/language/${code}`"
          :class="{ chosen: isIn(`/settings/language/${code}`) }"
        >
          {{ name }}
        </RouterLink>
        <RouterLink to="/settings/language" :class="{ chosen: route.path === '/settings/language' }">
          <AppIcon name="add" :size="20" />Another language
        </RouterLink>
        <h2>Connections</h2>
        <RouterLink to="/settings/ai-keys" :class="{ chosen: isIn('/settings/ai-keys') }">
          <AppIcon name="key" :size="20" />AI keys
        </RouterLink>
        <RouterLink to="/settings/anki" :class="{ chosen: isIn('/settings/anki') }">
          <AppIcon name="cards" :size="20" />Anki
        </RouterLink>
        <RouterLink to="/settings/export" :class="{ chosen: isIn('/settings/export') }">
          <AppIcon name="export" :size="20" />Export words
        </RouterLink>
        <h2>App</h2>
        <RouterLink to="/library/my-language">
          <AppIcon name="person" :size="20" />My language
        </RouterLink>
        <RouterLink to="/settings/about" :class="{ chosen: isIn('/settings/about') }">
          <AppIcon name="about" :size="20" />About
        </RouterLink>
      </nav>
      <main>
        <RouterView v-slot="{ Component }">
          <component :is="Component" :key="route.path" />
        </RouterView>
      </main>
    </div>
  </div>
</template>

<style scoped>
.wide .columns {
  display: flex;
  gap: 32px;
  max-width: 1180px;
  margin: 0 auto;
  padding: 24px 16px;
}

nav {
  display: flex;
  flex: 0 0 210px;
  flex-direction: column;
  gap: 2px;
}

nav h2 {
  margin: 0;
  padding: 12px 14px 4px;
  color: var(--muted);
  font-size: 14px;
  font-weight: 600;
}

nav a {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 44px;
  padding: 0 14px;
  border-radius: 10px;
  color: var(--ink);
  font-weight: 500;
  text-decoration: none;
}

nav a.chosen {
  background: var(--accent);
  font-weight: 600;
}

main {
  flex: 1;
  min-width: 0;
}
</style>

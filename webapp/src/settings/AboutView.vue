<script setup lang="ts">
import { computed } from "vue";
import { useSession } from "../stores/session";
import SettingsScreen from "./SettingsScreen.vue";

const session = useSession();
const guideUrl = computed(() => {
  const path = session.boot?.user_language === "ru" ? "ru/" : "";
  return `https://andgineer.github.io/lexiflux/${path}`;
});
</script>

<template>
  <SettingsScreen title="About Lexiflux" up="/library">
    <p>Version {{ session.boot?.version }}</p>
    <p>Lexiflux is an AI companion that helps you learn languages by reading books.</p>
    <p><a :href="guideUrl" target="_blank" rel="noopener">User Guide</a></p>
  </SettingsScreen>
</template>

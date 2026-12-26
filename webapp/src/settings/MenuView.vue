<script setup lang="ts">
import { computed, watch } from "vue";
import { useRouter } from "vue-router";
import AppIcon from "../components/AppIcon.vue";
import { useWide } from "../useWide";
import { type AnkiState, useAnki } from "./anki";
import { syncText } from "./syncText";
import { useOverview } from "./overview";
import SettingsScreen from "./SettingsScreen.vue";
import { useAnswer } from "./useWork";

const router = useRouter();
const wide = useWide();
const menu = useOverview();
const anki = useAnki();
const { answer, ask } = useAnswer<AnkiState>(() => "/api/anki");

// The menu is beside every screen there, so it is none by itself.
watch(
  [wide, () => menu.overview],
  () => {
    if (wide.value && menu.overview)
      void router.replace(`/settings/language/${menu.overview.last_language}`);
  },
  { immediate: true },
);
void ask().then((isNew) => {
  if (isNew && answer.value) anki.show(answer.value);
});

const ankiLine = computed(() => {
  if (!anki.state) return "";
  if (!anki.state.login) return "Not connected";
  return ["Connected", syncText(anki.state.sync)].filter(Boolean).join(", ");
});

function languageLine(userLanguage: string | null, articles: number): string {
  const count = `${articles} ${articles === 1 ? "article" : "articles"}`;
  return userLanguage ? `Translated to ${userLanguage}, ${count}` : count;
}
</script>

<template>
  <SettingsScreen title="Settings" up="/library">
    <section class="group">
      <h2>Languages you read</h2>
      <div class="card">
        <p v-if="!menu.overview" class="row note" role="status">Loading the languages…</p>
        <RouterLink
          v-for="language in menu.overview?.languages"
          :key="language.code"
          class="row"
          :to="`/settings/language/${language.code}`"
        >
          <span class="what">
            {{ language.name }}
            <small>{{ languageLine(language.user_language, language.articles) }}</small>
          </span>
          <AppIcon name="forward" :size="18" class="arrow" />
        </RouterLink>
        <RouterLink class="row" to="/settings/language">
          <AppIcon name="add" /><span class="what">Another language</span>
          <AppIcon name="forward" :size="18" class="arrow" />
        </RouterLink>
      </div>
    </section>
    <section class="group">
      <h2>Connections</h2>
      <div class="card">
        <RouterLink class="row" to="/settings/ai-keys">
          <AppIcon name="key" />
          <span class="what">
            AI keys
            <small v-if="menu.overview">
              {{ menu.overview.keys.set }} of {{ menu.overview.keys.total }} set
            </small>
          </span>
          <AppIcon name="forward" :size="18" class="arrow" />
        </RouterLink>
        <RouterLink class="row" to="/settings/anki">
          <AppIcon name="cards" />
          <span class="what">Anki <small v-if="ankiLine">{{ ankiLine }}</small></span>
          <AppIcon name="forward" :size="18" class="arrow" />
        </RouterLink>
        <RouterLink class="row" to="/settings/export">
          <AppIcon name="export" />
          <span class="what">Export words <small>To Anki or a CSV file</small></span>
          <AppIcon name="forward" :size="18" class="arrow" />
        </RouterLink>
      </div>
    </section>
    <section class="group">
      <h2>App</h2>
      <div class="card">
        <RouterLink class="row" to="/library/my-language">
          <AppIcon name="person" /><span class="what">My language</span>
          <AppIcon name="forward" :size="18" class="arrow" />
        </RouterLink>
        <RouterLink class="row" to="/settings/about">
          <AppIcon name="about" /><span class="what">About Lexiflux</span>
          <AppIcon name="forward" :size="18" class="arrow" />
        </RouterLink>
      </div>
    </section>
  </SettingsScreen>
</template>

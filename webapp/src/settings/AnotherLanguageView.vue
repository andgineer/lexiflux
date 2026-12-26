<script setup lang="ts">
import { computed, ref } from "vue";
import { useRouter } from "vue-router";
import FormField from "../components/FormField.vue";
import { useOverview } from "./overview";
import SettingsScreen from "./SettingsScreen.vue";

const router = useRouter();
const menu = useOverview();
const chosen = ref("");

const others = computed(() => {
  const known = new Set(menu.overview?.languages.map(({ code }) => code));
  return menu.overview?.all_languages.filter(({ code }) => !known.has(code));
});

function open(): void {
  if (chosen.value) void router.replace(`/settings/language/${chosen.value}`);
}
</script>

<template>
  <SettingsScreen title="Another language" nested>
    <p>
      A language gets its settings with its first book. Choose one here to set it up before that.
    </p>
    <p v-if="!others" class="note" role="status">Loading the languages…</p>
    <form v-else class="form" @submit.prevent="open">
      <FormField v-slot="{ control }" label="Language of the books">
        <select v-model="chosen" v-bind="control">
          <option value="" disabled>Choose a language</option>
          <option v-for="{ code, name } in others" :key="code" :value="code">{{ name }}</option>
        </select>
      </FormField>
      <button type="submit" class="button" :disabled="!chosen">Set up</button>
    </form>
  </SettingsScreen>
</template>

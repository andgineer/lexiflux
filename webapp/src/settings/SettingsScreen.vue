<script setup lang="ts">
import { onMounted, useTemplateRef } from "vue";
import AppIcon from "../components/AppIcon.vue";
import { useLeave } from "../useLeave";
import { useWide } from "../useWide";

const { title, up = "/settings" } = defineProps<{
  title: string;
  line?: string;
  /** Where Back leads when no screen of the app led here. */
  up?: string;
  /** Not in the menu, so there is a way back also beside the menu. */
  nested?: boolean;
}>();

const wide = useWide();
const leave = useLeave(up);
const heading = useTemplateRef<HTMLElement>("heading");

document.title = `${title} – Lexiflux`;
onMounted(() => heading.value?.focus());
</script>

<template>
  <div class="settings" :class="wide ? 'wide' : 'narrow'">
    <header>
      <button
        v-if="!wide || nested"
        type="button"
        class="icon-button"
        aria-label="Back"
        @click="leave"
      >
        <AppIcon name="back" />
      </button>
      <div>
        <h1 ref="heading" tabindex="-1">{{ title }}</h1>
        <span v-if="line">{{ line }}</span>
      </div>
    </header>
    <div class="form"><slot /></div>
  </div>
</template>

<style scoped>
header {
  display: flex;
  align-items: center;
  gap: 4px;
  min-height: 60px;
  padding: 8px 8px 8px 6px;
}

.wide header {
  min-height: 0;
  padding: 0 0 22px;
}

header div {
  flex: 1;
  min-width: 0;
}

h1 {
  margin: 0;
  outline: 0;
  font-size: 20px;
  line-height: 26px;
  letter-spacing: -0.01em;
  overflow-wrap: anywhere;
}

.wide h1 {
  font-size: 30px;
  line-height: 36px;
  letter-spacing: -0.015em;
}

header span {
  color: var(--muted);
  font-size: 14px;
  line-height: 18px;
}

.narrow .form {
  padding: 4px 16px calc(28px + env(safe-area-inset-bottom));
}
</style>

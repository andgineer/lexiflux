<script setup lang="ts">
import { onMounted, useTemplateRef } from "vue";
import "../assets/form.css";
import { useSession } from "../stores/session";
import { useLeave } from "../useLeave";
import { useWide } from "../useWide";
import AppIcon from "./AppIcon.vue";
import TopBar from "./TopBar.vue";

/** `offline` says what cannot be done without a connection. */
const { title } = defineProps<{ title: string; line?: string; offline: string }>();

const session = useSession();
const wide = useWide();
const leave = useLeave();
const heading = useTemplateRef<HTMLElement>("heading");

document.title = `${title} – Lexiflux`;
onMounted(() => heading.value?.focus());
</script>

<template>
  <div :class="wide ? 'wide' : 'narrow'">
    <TopBar v-if="wide" />
    <p v-if="!session.online" class="no-connection" role="status">
      No connection. {{ offline }} What you entered stays here.
    </p>
    <div class="screen">
      <header>
        <div>
          <h1 ref="heading" tabindex="-1">{{ title }}</h1>
          <span v-if="line">{{ line }}</span>
        </div>
        <button type="button" class="icon-button" aria-label="Close" @click="leave">
          <AppIcon name="close" />
        </button>
      </header>
      <main class="form"><slot /></main>
    </div>
  </div>
</template>

<style scoped>
.wide .screen {
  max-width: 592px;
  margin: 0 auto;
  padding: 24px 16px;
}

header {
  display: flex;
  align-items: center;
  min-height: 60px;
  padding: 8px 8px 8px 18px;
}

.wide header {
  padding: 8px 8px 12px 16px;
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
  overflow-wrap: anywhere;
}

main {
  padding: 4px 16px calc(28px + env(safe-area-inset-bottom));
}
</style>

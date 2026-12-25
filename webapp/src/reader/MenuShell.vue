<script setup lang="ts">
import { onMounted, useTemplateRef } from "vue";
import AppIcon from "../components/AppIcon.vue";

defineProps<{ title: string; line: string; closeLabel: string }>();
const emit = defineEmits<{ close: [] }>();
const shell = useTemplateRef<HTMLElement>("shell");

onMounted(() => shell.value?.focus());

/** Not left to the browser: Safari passes over the buttons and leaves the dialog. */
function moveFocus(event: KeyboardEvent): void {
  const controls = [
    ...(shell.value as HTMLElement).querySelectorAll<HTMLElement>("a[href], button, input, select"),
  ].filter((control) => !control.matches(":disabled") && control.getClientRects().length > 0);
  const at = controls.indexOf(document.activeElement as HTMLElement);
  const next = event.shiftKey ? (at < 1 ? controls.length : at) - 1 : (at + 1) % controls.length;
  controls[next].focus();
}
</script>

<template>
  <div class="layer" @click.self="emit('close')">
    <section
      ref="shell"
      class="shell"
      role="dialog"
      aria-modal="true"
      :aria-label="title"
      tabindex="-1"
      @keydown.esc.stop="emit('close')"
      @keydown.tab.prevent="moveFocus"
    >
      <header>
        <RouterLink to="/library" class="icon-button" aria-label="Library">
          <AppIcon name="back" />
        </RouterLink>
        <div class="names">
          <strong>{{ title }}</strong>
          <span>{{ line }}</span>
        </div>
        <button type="button" class="icon-button" :aria-label="closeLabel" @click="emit('close')">
          <AppIcon name="close" />
        </button>
      </header>
      <main><slot /></main>
    </section>
  </div>
</template>

<style scoped>
.layer {
  position: fixed;
  z-index: 2;
  inset: 0;
  background: rgb(21 32 43 / 25%);
}

.shell {
  display: flex;
  flex-direction: column;
  width: 100%;
  height: 100%;
  margin-left: auto;
  background: var(--page);
  outline: 0;
}

@media (min-width: 800px) {
  .shell {
    max-width: 440px;
    border-left: 1px solid var(--line);
  }
}

header {
  display: flex;
  flex: none;
  align-items: center;
  padding: 6px 4px;
}

.names {
  display: flex;
  flex: 1;
  flex-direction: column;
  justify-content: center;
  min-width: 0;
  min-height: 44px;
}

.names > * {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

strong {
  font-size: 16px;
  font-weight: 600;
  line-height: 20px;
}

.names span {
  color: var(--muted);
  font-size: 14px;
  line-height: 18px;
}

main {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 22px;
  min-height: 0;
  padding: 4px 16px calc(28px + env(safe-area-inset-bottom));
  overflow-y: auto;
}
</style>

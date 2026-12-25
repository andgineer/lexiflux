<script setup lang="ts">
import type { useReaderSettings } from "./readerSettings";
import { FONTS, MAX_SIZE, MIN_SIZE } from "./readerSettings";

const { settings, language } = defineProps<{
  settings: ReturnType<typeof useReaderSettings>;
  language: string | null;
  sample: string;
}>();
const { size, family, style } = settings;
</script>

<template>
  <section class="text">
    <div class="size">
      <h2>Text size</h2>
      <button
        type="button"
        class="button plain"
        aria-label="Smaller text"
        :disabled="size <= MIN_SIZE"
        @click="settings.change({ size: size - 1 })"
      >
        A&minus;
      </button>
      <output>{{ size }}</output>
      <button
        type="button"
        class="button plain"
        aria-label="Larger text"
        :disabled="size >= MAX_SIZE"
        @click="settings.change({ size: size + 1 })"
      >
        A+
      </button>
    </div>
    <p v-if="sample" class="sample" :lang="language ?? undefined" :style="style">{{ sample }}</p>
    <label>
      Font
      <select
        :value="family"
        @change="settings.change({ family: ($event.target as HTMLSelectElement).value })"
      >
        <option v-for="font in FONTS" :key="font.name" :value="font.value">{{ font.name }}</option>
      </select>
    </label>
  </section>
</template>

<style scoped>
.text {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.size {
  display: flex;
  align-items: center;
  gap: 8px;
}

h2 {
  flex: 1;
  margin: 0;
  font-size: 15px;
  font-weight: 600;
}

.button {
  width: 56px;
  padding: 0;
  border-color: var(--border);
  background: var(--surface);
}

output {
  width: 44px;
  font-size: 15px;
  text-align: center;
}

.sample {
  height: 84px;
  margin: 0;
  padding: 10px 14px;
  overflow: hidden;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--surface);
  line-height: 1.5;
}

label {
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 15px;
  font-weight: 600;
}

select {
  width: 100%;
  height: 48px;
  padding: 0 12px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--surface);
  font-size: 16px;
  font-weight: 400;
}
</style>

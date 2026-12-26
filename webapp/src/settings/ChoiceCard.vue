<script setup lang="ts" generic="T extends string">
import { useId } from "vue";

const { error } = defineProps<{
  label: string;
  options: { value: T; label: string; hint?: string }[];
  error?: string;
  disabled?: boolean;
}>();
const chosen = defineModel<T | null>({ required: true });
const id = useId();
</script>

<template>
  <section class="group">
    <h2 :id="id">{{ label }}</h2>
    <div
      class="card"
      role="radiogroup"
      :aria-labelledby="id"
      :aria-describedby="error ? `${id}-error` : undefined"
    >
      <label v-for="option in options" :key="option.value" class="choice">
        <input
          v-model="chosen"
          type="radio"
          :name="id"
          :value="option.value"
          :disabled="disabled"
          :aria-invalid="error ? 'true' : undefined"
        />
        <span class="what">
          {{ option.label }}
          <small v-if="option.hint">{{ option.hint }}</small>
        </span>
      </label>
      <slot />
    </div>
    <p v-if="error" :id="`${id}-error`" class="error" role="alert">{{ error }}</p>
  </section>
</template>

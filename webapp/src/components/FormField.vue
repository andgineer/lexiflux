<script setup lang="ts">
import { computed, useId } from "vue";

const { error } = defineProps<{ label: string; error?: string }>();
const id = useId();

/** For the control in the slot: `v-bind="control"`. */
const control = computed(() => ({
  id,
  "aria-invalid": error ? ("true" as const) : undefined,
  "aria-describedby": error ? `${id}-error` : undefined,
}));
</script>

<template>
  <div class="field">
    <label :for="id">{{ label }}</label>
    <slot :control="control" />
    <p v-if="error" :id="`${id}-error`" class="error" role="alert">{{ error }}</p>
  </div>
</template>

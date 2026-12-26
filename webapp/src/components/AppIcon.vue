<script setup lang="ts">
const ICONS = {
  add: "M12 5v14M5 12h14",
  book: "M4 5a2 2 0 0 1 2-2h14v15H6a2 2 0 0 0-2 2ZM4 20a2 2 0 0 0 2 1h14v-3",
  back: "m15 18-6-6 6-6",
  chat: "M21 12a8 8 0 0 1-8 8H4l2-3a8 8 0 1 1 15-5Z",
  check: "m5 12 5 5 9-10",
  close: "M18 6 6 18M6 6l12 12",
  compose: "M12 5H6a2 2 0 0 0-2 2v11a2 2 0 0 0 2 2h11a2 2 0 0 0 2-2v-6M18 3l3 3-8 8H10v-3Z",
  down: "m6 9 6 6 6-6",
  edit: "m16 4 4 4L8 20H4v-4Z",
  file: "M6 3h8l4 4v14H6ZM14 3v4h4",
  forward: "m9 18 6-6-6-6",
  more: "M4 12a1 1 0 1 0 2 0 1 1 0 1 0-2 0M11 12a1 1 0 1 0 2 0 1 1 0 1 0-2 0M18 12a1 1 0 1 0 2 0 1 1 0 1 0-2 0",
  redo: "m15 14 5-5-5-5M20 9H10a6 6 0 0 0 0 12h3",
  search: "M4 11a7 7 0 1 0 14 0 7 7 0 1 0-14 0M20 20l-4-4",
  send: "M12 19V5M6 11l6-6 6 6",
  settings:
    "M4 7h10M18 7h2M4 17h2M10 17h10M14 7a2 2 0 1 0 4 0 2 2 0 1 0-4 0M6 17a2 2 0 1 0 4 0 2 2 0 1 0-4 0",
  sound: "M11 5 6 9H3v6h3l5 4V5ZM15.5 9a4 4 0 0 1 0 6M18.5 6a8 8 0 0 1 0 12",
  stop: "M7 7h10v10H7Z",
  text: "M5 6h14M9 12h10M5 18h14",
  undo: "M9 14 4 9l5-5M4 9h10a6 6 0 0 1 0 12h-3",
};

const { name, size = 22 } = defineProps<{ name: keyof typeof ICONS; size?: number }>();
</script>

<template>
  <svg
    aria-hidden="true"
    :width="size"
    :height="size"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    stroke-width="1.8"
    stroke-linecap="round"
    stroke-linejoin="round"
  >
    <path :d="ICONS[name]" />
  </svg>
</template>

<style scoped>
svg {
  display: block;
  flex: none;
}
</style>

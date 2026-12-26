<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, useTemplateRef } from "vue";
import AppIcon from "../components/AppIcon.vue";
import type { Article } from "./articles";

const { articles, lineOf } = defineProps<{
  articles: Article[];
  /** Address of the settings of the language. */
  address: string;
  lineOf: (article: Article) => string;
  disabled?: boolean;
}>();
const emit = defineEmits<{ order: [articles: Article[]] }>();

/** Less is a tap with an unsteady hand. */
const DRAG_FROM_PX = 5;

const list = useTemplateRef<HTMLElement>("list");
/** The article whose buttons for moving it are shown. */
const moving = ref<number | null>(null);
const told = ref("");
const drag = ref<{ from: number; to: number; startY: number; shift: number; rows: DOMRect[] } | null>(null);
let hasDragged = false;

const isDragging = computed(() => drag.value !== null && drag.value.shift !== 0);

function move(from: number, to: number): void {
  if (to < 0 || to >= articles.length || from === to) return;
  const order = [...articles];
  const [article] = order.splice(from, 1);
  order.splice(to, 0, article);
  emit("order", order);
  told.value = `${article.title} is now ${to + 1} of ${order.length}`;
}

async function moveWithButton(event: MouseEvent, index: number, to: number): Promise<void> {
  const button = event.currentTarget as HTMLButtonElement;
  move(index, to);
  // The row was put elsewhere in the page, and at the end of the list the button does nothing.
  await nextTick();
  if (button.disabled) button.closest("li")?.querySelector<HTMLElement>(".handle")?.focus();
  else button.focus();
}

async function moveWithKeys(event: KeyboardEvent, index: number): Promise<void> {
  const step = { ArrowUp: -1, ArrowDown: 1 }[event.key];
  if (!step) return;
  event.preventDefault();
  const handle = event.currentTarget as HTMLElement;
  move(index, index + step);
  // The row was put elsewhere in the page.
  await nextTick();
  handle.focus();
}

function startDrag(event: PointerEvent, from: number): void {
  hasDragged = false;
  if (event.button !== 0 || !list.value) return;
  const rows = [...list.value.children].map((row) => row.getBoundingClientRect());
  drag.value = { from, to: from, startY: event.clientY, shift: 0, rows };
  addEventListener("pointermove", follow);
  addEventListener("pointerup", drop);
  addEventListener("pointercancel", stop);
}

function follow(event: PointerEvent): void {
  const it = drag.value;
  if (!it) return;
  const shift = event.clientY - it.startY;
  if (!hasDragged && Math.abs(shift) < DRAG_FROM_PX) return;
  hasDragged = true;
  moving.value = null;
  const { top, height } = it.rows[it.from];
  const middle = top + shift + height / 2;
  const others = it.rows.filter((_, index) => index !== it.from);
  const to = others.filter((row) => row.top + row.height / 2 < middle).length;
  drag.value = { ...it, shift, to };
}

function drop(): void {
  const it = drag.value;
  stop();
  if (it && hasDragged) move(it.from, it.to);
}

function stop(): void {
  drag.value = null;
  removeEventListener("pointermove", follow);
  removeEventListener("pointerup", drop);
  removeEventListener("pointercancel", stop);
}

function toggle(id: number): void {
  // The click that ends a drag.
  if (hasDragged) hasDragged = false;
  else moving.value = moving.value === id ? null : id;
}

/** The rows only look moved until the drop: moving them would end the touch. */
function placeOf(index: number): string | undefined {
  const it = drag.value;
  if (!it || !it.shift) return undefined;
  const { height } = it.rows[it.from];
  if (index === it.from) return `translateY(${it.shift}px)`;
  if (index > it.from && index <= it.to) return `translateY(${-height}px)`;
  if (index < it.from && index >= it.to) return `translateY(${height}px)`;
  return "none";
}

onBeforeUnmount(stop);
</script>

<template>
  <div class="card" :class="{ dragging: isDragging }">
    <ol ref="list" aria-label="Articles in the reader">
      <li
        v-for="(article, index) in articles"
        :key="article.id"
        :class="{ held: isDragging && drag?.from === index }"
        :style="{ transform: placeOf(index) }"
      >
        <div class="row">
          <button
            type="button"
            class="icon-button handle"
            :aria-label="`Move ${article.title}`"
            :aria-expanded="moving === article.id"
            :disabled="disabled"
            @pointerdown="startDrag($event, index)"
            @keydown="moveWithKeys($event, index)"
            @click="toggle(article.id)"
          >
            <AppIcon name="drag" />
          </button>
          <span class="what">
            {{ article.title }}
            <small>{{ lineOf(article) }}</small>
          </span>
          <RouterLink
            class="icon-button"
            :to="`${address}/article/${article.id}`"
            :aria-label="`Edit ${article.title}`"
          >
            <AppIcon name="edit" />
          </RouterLink>
        </div>
        <div v-if="moving === article.id" class="moves">
          <button
            type="button"
            class="button light"
            :disabled="disabled || index === 0"
            @click="moveWithButton($event, index, index - 1)"
          >
            Move up
          </button>
          <button
            type="button"
            class="button light"
            :disabled="disabled || index === articles.length - 1"
            @click="moveWithButton($event, index, index + 1)"
          >
            Move down
          </button>
        </div>
      </li>
    </ol>
    <RouterLink class="row add" :to="`${address}/article/new`">
      <AppIcon name="add" />Add article
    </RouterLink>
    <span class="told" role="status">{{ told }}</span>
  </div>
</template>

<style scoped>
.card {
  position: relative;
}

ol {
  margin: 0;
  padding: 0;
  list-style: none;
}

li {
  background: var(--surface);
}

li + li {
  border-top: 1px solid var(--line);
}

.dragging {
  cursor: grabbing;
  user-select: none;
}

.dragging li:not(.held) {
  transition: transform 0.15s;
}

.held {
  position: relative;
  z-index: 1;
  box-shadow: 0 4px 16px rgb(21 32 43 / 0.2);
}

.row {
  padding-left: 3px;
  gap: 1px;
}

.row > .icon-button:last-child {
  margin-right: -8px;
}

.handle {
  cursor: grab;
  touch-action: none;
  user-select: none;
  -webkit-user-select: none;
}

.moves {
  display: flex;
  gap: 8px;
  padding: 0 14px 12px;
}

.moves .button {
  flex: 1;
}

.add {
  gap: 12px;
  padding-left: 14px;
  font-weight: 600;
}

.told {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip-path: inset(50%);
}
</style>

<script setup lang="ts">
import { useTemplateRef } from "vue";
import AppIcon from "../components/AppIcon.vue";

// Without bindings: what changes here is written by the chat's own code.
const root = useTemplateRef<HTMLElement>("root");
defineExpose({ root });
</script>

<template>
  <div id="book-chat" ref="root" class="chat">
    <div class="messages">
      <p class="book-chat-empty">
        Ask about the text on screen or anything you have read so far.
      </p>
      <div class="book-chat-turns"></div>
    </div>
    <div class="controls">
      <button type="button" class="link book-chat-back" hidden>Back to where you were</button>
      <div class="about">
        <span>About: <strong class="book-chat-subject"></strong></span>
        <button type="button" class="book-chat-new">
          <AppIcon name="compose" :size="18" />New chat
        </button>
      </div>
      <form class="book-chat-form">
        <input
          type="text"
          class="book-chat-field"
          autocomplete="off"
          maxlength="1000"
          enterkeyhint="send"
          aria-label="Ask about the book"
        />
        <button type="submit" class="send-button book-chat-send" aria-label="Send" disabled>
          <AppIcon name="send" />
        </button>
        <button type="button" class="send-button book-chat-stop" aria-label="Stop" disabled hidden>
          <AppIcon name="stop" />
        </button>
      </form>
      <p class="refusal book-chat-refusal" hidden></p>
      <div class="flags">
        <label>
          <input type="checkbox" class="book-chat-spoilers" autocomplete="off" />Allow spoilers
        </label>
        <label>
          <input type="checkbox" class="book-chat-web" autocomplete="off" />Search Wikipedia
        </label>
      </div>
      <p class="limit">
        <span class="book-chat-limit"></span
        ><span class="book-chat-web-warning" hidden
          >. The AI may know the ending, and Wikipedia may reveal it.</span
        >
      </p>
      <p class="book-chat-meaning" hidden>
        <span class="spinner book-chat-meaning-spinner" role="status" hidden></span>
        <span class="book-chat-meaning-text"></span>
        <button type="button" class="book-chat-meaning-retry" hidden>Retry</button>
      </p>
    </div>
  </div>
</template>

<style scoped>
.chat {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 0;
}

.messages {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 0;
  padding: 12px 16px;
  overflow-y: auto;
}

.book-chat-empty {
  margin: auto 0;
  color: var(--muted);
}

.book-chat-turns {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.controls {
  display: flex;
  flex: none;
  flex-direction: column;
  gap: 8px;
  padding: 10px 16px calc(14px + env(safe-area-inset-bottom));
  border-top: 1px solid var(--line);
}

.link {
  align-self: flex-start;
  min-height: 44px;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--link);
  font-weight: 600;
  text-decoration: underline;
  text-underline-offset: 4px;
  cursor: pointer;
}

.about {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: -6px 0;
  color: var(--muted);
  font-size: 14px;
}

.about span {
  flex: 1;
  min-width: 0;
  overflow-wrap: anywhere;
}

.about strong {
  color: var(--ink);
  font-weight: 600;
}

.book-chat-new {
  display: flex;
  flex: none;
  align-items: center;
  gap: 6px;
  min-height: 44px;
  padding: 0;
  border: 0;
  background: transparent;
  font-weight: 600;
  color: var(--ink);
  cursor: pointer;
}

form {
  display: flex;
  gap: 8px;
}

.flags {
  display: flex;
  flex-wrap: wrap;
  column-gap: 18px;
}

.flags label {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 44px;
  font-size: 15px;
}

.flags input {
  width: 20px;
  height: 20px;
  accent-color: var(--ink);
}

.limit,
.book-chat-meaning {
  margin: 0;
  color: var(--muted);
  font-size: 14px;
  line-height: 19px;
  overflow-wrap: anywhere;
}

.book-chat-meaning {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

/* Too short to keep the field in view under the messages: everything scrolls as one. */
@media (max-height: 499px) {
  .chat {
    display: block;
    overflow-y: auto;
  }

  .messages {
    overflow-y: visible;
  }
}
</style>

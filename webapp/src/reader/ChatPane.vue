<script setup lang="ts">
import { useTemplateRef, watch } from "vue";
import AppIcon from "../components/AppIcon.vue";
import { type BookChat, meaningLine } from "./bookChat";
import ChatTurn from "./ChatTurn.vue";
import { NEEDS_CONNECTION } from "./followUps";

const props = defineProps<{ chat: BookChat }>();
const {
  turns,
  question,
  spoilers,
  web,
  refusal,
  canGoBack,
  online,
  asking,
  canAsk,
  limit,
  subject,
  unsent,
  meaning,
  meaningPending,
  canRetryMeaning,
} = props.chat;
const list = useTemplateRef<HTMLElement>("list");

watch(
  () => asking.value?.id,
  (id) => id && list.value?.lastElementChild?.scrollIntoView({ block: "nearest" }),
  { flush: "post" },
);

function onEnter(event: KeyboardEvent): void {
  // Enter that confirms an input-method composition is not a send.
  if (event.isComposing) event.preventDefault();
}
</script>

<template>
  <div id="book-chat" class="chat">
    <div class="messages">
      <p class="book-chat-empty" :hidden="turns.length > 0">
        Ask about the text on screen or anything you have read so far.
      </p>
      <div ref="list" class="book-chat-turns">
        <ChatTurn
          v-for="turn in turns"
          :key="turn.id"
          :chat="chat"
          :turn="turn"
          :unsent="unsent.has(turn)"
          :busy="!!asking"
        />
      </div>
    </div>
    <div class="controls">
      <button type="button" class="link book-chat-back" :hidden="!canGoBack" @click="chat.goBack()"
        >Back to where you were</button
      >
      <div class="about">
        <span>About: <strong class="book-chat-subject">{{ subject }}</strong></span>
        <button type="button" class="book-chat-new" @click="chat.newChat()">
          <AppIcon name="compose" :size="18" />New chat
        </button>
      </div>
      <form class="book-chat-form" @submit.prevent="chat.ask()">
        <!-- Not v-model: it waits for the end of a composition, and phone keyboards compose every word. -->
        <input
          type="text"
          class="book-chat-field"
          autocomplete="off"
          maxlength="1000"
          enterkeyhint="send"
          aria-label="Ask about the book"
          :value="question"
          :disabled="!online"
          :placeholder="online ? 'Ask about the book' : NEEDS_CONNECTION"
          @input="question = ($event.target as HTMLInputElement).value"
          @keydown.enter="onEnter"
        />
        <button
          type="submit"
          class="send-button book-chat-send"
          aria-label="Send"
          :disabled="!canAsk"
          :hidden="!!asking"
        >
          <AppIcon name="send" />
        </button>
        <button
          type="button"
          class="send-button book-chat-stop"
          aria-label="Stop"
          :disabled="!asking"
          :hidden="!asking"
          @click="chat.stop()"
        >
          <AppIcon name="stop" />
        </button>
      </form>
      <p class="refusal book-chat-refusal" :hidden="!refusal">{{ refusal }}</p>
      <div class="flags">
        <label>
          <input v-model="spoilers" type="checkbox" class="book-chat-spoilers" autocomplete="off" />Allow spoilers
        </label>
        <label>
          <input v-model="web" type="checkbox" class="book-chat-web" autocomplete="off" />Search Wikipedia
        </label>
      </div>
      <p class="limit">
        <span class="book-chat-limit">{{ limit }}</span
        ><span class="book-chat-web-warning" :hidden="spoilers || !web"
          >. The AI may know the ending, and Wikipedia may reveal it.</span
        >
      </p>
      <p class="book-chat-meaning" :hidden="!meaningLine(meaning)">
        <span class="spinner book-chat-meaning-spinner" role="status" :hidden="!meaningPending"></span>
        <span class="book-chat-meaning-text">{{ meaningLine(meaning) }}</span>
        <button
          type="button"
          class="book-chat-meaning-retry"
          :hidden="!canRetryMeaning"
          @click="chat.retryMeaning()"
          >Retry</button
        >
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

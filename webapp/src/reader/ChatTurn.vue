<script setup lang="ts">
import {
  answerHtml,
  type BookChat,
  type BookPassage,
  type ChatTurn,
  MODEL_DOWNLOAD,
  type OfferView,
  passageLine,
} from "./bookChat";

const props = defineProps<{ chat: BookChat; turn: ChatTurn; unsent: boolean; busy: boolean }>();

async function openPassage(passage: BookPassage, event: MouseEvent): Promise<void> {
  const button = event.currentTarget as HTMLElement;
  await props.chat.openPassage(props.turn, passage);
  // The keys that turn pages do nothing while the focus is in the panel.
  button.blur();
}

function openArticle(url: string): void {
  window.open(url, "_blank", "noopener,noreferrer");
}

function isPending({ state }: OfferView): boolean {
  return !["offered", "failed", "asked"].includes(state);
}

function offerLine({ state, percent, offer: { title, author } }: OfferView): string {
  switch (state) {
    case "reading":
    case "ready":
      return `Reading “${title}” from Calibre…`;
    case "preparing":
      return `Preparing meaning search for “${title}”… ${percent}%`;
    case "downloading":
      return MODEL_DOWNLOAD;
    case "failed":
      return "Couldn't read this book.";
    case "asked":
      return "Read — asked again below";
    default:
      return `“${title}”${author ? ` by ${author}` : ""} is in your Calibre library.`;
  }
}
</script>

<template>
  <div class="book-chat-turn" :data-state="turn.state">
    <p v-if="turn.askedAgainWith" class="book-chat-asked-again"
      >Asked again with “{{ turn.askedAgainWith.title }}”</p
    >
    <p class="book-chat-question">{{ turn.snapshot.question }}</p>
    <p class="book-chat-unsent" :hidden="!unsent">Not sent to the AI</p>
    <div v-if="turn.state === 'asking'" class="book-chat-waiting">
      <span class="spinner" role="status" aria-label="Waiting for the reply"></span>
      <span class="book-chat-progress">{{ turn.progress }}</span>
    </div>
    <template v-else-if="turn.state === 'done'">
      <div class="book-chat-answer" v-html="answerHtml(turn.answer)"></div>
      <ul v-if="turn.passages.length" class="book-chat-passages">
        <template v-for="(passage, index) in turn.passages" :key="index">
          <li v-if="passage.kind === 'wikipedia'">
            <a
              v-if="turn.spoilers"
              class="book-chat-passage-row book-chat-web-passage"
              :href="passage.url"
              target="_blank"
              rel="noopener noreferrer"
              >{{ passageLine(passage, true) }}</a
            >
            <!-- Without an href, hover or long press does not show the address, which can tell the ending. -->
            <button
              v-else
              type="button"
              class="book-chat-passage-row book-chat-web-passage"
              @click="openArticle(passage.url)"
              >{{ passageLine(passage) }}</button
            >
          </li>
          <li v-else-if="passage.book" class="book-chat-other-passage">{{ passageLine(passage) }}</li>
          <li v-else>
            <button
              type="button"
              class="book-chat-passage-row book-chat-passage"
              @click="openPassage(passage, $event)"
              >{{ passageLine(passage) }}</button
            >
          </li>
        </template>
      </ul>
      <div v-for="view in turn.offers" :key="view.offer.calibre_id" class="book-chat-offer">
        <p class="book-chat-offer-line">
          <span v-if="isPending(view)" class="spinner" role="status"></span>
          <span :class="{ refusal: view.state === 'failed' }">{{ offerLine(view) }}</span>
        </p>
        <template v-if="view.state === 'offered'">
          <button
            type="button"
            class="book-chat-look-inside"
            @click="chat.lookInside(view, turn.snapshot.question)"
            >Look inside</button
          >{{ " " }}<label
            ><input v-model="view.add" type="checkbox" class="book-chat-offer-add" /> Also add to the lexiflux
            library</label
          >
        </template>
      </div>
      <p v-if="turn.jumpFailed" class="refusal book-chat-jump-failed">Could not open this passage.</p>
    </template>
    <div v-else class="book-chat-cut">
      <!-- The server's own alert, laid out by the parent of this element. -->
      <div v-if="turn.state === 'failed'" style="display: contents" v-html="turn.errorHtml"></div>
      <span v-else class="book-chat-note">{{ turn.state === "stopped" ? "Stopped" : "No reply came." }}</span>
      <button type="button" class="book-chat-retry" :disabled="busy" @click="chat.retry(turn)">Retry</button>
    </div>
  </div>
</template>

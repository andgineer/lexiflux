import { defineStore } from "pinia";
import { ref } from "vue";

interface Card {
  id: string;
  title: string;
  author: string;
  language: string;
  evidence: string;
  code: string | null;
  calibre: { id: string; library: string; url: string } | null;
}

export interface Results {
  conversation: string;
  cards: Card[];
  redirects?: Record<string, string>;
  citations?: string[];
}

interface Turn {
  question: string;
  answer: string;
  citations: string[];
  cards: Card[];
  coverage: string[];
}

/** A tab's conversation survives a visit to the reader. Nothing is saved to disk. */
export const useLibraryChat = defineStore("libraryChat", () => {
  const conversation = ref("");
  const turns = ref<Turn[]>([]);
  const chatting = ref(false);
  return { conversation, turns, chatting };
});

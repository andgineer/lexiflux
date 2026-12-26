<script setup lang="ts">
import { computed, nextTick, ref } from "vue";
import { sendJson } from "../api";
import AppIcon from "../components/AppIcon.vue";
import { useSession } from "../stores/session";
import { useOverview } from "./overview";
import { useSaveQueue } from "./saveQueue";
import SettingsScreen from "./SettingsScreen.vue";
import { useAnswer, useWork } from "./useWork";

interface Key {
  ref: string;
  name: string;
  pool: boolean;
  /** Made by the server: text with links. */
  hint_html: string;
  effort: string;
  source: "own" | "server" | "none";
  last4: string;
}

const session = useSession();
const menu = useOverview();
const queue = useSaveQueue();
const { answer, refusal, ask } = useAnswer<{ keys: Key[]; server_keys: boolean }>(() => "/api/ai-keys");
const { busy, message, fields, run } = useWork();

const opened = ref<string | null>(null);
/** Never kept anywhere else, a draft included. */
const typed = ref("");
const saved = ref("");

void ask();

const groups = computed(() => [
  {
    name: "Free pool: articles, chat and translation",
    keys: answer.value?.keys.filter(({ pool }) => pool) ?? [],
    note: "Any one of these free keys is enough. More keys mean fewer “busy” answers.",
  },
  {
    name: "Paid models",
    keys: answer.value?.keys.filter(({ pool }) => !pool) ?? [],
    note: "Used only by the articles you set to a paid model. A saved key is never shown again.",
  },
]);

function stateText({ source, last4 }: Key): string {
  if (source === "server") return "Server’s key";
  if (source === "none") return "Not set";
  return last4 ? `Set, ends ${last4}` : "Set";
}

function toggle(key: Key): void {
  if (busy.value) return;
  opened.value = opened.value === key.ref ? null : key.ref;
  typed.value = "";
  saved.value = "";
  message.value = "";
  fields.value = {};
}

async function change(key: Key, value: string | null): Promise<void> {
  if (busy.value) return;
  saved.value = "";
  const url = `/api/ai-keys/${key.ref}/`;
  const send = () =>
    value === null
      ? sendJson<{ key: Key }>("DELETE", url)
      : sendJson<{ key: Key }>("POST", url, { key: value });
  const got = await queue.add(() => run(send));
  if (!got || !answer.value) return;
  const keys = answer.value.keys.map((item) => (item.ref === key.ref ? got.key : item));
  answer.value = { ...answer.value, keys };
  saved.value = value === null ? `The ${key.name} key is removed.` : `The ${key.name} key is saved.`;
  if (opened.value === key.ref) {
    typed.value = "";
    opened.value = null;
    await nextTick();
    document.getElementById(`key-${key.ref}`)?.focus();
  }
  void menu.ask();
}
</script>

<template>
  <SettingsScreen title="AI keys">
    <p v-if="refusal" class="error" role="alert">{{ refusal }}</p>
    <p v-else-if="!answer" class="note" role="status">Loading the keys…</p>
    <template v-else>
      <p>
        Your own key pays for your AI articles.
        <template v-if="answer.server_keys">
          Without one, Lexiflux uses the server’s key if the server has one.
        </template>
      </p>
      <section v-for="group in groups" :key="group.name" class="group">
        <h2>{{ group.name }}</h2>
        <div class="card">
          <div v-for="key in group.keys" :key="key.ref">
            <button
              :id="`key-${key.ref}`"
              type="button"
              class="row"
              :aria-expanded="opened === key.ref"
              @click="toggle(key)"
            >
              <span class="what">{{ key.name }}</span>
              <span class="state" :class="{ set: key.source === 'own' }">{{ stateText(key) }}</span>
              <AppIcon name="down" :size="18" class="arrow" />
            </button>
            <form
              v-if="opened === key.ref"
              class="key"
              novalidate
              autocomplete="off"
              @submit.prevent="change(key, typed)"
            >
              <p class="hint">
                <span v-html="key.hint_html"></span>
                <small v-if="key.effort">{{ key.effort }}</small>
              </p>
              <div class="entry">
                <input
                  v-model="typed"
                  type="password"
                  autocomplete="off"
                  :aria-label="`${key.name} key`"
                  :placeholder="key.source === 'own' ? 'Paste a new key' : 'Paste your key'"
                  :aria-invalid="fields.key ? 'true' : undefined"
                  :aria-describedby="fields.key ? 'key-error' : undefined"
                  :readonly="busy"
                />
                <button type="submit" class="button" :disabled="!typed.trim() || busy || !session.online">
                  Save
                </button>
              </div>
              <p v-if="fields.key" id="key-error" class="error" role="alert">{{ fields.key }}</p>
              <p v-if="message" class="error" role="alert">{{ message }}</p>
              <p v-if="busy" class="note" role="status">Saving…</p>
              <button
                v-if="key.source === 'own'"
                type="button"
                class="button danger"
                :disabled="busy || !session.online"
                @click="change(key, null)"
              >
                Remove the key
              </button>
            </form>
          </div>
        </div>
        <p class="note">{{ group.note }}</p>
      </section>
      <p class="note" role="status">{{ saved }}</p>
    </template>
  </SettingsScreen>
</template>

<style scoped>
.row {
  gap: 10px;
}

.arrow {
  color: var(--muted);
}

[aria-expanded="true"] .arrow {
  transform: rotate(180deg);
}

.state {
  padding: 4px 10px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--page);
  font-size: 14px;
  font-weight: 600;
  white-space: nowrap;
}

.state.set {
  border-color: var(--accent);
  background: var(--accent);
}

.key {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 0 14px 14px;
}

.hint {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 15px;
  overflow-wrap: anywhere;
}

.entry {
  display: flex;
  gap: 8px;
}

.entry input {
  flex: 1;
  min-width: 0;
}

.entry .button {
  min-height: 48px;
  padding: 0 18px;
  font-size: 16px;
}

.wide .group {
  max-width: 560px;
}
</style>

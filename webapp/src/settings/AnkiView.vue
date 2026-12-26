<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref } from "vue";
import { sendJson, SignedOut } from "../api";
import AppIcon from "../components/AppIcon.vue";
import FormField from "../components/FormField.vue";
import { pause } from "../reader/connection";
import { useSession } from "../stores/session";
import { type AnkiState, useAnki } from "./anki";
import SettingsScreen from "./SettingsScreen.vue";
import { syncText } from "./syncText";
import { useSaves } from "./useSaves";
import { useAnswer } from "./useWork";

const ASK_EVERY_MS = 3_000;

const session = useSession();
const anki = useAnki();
const { answer, refusal, closing, ask, drop } = useAnswer<AnkiState>(() => "/api/anki");
const { message, save } = useSaves(follow);

/** The password is never kept anywhere else, a draft included. */
const typed = reactive({ username: "", password: "" });
const another = ref(false);
let follows = 0;

anki.forgetMessages();
void follow();

const login = computed(() => anki.state?.login ?? null);
const sync = computed(() => anki.state?.sync ?? null);
const last = computed(() => sync.value?.last ?? null);
const line = computed(() => {
  if (!sync.value) return "";
  const text = syncText(sync.value);
  const line = text[0].toUpperCase() + text.slice(1);
  if (sync.value.state !== "open" || !last.value?.at || last.value.one_way) return line;
  return `${line}, ${last.value.waiting ? "changes" : "nothing"} waiting`;
});
const canSend = computed(() => session.online && !anki.kind);

/** The collection may take minutes to be ready: shown when it is. */
async function follow(): Promise<void> {
  const own = ++follows;
  try {
    while (own === follows) {
      if (!anki.kind && (await ask()) && answer.value) anki.show(answer.value);
      if (refusal.value) return;
      if (!anki.kind && anki.state?.sync?.state !== "preparing") return;
      await pause(ASK_EVERY_MS, closing);
    }
  } catch (err) {
    if (!closing.aborted && !(err instanceof SignedOut)) throw err;
  }
}

async function connect(): Promise<void> {
  const { username, password } = typed;
  typed.password = "";
  if (await anki.start("connect", { username, password })) {
    typed.username = "";
    another.value = false;
  }
  void follow();
}

async function disconnect(): Promise<void> {
  await anki.start("disconnect");
  void follow();
}

async function takeCopy(): Promise<void> {
  await anki.start("take-copy");
  void follow();
}

function switchCards(code: string, isOn: boolean): void {
  if (!anki.state) return;
  const before = anki.state;
  const languages = before.languages.map((item) =>
    item.code === code ? { ...item, instant: isOn } : item,
  );
  anki.state = { ...before, languages };
  const url = `/api/settings/${encodeURIComponent(code)}`;
  drop();
  void save(code, () => sendJson("PUT", url, { anki_instant: isOn }));
}

onBeforeUnmount(() => {
  typed.password = "";
});
</script>

<template>
  <SettingsScreen title="Anki">
    <p v-if="refusal" class="error" role="alert">{{ refusal }}</p>
    <p v-else-if="!anki.state" class="note" role="status">Loading the state of Anki…</p>
    <template v-else>
      <section class="group">
        <h2>AnkiWeb</h2>
        <div class="card">
          <div class="row login">
            <span class="what">
              {{ login ?? "Not connected" }}
              <small v-if="login && !anki.state.own">With the server’s AnkiWeb login</small>
              <small v-if="line" class="sync">{{ line }}</small>
            </span>
            <button
              v-if="login && anki.state.own"
              type="button"
              class="button light"
              :disabled="!canSend"
              @click="disconnect"
            >
              Disconnect
            </button>
          </div>
          <button v-if="login && !another" type="button" class="row" @click="another = true">
            <span class="what">
              {{ anki.state.own ? "Log in again or switch the account" : "Use your own login" }}
            </span>
            <AppIcon name="down" :size="18" class="arrow" />
          </button>
          <form v-else class="inside" novalidate @submit.prevent="connect">
            <p class="note">
              Sync every device with AnkiWeb before connecting: a device with cards it never synced
              would have to choose between its copy and AnkiWeb’s.
              <template v-if="anki.state.own">
                Log in again here, or with another account to switch.
              </template>
              <template v-else-if="login">Your own login replaces the server’s.</template>
            </p>
            <FormField v-slot="{ control }" label="AnkiWeb e-mail">
              <input
                v-model="typed.username"
                type="email"
                autocomplete="username"
                v-bind="control"
                :readonly="!!anki.kind"
              />
            </FormField>
            <FormField v-slot="{ control }" label="AnkiWeb password">
              <input
                v-model="typed.password"
                type="password"
                autocomplete="current-password"
                v-bind="control"
                :readonly="!!anki.kind"
              />
            </FormField>
            <button type="submit" class="button" :disabled="!canSend">Connect</button>
            <p class="note">The password is used once to log in and is never stored.</p>
          </form>
        </div>
        <p v-if="anki.kind" class="working" role="status">
          <span class="spinner" aria-hidden="true"></span>
          {{
            anki.kind === "connect"
              ? "Connecting to AnkiWeb…"
              : anki.kind === "disconnect"
                ? "Syncing for the last time, then disconnecting…"
                : "Taking AnkiWeb’s copy of your collection…"
          }}
        </p>
        <p v-if="anki.done" class="note" role="status">{{ anki.done }}</p>
        <p v-if="anki.warning" class="warning" role="alert">{{ anki.warning }}</p>
        <p v-if="anki.problem" class="error" role="alert">{{ anki.problem }}</p>
        <p v-if="sync?.error && sync.error !== anki.problem" class="error" role="alert">{{ sync.error }}</p>
        <p v-if="sync?.write_error" class="error" role="alert">
          The last card could not be written: {{ sync.write_error }}. It is written once this is
          fixed.
        </p>
        <div v-if="last?.one_way" class="warning one-way">
          <p>
            AnkiWeb needs a one-way sync: lexiflux’s copy of your collection and AnkiWeb’s can no
            longer be merged. Lexiflux never overwrites your reviews on its own.
          </p>
          <button type="button" class="button" :disabled="!canSend" @click="takeCopy">
            Take AnkiWeb’s copy
          </button>
        </div>
        <p v-else-if="last?.error" class="error" role="alert">
          The last sync failed: {{ last.error }}
        </p>
        <p v-if="last?.newer_on_ankiweb" class="note">
          AnkiWeb has changes from your other devices; Lexiflux takes them with its next sync.
        </p>
        <p class="note">Each word you tap becomes three cards in your collection.</p>
      </section>
      <section class="group">
        <h2>Languages</h2>
        <div class="card">
          <p v-if="!anki.state.languages.length" class="row note">
            Languages appear here once you read a book in them.
          </p>
          <div v-for="item in anki.state.languages" :key="item.code" class="row">
            <span class="what">
              <RouterLink :to="`/settings/language/${item.code}`">{{ item.name }}</RouterLink>
              <small>{{ item.instant ? item.deck : "Off" }}</small>
            </span>
            <input
              class="switch"
              type="checkbox"
              role="switch"
              :aria-label="`${item.name} cards`"
              :checked="item.instant"
              :disabled="!session.online"
              @change="switchCards(item.code, ($event.target as HTMLInputElement).checked)"
            />
          </div>
        </div>
        <p v-if="message" class="error" role="alert">{{ message }}</p>
        <p class="note">Change a deck’s name in that language’s settings.</p>
      </section>
      <div class="card">
        <RouterLink class="row" to="/settings/export">
          <AppIcon name="export" />
          <span class="what">Export older words <small>Words from before you connected</small></span>
          <AppIcon name="forward" :size="18" class="arrow" />
        </RouterLink>
      </div>
    </template>
  </SettingsScreen>
</template>

<style scoped>
.wide :is(.group, .card) {
  max-width: 560px;
}

.row a {
  color: var(--ink);
  text-decoration: none;
}

.inside .button {
  min-height: 48px;
  font-size: 16px;
}

.working {
  display: flex;
  align-items: center;
  gap: 12px;
}

.one-way {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
</style>

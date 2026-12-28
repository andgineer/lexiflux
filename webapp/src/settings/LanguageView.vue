<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, useTemplateRef } from "vue";
import { useRoute, useRouter } from "vue-router";
import { sendJson } from "../api";
import AppIcon from "../components/AppIcon.vue";
import FormField from "../components/FormField.vue";
import { settingsUrl } from "../settingsUrl";
import { useSession } from "../stores/session";
import { useLeave } from "../useLeave";
import { useWide } from "../useWide";
import ArticleList from "./ArticleList.vue";
import { type Article, DICTIONARY, type LanguageSettings, summary, typeLabel } from "./articles";
import ChoiceCard from "./ChoiceCard.vue";
import { useOverview } from "./overview";
import { useSaveQueue } from "./saveQueue";
import SettingsScreen from "./SettingsScreen.vue";
import { useSaves } from "./useSaves";
import { useAnswer, useWork } from "./useWork";

const SOMETHING_ELSE = "else";
const NOT_USED =
  "The other languages were not changed: a change made here before that was not saved.";
/** In the words of the reader, not of the server; a new translator shows with the server's words. */
const POPUP: Record<string, { label: string; hint: string }> = {
  LLMTranslation: { label: "AI translation", hint: "A word or two that fits the sentence" },
  Google: { label: "Google", hint: "Fast, but ignores the sentence" },
  Wiktionary: { label: "Wiktionary", hint: "Every sense, a long list" },
};

const route = useRoute();
const router = useRouter();
const leave = useLeave("/settings");
const queue = useSaveQueue();
const session = useSession();
const wide = useWide();
const menu = useOverview();
const code = String(route.params.code);
const address = `/settings/language/${encodeURIComponent(code)}`;
const url = `/api/settings/${encodeURIComponent(code)}`;
const { answer: settings, refusal, closing, ask, drop } = useAnswer<LanguageSettings>(() => url);
const { saving, message, fields, save: send } = useSaves(() => {
  void session.askBoot();
  void menu.ask();
  return load();
});

const deletion = useWork();
const askingToDelete = ref(false);
const deleting = ref(false);
const keepButton = useTemplateRef<HTMLElement>("keepButton");
const deleteButton = useTemplateRef<HTMLElement>("deleteButton");

const popup = ref<string | null>(null);
const deck = ref("");
const asking = ref(false);
const done = ref("");
const cancelButton = useTemplateRef<HTMLElement>("cancelButton");
const everywhereButton = useTemplateRef<HTMLElement>("everywhereButton");
/** What the server has or was sent; a field with something else is being changed by the reader. */
let had = { popup: null as string | null, deck: "" };

void load();

const popupChoices = computed(() => {
  const known = Object.keys(POPUP);
  const place = (value: string) => (known.indexOf(value) + 1 || known.length + 1);
  const translators = [...(settings.value?.translators ?? [])].sort(
    (a, b) => place(a.value) - place(b.value),
  );
  return [
    ...translators.map(({ value, label, hint }) => ({ value, ...(POPUP[value] ?? { label, hint }) })),
    { value: SOMETHING_ELSE, label: "Something else", hint: elseLine.value || "An AI article" },
  ];
});
/** What the popup shows now when it is not a dictionary. */
const elseLine = computed(() => {
  const inline = settings.value?.inline;
  if (!settings.value || !inline || inline.type === DICTIONARY) return "";
  return `${typeLabel(inline.type)}: ${summary(inline, settings.value)}`;
});
const chosenPopup = computed({
  get: () => popup.value,
  set: (value) => {
    popup.value = value;
    // An article is chosen on its own screen.
    if (value && value !== SOMETHING_ELSE) {
      had.popup = value;
      save({ inline: { type: DICTIONARY, parameters: { dictionary: value } } });
    }
  },
});

async function load(): Promise<void> {
  // Asking for the settings of a deleted language would make them again.
  if (deleting.value || !(await ask()) || !settings.value) return;
  const { inline, anki_deck } = settings.value;
  const now = {
    popup: inline.type === DICTIONARY ? String(inline.parameters.dictionary) : SOMETHING_ELSE,
    deck: anki_deck,
  };
  if (popup.value === had.popup) popup.value = now.popup;
  if (deck.value === had.deck) deck.value = now.deck;
  had = now;
  document.title = `${settings.value.name} – Lexiflux`;
  // It got its settings just now.
  if (!menu.overview?.languages.some((item) => item.code === code)) void menu.ask();
}

/** At once: there is no Save button. What is on the screen is ahead of the server meanwhile. */
function show(changes: Partial<LanguageSettings>): void {
  if (!settings.value) return;
  drop();
  done.value = "";
  settings.value = { ...settings.value, ...changes };
}

function save(changes: Partial<LanguageSettings>): void {
  show(changes);
  void send(Object.keys(changes).join(), () => sendJson("PUT", url, changes));
}

function saveOrder(articles: Article[]): void {
  const body = { articles: articles.map(({ id }) => id) };
  show({ articles });
  void send("order", () => sendJson("PUT", `${url}/order`, body));
}

function saveDeck(): void {
  if (!settings.value || deck.value.trim() === settings.value.anki_deck) return;
  had.deck = deck.value;
  save({ anki_deck: deck.value });
}

async function askEverywhere(): Promise<void> {
  asking.value = true;
  await nextTick();
  cancelButton.value?.focus();
}

async function cancel(): Promise<void> {
  asking.value = false;
  await nextTick();
  everywhereButton.value?.focus();
}

function useEverywhere(): void {
  void cancel();
  show({});
  const use = async () => {
    await sendJson("POST", `${url}/everywhere`);
    done.value = "All languages have these settings now.";
  };
  void send("everywhere", use, NOT_USED);
}

async function askToDelete(): Promise<void> {
  askingToDelete.value = true;
  await nextTick();
  keepButton.value?.focus();
}

async function keep(): Promise<void> {
  askingToDelete.value = false;
  await nextTick();
  deleteButton.value?.focus();
}

async function remove(): Promise<void> {
  askingToDelete.value = false;
  deleting.value = true;
  drop();
  const gone = await queue.add(() =>
    deletion.run(() => sendJson<{ last_language: string | null }>("DELETE", url)),
  );
  if (!gone) {
    deleting.value = false;
    void load();
    return;
  }
  await Promise.all([session.askBoot(), menu.ask()]);
  if (closing.aborted) return;
  // Beside the menu there is always a language on the screen.
  if (wide.value) void router.replace(settingsUrl(gone.last_language));
  else leave();
}

// Leaving with the cursor still in the field.
onBeforeUnmount(() => {
  if (!deleting.value) saveDeck();
});
</script>

<template>
  <SettingsScreen :title="settings?.name ?? menu.overview?.all_languages.find((item) => item.code === code)?.name ?? 'Language'">
    <p v-if="refusal" role="alert">
      {{ refusal }}. <RouterLink to="/settings">Back to the settings</RouterLink>
    </p>
    <p v-else-if="deleting" class="note" role="status">Deleting the language…</p>
    <p v-else-if="!settings" class="note" role="status">Loading the settings…</p>
    <template v-else>
      <div :class="wide ? 'columns' : 'form'">
        <div class="form">
          <FormField v-slot="{ control }" label="Translate to" :error="fields.user_language">
            <select
              :value="settings.user_language"
              v-bind="control"
              :disabled="!session.online"
              @change="save({ user_language: ($event.target as HTMLSelectElement).value })"
            >
              <option v-for="item in settings.languages" :key="item.code" :value="item.code">
                {{ item.name }}
              </option>
            </select>
          </FormField>
          <ChoiceCard
            v-model="chosenPopup"
            label="When I tap a word, show"
            :options="popupChoices"
            :error="fields.dictionary ?? fields.type"
            :disabled="!session.online"
          >
            <RouterLink v-if="popup === SOMETHING_ELSE" class="row" :to="`${address}/popup`">
              <AppIcon name="edit" />
              <span class="what">
                {{ elseLine ? "Change the article" : "Choose the article" }}
                <small v-if="!elseLine">Until then nothing changes</small>
              </span>
              <AppIcon name="forward" :size="18" class="arrow" />
            </RouterLink>
          </ChoiceCard>
        </div>
        <div class="form">
          <section class="group">
            <h2>Articles in the reader</h2>
            <ArticleList
              :articles="settings.articles"
              :address="address"
              :line-of="(article) => summary(article, settings as LanguageSettings)"
              :disabled="!session.online"
              @order="saveOrder"
            />
            <p class="note">
              Drag to reorder, or tap the dots. The order here is the order of the buttons in the
              reader.
            </p>
          </section>
          <section class="group">
            <h2>Anki cards</h2>
            <div class="card">
              <label class="row">
                <span class="what">Make cards from words I tap</span>
                <input
                  class="switch"
                  type="checkbox"
                  role="switch"
                  :checked="settings.anki_instant"
                  :disabled="!session.online"
                  @change="save({ anki_instant: ($event.target as HTMLInputElement).checked })"
                />
              </label>
              <div class="inside">
                <FormField v-slot="{ control }" label="Deck" :error="fields.anki_deck">
                  <input
                    v-model="deck"
                    type="text"
                    maxlength="255"
                    v-bind="control"
                    :disabled="!session.online"
                    @change="saveDeck"
                  />
                </FormField>
              </div>
            </div>
            <p v-if="!settings.anki_connected" class="note">
              Cards are made once you <RouterLink to="/settings/anki">connect AnkiWeb</RouterLink>.
            </p>
          </section>
        </div>
      </div>
      <section v-if="asking" class="group everywhere" aria-label="Use these settings for all languages">
        <p>
          Every other language gets this translation, popup and articles, and loses its own. This
          cannot be undone. Its Anki cards stay as they are.
        </p>
        <div class="pair">
          <button ref="cancelButton" type="button" class="button light" @click="cancel">Cancel</button>
          <button
            type="button"
            class="button danger main"
            :disabled="!session.online"
            @click="useEverywhere"
          >
            Use for all languages
          </button>
        </div>
      </section>
      <button
        v-else
        ref="everywhereButton"
        type="button"
        class="button light everywhere"
        :disabled="!session.online"
        @click="askEverywhere"
      >
        Use these settings for all languages
      </button>
      <p v-if="settings.kept_because" class="note">{{ settings.kept_because }}</p>
      <section v-else-if="askingToDelete" class="group everywhere" aria-label="Delete the language">
        <p>
          Delete {{ settings.name }}? All its settings will be deleted: the translation, the popup,
          the articles and the Anki deck. This cannot be undone. Words waiting for export stay.
        </p>
        <div class="pair">
          <button ref="keepButton" type="button" class="button light" @click="keep">Keep</button>
          <button
            type="button"
            class="button danger main"
            :disabled="!session.online"
            @click="remove"
          >
            Delete
          </button>
        </div>
      </section>
      <button
        v-else
        ref="deleteButton"
        type="button"
        class="button danger everywhere"
        :disabled="!session.online"
        @click="askToDelete"
      >
        Delete {{ settings.name }}
      </button>
      <p v-if="deletion.message.value" class="error" role="alert">{{ deletion.message.value }}</p>
      <p v-if="message" class="error" role="alert">{{ message }}</p>
      <p class="note" role="status">{{ saving ? "Saving…" : done }}</p>
    </template>
  </SettingsScreen>
</template>

<style scoped>
.columns {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(340px, 100%), 1fr));
  gap: 28px;
  align-items: start;
}

.wide .everywhere {
  max-width: 360px;
}

section.everywhere .pair {
  flex-wrap: wrap;
}
</style>

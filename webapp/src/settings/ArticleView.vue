<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, reactive, ref, useTemplateRef, watch } from "vue";
import { useRoute } from "vue-router";
import { Refused, sendJson } from "../api";
import FormField from "../components/FormField.vue";
import { Draft } from "../draft";
import { useSession } from "../stores/session";
import { useLeave } from "../useLeave";
import { focusOnError } from "../useSending";
import {
  type ArticleForm,
  DICTIONARY,
  formOf,
  isAi,
  knobLabel,
  knobsOf,
  type LanguageSettings,
  newForm,
  OWN_PROMPT,
  parametersOf,
  PROMPT_EXAMPLE,
  SITE,
  siteName,
  sorted,
  titleFor,
  typeLabel,
  WEBSITES,
} from "./articles";
import ChoiceCard from "./ChoiceCard.vue";
import { useOverview } from "./overview";
import { useSaveQueue } from "./saveQueue";
import SettingsScreen from "./SettingsScreen.vue";
import { useAnswer, useWork } from "./useWork";

const route = useRoute();
const session = useSession();
const menu = useOverview();
const queue = useSaveQueue();
const code = String(route.params.code);
const up = `/settings/language/${encodeURIComponent(code)}`;
const leave = useLeave(up);
const url = `/api/settings/${encodeURIComponent(code)}`;
/** Without an id it is what the popup shows. */
const id = route.params.id as string | undefined;
const isPopup = id === undefined;
const isNew = id === "new";
const { answer: settings, refusal, closing, ask } = useAnswer<LanguageSettings>(() => url);
const { busy, message, fields, run } = useWork();

const form = reactive<Partial<ArticleForm>>({});
const missing = ref(false);
/** Until the reader names the button, its name follows what it shows. */
const named = ref(!isNew);
const asking = ref(false);
const keepButton = useTemplateRef<HTMLElement>("keepButton");
const deleteButton = useTemplateRef<HTMLElement>("deleteButton");
const draft = new Draft<ArticleForm>(session.boot?.user, `article-${code}-${id ?? "popup"}`);
let loaded: ArticleForm | null = null;

void load();

const title = isPopup ? "Popup" : isNew ? "Add article" : "Edit article";
const types = computed(() =>
  sorted(settings.value?.types ?? []).filter(
    (type) => !isPopup || (type !== SITE && type !== DICTIONARY) || type === form.type,
  ),
);
const model = computed(() => settings.value?.models.find(({ key }) => key === form.model));
const canSend = computed(() => session.online && !busy.value);

async function load(): Promise<void> {
  if (!(await ask()) || !settings.value) return;
  const start = startOf(settings.value);
  if (!start) {
    missing.value = true;
    return;
  }
  loaded = start;
  const typed = draft.read();
  Object.assign(form, start, typed);
  if (typed.title !== undefined) named.value = true;
  else rename();
}

function startOf(all: LanguageSettings): ArticleForm | null {
  if (isPopup) return all.inline.type === DICTIONARY ? newForm(all) : formOf(all.inline, all);
  if (isNew) return newForm(all);
  const article = all.articles.find((item) => String(item.id) === id);
  return article ? formOf(article, all) : null;
}

function rename(): void {
  if (named.value || !settings.value || !loaded) return;
  form.title = titleFor(form as ArticleForm, settings.value);
  // Not typed, so not a change to keep.
  loaded = { ...loaded, title: form.title };
}

function name(event: Event): void {
  form.title = (event.target as HTMLInputElement).value;
  named.value = form.title.trim() !== "";
}

watch(
  () => [form.type, form.model, form.dictionary, form.url],
  (_now, before) => before[0] !== undefined && rename(),
);
watch(form, () => {
  if (loaded) draft.keepChanges(form as ArticleForm, loaded);
});

/** The knobs that were measured to be the best for this model. */
function chooseModel(key: string | null): void {
  if (!key || !settings.value) return;
  Object.assign(form, { model: key, ...knobsOf(key, settings.value) });
}

async function save(): Promise<void> {
  if (busy.value) return;
  const article = form as ArticleForm;
  const body = { title: article.title, type: article.type, parameters: parametersOf(article) };
  const send = () => {
    if (isPopup) return sendJson("PUT", url, { inline: body });
    if (isNew) return sendJson("POST", `${url}/articles`, body);
    return sendJson("PUT", `${url}/articles/${id}`, body);
  };
  const saved = await queue.add(() => run(send));
  if (saved === null) void focusOnError();
  else await close();
}

async function close(): Promise<void> {
  busy.value = true;
  await Promise.all([session.askBoot(), menu.ask()]);
  // Closed meanwhile: the reader is somewhere else already.
  if (!closing.aborted) leave();
}

async function askToDelete(): Promise<void> {
  asking.value = true;
  await nextTick();
  keepButton.value?.focus();
}

async function keep(): Promise<void> {
  asking.value = false;
  await nextTick();
  deleteButton.value?.focus();
}

async function remove(): Promise<void> {
  if (busy.value) return;
  const send = () =>
    sendJson("DELETE", `${url}/articles/${id}`).catch((err: unknown) => {
      // Deleted already: the first answer was lost.
      if (!(err instanceof Refused && err.status === 404)) throw err;
      return true;
    });
  const gone = await queue.add(() => run(send));
  if (gone) await close();
}

onBeforeUnmount(() => draft.drop());
</script>

<template>
  <SettingsScreen :title="title" :line="settings ? `${settings.name} books` : undefined" :up="up" nested>
    <p v-if="refusal || missing" role="alert">
      {{ refusal || "There is no such article" }}.
      <RouterLink :to="refusal ? '/settings' : up">Back to the settings</RouterLink>
    </p>
    <p v-else-if="!settings || !form.type" class="note" role="status">Loading the article…</p>
    <form v-else class="form narrowed" novalidate @submit.prevent="save">
      <p v-if="isPopup">Shown in the popup when you tap a word, instead of a dictionary.</p>
      <FormField
        v-if="!isPopup"
        v-slot="{ control }"
        label="Button name in the reader"
        :error="fields.title"
      >
        <input type="text" maxlength="100" :value="form.title" v-bind="control" @input="name" />
      </FormField>
      <FormField v-slot="{ control }" label="What it shows" :error="fields.type">
        <select v-model="form.type" v-bind="control">
          <option v-for="type in types" :key="type" :value="type">{{ typeLabel(type) }}</option>
        </select>
      </FormField>

      <template v-if="isAi(form.type)">
        <FormField
          v-if="form.type === OWN_PROMPT"
          v-slot="{ control }"
          label="What to ask the AI"
          :error="fields.prompt"
        >
          <textarea v-model="form.prompt" :placeholder="PROMPT_EXAMPLE" v-bind="control"></textarea>
          <small>
            Lexiflux puts in <code>{word}</code>, <code>{sentence}</code>,
            <code>{text_language}</code> and <code>{user_language}</code>.
          </small>
        </FormField>
        <ChoiceCard
          :model-value="form.model ?? null"
          label="Who writes it"
          :options="settings.models.map((item) => ({ value: item.key, label: item.title, hint: item.hint }))"
          :error="fields.model"
          @update:model-value="chooseModel"
        />
        <p v-if="!model" class="warning">
          {{ form.model }} is no longer offered. Choose another one.
        </p>
        <div v-if="model?.efforts.length || model?.tiers.length" class="group">
          <div class="pair">
            <FormField
              v-if="model.efforts.length"
              v-slot="{ control }"
              label="Reasoning"
              :error="fields.effort"
            >
              <select v-model="form.effort" v-bind="control">
                <option v-for="effort in [...model.efforts, '']" :key="effort" :value="effort">
                  {{ knobLabel(effort) }}
                </option>
              </select>
            </FormField>
            <FormField
              v-if="model.tiers.length"
              v-slot="{ control }"
              label="Processing"
              :error="fields.tier"
            >
              <select v-model="form.tier" v-bind="control">
                <option v-for="tier in [...model.tiers, '']" :key="tier" :value="tier">
                  {{ knobLabel(tier) }}
                </option>
              </select>
            </FormField>
          </div>
          <p v-if="form.tier === 'priority'" class="note">
            Priority: about 2× the price, about 3× faster.
          </p>
        </div>
      </template>

      <ChoiceCard
        v-else-if="form.type === DICTIONARY"
        :model-value="form.dictionary ?? null"
        label="Dictionary"
        :options="settings.translators"
        :error="fields.dictionary"
        @update:model-value="form.dictionary = $event ?? undefined"
      />

      <template v-else>
        <FormField v-slot="{ control }" label="Website">
          <select
            :value="WEBSITES.includes(form.url ?? '') ? form.url : ''"
            v-bind="control"
            @change="form.url = ($event.target as HTMLSelectElement).value || form.url"
          >
            <option value="">Another website</option>
            <option v-for="site in WEBSITES" :key="site" :value="site">{{ siteName(site) }}</option>
          </select>
        </FormField>
        <FormField v-slot="{ control }" label="Address" :error="fields.url">
          <input
            v-model="form.url"
            type="url"
            inputmode="url"
            autocapitalize="off"
            autocomplete="off"
            spellcheck="false"
            placeholder="https://example.com/{term}"
            v-bind="control"
          />
          <small>
            Lexiflux puts in <code>{term}</code>, the languages <code>{lang}</code> and
            <code>{toLang}</code>, their codes <code>{langCode}</code> and
            <code>{toLangCode}</code>, for Lingea <code>{toLangLingea}</code> and the word in Latin
            letters <code>{termLatin}</code>.
          </small>
        </FormField>
        <div class="card">
          <label class="row">
            <span class="what">
              Open in a new window at once
              <small>Otherwise the article has a button that opens it</small>
            </span>
            <input v-model="form.window" class="switch" type="checkbox" role="switch" />
          </label>
        </div>
      </template>

      <section v-if="asking" class="group" aria-label="Delete the article">
        <p>Delete “{{ form.title }}”? Its button leaves the reader.</p>
        <div class="pair">
          <button ref="keepButton" type="button" class="button light" @click="keep">Keep</button>
          <button type="button" class="button danger" :disabled="!canSend" @click="remove">
            Delete
          </button>
        </div>
      </section>
      <div v-else class="pair">
        <button
          v-if="!isPopup && !isNew"
          ref="deleteButton"
          type="button"
          class="button danger"
          :disabled="!canSend"
          @click="askToDelete"
        >
          Delete
        </button>
        <button type="submit" class="button main" :disabled="!canSend">Save</button>
      </div>
      <p v-if="message" class="error" role="alert">{{ message }}</p>
      <p v-if="busy" class="note" role="status">Saving…</p>
    </form>
  </SettingsScreen>
</template>

<style scoped>
.wide .narrowed {
  max-width: 560px;
}

code {
  overflow-wrap: anywhere;
}
</style>

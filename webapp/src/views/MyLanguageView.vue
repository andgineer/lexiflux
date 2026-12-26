<script setup lang="ts">
import { onBeforeUnmount, reactive, shallowRef, watch } from "vue";
import { getJson, Refused, sendJson, SignedOut } from "../api";
import FormField from "../components/FormField.vue";
import FormScreen from "../components/FormScreen.vue";
import { Draft } from "../draft";
import { untilHad } from "../reader/connection";
import { useConnection } from "../reader/useConnection";
import { useSession } from "../stores/session";
import { useLeave } from "../useLeave";
import { useSending } from "../useSending";

interface MyLanguage {
  language: string | null;
  languages: { code: string; name: string }[];
}

const URL = "/api/my-language";

const session = useSession();
const connection = useConnection();
const leave = useLeave();
const { busy, message, fields, send } = useSending();

const known = shallowRef<MyLanguage | null>(null);
const entered = reactive({ language: null as string | null, everywhere: false });
const draft = new Draft<typeof entered>(session.boot?.user, "my-language");
const closing = new AbortController();
watch(entered, () => {
  if (known.value) draft.keepChanges(entered, { language: known.value.language, everywhere: false });
});
void load();

async function load(): Promise<void> {
  try {
    const ask = () => session.request(() => getJson<MyLanguage>(URL));
    known.value = await untilHad(connection, ask, closing.signal);
    Object.assign(entered, { language: known.value.language }, draft.read());
  } catch (err) {
    if (err instanceof Refused) message.value = "The languages did not load.";
    else if (!closing.signal.aborted && !(err instanceof SignedOut)) throw err;
  }
}

async function save(): Promise<void> {
  if (!(await send(() => sendJson("PUT", URL, entered)))) return;
  busy.value = true;
  await session.askBoot();
  // Closed meanwhile: the reader is somewhere else already.
  if (!closing.signal.aborted) leave();
}

onBeforeUnmount(() => {
  closing.abort();
  draft.drop();
});
</script>

<template>
  <FormScreen title="My language" offline="The language can be changed only with one.">
    <form v-if="known" class="form" novalidate @submit.prevent="save">
      <p v-if="!known.language">
        <strong>Welcome to Lexiflux!</strong> Choose the language you speak: translations and
        explanations are written in it.
      </p>
      <FormField v-slot="{ control }" label="I speak" :error="fields.language">
        <select v-model="entered.language" v-bind="control">
          <option v-if="!known.language" :value="null">Choose your language</option>
          <option v-for="{ code, name } in known.languages" :key="code" :value="code">
            {{ name }}
          </option>
        </select>
      </FormField>
      <div v-if="known.language" class="card">
        <label class="row">
          <span class="what">
            Translate all my books to it
            <small>Otherwise each language you read keeps its own setting</small>
          </span>
          <input v-model="entered.everywhere" class="switch" type="checkbox" role="switch" />
        </label>
      </div>
      <button type="submit" class="button" :disabled="busy || !session.online">Save</button>
    </form>
    <p v-else-if="!message" class="note" role="status">Loading the languages…</p>
    <p v-if="message" class="error" role="alert">{{ message }}</p>
  </FormScreen>
</template>

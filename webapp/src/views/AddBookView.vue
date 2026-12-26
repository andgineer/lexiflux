<script setup lang="ts">
import { computed, onBeforeUnmount, watch } from "vue";
import { useRouter } from "vue-router";
import AppIcon from "../components/AppIcon.vue";
import CalibreSetup from "../components/CalibreSetup.vue";
import FormField from "../components/FormField.vue";
import FormScreen from "../components/FormScreen.vue";
import { isLink, useImports } from "../stores/imports";
import { useSession } from "../stores/session";
import { focusOnError } from "../useSending";

const router = useRouter();
const session = useSession();
const imports = useImports();

const failure = computed(() => (imports.isOwn ? imports.failure : null));
const errors = computed(() => failure.value?.fields ?? {});
/** Not about one of the fields. */
const message = computed(() =>
  Object.keys(errors.value).length ? undefined : failure.value?.error,
);

function choose(event: Event): void {
  imports.file = (event.target as HTMLInputElement).files?.[0] ?? null;
  imports.dismiss();
}

watch(
  () => imports.added,
  (added) => added && imports.isOwn && void router.replace(`/library/edit/${added.book}?added`),
);
watch(failure, (it) => it && void focusOnError());
imports.resume();

onBeforeUnmount(() => {
  // Of a running import the entered things may still be needed.
  if (imports.running && imports.isOwn) return;
  imports.resetForm();
  if (imports.isOwn) imports.dismiss();
});
</script>

<template>
  <FormScreen title="Add a book" offline="A book can be added only with one.">
    <div v-if="imports.running" class="wait" role="status">
      <span class="spinner"></span>
      <div>
        <p>Adding {{ imports.running.name }}…</p>
        <p v-if="session.online" class="note">
          A long book or a page with many pictures takes a while. You can leave: the book comes to
          your library by itself.
        </p>
        <p v-else class="note">It goes on by itself when the connection is back.</p>
      </div>
      <RouterLink to="/library" class="button light">To the library</RouterLink>
    </div>
    <form v-else class="form" novalidate @submit.prevent="imports.add">
      <div class="field">
        <label class="file">
          <AppIcon name="file" :size="28" />
          <span class="name">{{ imports.file ? imports.file.name : "Choose a file" }}</span>
          <small>{{ imports.file ? "Choose another file" : "EPUB, HTML or TXT" }}</small>
          <input
            type="file"
            accept=".epub,.txt,.html"
            :aria-invalid="errors.file ? 'true' : undefined"
            :aria-describedby="errors.file ? 'file-error' : undefined"
            @change="choose"
          />
        </label>
        <p v-if="errors.file" id="file-error" class="error" role="alert">{{ errors.file }}</p>
        <button v-if="imports.file" type="button" class="button light" @click="imports.file = null">
          Remove the file
        </button>
      </div>

      <template v-if="!imports.file">
        <FormField
          v-slot="{ control }"
          label="Or paste a link or text"
          :error="errors.url ?? errors.pasted_content"
        >
          <textarea
            v-model="imports.typed.text"
            v-bind="control"
            placeholder="https://… or the text itself"
          ></textarea>
        </FormField>
        <FormField
          v-if="isLink(imports.typed.text)"
          v-slot="{ control }"
          label="How much of the page to keep"
        >
          <select v-model="imports.typed.cleaning" v-bind="control">
            <option value="moderate">The article, without menus and ads</option>
            <option value="aggressive">The article, cleaned harder</option>
            <option value="minimal">Almost everything, with links</option>
          </select>
        </FormField>
        <FormField v-else-if="imports.typed.text.trim()" v-slot="{ control }" label="The pasted text is">
          <select v-model="imports.typed.format" v-bind="control">
            <option value="txt">Plain text</option>
            <option value="html">HTML</option>
          </select>
        </FormField>
      </template>

      <p v-if="message" class="error" role="alert">{{ message }}</p>
      <button type="submit" class="button" :disabled="!session.online">Add book</button>
    </form>

    <CalibreSetup />
  </FormScreen>
</template>

<style scoped>
.wait {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 14px;
  padding: 16px;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--surface);
}

.wait > div {
  display: flex;
  flex: 1 1 200px;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
  overflow-wrap: anywhere;
}

.wait .button {
  width: 100%;
}

.file {
  position: relative;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 6px;
  min-height: 132px;
  padding: 12px;
  border: 2px dashed #8c98a3;
  border-radius: 16px;
  background: var(--surface);
  text-align: center;
  cursor: pointer;
}

.file:focus-within {
  outline: 3px solid var(--link);
  outline-offset: 2px;
}

.file:has([aria-invalid]) {
  border-color: var(--danger);
}

.name {
  max-width: 100%;
  font-size: 18px;
  overflow-wrap: anywhere;
}

/* Over the whole area, so a file can be dropped on it. */
.file input {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  opacity: 0;
  cursor: pointer;
}
</style>

<script setup lang="ts">
import { ref, useTemplateRef } from "vue";
import { sendJson } from "../api";
import { useSession } from "../stores/session";
import { useSending } from "../useSending";
import AppIcon from "./AppIcon.vue";
import FormField from "./FormField.vue";

const session = useSession();
const { busy, message, send } = useSending();

const open = ref(false);
const token = ref("");
const address = location.origin;
const copied = ref("");
const addressField = useTemplateRef<HTMLInputElement>("addressField");
const tokenField = useTemplateRef<HTMLInputElement>("tokenField");

async function makeToken(): Promise<void> {
  await send(async () => {
    const answer = await sendJson<{ token: string }>("POST", "/api/generate-token/", {
      name: "Calibre Plugin",
    });
    token.value = answer.token;
    copied.value = "";
  });
}

async function copy(what: string, field: HTMLInputElement | null): Promise<void> {
  field?.select();
  try {
    await navigator.clipboard.writeText(field?.value ?? "");
    copied.value = `${what} copied`;
  } catch {
    // Plain http has no clipboard.
    copied.value = `${what} selected: copy it with the keyboard or the menu`;
  }
}
</script>

<template>
  <section class="card" aria-label="Calibre">
    <button type="button" class="row" :aria-expanded="open" @click="open = !open">
      <AppIcon name="book" />
      <span class="what">
        Send books from Calibre
        <small>Set up the plugin once, then send from Calibre</small>
      </span>
      <AppIcon :name="open ? 'down' : 'forward'" :size="18" />
    </button>
    <div v-if="open" class="setup">
      <p>
        <a href="https://calibre-ebook.com/" target="_blank" rel="noopener">Calibre</a> is a free
        program for e-books. Its plugin sends books straight to Lexiflux.
      </p>
      <RouterLink v-if="session.boot?.single_user && session.online" to="/library/calibre">
        Connect a local library for search
      </RouterLink>
      <h2>First time</h2>
      <a v-if="session.online" class="button light" href="/api/calibre-plugin/" download>
        Download the plugin
      </a>
      <button v-else type="button" class="button" disabled>Download the plugin</button>
      <ol>
        <li>In Calibre: Preferences → Plugins → Load plugin from file.</li>
        <li>Restart Calibre.</li>
        <li>
          Select one or more books and choose <b>Send to Lexiflux</b> from the toolbar or the book
          menu, or press Cmd+Shift+L on macOS, Ctrl+Shift+L on Windows and Linux.
        </li>
        <li>
          EPUB, HTML and TXT are sent at once. For other formats that Calibre converts choose
          <b>Convert and send</b>. After a single book, <b>Open in Lexiflux</b> opens it.
        </li>
      </ol>

      <h2>Change the settings of the plugin</h2>
      <p>
        In Calibre: Preferences → Plugins → Send to Lexiflux → Customize plugin. Enter these values:
      </p>
      <FormField v-slot="{ control }" label="Server URL">
        <span class="copy">
          <input ref="addressField" v-bind="control" :value="address" readonly />
          <button type="button" class="button light" @click="copy('Server URL', addressField)">
            Copy<span class="hidden"> the server URL</span>
          </button>
        </span>
      </FormField>
      <FormField v-if="token" v-slot="{ control }" label="API token">
        <span class="copy">
          <input ref="tokenField" v-bind="control" :value="token" readonly />
          <button type="button" class="button light" @click="copy('API token', tokenField)">
            Copy<span class="hidden"> the API token</span>
          </button>
        </span>
      </FormField>
      <button
        type="button"
        class="button light"
        :disabled="busy || !session.online"
        @click="makeToken"
      >
        {{ token ? "Make another API token" : "Make an API token" }}
      </button>
      <p class="note">A new token replaces the one that the plugin has.</p>
      <p role="status" class="note">{{ copied }}</p>
      <p v-if="message" class="error" role="alert">{{ message }}</p>
    </div>
  </section>
</template>

<style scoped>
.setup {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 14px;
}

h2 {
  margin: 8px 0 0;
  font-size: 16px;
}

ol {
  margin: 0;
  padding-left: 22px;
}

li + li {
  margin-top: 6px;
}

.copy {
  display: flex;
  gap: 8px;
}

.hidden {
  position: absolute;
  overflow: hidden;
  width: 1px;
  height: 1px;
  clip-path: inset(50%);
}
</style>

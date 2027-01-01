<script setup lang="ts">
import { computed, onScopeDispose, ref } from "vue";
import { getJson, Refused, sendJson } from "../api";
import FormField from "../components/FormField.vue";
import { useSession } from "../stores/session";
import ChoiceCard from "./ChoiceCard.vue";
import { safeCalibreUrl } from "../librarySearch";
const emit = defineEmits<{ status: [catalog: Catalog] }>();

interface Activity {
  title: string;
  state: "reading" | "downloading" | "preparing" | "ready" | "failed";
  percent: number;
}

const states = {
  waiting: "Waiting to start",
  scanning: "Checking for changes",
  downloading: "Downloading the search model",
  metadata: "Indexing titles and descriptions",
  reading: "Extracting book text",
  indexing: "Indexing passages",
  ready: "Scan complete",
  paused: "Paused",
  failed: "Indexing interrupted",
  unavailable: "Meaning search is unavailable on this server",
};

const repairs = [
  { label: "PDFs without selectable text", issues: ["scan"] },
  { label: "Missing files", issues: ["missing"] },
  { label: "Conversion failures and timeouts", issues: ["conversion", "timeout"] },
  { label: "Unreadable files", issues: ["unreadable"] },
] as const;

interface Problem {
  id: number;
  title: string;
  url: string;
  issue: typeof repairs[number]["issues"][number];
}

interface IndexStatus {
  state: keyof typeof states;
  title: string;
  percent: number;
  searchable: number;
  lexical: number;
  lexical_failed: number;
  indexed: number;
  failed: number;
  problems: Problem[];
  generated?: { id: number; title: string; token: string }[];
  total: number;
  scanned: number;
  message: string;
}

interface Candidate {
  id: number;
  title: string;
  author: string;
  token: string;
  format: string;
}

interface Catalog {
  conversion?: { id: number; title: string; state: "converting" | "added" | "failed"; error?: string; warning?: string };
  custom: string | null;
  detected: string | null;
  count: number | null;
  index: IndexStatus | null;
  activity: Activity[];
}

const labels = {
  reading: "Reading from Calibre",
  downloading: "Downloading the search model",
  preparing: "Preparing meaning search",
  ready: "Imported",
  failed: "Import failed",
};
const url = "/api/calibre";
const session = useSession();
const catalog = ref<Catalog>();
const mode = ref<"auto" | "custom">("auto");
const folder = ref("");
const busy = ref(false);
const error = ref("");
const message = ref("");
const selected = computed(() => mode.value === "custom" ? folder.value.trim() : null);
const changed = computed(() => selected.value !== catalog.value?.custom);
const status = computed(() => catalog.value?.index);
const groups = computed(() => repairs.map(({ label, issues }) => ({
  label,
  kind: issues[0],
  books: (status.value?.problems ?? []).filter(book => issues.some(issue => issue === book.issue)),
})).filter(group => group.books.length));
const confirmRebuild = ref(false);
const retryMessage = ref("");
const exportMessage = ref("");
const exporting = ref(false);
const conversion = computed(() => catalog.value?.conversion);
const converting = computed(() => conversion.value?.state === "converting");
const connected = computed(() => catalog.value?.custom ?? catalog.value?.detected);
const choices = ref<{ folder: string; books: Candidate[] }>();
const filter = ref("");
const conversionError = ref("");
const matches = computed(() => {
  const query = filter.value.toLowerCase().trim();
  return choices.value?.books.filter(book =>
    `${book.title} ${book.author} ${book.id}`.toLowerCase().includes(query),
  ) ?? [];
});
const batch = ref<number>();
const retrying = ref<Problem>();
const active = computed(() => converting.value || (status.value && !["ready", "paused", "unavailable", "failed"].includes(status.value.state)) || catalog.value?.activity.some(
  (job) => job.state !== "ready" && job.state !== "failed",
));
let timer: number | undefined;
let closed = false;
let latest = 0;
let pendingConversion: number | undefined;

async function update(action: "check" | "save" | "poll" | "sync" | "pause" | "resume" | "rebuild" | "retry", problem?: Problem) {
  const request = ++latest;
  window.clearTimeout(timer);
  if (action !== "poll") {
    retryMessage.value = "";
    retrying.value = undefined;
    batch.value = undefined;
    if (action === "save") exportMessage.value = "";
    busy.value = true;
    message.value = error.value = "";
  }
  try {
    const result = await session.request(() => {
      if (action === "save") return sendJson<Catalog>("PUT", url, { folder: selected.value });
      if (action === "check" || action === "poll") return getJson<Catalog>(url);
      if (problem) {
        return sendJson<Catalog>("POST", url, {
          action, id: problem.id, folder: catalog.value?.custom ?? catalog.value?.detected,
        });
      }
      return sendJson<Catalog>("POST", url, { action });
    });
    if (closed || request !== latest) return;
    if (!catalog.value || action === "save") {
      folder.value = result.custom ?? "";
      mode.value = result.custom ? "custom" : "auto";
    }
    if (action !== "poll" || result.custom !== catalog.value?.custom) confirmRebuild.value = false;
    if (action === "sync" && status.value?.failed) batch.value = status.value.failed;
    catalog.value = result;
    if (choices.value && choices.value.folder !== connected.value) {
      choices.value = undefined;
      conversionError.value = filter.value = "";
    }
    if (choices.value) {
      const excluded = new Set(result.index?.generated?.map(book => book.id));
      if (conversion.value?.state === "added" && pendingConversion === conversion.value.id) {
        excluded.add(conversion.value.id);
      }
      if (excluded.size) choices.value.books = choices.value.books.filter(book => !excluded.has(book.id));
    }
    if (!converting.value) pendingConversion = undefined;
    emit("status", result);
    if (batch.value && result.index) {
      if (result.index.state === "ready") {
        retryMessage.value = `Retry finished. ${result.index.failed} books still need attention.`;
        batch.value = undefined;
      } else if (active.value) {
        retryMessage.value = `Retrying ${batch.value} failed books. You can leave this page.`;
      } else {
        retryMessage.value = "";
      }
    }
    if (problem) {
      retrying.value = problem;
      retryMessage.value = `Reindex requested for “${problem.title}”.`;
    }
    const retried = retrying.value;
    if (retried && result.index?.problems) {
      const failed = result.index.problems.find(book => book.id === retried.id);
      if (failed) {
        retryMessage.value = failed.issue === "scan"
          ? `“${retried.title}” still has no extractable text. Check the OCR setup and language packs below.`
          : `“${retried.title}” still needs repair. Check the instructions for its error group.`;
        retrying.value = undefined;
      } else if (result.index.state === "ready") {
        retryMessage.value = `Reindex finished. “${retried.title}” is no longer on the error list.`;
        retrying.value = undefined;
      }
    }
    if (action === "save") message.value = "Library location saved.";
  } catch (err) {
    if (request !== latest || action === "poll") return;
    if (problem) retryMessage.value = "Could not queue this book. Check the connection and retry.";
    else if (err instanceof Refused && err.fault.fields?.folder) error.value = err.fault.fields.folder;
    else message.value = "Could not reach the server. Try again.";
  } finally {
    if (!closed && request === latest) {
      busy.value = false;
      timer = window.setTimeout(() => void update("poll"), active.value ? 3000 : 30000);
    }
  }
}

async function convert(book?: Candidate) {
  if (busy.value || changed.value || converting.value) return;
  busy.value = true;
  conversionError.value = "";
  ++latest;
  window.clearTimeout(timer);
  try {
    if (book) {
      await session.request(() => sendJson("POST", url, {
        action: "convert", folder: choices.value?.folder, id: book.id, token: book.token,
      }));
      pendingConversion = book.id;
    } else {
      choices.value = await session.request(() => getJson<{ folder: string; books: Candidate[] }>(url + "?exports=1"));
    }
  } catch (err) {
    conversionError.value = (err instanceof Refused && err.fault.error) || "Check your connection and retry.";
  } finally {
    busy.value = false;
    if (!closed) await update("check");
  }
}

async function exportBooks() {
  const books = status.value?.generated;
  const folder = catalog.value?.custom ?? catalog.value?.detected;
  if (!books?.length || !folder || busy.value) return;
  exporting.value = busy.value = true;
  ++latest;
  window.clearTimeout(timer);
  let added = 0;
  let warning = "";
  try {
    for (const { id, token, title } of books) {
      if (closed) break;
      exportMessage.value = `Adding ${added + 1} of ${books.length} · ${title}`;
      const saved = await session.request(() => sendJson<{ warning?: string }>("POST", url, { action: "export", folder, id, token }));
      warning ||= saved.warning || "";
      added++;
    }
    exportMessage.value = `Added ${added} EPUBs to Calibre. ${warning || "The next scan will pick them up."}`;
  } catch (err) {
    const detail = err instanceof Refused ? err.fault.error : null;
    exportMessage.value = `Added ${added} of ${books.length}. ${detail || "Check your connection and retry."}`;
  } finally {
    exporting.value = busy.value = false;
    if (!closed) await update("check");
  }
}

if (session.boot?.single_user) void update("check");
onScopeDispose(() => {
  closed = true;
  window.clearTimeout(timer);
});
</script>

<template>
  <div class="settings"><div class="form">
    <p v-if="!session.boot?.single_user">Local Calibre libraries require single-user mode.</p>
    <template v-else>
      <section v-if="catalog" class="group">
        <h2>Book Chat library</h2>
        <div class="card">
          <div class="row">
            <span class="what" role="status">
              <span v-if="catalog.count !== null">
                Connected · {{ catalog.count.toLocaleString() }} {{ catalog.count === 1 ? "book" : "books" }}
              </span>
              <span v-else>Not connected</span>
              <small>{{ catalog.custom || catalog.detected || "No Calibre library detected" }}</small>
            </span>
          </div>
        </div>
        <p class="note">Ask Library searches without importing. In reader chat, searching inside a book imports a private, archived copy.</p>
      </section>

      <button type="button" class="button plain" :disabled="busy || !session.online" @click="update('check')">
        {{ busy && !catalog ? "Checking…" : "Check connection" }}
      </button>

      <section v-if="status && catalog?.count != null" class="group">
        <h2>Semantic search</h2>
        <div class="card">
          <div class="inside">
            <strong role="status">{{ states[status.state] }}</strong>
            <template v-if="status.state !== 'unavailable'">
              <progress v-if="status.total" :value="status.indexed + status.failed" :max="status.total" aria-label="Books processed" />
              <span>{{ status.indexed }} of {{ status.total }} books indexed in full</span>
              <small>{{ status.searchable }} searchable by title and description</small>
              <small>{{ status.lexical }} with searchable word counts · {{ status.lexical_failed }} failed</small>
              <small v-if="retryMessage" role="status">{{ retryMessage }}</small>
              <button v-if="status.failed" class="button" type="button"
                :disabled="busy || !session.online || !!batch" @click="update('sync')">
                Retry all failed books ({{ status.failed }})
              </button>
              <details v-if="status.problems.length">
                <summary>{{ status.problems.length }} with metadata only due to errors</summary>
                <p class="note">
                  New and changed files are picked up automatically. After installing tools,
                  retry all failed books once. Select a title to open it in Calibre. To import a book, select it in
                  Calibre and click <b>Send to Lexiflux</b>.
                </p>
                <details v-for="group in groups" :key="group.kind" class="repair" open>
                  <summary>{{ group.label }} ({{ group.books.length }})</summary>
                  <template v-if="group.kind === 'scan'">
                    <p>Lexiflux runs OCRmyPDF locally on scans and creates searchable EPUBs.
                      The originals stay in Calibre. Large scans can take several minutes each.</p>
                    <details class="setup">
                      <summary>Set up automatic OCR on macOS</summary>
                      <ol>
                        <li>In Terminal with <a href="https://brew.sh/" target="_blank" rel="noopener">Homebrew</a>, run
                          <code>brew install ocrmypdf tesseract-lang poppler</code>
                          <code>tesseract --list-langs</code>
                        </li>
                        <li>Check <b>Edit metadata → Languages</b> in Calibre. For Serbian, install both
                          <b>srp</b> and <b>srp_latn</b>. For Croatian, check <b>hrv</b> and <b>srp_latn</b>.
                          Missing language metadata defaults to English.</li>
                        <li>Keep Calibre installed for EPUB conversion. Click <b>Retry all failed books</b> once.
                          If a scan still fails, check that the PDF opens and the language packs are listed.</li>
                      </ol>
                    </details>
                  </template>
                  <ol v-else-if="group.kind === 'missing'">
                    <li>Open <b>Edit metadata</b> for the selected book. Check the formats at the top right.</li>
                    <li>Click <b>Add format</b> (the book with a plus), choose the file from your backup
                      and click <b>OK</b>. If you have several formats, choose EPUB.</li>
                    <li>Click <b>View</b> to check that the restored file opens. A catalog entry alone has no text to index.</li>
                  </ol>
                  <ol v-else-if="group.kind === 'conversion'">
                    <li>Lexiflux stops conversions after five minutes. In Calibre, select the book and click <b>Convert books</b>.</li>
                    <li>Choose the readable source under <b>Input format</b>, set <b>Output format</b> to <b>EPUB</b> and click <b>OK</b>.</li>
                    <li>Open <b>Jobs</b> at the bottom right. When finished, open the EPUB from the book details.
                      If conversion fails, double-click the failed job for the error and try another source format.</li>
                  </ol>
                  <ol v-else>
                    <li>In Calibre, click <b>View</b> and try copying a paragraph. If it opens but has no text, obtain a text edition.</li>
                    <li>Use <b>Save to disk</b> to back up the original. In <b>Edit metadata → Add format</b>,
                      select a working EPUB, confirm replacement if prompted and click <b>OK</b>.</li>
                  </ol>
                  <ul>
                    <li v-for="problem in group.books" :key="problem.id" class="problem">
                      <a v-if="safeCalibreUrl(problem.url, String(problem.id))" :href="problem.url" title="Show in Calibre">{{ problem.title }}</a>
                      <span v-else>{{ problem.title }} · ID {{ problem.id }}</span>
                      <button
                        class="button plain"
                        type="button"
                        :disabled="busy || !session.online || status.state === 'paused'"
                        :aria-label="`Reindex ${problem.title}`"
                        @click="update('retry', problem)"
                      >Reindex</button>
                    </li>
                  </ul>
                </details>
                <small v-if="status.state === 'paused'">Resume indexing to retry individual books.</small>
              </details>
              <details v-if="status.generated?.length" class="repair">
                <summary>Searchable OCR copies ({{ status.generated.length }})</summary>
                <p>These EPUBs are stored locally for search and reading. OCR can make mistakes.
                  To add them to the same Calibre records, quit Calibre first and keep this page open.
                  Existing formats are preserved.</p>
                <ul><li v-for="book in status.generated" :key="book.token">{{ book.title }}</li></ul>
                <button class="button plain" :disabled="busy || converting || changed || !session.online" @click="exportBooks">
                  {{ exporting ? "Adding EPUBs…" : "Add all OCR EPUBs to Calibre" }}
                </button>
              </details>
              <small v-if="exportMessage" role="status">{{ exportMessage }}</small>
              <span v-if="status.title" class="title">{{ status.title }}</span>
              <small v-if="status.state === 'indexing' || status.state === 'metadata'">{{ status.percent }}% complete</small>
              <p v-if="status.state === 'failed'" class="error">{{ status.message }}</p>
              <small v-if="status.scanned">Last scan {{ new Date(status.scanned * 1000).toLocaleString() }}</small>
            </template>
          </div>
          <div v-if="status.state !== 'unavailable'" class="inside">
            <div class="pair">
              <button class="button" :disabled="busy || !session.online" @click="update(status.state === 'paused' ? 'resume' : 'pause')">
                {{ status.state === 'paused' ? 'Resume' : 'Pause' }}
              </button>
              <button class="button plain" :disabled="busy || !session.online" @click="update('sync')">Sync now</button>
            </div>
            <template v-if="confirmRebuild">
              <p class="note">Replace the search index and process every book again? Your books stay unchanged.</p>
              <div class="pair">
                <button class="button plain" @click="confirmRebuild = false">Cancel</button>
                <button class="button" :disabled="busy || !session.online" @click="update('rebuild')">Rebuild</button>
              </div>
            </template>
            <button v-else class="button plain" :disabled="busy || !session.online" @click="confirmRebuild = true">Rebuild index</button>
          </div>
        </div>
        <p v-if="status.state !== 'unavailable'" class="note">
          Lexiflux indexes books locally and checks for changes every 15 minutes while running. Pausing keeps completed results searchable.
        </p>
      </section>

      <section v-if="catalog?.count != null" class="group">
        <h2>Save EPUBs to Calibre</h2>
        <div class="card">
          <div class="inside">
            <p class="note">Optional. Quit Calibre first. Choose a book to convert locally and add
              an EPUB to its record. Original files and existing EPUBs stay unchanged.</p>
            <span v-if="conversion" role="status">
              <template v-if="converting">Converting “{{ conversion.title }}”. You can leave this page.</template>
              <template v-else-if="conversion.state === 'added'">Added an EPUB for “{{ conversion.title }}”. {{ conversion.warning }}</template>
              <template v-else>“{{ conversion.title }}” · {{ conversion.error }}</template>
            </span>
            <span v-if="conversionError" class="error" role="alert">{{ conversionError }}</span>
            <button class="button plain" type="button" :disabled="busy || converting || changed || !session.online"
              @click="convert()">{{ choices ? "Refresh list" : "Show eligible books" }}</button>
            <template v-if="choices?.books.length">
              <input v-model="filter" type="search" placeholder="Title, author or ID" aria-label="Filter eligible books" />
              <ul v-if="matches.length">
                <li v-for="book in matches" :key="book.token" class="problem">
                  <span>{{ book.title }} · {{ book.author }}<br /><small>{{ book.format }} · ID {{ book.id }}</small></span>
                  <button class="button plain" type="button" :aria-label="`Add EPUB for ${book.title}`"
                    :disabled="busy || converting || changed || !session.online" @click="convert(book)">Add EPUB</button>
                </li>
              </ul>
              <small v-else>No matching books.</small>
            </template>
            <small v-else-if="choices">No books eligible for conversion. Check searchable OCR copies separately.</small>
          </div>
        </div>
      </section>

      <form v-if="catalog" class="form" @submit.prevent="update('save')">
        <ChoiceCard
          v-model="mode"
          label="Library location"
          :disabled="busy"
          :options="[
            { value: 'auto', label: 'Detect automatically', hint: catalog.detected || 'Use the current library in Calibre' },
            { value: 'custom', label: 'Use a different folder' },
          ]"
        >
          <div v-if="mode === 'custom'" class="inside">
            <FormField v-slot="{ control }" label="Library folder" :error="error">
              <input v-bind="control" v-model="folder" :disabled="busy" required spellcheck="false" @input="error = ''" />
            </FormField>
            <p class="note">Enter the full path to the folder containing metadata.db on the computer running Lexiflux.</p>
          </div>
        </ChoiceCard>
        <button type="submit" class="button" :disabled="!changed || busy || !session.online">Save location</button>
      </form>
      <p v-if="message" role="status">{{ message }}</p>

      <section v-if="catalog" class="group">
        <h2>Book Chat imports</h2>
        <div v-if="catalog.activity.length" class="card">
          <div v-for="(job, index) in catalog.activity" :key="index" class="row">
            <span class="what">
              <span>{{ job.title }}</span>
              <small>{{ labels[job.state] }}<template v-if="job.state === 'preparing'"> · {{ job.percent }}%</template></small>
              <progress v-if="job.state === 'preparing'" :value="job.percent" max="100" :aria-label="job.title" />
            </span>
          </div>
        </div>
        <p v-else class="note">No imports since the server started.</p>
      </section>
    </template>
  </div></div>
</template>

<style scoped>
.title, li { overflow-wrap: anywhere; }
summary { cursor: pointer; }
ul {
  margin: 8px 0;
  list-style: none;
  padding: 0 4px;
  max-height: 45vh;
  overflow-y: auto;
}
li { padding: 8px 0; }
.problem { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.problem button { width: auto; flex: none; }
li a { color: inherit; text-decoration: underline; text-underline-offset: 0.15em; }
.repair { margin-top: 16px; font-size: 0.94rem; line-height: 1.45; }
.repair > summary { font-weight: 600; }
.repair p, ol { margin: 8px 0; }
ol { padding-left: 22px; }
ol li { padding: 3px 0; }
.setup { margin: 8px 0; padding: 8px; border: 1px solid currentColor; border-radius: 8px; }
code { overflow-wrap: anywhere; user-select: all; }
li code { display: block; margin: 6px 0; }

progress {
  width: 100%;
  accent-color: var(--ink);
}
</style>

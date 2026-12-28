<script setup lang="ts">
import { ref } from "vue";
import { RouterLink, RouterView, useRoute } from "vue-router";
import TopBar from "./components/TopBar.vue";
import { useWide } from "./useWide";
import { waitingForScreen } from "./router";
import { useSession } from "./stores/session";

const wide = useWide();
const route = useRoute();
const session = useSession();
const starting = ref(true);

async function start(work: () => Promise<void>) {
  starting.value = true;
  await work();
  starting.value = false;
}

void start(session.start);
</script>

<template>
  <p v-if="session.boot && waitingForScreen" class="no-connection" role="status">
    No answer from the server. This screen opens by itself once there is one.
    <RouterLink v-if="!route.matched.length" to="/library">To the library</RouterLink>
  </p>
  <RouterView v-if="session.boot" v-slot="{ Component }">
    <template v-if="route.meta.mainMenu">
      <TopBar v-if="wide" />
      <p v-if="!session.online" class="no-connection" role="status">No connection.</p>
      <main :class="{ standalone: wide }">
        <component :is="Component" />
      </main>
    </template>
    <component v-else :is="Component" :key="String(route.query['book-code'] ?? '')" />
  </RouterView>
  <main v-else-if="!starting" class="unknown">
    <h1>Lexiflux</h1>
    <p role="status">
      No answer from the server. Your saved books show once it has said who is reading.
    </p>
    <button type="button" class="button" @click="start(session.askBoot)">Try again</button>
  </main>
</template>

<style scoped>
.standalone {
  max-width: 592px;
  margin: 0 auto;
  padding: 24px 16px;
}

.unknown {
  display: flex;
  flex-direction: column;
  gap: 16px;
  max-width: 420px;
  margin: 0 auto;
  padding: 25vh 16px 24px;
}

h1,
p {
  margin: 0;
}

h1 {
  font: 700 30px/36px var(--serif);
}
</style>

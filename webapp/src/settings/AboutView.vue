<script setup lang="ts">
import { useSession } from "../stores/session";
import SettingsScreen from "./SettingsScreen.vue";

const session = useSession();
</script>

<template>
  <SettingsScreen title="About Lexiflux">
    <p>Version {{ session.boot?.version }}</p>
    <p>
      A reading application that supports EPUB, HTML, plain text, and web page imports. Tap any word
      or phrase to get instant translations, explanations, etymology, and AI-generated insights
      using various language models (OpenAI, Claude, Google, etc.).
    </p>
    <p>
      Features include customizable articles with AI insights, vocabulary tracking with Anki export,
      reading progress synchronization, and multi-language support.
    </p>
    <a class="button" href="https://andgineer.github.io/lexiflux/" target="_blank" rel="noopener">
      User Guide
    </a>
  </SettingsScreen>
</template>

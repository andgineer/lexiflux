import vue from "@vitejs/plugin-vue";
import { defineConfig, type Plugin } from "vite";
import { VitePWA } from "vite-plugin-pwa";

const BASE = "/static/lexiflux/app/";

// In the page itself and not in a header: the service worker answers with the page it saved.
const CONTENT_SECURITY_POLICY = [
  "default-src 'self'",
  "img-src 'self' blob: data:",
  "media-src 'self' blob:",
  // Books have their formatting in style attributes.
  "style-src-attr 'unsafe-inline'",
  "object-src 'none'",
  "frame-src 'none'",
  "base-uri 'none'",
  "form-action 'self'",
].join("; ");

const contentSecurityPolicy: Plugin = {
  name: "content-security-policy",
  // The development server needs inline scripts and styles.
  apply: "build",
  transformIndexHtml: () => [
    {
      tag: "meta",
      attrs: { "http-equiv": "Content-Security-Policy", content: CONTENT_SECURITY_POLICY },
      injectTo: "head-prepend",
    },
  ],
};

export default defineConfig({
  base: BASE,
  plugins: [
    vue(),
    contentSecurityPolicy,
    VitePWA({
      strategies: "injectManifest",
      srcDir: "src",
      filename: "sw.ts",
      injectRegister: false,
      injectManifest: {
        globPatterns: ["**/*.{js,css,html}"],
        // The worker is served from the root of the site, the build is not.
        modifyURLPrefix: { "": BASE },
      },
      manifest: {
        name: "Lexiflux",
        short_name: "Lexiflux",
        id: "/",
        start_url: "/",
        scope: "/",
        display: "standalone",
        theme_color: "#F5F7F8",
        background_color: "#F5F7F8",
        icons: [192, 512].map((size) => ({
          src: `/static/android-chrome-${size}x${size}.png`,
          sizes: `${size}x${size}`,
          type: "image/png",
        })),
      },
    }),
  ],
  build: {
    outDir: "../lexiflux/static/lexiflux/app",
    emptyOutDir: true,
  },
  server: {
    port: 5173,
    proxy: Object.fromEntries(
      [
        "/ai-keys",
        "/anki",
        "/api",
        "/accounts",
        "/book",
        "/language-preferences",
        "/library/",
        "/page",
        "/pronounce",
        "/search",
        "/static/android",
        "/translate",
        "/words-export",
      ].map(
        (path) => [path, "http://127.0.0.1:8001"],
      ),
    ),
  },
});

import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";

// Swagger UI for /docs, served by the API from the same assets folder, so the page needs no
// CDN (server/ais/openapi.py finds the files by these names). The version is in the name
// because assets are cached forever.
function swaggerUi(): Plugin {
  const dir = dirname(createRequire(import.meta.url).resolve("swagger-ui-dist/package.json"));
  const { version } = JSON.parse(readFileSync(join(dir, "package.json"), "utf8")) as { version: string };
  const files = {
    [`swagger-ui-bundle-${version}.js`]: "swagger-ui-bundle.js",
    [`swagger-ui-${version}.css`]: "swagger-ui.css",
    "swagger-ui-LICENSE.txt": "LICENSE",
    "swagger-ui-NOTICE.txt": "NOTICE",
  };
  return {
    name: "swagger-ui",
    apply: "build",
    generateBundle() {
      for (const [name, file] of Object.entries(files)) {
        this.emitFile({ type: "asset", fileName: `assets/${name}`, source: readFileSync(join(dir, file)) });
      }
    },
  };
}

// The build lands in server/ais/static, where FastAPI serves it at / (same origin as
// the API, so the bearer token needs no CORS). `npm run dev` proxies the API to a local
// `ais serve` on :8000.
export default defineConfig({
  plugins: [react(), swaggerUi()],
  build: {
    outDir: "../server/ais/static",
    emptyOutDir: true,
  },
  server: {
    proxy: {
      "/api": "http://127.0.0.1:8000",
      "/healthz": "http://127.0.0.1:8000",
      "/docs": "http://127.0.0.1:8000",
      "/openapi.json": "http://127.0.0.1:8000",
      "/assets/swagger-ui": "http://127.0.0.1:8000",
    },
  },
});

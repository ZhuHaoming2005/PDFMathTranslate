import { createHash } from "node:crypto";
import { cpSync, readFileSync, readdirSync, statSync, writeFileSync } from "node:fs";
import { resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

const web = fileURLToPath(new URL(".", import.meta.url));
const outDir = resolve(web, "../src/pdftrans/server/static");
const pdf = resolve(web, "node_modules/pdfjs-dist");
const folders = ["cmaps", "standard_fonts", "wasm", "iccs"];

export default defineConfig({
  base: "./",
  plugins: [
    react(),
    tailwindcss(),
    {
      name: "pdftrans-offline-assets",
      apply: "build",
      writeBundle() {
        for (const name of [...folders, "LICENSE"])
          cpSync(resolve(pdf, name), resolve(outDir, "pdfjs", name), { recursive: true });
      },
      closeBundle() {
        // A later wheel build from the sdist has no Node installation to compare against.
        const digests = readdirSync(outDir, { recursive: true, encoding: "utf8" })
          .filter((key) => key !== "static-files.json" && statSync(resolve(outDir, key)).isFile())
          .sort()
          .map((key) => [
            key.split(sep).join("/"),
            createHash("sha256")
              .update(readFileSync(resolve(outDir, key)))
              .digest("hex"),
          ]);
        writeFileSync(
          resolve(outDir, "static-files.json"),
          JSON.stringify(Object.fromEntries(digests)) + "\n",
        );
      },
    },
    {
      name: "pdftrans-dev-assets",
      apply: "serve",
      configureServer(server) {
        server.middlewares.use((req, _res, next) => {
          if (req.url?.startsWith("/pdfjs/"))
            req.url = req.url.replace("/pdfjs/", "/node_modules/pdfjs-dist/");
          next();
        });
      },
    },
  ],
  server: { proxy: { "/api": { target: "http://127.0.0.1:7860" } } },
  build: {
    outDir,
    emptyOutDir: true,
    assetsInlineLimit: 0,
    license: { fileName: "THIRD_PARTY_LICENSES.md" },
  },
});

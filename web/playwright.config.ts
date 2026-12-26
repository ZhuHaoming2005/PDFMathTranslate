import { defineConfig } from "@playwright/test";

const origin = `http://127.0.0.1:${process.env.PDFTRANS_TEST_PORT || "7798"}`;
export default defineConfig({
  testDir: "e2e",
  testMatch: process.env.PDFTRANS_LARGE ? /reader\.spec\.ts/ : /workspace\.spec\.ts/,
  workers: 1,
  globalSetup: "./e2e/server.ts",
  timeout: 150000,
  use: {
    baseURL: origin,
    launchOptions: { executablePath: process.env.CHROMIUM_PATH },
    locale: "zh-CN",
    viewport: { width: 1420, height: 960 },
    screenshot: "only-on-failure",
  },
});

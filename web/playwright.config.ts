import { defineConfig } from "@playwright/test";

const origin = `http://127.0.0.1:${process.env.PDFTRANS_TEST_PORT || "7798"}`;
export default defineConfig({
  testDir: "e2e",
  testMatch: process.env.PDFTRANS_LARGE ? /reader\.spec\.ts/ : /workspace\.spec\.ts/,
  workers: 1,
  timeout: 150000,
  use: {
    baseURL: origin,
    launchOptions: { executablePath: process.env.CHROMIUM_PATH },
    locale: "zh-CN",
    viewport: { width: 1420, height: 960 },
    screenshot: "only-on-failure",
  },
  webServer: {
    command: `"${process.env.PDFTRANS_PYTHON || "python"}" -m tests.browser_server`,
    cwd: "..",
    url: origin + "/fixture",
    timeout: 120000,
    reuseExistingServer: false,
    // Let Uvicorn unwind the fixture's TemporaryDirectory, including large PDFs.
    gracefulShutdown: { signal: "SIGINT", timeout: 15000 },
  },
});

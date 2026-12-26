import { test, expect, type CDPSession } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { readFileSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

async function rendererRSS(session: CDPSession) {
  const { processInfo } = await session.send("SystemInfo.getProcessInfo");
  if (process.platform !== "linux") {
    const ids = processInfo.filter((p) => p.type === "renderer").map((p) => String(p.id));
    const script = fileURLToPath(new URL("../../tests/renderer_rss.py", import.meta.url));
    return Number(
      execFileSync(process.env.PDFTRANS_PYTHON || "python", [script, ...ids], {
        encoding: "utf8",
        windowsHide: true,
      }),
    );
  }
  let total = 0;
  for (const { type, id } of processInfo) {
    if (type !== "renderer") continue;
    try {
      const status = readFileSync("/proc/" + id + "/status", "utf-8");
      total += Number(status.match(/VmRSS:\s*(\d+)/)?.[1] || 0) * 1024;
    } catch {
      // The process exited between sampling its id and its working set.
    }
  }
  return total;
}

test("first frame and streaming two full PDFs with large images", async ({
  page,
  request,
  browser,
}, info) => {
  const created = await request.post("/fixture/large", { timeout: 45000 });
  expect(created.ok()).toBe(true);
  const source = await created.json();
  const jobURL = "/tools/pdf/api/v1/jobs/" + source.job_id;
  const job = async () => (await request.get(jobURL)).json();
  await expect.poll(async () => (await job()).status, { timeout: 95000 }).toMatch(/^(completed|failed)$/);
  const result = await job();
  expect(result.status, JSON.stringify(result)).toEqual("completed");
  expect(result.page_map).toHaveLength(source.pages);
  const translated = result.manifest[0].size;
  const cdp = await page.context().newCDPSession(page);
  const system = await browser.newBrowserCDPSession();
  await cdp.send("Network.enable");
  await cdp.send("Network.setCacheDisabled", { cacheDisabled: true });
  await cdp.send("Performance.enable");
  const requests = new Set<string>();
  const initialRanges: string[] = [];
  page.on("request", (request) => {
    const range = request.headers().range;
    if (request.url().includes("/artifacts/") && range?.startsWith("bytes=0-")) initialRanges.push(range);
  });
  let bytes = 0,
    ranges = 0,
    fullResponses = 0,
    totalBytes = 0;
  cdp.on("Network.requestWillBeSent", ({ requestId, request }) => {
    if (request.url.includes("/artifacts/")) requests.add(requestId);
  });
  cdp.on("Network.responseReceived", ({ requestId, response }) => {
    if (requests.has(requestId) && response.status === 206) ranges++;
    if (requests.has(requestId) && response.status === 200) fullResponses++;
  });
  cdp.on("Network.dataReceived", ({ requestId, dataLength }) => {
    if (requests.has(requestId)) bytes += dataLength;
    totalBytes += dataLength;
  });
  await page.goto("/tools/pdf/");
  const dataSaver = page.getByRole("checkbox", { name: "省流量阅读" });
  await expect(dataSaver).not.toBeChecked();
  const button = page
    .locator(".job")
    .filter({ hasText: "observations.pdf" })
    .getByRole("button", { name: "阅读" });
  await expect(button).toBeVisible();
  const initialRenderer = await rendererRSS(system);
  const started = performance.now();
  const existing = totalBytes;
  await button.click();
  // Wait until both first-page renders have also reached the compositor.
  await page.waitForFunction(
    () => document.querySelectorAll(".pane [data-page='1'] canvas[data-rendered=true]").length === 2,
  );
  await page.evaluate(
    () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))),
  );
  const ms = Math.round(performance.now() - started);
  const initialBytes = bytes;
  const all = totalBytes - existing;
  expect(ranges).toBeGreaterThan(0);
  expect(initialRanges).toEqual(["bytes=0-32767", "bytes=0-32767"]);
  expect(fullResponses).toBe(0);
  expect(initialBytes).toBeGreaterThan(0);
  expect(initialBytes).toBeLessThan((translated + source.bytes) * 0.65);
  let peakRSS = await rendererRSS(system),
    peakHeap = 0,
    maxCanvases = 0;
  for (let n = 1; n <= source.pages; n++) {
    await page
      .locator(".pane")
      .first()
      .evaluate((element, n) => {
        element.scrollTop = Number((element as HTMLElement).dataset.stride) * (n - 1);
      }, n);
    await page.waitForFunction(
      (n) =>
        document.querySelectorAll(".pane [data-page='" + n + "'] canvas[data-rendered=true]").length ===
        2,
      n,
    );
    peakRSS = Math.max(peakRSS, await rendererRSS(system));
    const metrics = await cdp.send("Performance.getMetrics");
    peakHeap = Math.max(
      peakHeap,
      metrics.metrics.find((metric) => metric.name === "JSHeapUsedSize")!.value,
    );
    maxCanvases = Math.max(maxCanvases, await page.locator("canvas").count());
    expect(maxCanvases).toBeLessThanOrEqual(10);
  }
  const report = {
    chromium: browser.version(),
    pages: source.pages,
    source_bytes: source.bytes,
    translated_bytes: translated,
    first_two_panes_ms: ms,
    first_pdf_bytes: initialBytes,
    first_body_bytes: all,
    ranges,
    full_responses: fullResponses,
    initial_renderer_rss: initialRenderer,
    peak_renderer_rss: peakRSS,
    peak_page_js_heap: peakHeap,
    max_canvases: maxCanvases,
  };
  writeFileSync(info.outputPath("reader.json"), JSON.stringify(report, null, 2) + "\n");
  await page.getByRole("button", { name: "关闭", exact: true }).click();
  await expect(page.locator("canvas")).toHaveCount(0);
  expect(peakRSS).toBeGreaterThan(0);
  await system.detach();
  await cdp.detach();

  await dataSaver.check();
  await page.reload();
  await expect(dataSaver).toBeChecked();
  initialRanges.length = 0;
  await button.click();
  await expect(page.locator(".pane [data-page='1'] canvas[data-rendered=true]")).toHaveCount(2, {
    timeout: 20000,
  });
  expect(initialRanges).toEqual(["bytes=0-16383", "bytes=0-16383"]);
  await page.keyboard.press("Escape");
  await expect(page.locator("canvas")).toHaveCount(0);

  // Some reverse proxies strip the first Range header. Fall back to the built-in
  // URL loader without keeping the abandoned transport or its canvases alive.
  let intercepted = false;
  await page.route("**/artifacts/source?inline=true", async (route) => {
    if (!intercepted && route.request().headers().range) {
      intercepted = true;
      await route.fulfill({ status: 200, body: "range ignored" });
    } else await route.continue();
  });
  await button.click();
  await expect(page.locator(".pane").first().locator("canvas[data-rendered=true]").first()).toBeVisible({
    timeout: 20000,
  });
  expect(intercepted).toBe(true);
  await page.keyboard.press("Escape");
  await expect(page.locator("canvas")).toHaveCount(0);
});

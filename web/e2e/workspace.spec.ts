import { readFileSync } from "node:fs";
import { test, expect } from "@playwright/test";
import { resolve } from "node:path";

const fixture = (name: string) => resolve("../tests/fixtures", name);
test("first use, submit, native SSE, PDF preview, download, mobile, cache", async ({ page, request }) => {
  const errors: string[] = [];
  const requests: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("request", (r) => requests.push(r.url()));
  const url = (await (await request.get("/fixture")).json()).endpoint;
  await page.goto("/tools/pdf/");
  await expect(page.getByRole("heading", { name: "文档翻译" })).toBeVisible();
  expect(requests.some((url) => new URL(url).pathname.endsWith("/providers"))).toBe(false);
  await page.getByRole("button", { name: "添加服务" }).first().click();
  const editor = page.getByRole("dialog");
  await editor.getByLabel("服务名称").fill("local");
  await editor.getByLabel("服务预设").selectOption("");
  await editor.getByLabel("端点地址").fill(url);
  await editor.locator("[name=model]").fill("test");
  await editor.getByRole("button", { name: "保存" }).click();
  await expect(editor).toHaveCount(0);
  await expect(page.locator(".endpoint")).toContainText(url);
  await page.getByTestId("pdf-input").setInputFiles(fixture("academic.pdf"));
  await page.getByRole("button", { name: "更多设置" }).click();
  await page.getByLabel("页码范围").fill("1,3");
  await page.getByLabel("仅输出选中页").check();
  await page.getByRole("button", { name: "开始翻译" }).click();
  const row = page.locator(".job").first();
  await expect(row).toHaveAttribute("data-status", "completed", { timeout: 95000 });
  expect(requests.some((url) => url.endsWith("/events"))).toBe(true);
  await page.getByRole("button", { name: "更多设置" }).click();
  await row.getByRole("button", { name: "任务详情" }).click();
  await expect(page.getByText("用量明细")).toBeVisible();
  await page.keyboard.press("Escape");
  const downloading = page.waitForEvent("download");
  await row.getByRole("link", { name: "仅译文" }).click();
  const download = await downloading;
  expect(download.suggestedFilename()).toContain(".mono.pdf");
  expect(await download.failure()).toBeNull();
  await row.getByRole("button", { name: "阅读" }).click();
  await expect(page.locator(".pane")).toHaveCount(2);
  await expect(page.locator("canvas[data-rendered=true]").first()).toBeVisible({ timeout: 20000 });
  await expect(page.locator(".pane").nth(1).locator("canvas[data-rendered=true]").first()).toBeVisible({
    timeout: 20000,
  });
  const contents = page.getByRole("button", { name: "目录", exact: true });
  await contents.click();
  const outline = page.getByRole("navigation", { name: "目录" });
  await expect(outline.getByText("Wave energy")).toHaveCount(0);
  await outline.getByText("Heat transfer").click();
  const counter = page.getByRole("textbox", { name: "当前页码" });
  await expect(counter).toHaveValue("2");
  await contents.click();
  await page.keyboard.press("ArrowLeft");
  await expect(counter).toHaveValue("1");
  await page.keyboard.press("=");
  await expect(page.getByText("120%", { exact: true })).toBeVisible();
  await page.keyboard.press("-");
  await counter.focus();
  await page.keyboard.press("ArrowRight");
  await expect(counter).toHaveValue("1");
  await counter.press("Enter");
  await page.keyboard.press("ArrowRight");
  await expect
    .poll(() =>
      page
        .locator(".pane")
        .nth(1)
        .evaluate((e) => e.scrollTop),
    )
    .toBeGreaterThan(200);
  const number = page.getByRole("textbox", { name: "当前页码" });
  await expect(number).toHaveValue("2");
  await page.getByRole("dialog").getByRole("button", { name: "原文", exact: true }).click();
  await expect(number).toHaveValue("3");
  await page.getByRole("dialog").getByRole("button", { name: "双语对照" }).click();
  await expect(number).toHaveValue("2");
  await expect(page.locator(".pane")).toHaveCount(1);
  await expect(page.locator("canvas[data-rendered=true]").first()).toBeVisible({ timeout: 20000 });
  await page.getByRole("button", { name: "放大" }).click();
  await expect(number).toHaveValue("2");
  await number.fill("1");
  await number.press("Enter");
  await expect(number).toHaveValue("1");
  await page.getByRole("button", { name: "关闭", exact: true }).click();
  await expect(page.locator("canvas")).toHaveCount(0);
  await page.setViewportSize({ width: 375, height: 812 });
  expect(await page.evaluate(() => document.body.scrollWidth)).toBeLessThanOrEqual(375);
  await page.getByRole("button", { name: "EN", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Translate documents" })).toBeVisible();
  await page.getByRole("button", { name: "Cache", exact: true }).click();
  await expect(page.getByText("Entries", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Clear cache", exact: true }).click();
  const clear = page.getByRole("dialog", { name: "Confirm action" });
  await expect(clear).toContainText("Clear all cached translations?");
  await clear.getByRole("button", { name: "Cancel", exact: true }).click();
  expect(requests.some((url) => url.endsWith("/cache/clear"))).toBe(false);
  expect(requests.filter((url) => url.startsWith("http") && !url.includes("127.0.0.1"))).toEqual([]);
  expect(requests.some((url) => url.includes("pdf.worker"))).toBe(true);
  expect(requests.filter((url) => new URL(url).pathname.endsWith("/providers"))).toHaveLength(1);
  expect(requests.some((url) => url.endsWith("/providers?include_schema=false"))).toBe(true);
  expect(errors).toEqual([]);
});

for (const layout of ["side_by_side", "alternating"]) {
  test("compare dual-only selected pages on mobile, " + layout, async ({ request, page }) => {
    const endpoint = (await (await request.get("/fixture")).json()).endpoint;
    const base = "/tools/pdf/api/v1/";
    const profile = await request.put(base + "profiles/reader", {
      data: { profile: { endpoint, model: "test" }, key: { action: "clear" } },
    });
    expect(profile.ok()).toBe(true);
    const filename = layout + ".pdf";
    const response = await request.post(base + "jobs", {
      multipart: {
        file: {
          name: filename,
          mimeType: "application/pdf",
          buffer: readFileSync(fixture("academic.pdf")),
        },
        options: JSON.stringify({
          profile: "reader",
          pages: "1,3",
          only_selected: true,
          output: "dual",
          dual_layout: layout,
          translation_first: false,
          strict: true,
        }),
      },
    });
    expect(response.ok()).toBe(true);
    const detailsPath = base + "jobs/" + (await response.json()).id;
    await page.setViewportSize({ width: 375, height: 812 });
    await page.goto("/tools/pdf/");
    const row = page.locator(".job").filter({ hasText: filename });
    await expect(row).toHaveAttribute("data-status", "completed", { timeout: 95000 });
    await row.getByRole("button", { name: "阅读" }).click();
    const panes = page.locator(".pane");
    await expect(panes).toHaveCount(2);
    const number = page.getByRole("textbox", { name: "当前页码" });
    await expect(number).toHaveValue("1");
    await expect(panes.nth(1).locator("canvas[data-rendered=true]").first()).toBeVisible({
      timeout: 15000,
    });
    await page.getByRole("button", { name: "下一页" }).click();
    await expect(number).toHaveValue("2");
    await expect(panes.first().locator("[data-page='3'] canvas[data-rendered=true]")).toBeInViewport();
    const translatedPage = layout === "alternating" ? 4 : 2;
    await expect(
      panes.nth(1).locator("[data-page='" + translatedPage + "'] canvas[data-rendered=true]"),
    ).toBeInViewport();
    await page.getByRole("dialog").getByRole("button", { name: "双语对照" }).click();
    await expect(number).toHaveValue(layout === "alternating" ? "3" : "2");
    await page.getByRole("dialog").getByRole("button", { name: "原文" }).click();
    await expect(number).toHaveValue("3");
    await page.keyboard.press("Escape");
    await expect(page.locator("canvas")).toHaveCount(0);
    const detail = await (await request.get(detailsPath)).json();
    await page.route(detailsPath, (route) =>
      route.fulfill({
        json: {
          ...detail,
          seq: detail.seq + 1,
          warnings: [{ code: "number_changed", detail: "", paragraphs: ["0:3:2", "0:3:4"] }],
        },
      }),
    );
    await row.getByRole("button", { name: "任务详情" }).click();
    const review = page.getByRole("button", { name: "复核原文第 3 页" });
    await expect(review).toHaveCount(1);
    await review.click();
    await expect(number).toHaveValue("2");
    await expect(panes.first().locator("[data-page='3'] canvas[data-rendered=true]")).toBeInViewport();
    await expect(
      panes.nth(1).locator("[data-page='" + translatedPage + "'] canvas[data-rendered=true]"),
    ).toBeInViewport();
  });
}

test("render the translated rich text in a dual-only PDF and download it", async ({ page, request }) => {
  const base = "/tools/pdf/api/v1/";
  const endpoint = (await (await request.get("/fixture")).json()).endpoint;
  const profile = await request.put(base + "profiles/rich", {
    data: { profile: { provider: "deepl", endpoint }, key: { action: "clear" } },
  });
  expect(profile.ok()).toBe(true);
  const response = await request.post(base + "jobs", {
    multipart: {
      file: {
        name: "styles.pdf",
        mimeType: "application/pdf",
        buffer: readFileSync(fixture("styles.pdf")),
      },
      options: JSON.stringify({ profile: "rich", output: "dual", strict: true, translation_first: true }),
    },
  });
  expect(response.ok()).toBe(true);
  await page.goto("/tools/pdf/");
  const row = page.locator(".job").filter({ hasText: "styles.pdf" });
  await expect(row).toHaveAttribute("data-status", "completed", { timeout: 95000 });
  await row.getByRole("button", { name: "阅读" }).click();
  const canvas = page.locator(".pane").nth(1).locator("canvas[data-rendered=true]");
  await expect(canvas).toBeVisible({ timeout: 20000 });
  const ink = await canvas.evaluate((element: HTMLCanvasElement) => {
    const { width, height } = element;
    const context = element.getContext("2d")!;
    // Each coloured phrase sits in its own horizontal band in the 600x740 fixture.
    return [135, 197, 259, 321, 383].map((baseline, index) => {
      const pixels = context.getImageData(
        Math.floor(width * 0.23),
        Math.floor((height * (baseline - 24)) / 740),
        Math.ceil(width * 0.22),
        Math.ceil((height * 33) / 740),
      ).data;
      let count = 0;
      for (let i = 0; i < pixels.length; i += 4) {
        const [r, g, b] = [pixels[i], pixels[i + 1], pixels[i + 2]];
        if (
          index === 1
            ? b > g + 30 && g > r + 30
            : index === 2
              ? b > r + 30 && r > g + 30
              : index === 4
                ? Math.max(r, g, b) < 150
                : r > g + 60 && r > b + 60
        )
          count++;
      }
      return count;
    });
  });
  for (const pixels of ink) expect(pixels).toBeGreaterThan(40);
  const download = page.waitForEvent("download");
  await page.getByRole("dialog").getByRole("link", { name: "下载" }).click();
  const pdf = readFileSync(await (await download).path());
  expect(pdf.subarray(0, 5).toString()).toBe("%PDF-");
});

test("submit a batch, review combined usage and download both PDFs", async ({ page, request }) => {
  const endpoint = (await (await request.get("/fixture")).json()).endpoint;
  const response = await request.put("/tools/pdf/api/v1/profiles/batch", {
    data: { profile: { endpoint, model: "test" }, key: { action: "clear" }, default: true },
  });
  expect(response.ok()).toBe(true);
  await page.goto("/tools/pdf/");
  const files = ["outline.pdf", "experiment.pdf"].map((name) => ({
    name,
    mimeType: "application/pdf",
    buffer: readFileSync(fixture("translate.cli.plain.text.pdf")),
  }));
  await page.getByTestId("pdf-input").setInputFiles(files);
  await page.getByRole("button", { name: "仅译文", exact: true }).click();
  await page.getByRole("button", { name: "更多设置" }).click();
  await page.getByLabel("每卷页数").fill("2");
  await page.getByLabel("最短段落长度").fill("4");
  const keys: string[] = [];
  await page.route("**/api/v1/jobs", async (route) => {
    if (route.request().method() === "POST") {
      keys.push(route.request().headers()["idempotency-key"]);
      if (keys.length === 2) {
        await route.fulfill({ status: 503, json: { detail: "network_error" } });
        return;
      }
    }
    await route.continue();
  });
  await page.getByRole("button", { name: "开始翻译 (2)" }).click();
  await expect(page.getByRole("alert")).toBeVisible();
  await page.getByRole("button", { name: "开始翻译", exact: true }).click();
  await expect.poll(() => keys.length).toBe(3);
  expect(keys[1]).toBeTruthy();
  expect(keys[0]).not.toEqual(keys[1]);
  expect(keys[1]).toEqual(keys[2]);
  const summary = page.getByRole("button", { name: /批次汇总/ });
  await expect(summary).toHaveCount(1);
  for (const file of files) {
    await expect(page.locator(".job").filter({ hasText: file.name })).toHaveAttribute(
      "data-status",
      "completed",
      { timeout: 100000 },
    );
  }
  await summary.click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText("已完成 · 2")).toBeVisible();
  await expect(dialog.getByText("用量明细")).toBeVisible();
  await expect(dialog.locator("tbody tr").first().locator("td").first()).not.toHaveText("0");
  const saved = page.waitForEvent("download");
  await dialog.getByRole("link", { name: "打包下载 (2)" }).click();
  const archive = await saved;
  expect(archive.suggestedFilename()).toBe("pdftrans.zip");
  expect(await archive.failure()).toBeNull();
  expect(
    readFileSync(await archive.path())
      .subarray(0, 2)
      .toString("ascii"),
  ).toBe("PK");

  // These small files use the native URL loader. Smaller chunks would add
  // round trips even when the first page needs the same font and text data.
  await page.keyboard.press("Escape");
  await page.getByRole("checkbox", { name: "省流量阅读" }).check();
  const ranges: string[] = [];
  page.on("request", (r) => {
    const range = r.headers().range;
    if (r.url().includes("/artifacts/source?inline=true") && range) ranges.push(range);
  });
  const row = page.locator(".job").filter({ hasText: "outline.pdf" });
  await row.getByRole("button", { name: "阅读" }).click();
  await expect(page.locator(".pane").first().locator("canvas[data-rendered=true]").first()).toBeVisible();
  expect(ranges).toContain("bytes=0-32767");
  await page.keyboard.press("Escape");
});

test("member login, same-origin submission and logout in a shared workspace", async ({
  page,
  context,
}) => {
  await page.goto("/team/");
  const token = page.getByLabel("访问令牌");
  await token.fill("wrong");
  await page.getByRole("button", { name: "登录工作区" }).click();
  await expect(page.getByRole("alert")).toContainText("令牌无效");
  await token.fill("local-example-member");
  await page.getByRole("button", { name: "登录工作区" }).click();
  await expect(page.getByText(/共享工作区内所有成员/)).toBeVisible();
  const cookie = (await context.cookies()).find((item) => item.name === "pdftrans_session");
  expect(cookie?.httpOnly).toBe(true);
  expect(cookie?.sameSite).toBe("Strict");
  expect(cookie?.path).toBe("/team");
  await expect(page.getByRole("button", { name: /添加服务|缓存管理|翻译服务/ })).toHaveCount(0);
  await expect(page.getByLabel("翻译服务", { exact: true })).toHaveValue("approved");
  await page.getByTestId("pdf-input").setInputFiles(fixture("academic.pdf"));
  await page.getByRole("button", { name: "开始翻译" }).click();
  await expect(page.locator(".job")).toHaveAttribute("data-status", "queued");
  await expect(page.getByRole("button", { name: /取消|重试|删除任务/ })).toHaveCount(0);
  await page.reload();
  await expect(page.getByText("academic.pdf")).toBeVisible();
  await page.getByRole("button", { name: "退出登录" }).click();
  await expect(token).toBeVisible();
  expect((await context.cookies()).filter((item) => item.name === "pdftrans_session")).toHaveLength(0);

  // Expire the session when the queued job subscribes again. EventSource hides the status.
  await page.route("**/team/api/v1/jobs/*/events", async (route) => {
    await context.clearCookies();
    await route.fulfill({ status: 401 });
  });
  const checked = page.waitForResponse(
    (response) => /\/team\/api\/v1\/jobs\/[^/]+$/.test(response.url()) && response.status() === 401,
    { timeout: 8000 },
  );
  await token.fill("local-example-member");
  await page.getByRole("button", { name: "登录工作区" }).click();
  await checked;
  await expect(token).toBeVisible();
});

test("edit protocol, quota and retry settings without an implicit provider request", async ({
  page,
  request,
}) => {
  const endpoint = (await (await request.get("/fixture")).json()).endpoint;
  await page.goto("/tools/pdf/");
  await page.getByRole("button", { name: "翻译服务", exact: true }).click();
  await page.getByRole("button", { name: "添加服务" }).click();
  const editor = page.getByRole("dialog");
  await editor.getByRole("button", { name: "关闭" }).click();
  await expect(editor).toHaveCount(0);
  await page.getByRole("button", { name: "添加服务" }).click();
  const protocol = editor.getByLabel("接口类型");
  const effort = editor.getByLabel("推理强度");
  for (const id of ["deepl", "qwen_mt", "azure_mt", "tencent_mt", "google", "bing"]) {
    await protocol.selectOption(id);
    await expect(effort).toHaveCount(0);
  }
  await protocol.selectOption("azure_openai");
  await effort.selectOption("medium");
  await protocol.selectOption("anthropic");
  await expect(effort).toHaveValue("");
  await effort.selectOption("xhigh");
  await protocol.selectOption("openai_compatible");
  const preset = editor.getByLabel("服务预设");
  for (const id of await preset
    .locator("option")
    .evaluateAll((items) => items.map((item) => (item as HTMLOptionElement).value))) {
    await preset.selectOption(id);
    await effort.selectOption("low");
  }
  await preset.selectOption("deepseek");
  await editor.getByLabel("思考模式").selectOption("disabled");
  await expect(effort).toHaveCount(0);
  await preset.selectOption("openai");
  await expect(editor.getByText("模型版本")).toHaveCount(0);
  await expect(editor.getByLabel("推理强度")).toHaveValue("");
  await editor.getByLabel("服务预设").selectOption("");
  await editor.getByLabel("服务名称").fill("test-advanced");
  await editor.getByLabel("端点地址").fill(endpoint);
  await editor.locator("[name=model]").fill("test");
  await editor.getByLabel("推理强度").selectOption("medium");
  const key = editor.locator('[name="key"]');
  await expect(editor).not.toContainText("环境变量");
  await expect(editor.getByText("密钥将以明文保存在服务端配置文件中。")).toBeVisible();
  await expect(key).toHaveAttribute("type", "password");
  await key.fill("sk-test-123");
  await page.mouse.click(3, 3);
  await page.keyboard.press("Escape");
  await expect(key).toHaveValue("sk-test-123");
  await editor.getByRole("button", { name: "保存" }).click();
  await expect(editor).toHaveCount(0);
  const row = page.locator(".provider-row").filter({ hasText: "test-advanced" });
  await row.getByRole("button", { name: "编辑" }).click();
  await expect(editor.getByLabel("推理强度")).toHaveValue("medium");
  await editor.getByLabel("服务预设").selectOption("deepseek");
  await editor.getByLabel("端点地址").fill(endpoint);
  await editor.getByLabel("思考模式").selectOption("enabled");
  await editor.getByLabel("推理强度").selectOption("high");
  await editor.getByText("重试、配额与模型参数").click();
  await editor.getByLabel("共享配额组").fill("qa");
  await editor.getByLabel("最大重试次数").fill("0");
  await editor.getByLabel("重试预算").fill("15");
  await editor.getByLabel("采样温度").fill("0");
  const context = editor.getByLabel("上下文限制（tokens）", { exact: true });
  await expect(context).toHaveAccessibleDescription(/o200k_base/);
  await context.fill("32000");
  await editor.getByLabel("输出上限").fill("2048");
  const compact = editor.getByLabel("去掉批量提示词中 JSON 的缩进和多余空格");
  await expect(compact).not.toBeChecked();
  await compact.check();
  await editor.getByLabel("端点支持时使用 HTTP/2").uncheck();
  await editor.getByRole("button", { name: "保存" }).click();
  await expect(editor).toHaveCount(0);
  await row.getByRole("button", { name: "编辑" }).click();
  await expect(editor.getByLabel("思考模式")).toHaveValue("enabled");
  await editor.getByText("重试、配额与模型参数").click();
  await expect(editor.getByLabel("最大重试次数")).toHaveValue("0");
  await expect(editor.getByLabel("采样温度")).toHaveValue("0");
  await expect(editor.getByLabel("端点支持时使用 HTTP/2")).not.toBeChecked();
  await expect(compact).toBeChecked();
  await editor.getByRole("button", { name: "保存" }).click();
  await expect(editor).toHaveCount(0);
  const profiles = await (await request.get("/tools/pdf/api/v1/profiles")).json();
  expect(JSON.stringify(profiles)).not.toContain("sk-test-123");
  expect(profiles["test-advanced"]).toMatchObject({
    has_api_key: true,
    quota_group: "qa",
    retry_limit: 0,
    retry_budget_sec: 15,
    options: {
      max_tokens: 2048,
      temperature: 0,
      context_tokens: 32000,
      reasoning_effort: "high",
      compact_json: true,
      http2: false,
    },
  });
  await row.getByRole("button", { name: "删除" }).click();
  const confirmation = page.getByRole("dialog", { name: "确认操作" });
  await expect(confirmation).toContainText("确定删除此翻译服务");
  await confirmation.getByRole("button", { name: "删除" }).click();
  await expect(row).toHaveCount(0);
});

test("load earlier jobs without duplicate rows or losing current updates", async ({ page, request }) => {
  const buffer = readFileSync(fixture("translate.cli.plain.text.pdf"));
  for (let i = 0; i < 101; i++) {
    const response = await request.post("/team/api/v1/jobs", {
      headers: { Authorization: "Bearer local-example-member" },
      multipart: { file: { name: "paper-" + i + ".pdf", mimeType: "application/pdf", buffer } },
    });
    expect(response.status()).toBe(202);
    await response.dispose();
  }
  await page.goto("/team/");
  await page.getByLabel("访问令牌").fill("local-example-member");
  await page.getByRole("button", { name: "登录工作区" }).click();
  await expect(page.locator(".job")).toHaveCount(100);
  await expect(page.getByText("paper-0.pdf", { exact: true })).toHaveCount(0);
  const more = page.getByRole("button", { name: "加载更早的任务" });
  await more.click();
  await expect(page.getByText("paper-0.pdf", { exact: true })).toBeVisible();
  await expect(page.locator(".filename").filter({ hasText: /^paper-\d+\.pdf$/ })).toHaveCount(101);
  await expect(more).toHaveCount(0);
});

test("a long warning keeps review groups bounded and keyboard accessible", async ({ page, request }) => {
  const template = await request.post("/team/api/v1/jobs", {
    headers: { Authorization: "Bearer local-example-member" },
    multipart: {
      file: {
        name: "review.pdf",
        mimeType: "application/pdf",
        buffer: readFileSync(fixture("academic.pdf")),
      },
    },
  });
  expect(template.ok()).toBe(true);
  const pages = Array.from({ length: 1003 }, (_, i) => i + 1);
  const warning = {
    code: "sparse_text",
    detail: "1–1003",
    page_count: pages.length,
    page_ranges: [[1, 1003]],
    paragraphs: [],
  };
  const job = { ...(await template.json()), status: "completed", warnings: [warning] };
  await page.route("**/api/v1/jobs?*", (route) => route.fulfill({ json: [job] }));
  await page.route("**/api/v1/jobs/" + job.id, (route) =>
    route.fulfill({
      json: {
        ...job,
        page_map: pages.map((p) => ({
          source_page: p,
          artifact_kind: "mono",
          artifact_page: p,
          side: "full",
        })),
        warnings: [{ ...warning, pages, paragraphs: pages.map((p) => "0:" + p + ":2") }],
      },
    }),
  );
  await page.setViewportSize({ width: 375, height: 812 });
  await page.goto("/tools/pdf/");
  await expect(page.locator(".warn-text")).toContainText("共 1003 页");
  await page.getByRole("button", { name: "任务详情" }).click();
  const buttons = page.locator(".review-pages button");
  await expect(buttons).toHaveCount(20);
  await expect(buttons.first()).toHaveText("复核原文第 1 页");
  await page.getByRole("button", { name: "下一组复核页" }).press("Enter");
  await expect(buttons.first()).toHaveText("复核原文第 21 页");
  await page.getByRole("button", { name: "末组复核页" }).click();
  await expect(buttons).toHaveCount(3);
  await expect(buttons.last()).toHaveText("复核原文第 1003 页");
  await page.getByRole("button", { name: "上一组复核页" }).click();
  await expect(buttons.first()).toHaveText("复核原文第 981 页");
  await page.getByRole("button", { name: "首组复核页" }).click();
  await expect(buttons.first()).toHaveText("复核原文第 1 页");
  await expect(page.locator(".warning details p")).toHaveCount(0);
  await page.getByText("查看 1003 个段落编号").click();
  await expect(page.locator(".warning details p")).toContainText("0:1003:2");
  expect(await page.evaluate(() => document.body.scrollWidth)).toBe(375);
});

test("retry after a lost acknowledgement reuses the confirmed job", async ({ page, request }) => {
  const base = "/tools/pdf/api/v1/";
  const endpoint = (await (await request.get("/fixture")).json()).endpoint;
  const configure = async (model: string) => {
    const result = await request.put(base + "profiles/replay", {
      data: { profile: { endpoint, model }, key: { action: "clear" } },
    });
    expect(result.ok()).toBe(true);
  };
  await configure("original");
  // A readable header and no PDF body give a terminal job without a paid provider call.
  const name = "retry-once.pdf";
  const res = await request.post(base + "jobs", {
    multipart: {
      file: { name, mimeType: "application/pdf", buffer: Buffer.from("%PDF-1.7\n") },
      options: JSON.stringify({ profile: "replay" }),
    },
  });
  expect(res.status()).toBe(202);
  const source = await res.json();
  await page.goto("/tools/pdf/");
  const rows = page.locator(".job").filter({ hasText: name });
  await expect(rows).toHaveAttribute("data-status", "failed", { timeout: 60000 });
  await configure("updated");
  const keys: string[] = [];
  const gate = Promise.withResolvers<void>();
  let committed: string | undefined;
  await page.route(`**/api/v1/jobs/${source.id}/retry*`, async (route) => {
    keys.push(route.request().headers()["idempotency-key"]);
    if (route.request().url().includes("confirm_change=true") && !committed) {
      expect(new URL(route.request().url()).searchParams.get("expected_profile_revision")).toBeTruthy();
      const reply = await route.fetch();
      if (reply.status() === 409) {
        await route.fulfill({ response: reply });
        return;
      }
      expect(reply.status()).toBe(202);
      const accepted = await reply.json();
      expect(accepted.profiles.main.model).toBe("reviewed-again");
      committed = accepted.id;
      await gate.promise;
      await route.fulfill({ status: 503, json: { detail: "network_error" } });
      return;
    }
    await route.continue();
  });
  const retry = rows.last().getByRole("button", { name: "重试", exact: true });
  try {
    await retry.click();
    const confirmation = page.getByRole("dialog", { name: "确认操作" });
    await expect(confirmation).toContainText("updated");
    await configure("reviewed-again");
    await confirmation.getByRole("button", { name: "继续" }).click();
    await expect(confirmation).toContainText("reviewed-again");
    await expect(rows).toHaveCount(1);
    await confirmation.getByRole("button", { name: "继续" }).click();
    await expect.poll(() => committed).toBeTruthy();
    await expect(retry).toBeDisabled();
    await page.getByRole("button", { name: "翻译服务", exact: true }).click();
    await page.getByRole("button", { name: "翻译工作台", exact: true }).click();
    await expect(retry).toBeDisabled();
  } finally {
    gate.resolve();
  }
  await expect(page.getByRole("alert")).toContainText("连接失败");
  await retry.click();
  await expect.poll(() => keys.length).toBe(4);
  await expect(retry).toBeEnabled();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  expect(keys[0]).toBeTruthy();
  expect(new Set(keys).size).toBe(1);
  await expect(rows).toHaveCount(2);
  const history: { retry_of: string | null; id: string }[] = await (
    await request.get(base + "jobs")
  ).json();
  expect(history.filter((j) => j.retry_of === source.id).map((j) => j.id)).toEqual([committed]);
  const remove = rows.last().getByRole("button", { name: "删除任务" });
  await remove.click();
  await page.keyboard.press("Escape");
  await expect(rows).toHaveCount(2);
  await remove.click();
  await page.getByRole("dialog").getByRole("button", { name: "删除", exact: true }).click();
  await expect(rows).toHaveCount(1);
  expect((await request.get(base + "jobs/" + source.id)).status()).toBe(404);
});

test("mixed pages stay aligned and deleting a preview leaves other job details accessible", async ({
  page,
  request,
}) => {
  const endpoint = (await (await request.get("/fixture")).json()).endpoint;
  const base = "/tools/pdf/api/v1/";
  const profile = await request.put(base + "profiles/mixed", {
    data: { profile: { endpoint, model: "test" } },
  });
  expect(profile.ok()).toBe(true);
  const response = await request.post(base + "jobs", {
    multipart: {
      file: {
        name: "mixed.pdf",
        mimeType: "application/pdf",
        buffer: await (await request.get("/fixture/mixed")).body(),
      },
      options: JSON.stringify({ profile: "mixed", pages: "1", output: "mono" }),
    },
  });
  expect(response.ok()).toBe(true);
  const job = base + "jobs/" + (await response.json()).id;
  await page.goto("/tools/pdf/");
  const row = page.locator(".job").filter({ hasText: "mixed.pdf" });
  await expect(row).toHaveAttribute("data-status", "completed", { timeout: 95000 });
  // Start with a stable list so neither the list nor the detail needs a body on refresh.
  await page.reload();
  await row.getByRole("button", { name: "阅读" }).click();
  const panes = page.locator(".pane");
  await expect(panes).toHaveCount(2);
  const next = page.getByRole("button", { name: "下一页" });
  await expect(next).toBeEnabled();
  const contents = page.getByRole("button", { name: "目录", exact: true });
  await contents.click();
  const outline = page.getByRole("navigation", { name: "目录" });
  const child = outline.getByRole("button", { name: "Landscape" });
  await expect(child).toHaveCount(0);
  await outline.getByRole("button", { name: /展开或收起/ }).click();
  await child.click();
  const counter = page.getByRole("textbox", { name: "当前页码" });
  await expect(counter).toHaveValue("2");
  await contents.click();
  await page.keyboard.press("ArrowLeft");
  await expect(counter).toHaveValue("1");
  await next.click();
  for (const pane of await panes.all()) {
    const sheet = pane.locator("[data-page='2']");
    await expect(sheet.locator("canvas[data-rendered=true]")).toBeInViewport();
    expect(await sheet.evaluate((el) => el.clientWidth / el.clientHeight)).toBeCloseTo(2, 1);
  }
  await panes.last().evaluate((el) => {
    el.scrollTop = (el.querySelector("[data-page='3']") as HTMLElement).offsetTop - 16;
  });
  await expect(page.getByRole("textbox", { name: "当前页码" })).toHaveValue("3");
  await expect(panes.first().locator("[data-page='3'] canvas[data-rendered=true]")).toBeInViewport();
  const hits = [base + "jobs?", job].map((path) =>
    page.waitForResponse((r) => r.url().includes(path) && r.status() === 304, { timeout: 6000 }),
  );
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  for (const hit of await Promise.all(hits)) {
    expect(hit.request().headers()["if-none-match"]).toBe(hit.headers().etag);
  }
  await expect(counter).toHaveValue("3");
  const snapshot = await (await request.get(job)).json();
  await page.route(job, (route) =>
    route.fulfill({ json: { ...snapshot, expired: true, seq: snapshot.seq + 1 } }),
  );
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await expect(panes).toHaveCount(0);
  await expect(row.getByRole("button", { name: "阅读" })).toHaveCount(0);
  const other = { ...snapshot, id: "other", filename: "other.pdf" };
  await page.route("**/api/v1/jobs?*", (route) => route.fulfill({ json: [other] }));
  await page.route(base + "jobs/other", (route) => route.fulfill({ json: other }));
  await page.route(job, (route) => route.fulfill({ status: 404, json: { detail: "not_found" } }));
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(row).toHaveCount(0);
  await page.getByRole("button", { name: "other.pdf" }).click();
  await expect(page.getByRole("dialog", { name: "other.pdf" })).toContainText("用量明细");
});

// Run against the Start pdfTrans.exe instance owned by scripts/check_windows.py.
import assert from "node:assert/strict";
import { chromium } from "@playwright/test";

const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
try {
  const page = await browser.newPage({ locale: "zh-CN", viewport: { width: 1420, height: 960 } });
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.goto(process.argv[2]);
  const row = page.locator(".job").filter({ hasText: "academic.pdf" });
  await row.getByRole("button", { name: "阅读" }).click();
  for (const index of [0, 1]) {
    const canvas = page.locator(".pane").nth(index).locator("canvas[data-rendered=true]").first();
    await canvas.waitFor({ state: "visible", timeout: 20000 });
    const hasInk = await canvas.evaluate((element) => {
      const pixels = element.getContext("2d").getImageData(0, 0, element.width, element.height).data;
      let ink = 0;
      for (let i = 0; i < pixels.length; i += 4) {
        if (pixels[i + 3] > 128 && pixels[i] < 180 && ++ink > 100) return true;
      }
      return false;
    });
    assert.ok(hasInk, "The PDF preview is blank in pane " + index);
  }
  assert.deepEqual(errors, []);
  console.log("Portable reader rendered source and translation");
} finally {
  await browser.close();
}

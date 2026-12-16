import { screenReaderTest as test } from "@guidepup/playwright";
import { expect } from "@playwright/test";
import fs from "node:fs";

const URL = "https://smartpark-preview.pages.dev/";
const ev = { platform: process.platform, url: URL, steps: [], phrases: [] };
const log = (step, data) => {
  ev.steps.push({ step, ...data });
  console.log(`SR-EVIDENCE ${step} ${JSON.stringify(data)}`);
};

test("A146 real screen reader probe (NVDA/Windows or VoiceOver/macOS)", async ({ page, screenReader }) => {
  test.setTimeout(5 * 60 * 1000);
  try {
    await page.goto(URL, { waitUntil: "load", timeout: 60000 });
    const combo = page.getByRole("combobox", { name: /search places/i }).first();
    await combo.waitFor({ state: "visible", timeout: 30000 });
    log("landing", { title: await page.title() });

    await screenReader.navigateToWebContent();
    const headings = [];
    for (let i = 0; i < 6; i++) {
      await screenReader.nextHeading();
      headings.push(await screenReader.lastSpokenPhrase());
    }
    log("headings", { headings });

    // Flow 1: search destination
    try {
      await combo.click();
      await combo.fill("lib");
      await page.waitForTimeout(2000);
      log("search-typed", { phrases: await screenReader.spokenPhraseLog() });
      await combo.press("ArrowDown");
      await page.waitForTimeout(1500);
      log("search-arrow", { last: await screenReader.lastSpokenPhrase() });
      await combo.press("Enter");
      await page.waitForTimeout(3000);
      log("search-enter", { phrases: await screenReader.spokenPhraseLog() });
    } catch (e) { log("search-error", { error: String(e).slice(0, 500) }); }

    // Flow 2: lot detail dialog + Escape focus return
    try {
      const card = page.getByRole("button", { name: /spaces free/i }).first();
      await card.scrollIntoViewIfNeeded();
      const cap = await screenReader.capture(() => card.click());
      await page.waitForTimeout(2000);
      const close = page.getByRole("button", { name: /close lot details/i }).first();
      const dialogOpen = await close.isVisible().catch(() => false);
      log("lot-dialog", { dialogOpen, capture: cap, last: await screenReader.lastSpokenPhrase() });
      await page.keyboard.press("Escape");
      await page.waitForTimeout(1500);
      log("lot-escape", { dialogStillOpen: await close.isVisible().catch(() => false), last: await screenReader.lastSpokenPhrase() });
    } catch (e) { log("lot-error", { error: String(e).slice(0, 500) }); }

    // Flow 5: More menu
    try {
      const more = page.getByRole("button", { name: /^more/i }).first();
      const cap = await screenReader.capture(() => more.click());
      await page.waitForTimeout(1500);
      log("more-menu", { capture: cap, last: await screenReader.lastSpokenPhrase() });
      await page.keyboard.press("Escape");
      await page.waitForTimeout(1000);
      log("more-escape", { last: await screenReader.lastSpokenPhrase() });
    } catch (e) { log("more-error", { error: String(e).slice(0, 500) }); }

    ev.phrases = await screenReader.spokenPhraseLog();
  } finally {
    fs.mkdirSync("test-results", { recursive: true });
    fs.writeFileSync("test-results/sr-evidence.json", JSON.stringify(ev, null, 2));
    console.log(`SR-EVIDENCE-ALL ${JSON.stringify(ev.phrases)}`);
  }
  const joined = JSON.stringify(ev);
  expect(joined).toMatch(/SmartPark|Where are you headed|Search places/i);
  expect(ev.phrases.length).toBeGreaterThan(0);
});

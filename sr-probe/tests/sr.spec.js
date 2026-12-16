import { screenReaderTest as test } from "@guidepup/playwright";
import { expect } from "@playwright/test";
import fs from "node:fs";

const URL = "https://smartpark-preview.pages.dev/";
const ev = { platform: process.platform, url: URL, steps: [], phrases: [] };
const log = (step, data) => { ev.steps.push({ step, ...data }); console.log(`SR-EVIDENCE ${step} ${JSON.stringify(data)}`); };
const active = (page) => page.evaluate(() => {
  const a = document.activeElement;
  return a ? { tag: a.tagName, label: a.getAttribute("aria-label") || a.textContent?.trim().slice(0, 120), role: a.getAttribute("role") } : null;
});

test("A146 real screen reader probe v2", async ({ page, screenReader }) => {
  test.setTimeout(5 * 60 * 1000);
  const delta = async (fn) => {
    const before = (await screenReader.spokenPhraseLog()).length;
    const cap = await screenReader.capture(fn).catch((e) => ({ error: String(e).slice(0, 300) }));
    await page.waitForTimeout(2000);
    const all = await screenReader.spokenPhraseLog();
    return { capture: cap, newPhrases: all.slice(before) };
  };
  try {
    await page.goto(URL, { waitUntil: "load", timeout: 60000 });
    const combo = page.getByRole("combobox", { name: /search places/i }).first();
    await combo.waitFor({ state: "visible", timeout: 30000 });
    log("landing", { title: await page.title() });
    await screenReader.navigateToWebContent();
    const headings = [];
    for (let i = 0; i < 4; i++) { await screenReader.nextHeading(); headings.push(await screenReader.lastSpokenPhrase()); }
    log("headings", { headings });

    try {
      log("search-focus", await delta(() => combo.focus()));
      await combo.fill("lib");
      await page.waitForTimeout(2000);
      const opts = page.getByRole("option");
      log("search-typed", { optionCount: await opts.count(), options: (await opts.allTextContents()).slice(0, 5), phrases: await screenReader.spokenPhraseLog() });
      await combo.press("ArrowDown"); await page.waitForTimeout(1500);
      log("search-arrow", { activeDescendant: await combo.getAttribute("aria-activedescendant"), last: await screenReader.lastSpokenPhrase() });
      log("search-enter", await delta(() => combo.press("Enter")));
      log("search-result-dom", { bodyHasBest: /best|Pollak/i.test(await page.locator("body").innerText()) });
    } catch (e) { log("search-error", { error: String(e).slice(0, 500) }); }

    try {
      const card = page.getByRole("button", { name: /spaces free/i }).first();
      await card.scrollIntoViewIfNeeded();
      const d = await delta(() => card.click());
      const close = page.getByRole("button", { name: /close lot details/i }).first();
      log("lot-dialog", { dialogOpen: await close.isVisible().catch(() => false), active: await active(page), ...d });
      log("lot-escape", { ...(await delta(() => page.keyboard.press("Escape"))), dialogStillOpen: await close.isVisible().catch(() => false), active: await active(page) });
    } catch (e) { log("lot-error", { error: String(e).slice(0, 500) }); }

    try {
      const more = page.getByRole("button", { name: /^more/i }).first();
      const d = await delta(() => more.click());
      log("more-menu", { expanded: await more.getAttribute("aria-expanded"), active: await active(page), ...d });
      log("more-escape", { ...(await delta(() => page.keyboard.press("Escape"))), expanded: await more.getAttribute("aria-expanded"), active: await active(page) });
    } catch (e) { log("more-error", { error: String(e).slice(0, 500) }); }

    ev.phrases = await screenReader.spokenPhraseLog();
  } finally {
    fs.mkdirSync("test-results", { recursive: true });
    fs.writeFileSync("test-results/sr-evidence.json", JSON.stringify(ev, null, 2));
  }
  expect(JSON.stringify(ev)).toMatch(/SmartPark|Where are you headed/i);
  expect(ev.phrases.length).toBeGreaterThan(0);
});

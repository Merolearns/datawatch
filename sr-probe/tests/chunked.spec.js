// Dec 20 finishall — row 52 chunked SR retry. SMALL tests, one flow each,
// evidence written after EVERY chunk so a later timeout cannot erase
// earlier passes. Flows (task spec): home -> live counts -> search a
// place -> a lot page -> sign-in screen. EN for all chunks; ES/AR for
// the search/headed chunk (the Dec 19 verbatim line, re-run on the
// CURRENT bundle index-B0XbjZ0k.js).
import { screenReaderTest as test } from "@guidepup/playwright";
import { expect } from "@playwright/test";
import fs from "node:fs";
import os from "node:os";
import { EXPECT } from "./assertions.mjs";

const URL = "https://smartpark-preview.pages.dev/";
const race = (p, ms, label) => Promise.race([
  Promise.resolve().then(p).then((v) => ({ ok: true, v })).catch((e) => ({ ok: false, err: String(e).slice(0, 300) })),
  new Promise((r) => setTimeout(() => r({ ok: false, err: `${label} timeout ${ms}ms` }), ms)),
]);
const BROWSER = process.env.SR_BROWSER || "(default)";
const READER = process.platform === "win32" ? "nvda" : "voiceover";

function saver(name, ev) {
  return () => { fs.mkdirSync("test-results", { recursive: true });
    fs.writeFileSync(`test-results/chunk-${name}.json`, JSON.stringify(ev, null, 1)); };
}
function baseEv(name) {
  return { track: "dec20-finishall-chunked", chunk: name, reader: READER, platform: process.platform,
    osRelease: os.release(), node: process.version, srBrowser: BROWSER, url: URL,
    startedAt: new Date().toISOString(), steps: [], spokenNew: [], pass: null };
}
async function gotoLang(page, lang, tag) {
  await page.goto(`${URL}?a163=${tag}-${Date.now()}`, { waitUntil: "load", timeout: 60000 });
  await page.evaluate((v) => { try { localStorage.clear(); localStorage.setItem("smartpark-lang", v); } catch {} }, lang);
  await page.reload({ waitUntil: "load", timeout: 60000 });
  await page.waitForTimeout(5000);
  return page.evaluate(() => ({ htmlLang: document.documentElement.lang, dir: document.documentElement.dir,
    bundle: [...document.querySelectorAll("script[src]")].map((s) => s.src.split("/").pop()).find((s) => s.startsWith("index-")) || "?" }));
}
async function walkCapture(page, screenReader, n, waitMs = 700) {
  await race(async () => screenReader.capture(async () => {
    for (let i = 0; i < n; i++) { await screenReader.next(); await page.waitForTimeout(waitMs); }
  }), 60000, "walk").catch(() => {});
}

// ---- Chunk A: home + live counts (EN) ----
test("A home live counts EN", async ({ page, screenReader }) => {
  test.setTimeout(8 * 60 * 1000);
  const ev = baseEv("A-home-live-counts-en"); const save = saver("A-home-live-counts-en", ev);
  try {
    ev.meta = await gotoLang(page, "en", "A");
    await race(() => screenReader.navigateToWebContent(), 20000, "nav");
    const off = (await screenReader.spokenPhraseLog()).length;
    await walkCapture(page, screenReader, 8);
    ev.spokenNew = (await screenReader.spokenPhraseLog()).map(String).slice(off);
    ev.liveRegions = await page.evaluate(() =>
      [...document.querySelectorAll('[aria-live],[role="status"],[role="alert"]')].map((e) => (e.innerText || "").trim()).filter(Boolean).slice(0, 8));
    ev.h1 = await page.evaluate(() => document.querySelector("h1")?.innerText?.trim() ?? null);
    ev.steps.push({ liveRegions: ev.liveRegions, h1: ev.h1 });
    ev.countSpoken = ev.spokenNew.some((p) => /Nutwood|Eastside|State College|spaces|available/i.test(p));
    ev.pass = ev.meta.bundle.startsWith("index-") && ev.liveRegions.length > 0;
  } catch (e) { ev.error = String(e).slice(0, 400); ev.pass = false; }
  ev.finishedAt = new Date().toISOString(); save();
  expect(ev.pass, JSON.stringify(ev.steps)).toBe(true);
});

// ---- Chunk B: search a place -> headed-to (EN/ES/AR, one test per lang) ----
for (const lang of ["en", "es", "ar"]) {
test(`B search headed ${lang}`, async ({ page, screenReader }) => {
  test.setTimeout(10 * 60 * 1000);
  const name = `B-search-headed-${lang}`;
  const ev = baseEv(name); const save = saver(name, ev);
  try {
    ev.meta = await gotoLang(page, lang, `B-${lang}`);
    await race(() => screenReader.navigateToWebContent(), 20000, "nav");
    await page.locator("#place-search").waitFor({ state: "visible", timeout: 30000 });
    const combo = page.locator("#place-search");
    await combo.focus();
    await combo.pressSequentially("lib", { delay: 120 });
    await expect.poll(() => page.getByRole("option").count(), { timeout: 15000 }).toBeGreaterThan(0);
    const optionTexts = await page.getByRole("option").allTextContents();
    ev.steps.push({ optionTexts });
    ev.optionDom = optionTexts.includes(EXPECT[lang].optionText);
    await page.waitForTimeout(5000);
    let foundAt = -1;
    for (let i = 0; i < 8; i++) {
      const item = await race(() => screenReader.itemText(), 8000, "itemText");
      const last = await race(() => screenReader.lastSpokenPhrase(), 8000, "lastSpoken");
      const seen = `${item.v ?? ""} | ${last.v ?? ""}`;
      ev.steps.push({ navSeen: seen.slice(0, 160) });
      if (/Pollak Library/.test(seen) && /(Study|Estudio|دراسة)/.test(seen) && !/Titan/.test(seen)) { foundAt = i; break; }
      const move = /Titan Shops/.test(seen) ? "previous" : "next";
      await race(() => screenReader[move](), 10000, move);
      await page.waitForTimeout(900);
    }
    ev.optionFoundBySrNav = foundAt >= 0;
    const off = (await screenReader.spokenPhraseLog()).length;
    await race(async () => screenReader.capture(async () => {
      if (foundAt >= 0) await race(() => screenReader.act(), 15000, "act");
      else await combo.press("Enter");
      await page.waitForTimeout(8000);
    }), 45000, "cap-act").catch(() => {});
    let headed = await page.evaluate(() => document.querySelector('.picker-selected [role="status"]')?.textContent ?? null);
    if (headed !== EXPECT[lang].headed) {
      ev.enterFallbackUsed = true;
      await combo.focus().catch(() => {});
      await race(async () => screenReader.capture(async () => { await combo.press("Enter"); await page.waitForTimeout(8000); }), 45000, "cap-enter").catch(() => {});
      headed = await page.evaluate(() => document.querySelector('.picker-selected [role="status"]')?.textContent ?? null);
    }
    ev.headedDom = headed;
    ev.spokenNew = (await screenReader.spokenPhraseLog()).map(String).slice(off);
    ev.headedSpoken = ev.spokenNew.find((p) => EXPECT[lang].headedPhrase.test(p)) ?? null;
    ev.pass = ev.optionDom && headed === EXPECT[lang].headed;
  } catch (e) { ev.error = String(e).slice(0, 400); ev.pass = false; }
  ev.finishedAt = new Date().toISOString(); save();
  expect(ev.pass, JSON.stringify(ev.steps).slice(0, 500)).toBe(true);
});
}

// ---- Chunk C: a lot page / lot dialog (EN) ----
test("C lot page EN", async ({ page, screenReader }) => {
  test.setTimeout(8 * 60 * 1000);
  const ev = baseEv("C-lot-page-en"); const save = saver("C-lot-page-en", ev);
  try {
    ev.meta = await gotoLang(page, "en", "C");
    await race(() => screenReader.navigateToWebContent(), 20000, "nav");
    const lotBtn = page.getByRole("button", { name: /^Nutwood Structure/i }).first();
    await lotBtn.scrollIntoViewIfNeeded().catch(() => {});
    await lotBtn.waitFor({ state: "visible", timeout: 30000 });
    const off = (await screenReader.spokenPhraseLog()).length;
    await race(async () => screenReader.capture(async () => {
      await lotBtn.focus(); await page.waitForTimeout(1500);
      await lotBtn.press("Enter"); await page.waitForTimeout(4000);
    }), 45000, "cap-lot").catch(() => {});
    let dlg = await page.evaluate(() => {
      const d = document.querySelector('[role="dialog"],dialog[open]');
      return d ? { text: (d.innerText || "").trim().slice(0, 600),
        buttons: [...d.querySelectorAll("button")].map((e) => (e.getAttribute("aria-label") || e.innerText || "").trim().slice(0, 60)) } : null;
    });
    if (!dlg) { // click fallback, recorded
      ev.clickFallbackUsed = true;
      await lotBtn.click().catch(() => {});
      await page.waitForTimeout(3000);
      dlg = await page.evaluate(() => {
        const d = document.querySelector('[role="dialog"],dialog[open]');
        return d ? { text: (d.innerText || "").trim().slice(0, 600),
          buttons: [...d.querySelectorAll("button")].map((e) => (e.getAttribute("aria-label") || e.innerText || "").trim().slice(0, 60)) } : null;
      });
    }
    ev.steps.push({ dialog: dlg });
    await walkCapture(page, screenReader, 6);
    ev.spokenNew = (await screenReader.spokenPhraseLog()).map(String).slice(off);
    ev.nutwoodSpoken = ev.spokenNew.some((p) => /Nutwood/.test(p));
    ev.pass = !!dlg && /Nutwood/.test(dlg.text || "");
  } catch (e) { ev.error = String(e).slice(0, 400); ev.pass = false; }
  ev.finishedAt = new Date().toISOString(); save();
  expect(ev.pass, JSON.stringify(ev.steps).slice(0, 500)).toBe(true);
});

// ---- Chunk D: sign-in screen (EN) ----
test("D sign-in screen EN", async ({ page, screenReader }) => {
  test.setTimeout(8 * 60 * 1000);
  const ev = baseEv("D-signin-en"); const save = saver("D-signin-en", ev);
  try {
    await page.goto(`${URL}?a163=D-${Date.now()}#/signin`, { waitUntil: "load", timeout: 60000 });
    await page.evaluate(() => { try { localStorage.clear(); localStorage.setItem("smartpark-lang", "en"); } catch {} });
    await page.reload({ waitUntil: "load", timeout: 60000 });
    await page.waitForTimeout(5000);
    ev.meta = await page.evaluate(() => ({ hash: location.hash,
      bundle: [...document.querySelectorAll("script[src]")].map((s) => s.src.split("/").pop()).find((s) => s.startsWith("index-")) || "?" }));
    await page.locator("#auth-email").waitFor({ state: "visible", timeout: 30000 });
    await race(() => screenReader.navigateToWebContent(), 20000, "nav");
    const off = (await screenReader.spokenPhraseLog()).length;
    // Focus email then password through the SR capture so the reader voices them.
    await race(async () => screenReader.capture(async () => {
      await page.locator("#auth-email").focus(); await page.waitForTimeout(2500);
      await page.locator("#auth-password").focus(); await page.waitForTimeout(2500);
      await page.locator('button[type="submit"]').focus(); await page.waitForTimeout(2500);
    }), 45000, "cap-signin").catch(() => {});
    await walkCapture(page, screenReader, 4);
    ev.spokenNew = (await screenReader.spokenPhraseLog()).map(String).slice(off);
    ev.fields = await page.evaluate(() => [...document.querySelectorAll("input")].filter((e) => e.offsetParent !== null).map((e) => ({
      id: e.id, type: e.type, label: document.querySelector(`label[for="${e.id}"]`)?.innerText?.trim() ?? e.getAttribute("aria-label") ?? null })));
    ev.steps.push({ fields: ev.fields });
    ev.emailSpoken = ev.spokenNew.some((p) => /e-?mail/i.test(p));
    ev.pass = ev.fields.some((f) => f.id === "auth-email") && ev.fields.some((f) => f.id === "auth-password");
  } catch (e) { ev.error = String(e).slice(0, 400); ev.pass = false; }
  ev.finishedAt = new Date().toISOString(); save();
  expect(ev.pass, JSON.stringify(ev.steps).slice(0, 500)).toBe(true);
});

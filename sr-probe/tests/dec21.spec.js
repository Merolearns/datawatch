// Dec 20 finishall retry v2 — chunks A/C/D only. Run 1 (50694160233):
// chunk B passed in all 4 pairings, but A/C/D hung inside
// screenReader.capture()+next() walks ("Tearing down screenReader
// exceeded the test timeout"). V2 uses NO capture walks: SR next()
// outside capture (the pattern chunk B's nav loop used successfully),
// page-driven focus/click, phrase log read after each step.
import { screenReaderTest as test } from "@guidepup/playwright";
import { expect } from "@playwright/test";
import fs from "node:fs";
import os from "node:os";

const URL = "https://smartpark-preview.pages.dev/";
const race = (p, ms, label) => Promise.race([
  Promise.resolve().then(p).then((v) => ({ ok: true, v })).catch((e) => ({ ok: false, err: String(e).slice(0, 300) })),
  new Promise((r) => setTimeout(() => r({ ok: false, err: `${label} timeout ${ms}ms` }), ms)),
]);
const READER = process.platform === "win32" ? "nvda" : "voiceover";
function baseEv(name) {
  return { track: "dec21-row52-fresh", chunk: name, reader: READER, platform: process.platform,
    osRelease: os.release(), node: process.version, srBrowser: process.env.SR_BROWSER || "(default)",
    url: URL, startedAt: new Date().toISOString(), steps: [], spokenTrail: [], pass: null };
}
function save(name, ev) { fs.mkdirSync("test-results", { recursive: true });
  fs.writeFileSync(`test-results/chunk-${name}.json`, JSON.stringify(ev, null, 1)); }
async function gotoLang(page, lang, tag, hash = "") {
  await page.goto(`${URL}?a165=${tag}-${Date.now()}${hash}`, { waitUntil: "load", timeout: 60000 });
  await page.evaluate((v) => { try { localStorage.clear(); localStorage.setItem("smartpark-lang", v); } catch {} }, lang);
  await page.reload({ waitUntil: "load", timeout: 60000 });
  await page.waitForTimeout(5000);
  return page.evaluate(() => ({ htmlLang: document.documentElement.lang, dir: document.documentElement.dir, hash: location.hash,
    bundle: [...document.querySelectorAll("script[src]")].map((s) => s.src.split("/").pop()).find((s) => s.startsWith("index-")) || "?" }));
}
async function srWalk(page, screenReader, ev, n) {
  for (let i = 0; i < n; i++) {
    const r = await race(() => screenReader.next(), 12000, "next");
    const item = await race(() => screenReader.itemText(), 8000, "itemText");
    const last = await race(() => screenReader.lastSpokenPhrase(), 8000, "lastSpoken");
    ev.spokenTrail.push({ i, moveOk: r.ok, item: String(item.v ?? "").slice(0, 160), last: String(last.v ?? "").slice(0, 160) });
    save(ev.chunk, ev);
    await page.waitForTimeout(700);
  }
}

// ---- A2: home + live counts ----
test("A2 home live counts EN", async ({ page, screenReader }) => {
  test.setTimeout(7 * 60 * 1000);
  const ev = baseEv("A2-home-live-counts-en");
  try {
    ev.meta = await gotoLang(page, "en", "A2");
    await race(() => screenReader.navigateToWebContent(), 20000, "nav");
    await srWalk(page, screenReader, ev, 10);
    ev.liveRegions = await page.evaluate(() =>
      [...document.querySelectorAll('[aria-live],[role="status"],[role="alert"]')].map((e) => (e.innerText || "").trim()).filter(Boolean).slice(0, 8));
    ev.h1 = await page.evaluate(() => document.querySelector("h1")?.innerText?.trim() ?? null);
    ev.allPhrases = (await race(() => screenReader.spokenPhraseLog(), 15000, "phrases")).v?.map(String) ?? [];
    ev.countSpoken = [...ev.spokenTrail.map((t) => `${t.item} ${t.last}`), ...ev.allPhrases].some((p) => /Nutwood|Eastside|State College|spaces|available/i.test(p));
    ev.pass = ev.meta.bundle.startsWith("index-") && ev.liveRegions.length > 0;
  } catch (e) { ev.error = String(e).slice(0, 400); ev.pass = false; }
  ev.finishedAt = new Date().toISOString(); save(ev.chunk, ev);
  expect(ev.pass).toBe(true);
});

// ---- C2: a lot page (lot dialog) ----
test("C2 lot page EN", async ({ page, screenReader }) => {
  test.setTimeout(7 * 60 * 1000);
  const ev = baseEv("C2-lot-page-en");
  try {
    ev.meta = await gotoLang(page, "en", "C2");
    await race(() => screenReader.navigateToWebContent(), 20000, "nav");
    const lotBtn = page.getByRole("button", { name: /^Nutwood Structure/i }).first();
    await lotBtn.scrollIntoViewIfNeeded().catch(() => {});
    await lotBtn.waitFor({ state: "visible", timeout: 30000 });
    await lotBtn.click();
    await page.waitForTimeout(3500);
    const dlg = await page.evaluate(() => {
      const d = document.querySelector('[role="dialog"],dialog[open]');
      return d ? { text: (d.innerText || "").trim().slice(0, 700),
        buttons: [...d.querySelectorAll("button")].map((e) => (e.getAttribute("aria-label") || e.innerText || "").trim().slice(0, 60)) } : null;
    });
    ev.steps.push({ dialog: dlg });
    save(ev.chunk, ev);
    // SR-walk from the top of the dialog content
    await race(() => screenReader.navigateToWebContent(), 20000, "nav2");
    await srWalk(page, screenReader, ev, 12);
    ev.allPhrases = (await race(() => screenReader.spokenPhraseLog(), 15000, "phrases")).v?.map(String) ?? [];
    ev.nutwoodSpoken = [...ev.spokenTrail.map((t) => `${t.item} ${t.last}`), ...ev.allPhrases].some((p) => /Nutwood/.test(p));
    ev.pass = !!dlg && /Nutwood/.test(dlg.text || "");
  } catch (e) { ev.error = String(e).slice(0, 400); ev.pass = false; }
  ev.finishedAt = new Date().toISOString(); save(ev.chunk, ev);
  expect(ev.pass).toBe(true);
});

// ---- D2: sign-in screen ----
test("D2 sign-in screen EN", async ({ page, screenReader }) => {
  test.setTimeout(7 * 60 * 1000);
  const ev = baseEv("D2-signin-en");
  try {
    ev.meta = await gotoLang(page, "en", "D2", "#/signin");
    await page.locator("#auth-email").waitFor({ state: "visible", timeout: 30000 });
    await race(() => screenReader.navigateToWebContent(), 20000, "nav");
    await page.locator("#auth-email").focus(); await page.waitForTimeout(2000);
    await srWalk(page, screenReader, ev, 5);
    await page.locator("#auth-password").focus(); await page.waitForTimeout(2000);
    await srWalk(page, screenReader, ev, 5);
    await page.locator('button[type="submit"]').focus(); await page.waitForTimeout(2000);
    await srWalk(page, screenReader, ev, 4);
    ev.allPhrases = (await race(() => screenReader.spokenPhraseLog(), 15000, "phrases")).v?.map(String) ?? [];
    ev.fields = await page.evaluate(() => [...document.querySelectorAll("input")].filter((e) => e.offsetParent !== null).map((e) => ({
      id: e.id, type: e.type, label: document.querySelector(`label[for="${e.id}"]`)?.innerText?.trim() ?? e.getAttribute("aria-label") ?? null })));
    ev.steps.push({ fields: ev.fields });
    ev.emailSpoken = [...ev.spokenTrail.map((t) => `${t.item} ${t.last}`), ...ev.allPhrases].some((p) => /e-?mail/i.test(p));
    ev.pass = ev.fields.some((f) => f.id === "auth-email") && ev.fields.some((f) => f.id === "auth-password");
  } catch (e) { ev.error = String(e).slice(0, 400); ev.pass = false; }
  ev.finishedAt = new Date().toISOString(); save(ev.chunk, ev);
  expect(ev.pass).toBe(true);
});

// ---- Chunk B (from Dec 20 chunked.spec.js, adapted to v2 save/gotoLang) ----
const EXPECT = {
  en: { optionText: "Pollak Library Study", headed: "Headed to Pollak Library — best lots below.", headedPhrase: /Headed to Pollak Library/ },
  es: { optionText: "Pollak Library Estudio", headed: "Con destino a Pollak Library — mejores estacionamientos abajo.", headedPhrase: /Con destino a Pollak Library/ },
  ar: { optionText: "Pollak Library دراسة", headed: "متجه إلى Pollak Library — أفضل المواقف أدناه.", headedPhrase: /متجه إلى Pollak Library/ },
};
// ---- Chunk B: search a place -> headed-to (EN/ES/AR, one test per lang) ----
for (const lang of ["en", "es", "ar"]) {
test(`B search headed ${lang}`, async ({ page, screenReader }) => {
  test.setTimeout(10 * 60 * 1000);
  const name = `B-search-headed-${lang}`;
  const ev = baseEv(name);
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
  ev.finishedAt = new Date().toISOString(); save(name, ev);
  expect(ev.pass, JSON.stringify(ev.steps).slice(0, 500)).toBe(true);
});
}


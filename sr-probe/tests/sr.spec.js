// D205 run 2 variations (see sr.spec.js header for run 1):
// F Enter via screenReader.press (SR key path, not Playwright),
// G stopSpeech (if API exists) before Enter capture,
// H Enter then immediate next/previous navigation captures,
// ES/AR retry with focus inside capture + navigateToWebContent,
// sign-in error focus-read (next/previous after error),
// unauth interstitial navigation read. DOM hard, spoken recorded.
import { screenReaderTest as test } from "@guidepup/playwright";
import { expect } from "@playwright/test";
import fs from "node:fs";
import os from "node:os";
import { EXPECT } from "./assertions.mjs";
const URL = "https://smartpark-preview.pages.dev/";

test("D205 run2 SR-key/stop-speech/focus-read variations", async ({ page, screenReader }) => {
  test.setTimeout(9 * 60 * 1000);
  const ev = { track: "D205-run2", platform: process.platform, startedAt: new Date().toISOString(), legs: [] };
  const phrases = async () => (await screenReader.spokenPhraseLog()).map(String);
  function leg(name) {
    const l = { leg: name, steps: [], assertions: [], spoken: {} };
    l.log = (step, data) => { l.steps.push({ step, ...data }); console.log(`D205R2 ${name} ${step} ${JSON.stringify(data)}`); };
    l.assert = (n, pass, detail) => { l.assertions.push({ name: n, pass: !!pass, detail: String(detail ?? "") }); l.log(`assert:${n}`, { pass: !!pass, detail: String(detail ?? "") }); };
    ev.legs.push(l); return l;
  }
  async function gotoLang(l, lang, tag) {
    await page.goto(`${URL}?d205r2=${tag}-${Date.now()}`, { waitUntil: "load", timeout: 60000 });
    await page.evaluate((v) => { try { localStorage.setItem("smartpark-lang", v); } catch {} }, lang);
    await page.reload({ waitUntil: "load", timeout: 60000 });
    await page.locator("#place-search").waitFor({ state: "visible", timeout: 30000 });
    await page.waitForTimeout(3500);
    await screenReader.navigateToWebContent().catch((e) => l.log("navigate-err", { error: String(e).slice(0, 160) }));
    const meta = await page.evaluate(() => ({ htmlLang: document.documentElement.lang, dir: document.documentElement.dir, scripts: [...document.querySelectorAll("script[src]")].map((s) => s.src.split("/").pop()) }));
    l.log("landing", meta); return meta;
  }
  async function setup(l, lang) {
    const combo = page.locator("#place-search");
    const off = (await phrases()).length;
    const cap = await screenReader.capture(async () => { await combo.focus(); await page.waitForTimeout(3000); }).catch((e) => ({ error: String(e).slice(0, 200) }));
    l.log("focus-capture", { capture: cap, newPhrases: (await phrases()).slice(off) });
    await combo.fill("lib");
    await expect.poll(() => page.getByRole("option").count(), { timeout: 15000 }).toBeGreaterThan(0);
    l.log("typed", { options: await page.getByRole("option").allTextContents() });
    await page.waitForTimeout(8000);
    return combo;
  }
  async function captureWait(l, label, action, waitMs) {
    const off = (await phrases()).length;
    const cap = await screenReader.capture(async () => { await action(); await page.waitForTimeout(waitMs); }).catch((e) => ({ error: String(e).slice(0, 300) }));
    const newPhrases = (await phrases()).slice(off);
    l.log(label, { capture: cap, newPhrases });
    return newPhrases;
  }
  async function after(l, lang) {
    const a = await page.evaluate(() => {
      const el = document.querySelector('.picker-selected [role="status"]');
      return { headedText: el?.textContent ?? null, focusId: document.activeElement?.id ?? null };
    });
    l.log("after", a);
    l.assert("headed-dom", a.headedText === EXPECT[lang].headed, a.headedText);
    return a;
  }
  try {
    const methods = (() => { try { const p = Object.getPrototypeOf(screenReader); return Object.getOwnPropertyNames(p); } catch { return []; } })();
    console.log("D205R2 screenReader methods", JSON.stringify(methods));
    ev.methods = methods;

    { const l = leg("F-sr-press-enter"); await gotoLang(l, "en", "F"); const combo = await setup(l, "en");
      const np = await captureWait(l, "sr-press-enter-capture-15s", async () => {
        if (typeof screenReader.press === "function") await screenReader.press("Enter");
        else throw new Error("press not a function");
      }, 15000);
      await after(l, "en");
      l.spoken.headedAtEnter = np.find((p) => EXPECT.en.headedPhrase.test(p)) ?? null; l.log("verdict", l.spoken); }

    { const l = leg("G-stop-speech-enter"); await gotoLang(l, "en", "G"); const combo = await setup(l, "en");
      const stop = await (async () => {
        for (const m of ["stopSpeech", "stop", "silence"]) {
          if (typeof screenReader[m] === "function") return { method: m, result: await screenReader[m]().then(() => "ok").catch((e) => String(e).slice(0, 160)) };
        }
        return { method: null, note: "no stop-speech API on screenReader" };
      })();
      l.log("stop-speech", stop);
      const np = await captureWait(l, "enter-capture-15s", () => combo.press("Enter"), 15000);
      await after(l, "en");
      l.spoken.headedAtEnter = np.find((p) => EXPECT.en.headedPhrase.test(p)) ?? null; l.log("verdict", l.spoken); }

    { const l = leg("H-enter-then-nav-return"); await gotoLang(l, "en", "H"); const combo = await setup(l, "en");
      const np1 = await captureWait(l, "enter-capture-4s", () => combo.press("Enter"), 4000);
      const nav = [];
      for (const dir of ["next", "previous", "next", "previous"]) {
        const off = (await phrases()).length;
        const r = await screenReader[dir]().then(() => "ok").catch((e) => String(e).slice(0, 160));
        await page.waitForTimeout(1500);
        const np = (await phrases()).slice(off); nav.push(...np);
        l.log(`nav-${dir}`, { result: r, newPhrases: np });
      }
      await after(l, "en");
      l.spoken.headedAtEnter = np1.find((p) => EXPECT.en.headedPhrase.test(p)) ?? null;
      l.spoken.headedByNavReturn = nav.find((p) => EXPECT.en.headedPhrase.test(p)) ?? null;
      l.log("verdict", l.spoken); }

    for (const lang of ["es", "ar"]) {
      const l = leg(`${lang.toUpperCase()}-retry-focus-capture`);
      const meta = await gotoLang(l, lang, lang);
      l.assert("html-lang", meta.htmlLang?.startsWith(lang), meta.htmlLang);
      const combo = await setup(l, lang);
      const np = await captureWait(l, "enter-capture-15s", () => combo.press("Enter"), 15000);
      await after(l, lang);
      l.spoken.headedAtEnter = np.find((p) => EXPECT[lang].headedPhrase.test(p)) ?? null;
      l.spoken.bestBet = np.find((p) => /Mejor opción|أفضل خيار/.test(p)) ?? null;
      l.log("verdict-soft", l.spoken);
    }

    { const l = leg("signin-error-focus-read"); await gotoLang(l, "en", "signin");
      await page.getByRole("button", { name: /^sign in$/i }).first().click();
      await page.locator("#auth-email").waitFor({ state: "visible", timeout: 15000 });
      await page.waitForTimeout(2500);
      await page.locator("#auth-email").fill("not-an-email");
      await page.locator("#auth-password").fill("short");
      await page.waitForTimeout(3000);
      const submit = page.getByRole("button", { name: /^sign in$/i }).last();
      const np1 = await captureWait(l, "submit-capture-8s", () => submit.click(), 8000);
      const s = await page.evaluate(() => ({ focusId: document.activeElement?.id ?? null, err: document.getElementById("auth-email-error")?.textContent?.trim() ?? null }));
      l.log("state", s); l.assert("error-dom", s.err === "Enter a valid email address.", JSON.stringify(s));
      const reads = [];
      for (const dir of ["next", "previous", "previous", "next"]) {
        const off = (await phrases()).length;
        await screenReader[dir]().catch(() => {});
        await page.waitForTimeout(1500);
        const np = (await phrases()).slice(off); reads.push(...np);
        l.log(`read-${dir}`, { newPhrases: np });
      }
      l.spoken.errorAtSubmit = np1.find((p) => /valid email/i.test(p)) ?? null;
      l.spoken.errorByFocusRead = reads.find((p) => /valid email/i.test(p)) ?? null;
      l.log("verdict", l.spoken); }

    { const l = leg("unauth-interstitial-nav-read"); await gotoLang(l, "en", "unauth");
      const card = page.getByRole("button", { name: /Nutwood Structure\. Spaces/i }).first();
      await card.scrollIntoViewIfNeeded(); await card.click(); await page.waitForTimeout(2500);
      await page.getByRole("button", { name: /^save my spot$/i }).first().click(); await page.waitForTimeout(3000);
      const s = await page.evaluate(() => ({ interstitial: document.body.innerText.includes("sign in to continue"), active: document.activeElement?.tagName }));
      l.log("state", s); l.assert("interstitial-dom", s.interstitial, JSON.stringify(s));
      const reads = [];
      for (let i = 0; i < 6; i++) {
        const off = (await phrases()).length;
        await screenReader.next().catch(() => {});
        await page.waitForTimeout(1500);
        const np = (await phrases()).slice(off); reads.push(...np);
        l.log(`next-${i}`, { newPhrases: np });
        if (np.some((p) => /checking in/i.test(p))) break;
      }
      l.spoken.interstitialByNav = reads.find((p) => /checking in|sign in to continue/i.test(p)) ?? null;
      l.log("verdict", l.spoken); }

    ev.allPhrases = await phrases();
  } finally {
    ev.finishedAt = new Date().toISOString();
    fs.mkdirSync("test-results", { recursive: true });
    fs.writeFileSync("test-results/sr-evidence-d205.json", JSON.stringify(ev, null, 2));
    console.log("D205R2-SUMMARY " + JSON.stringify(ev.legs.map((l) => ({ leg: l.leg, spoken: l.spoken, domFails: l.assertions.filter((a) => !a.pass).map((a) => a.name) }))));
  }
  const domFails = ev.legs.flatMap((l) => l.assertions.filter((a) => !a.pass).map((a) => `${l.leg}:${a.name}`));
  expect(domFails, `DOM failures ${JSON.stringify(domFails)}`).toEqual([]);
  const settled = ev.legs.filter((l) => ["F-sr-press-enter", "G-stop-speech-enter", "H-enter-then-nav-return"].includes(l.leg)).some((l) => l.spoken.headedAtEnter);
  expect(settled, "EN headed-to spoken at Enter in run2 F/G/H").toBe(true);
});

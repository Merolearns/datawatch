// D205 row-52 VoiceOver settle attempt 2 + ES/AR spoken spot +
// check-in/sign-in error spoken legs (automated, Guidepup real
// NVDA/VoiceOver on GitHub Actions temp branch; $0; probe-only,
// no product change; target is the public preview URL only).
//
// D185 left open: VoiceOver EN "Headed to Pollak Library" polite
// announcement never captured at Enter (capture returned combobox
// hint/empty; best-bet suppressed, assertive diagnostic, and
// navigate-to-web-content variants all missed; region speakable
// in a quiet moment in run 3). NVDA settled verbatim both legs.
// D205 varies what D185 did not:
//   A control + LONG QUIET before Enter (8 s after typing so the
//     combobox usage hint finishes; D185 waited only 1.5 s, so the
//     polite announcement may have queued behind the hint) and a
//     15 s capture window held open inside the action.
//   B best-bet suppressed (probe-only aria-live=off) + long quiet
//     + SEQUENTIAL captures (Enter capture 6 s, then a second
//     capture window 10 s, then a third) to catch a queued polite
//     announcement surfacing after the first capture closes.
//   C mouse/tap path: click the Pollak option inside capture
//     (different trigger than Enter; labelled as such).
//   D navigation-after: Enter, then screen-reader next() steps;
//     headed-to encountered by navigation proves reachability/
//     speakability only, NOT at-Enter announcement (labelled).
//   E second destination in leg B page: retype "titan", Enter,
//     capture — a fresh headed-to text change.
// ES/AR spot: headed-to at Enter with long quiet + 15 s capture
// (soft: runner voice dependent, DOM hard).
// Sign-in errors: invalid email (focus to email, describedby
// error) and short/empty password, submit inside capture.
// Check-in: unauthenticated interstitial, then demo sign-in
// (public demo mode, throwaway example.com address, no real
// credential), lot -> Save my spot -> save with far geolocation
// if grantable, else no-geo alert; role=alert outcome inside
// capture. Either alert text is a pass if spoken; DOM recorded.
// Hard assertions: DOM texts/focus/error wiring. Spoken outcomes
// recorded per leg; final expect: EN headed-to spoken in at
// least one at-Enter/click leg (A/B/C/E) — a red VoiceOver job
// with complete evidence is an honest unsettled result, and the
// NVDA job is the control. Navigation leg D never counts.
import { screenReaderTest as test } from "@guidepup/playwright";
import { expect } from "@playwright/test";
import fs from "node:fs";
import os from "node:os";
import { EXPECT } from "./assertions.mjs";

const URL = "https://smartpark-preview.pages.dev/";
const HEADED_RE = /Headed to|Con destino a|متجه إلى/;

test("D205 VO settle attempt 2 + ES/AR + check-in/sign-in spoken", async ({ page, screenReader }) => {
  test.setTimeout(9 * 60 * 1000);
  const ev = { track: "D205", platform: process.platform, osRelease: os.release(), node: process.version, url: URL, startedAt: new Date().toISOString(), legs: [] };
  const phrases = async () => (await screenReader.spokenPhraseLog()).map(String);
  const since = async (offset) => (await phrases()).slice(offset);

  function leg(name) {
    const l = { leg: name, steps: [], assertions: [], spoken: {} };
    l.log = (step, data) => { l.steps.push({ step, ...data }); console.log(`D205 ${name} ${step} ${JSON.stringify(data)}`); };
    l.assert = (n, pass, detail) => { l.assertions.push({ name: n, pass: !!pass, detail: String(detail ?? "") }); l.log(`assert:${n}`, { pass: !!pass, detail: String(detail ?? "") }); return !!pass; };
    ev.legs.push(l);
    return l;
  }

  async function gotoLang(l, lang, tag) {
    await page.goto(`${URL}?d205=${tag}-${Date.now()}`, { waitUntil: "load", timeout: 60000 });
    await page.evaluate((v) => { try { localStorage.setItem("smartpark-lang", v); } catch {} }, lang);
    await page.reload({ waitUntil: "load", timeout: 60000 });
    await page.locator("#place-search").waitFor({ state: "visible", timeout: 30000 });
    await page.waitForTimeout(3500);
    const meta = await page.evaluate(() => ({
      htmlLang: document.documentElement.lang, dir: document.documentElement.dir,
      scripts: [...document.querySelectorAll("script[src]")].map((s) => s.src.split("/").pop()),
    }));
    l.log("landing", meta); l.meta = meta;
    return meta;
  }

  async function searchSetup(l, lang, { suppress = false, query = "lib", quietMs = 8000 } = {}) {
    if (suppress) {
      const sup = await page.evaluate(() => {
        const el = document.querySelector('[data-lot-announcer="true"]');
        if (!el) return { found: false };
        el.setAttribute("aria-live", "off"); el.setAttribute("data-d205-suppressed", "true");
        return { found: true, afterLive: el.getAttribute("aria-live") };
      });
      l.log("suppress-best-bet", sup);
      l.assert("suppression-applied", sup.found && sup.afterLive === "off", JSON.stringify(sup));
    }
    const combo = page.locator("#place-search");
    await combo.focus();
    await combo.fill(query);
    const opts = page.getByRole("option");
    await expect.poll(() => opts.count(), { timeout: 15000 }).toBeGreaterThan(0);
    const optionTexts = await opts.allTextContents();
    l.log("search-typed", { query, optionTexts, quietMs });
    if (query === "lib") l.assert("option-spaced-dom", optionTexts.includes(EXPECT[lang].optionText), optionTexts.join(" | "));
    await page.waitForTimeout(quietMs); // let hint/option speech finish
    const before = await page.evaluate(() => {
      const el = document.querySelector('.picker-selected [role="status"]');
      const bb = document.querySelector('[data-lot-announcer="true"]');
      return { headedText: el?.textContent ?? null, headedLive: el?.getAttribute("aria-live") ?? null, bestBetText: bb?.textContent ?? null, bestBetLive: bb?.getAttribute("aria-live") ?? null };
    });
    l.log("regions-before-trigger", before);
    return { combo, opts, before };
  }

  async function captureWait(l, label, action, waitMs) {
    const offset = (await phrases()).length;
    const cap = await screenReader.capture(async () => { await action(); await page.waitForTimeout(waitMs); })
      .catch((e) => ({ error: String(e).slice(0, 300) }));
    const newPhrases = await since(offset);
    l.log(label, { capture: cap, newPhrases });
    return { cap, newPhrases };
  }

  async function regionsAfter(l) {
    const after = await page.evaluate(() => {
      const el = document.querySelector('.picker-selected [role="status"]');
      const bb = document.querySelector('[data-lot-announcer="true"]');
      return { headedText: el?.textContent ?? null, bestBetText: bb?.textContent ?? null, focusId: document.activeElement?.id ?? null };
    });
    l.log("regions-after-trigger", after);
    return after;
  }

  try {
    await screenReader.navigateToWebContent().catch((e) => console.log("navigateToWebContent err", String(e).slice(0, 200)));

    // --- A: control, long quiet, 15 s capture
    {
      const l = leg("A-control-long-quiet");
      await gotoLang(l, "en", "A");
      const { combo } = await searchSetup(l, "en", {});
      const { newPhrases } = await captureWait(l, "enter-capture-15s", () => combo.press("Enter"), 15000);
      const after = await regionsAfter(l);
      l.assert("headed-to-dom-text", after.headedText === EXPECT.en.headed, after.headedText);
      l.assert("focus-stays-combobox", after.focusId === "place-search", after.focusId);
      l.spoken.headedAtEnter = newPhrases.find((p) => EXPECT.en.headedPhrase.test(p)) ?? null;
      l.spoken.bestBet = newPhrases.find((p) => /Best bet:/.test(p)) ?? null;
      l.log("spoken-verdict", l.spoken);
    }

    // --- B: suppressed, long quiet, sequential captures; then E second destination
    {
      const l = leg("B-suppressed-sequential-captures");
      await gotoLang(l, "en", "B");
      const { combo } = await searchSetup(l, "en", { suppress: true });
      const c1 = await captureWait(l, "enter-capture-6s", () => combo.press("Enter"), 6000);
      const c2 = await captureWait(l, "second-capture-10s", async () => {}, 10000);
      const c3 = await captureWait(l, "third-capture-6s", async () => {}, 6000);
      const after = await regionsAfter(l);
      l.assert("headed-to-dom-text", after.headedText === EXPECT.en.headed, after.headedText);
      const all = [...c1.newPhrases, ...c2.newPhrases, ...c3.newPhrases];
      l.spoken.headedAtEnter = all.find((p) => EXPECT.en.headedPhrase.test(p)) ?? null;
      l.spoken.inCapture = [c1, c2, c3].map((c) => c.newPhrases.some((p) => EXPECT.en.headedPhrase.test(p)));
      l.log("spoken-verdict", l.spoken);

      const e = leg("E-second-destination-titan");
      const combo2 = page.locator("#place-search");
      await combo2.focus(); await combo2.fill("titan");
      await expect.poll(() => page.getByRole("option").count(), { timeout: 15000 }).toBeGreaterThan(0);
      e.log("search-typed", { optionTexts: await page.getByRole("option").allTextContents() });
      await page.waitForTimeout(8000);
      const r = await captureWait(e, "enter-capture-15s", () => combo2.press("Enter"), 15000);
      const afterE = await regionsAfter(e);
      e.assert("headed-to-dom-changed", /Headed to Titan/.test(afterE.headedText ?? ""), afterE.headedText);
      e.spoken.headedAtEnter = r.newPhrases.find((p) => /Headed to Titan/.test(p)) ?? null;
      e.log("spoken-verdict", e.spoken);
    }

    // --- C: click option path
    {
      const l = leg("C-click-option");
      await gotoLang(l, "en", "C");
      const { opts } = await searchSetup(l, "en", {});
      const target = opts.filter({ hasText: "Pollak Library" }).first();
      const { newPhrases } = await captureWait(l, "click-capture-15s", () => target.click(), 15000);
      const after = await regionsAfter(l);
      l.assert("headed-to-dom-text", after.headedText === EXPECT.en.headed, after.headedText);
      l.spoken.headedAtTrigger = newPhrases.find((p) => EXPECT.en.headedPhrase.test(p)) ?? null;
      l.log("spoken-verdict", l.spoken);
    }

    // --- D: navigation-after (reachability only, never at-Enter proof)
    {
      const l = leg("D-navigation-after");
      await gotoLang(l, "en", "D");
      const { combo } = await searchSetup(l, "en", { quietMs: 4000 });
      await captureWait(l, "enter-capture-6s", () => combo.press("Enter"), 6000);
      const navPhrases = [];
      for (let i = 0; i < 8; i++) {
        const off = (await phrases()).length;
        const r = await screenReader.next().then(() => "ok").catch((err) => String(err).slice(0, 200));
        await page.waitForTimeout(1200);
        const np = await since(off);
        navPhrases.push(...np);
        l.log(`next-${i}`, { result: r, newPhrases: np, last: await screenReader.lastSpokenPhrase().catch(() => null) });
        if (np.some((p) => EXPECT.en.headedPhrase.test(p))) break;
      }
      l.spoken.headedByNavigation = navPhrases.find((p) => EXPECT.en.headedPhrase.test(p)) ?? null;
      l.spoken.note = "navigation reachability only; does not prove at-Enter announcement";
      l.log("spoken-verdict", l.spoken);
    }

    // --- ES / AR spoken spot (soft spoken, hard DOM)
    for (const lang of ["es", "ar"]) {
      const l = leg(`${lang.toUpperCase()}-headed-spot`);
      const meta = await gotoLang(l, lang, lang);
      l.assert("html-lang", meta.htmlLang?.startsWith(lang), meta.htmlLang);
      if (lang === "ar") l.assert("html-dir-rtl", meta.dir === "rtl", meta.dir);
      const { combo } = await searchSetup(l, lang, {});
      const { newPhrases } = await captureWait(l, "enter-capture-15s", () => combo.press("Enter"), 15000);
      const after = await regionsAfter(l);
      l.assert("headed-to-dom-text", after.headedText === EXPECT[lang].headed, after.headedText);
      l.spoken.headedAtEnter = newPhrases.find((p) => EXPECT[lang].headedPhrase.test(p)) ?? null;
      l.spoken.bestBet = newPhrases.find((p) => /Mejor opción|أفضل خيار/.test(p)) ?? null;
      l.log("spoken-verdict-soft-voice-dependent", l.spoken);
    }

    // --- Sign-in error spoken legs
    {
      const l = leg("signin-errors");
      await gotoLang(l, "en", "signin");
      await page.getByRole("button", { name: /^sign in$/i }).first().click();
      await page.locator("#auth-email").waitFor({ state: "visible", timeout: 15000 });
      await page.waitForTimeout(3000);
      const demoNote = await page.evaluate(() => document.body.innerText.includes("Demo mode"));
      l.log("signin-open", { demoNote, title: await page.title() });
      l.assert("no-bot-check-visible", !(await page.evaluate(() => /turnstile|captcha|verify you are human/i.test(document.body.innerHTML))), "body scan");
      await page.locator("#auth-email").fill("not-an-email");
      await page.locator("#auth-password").fill("whatever12345");
      await page.waitForTimeout(4000);
      const submit = page.getByRole("button", { name: /^sign in$/i }).last();
      const r1 = await captureWait(l, "invalid-email-submit-capture-10s", () => submit.click(), 10000);
      const s1 = await page.evaluate(() => ({
        focusId: document.activeElement?.id ?? null,
        ariaInvalid: document.getElementById("auth-email")?.getAttribute("aria-invalid"),
        describedby: document.getElementById("auth-email")?.getAttribute("aria-describedby"),
        errorText: document.getElementById("auth-email-error")?.textContent?.trim() ?? null,
      }));
      l.log("invalid-email-state", s1);
      l.assert("invalid-email-dom", s1.focusId === "auth-email" && s1.ariaInvalid === "true" && s1.errorText === "Enter a valid email address.", JSON.stringify(s1));
      l.spoken.invalidEmailError = r1.newPhrases.find((p) => /valid email/i.test(p)) ?? null;

      await page.locator("#auth-email").fill("d205-probe@example.com");
      await page.locator("#auth-password").fill("short");
      await page.waitForTimeout(4000);
      const r2 = await captureWait(l, "short-password-submit-capture-10s", () => submit.click(), 10000);
      const s2 = await page.evaluate(() => ({
        focusId: document.activeElement?.id ?? null,
        pwError: document.getElementById("auth-password-error")?.textContent?.trim() ?? null,
        emailError: document.getElementById("auth-email-error")?.textContent?.trim() ?? null,
        signedIn: document.body.innerText.includes("Signed in"),
      }));
      l.log("short-password-state", s2);
      l.spoken.shortPasswordError = r2.newPhrases.find((p) => /password/i.test(p)) ?? null;
      l.spoken.note = "demo mode: any email + 12+ char password signs in; wrong-password error does not exist in demo, short-password is the password error leg";
      l.log("spoken-verdict", l.spoken);
    }

    // --- Check-in spoken legs: unauth interstitial, then demo auth + save alert
    {
      const l = leg("checkin");
      await gotoLang(l, "en", "checkin");
      const card = page.getByRole("button", { name: /Nutwood Structure\. Spaces/i }).first();
      await card.scrollIntoViewIfNeeded(); await card.click();
      await page.waitForTimeout(2500);
      const save1 = page.getByRole("button", { name: /^save my spot$/i }).first();
      const r1 = await captureWait(l, "unauth-save-click-capture-10s", () => save1.click(), 10000);
      const s1 = await page.evaluate(() => ({
        title: document.title,
        interstitial: document.body.innerText.includes("sign in to continue"),
        activeTag: document.activeElement?.tagName, activeText: (document.activeElement?.textContent || "").trim().slice(0, 80),
      }));
      l.log("unauth-state", s1);
      l.assert("unauth-interstitial-dom", s1.interstitial, JSON.stringify(s1));
      l.spoken.unauthInterstitial = r1.newPhrases.find((p) => /checking in|sign in to continue/i.test(p)) ?? null;

      // demo sign-in from interstitial (throwaway, public demo mode)
      await page.locator("#auth-email").fill("d205-probe@example.com");
      await page.locator("#auth-password").fill("probe-pass-12345");
      await page.getByRole("button", { name: /^sign in$/i }).last().click();
      await page.waitForTimeout(3500);
      l.log("after-demo-signin", { title: await page.title(), signedIn: await page.evaluate(() => document.body.innerText.includes("(demo)")) });

      // far geolocation if grantable (300 m alert); else no-geo alert
      let geo = "none";
      try {
        await page.context().grantPermissions(["geolocation"], { origin: URL });
        await page.context().setGeolocation({ latitude: 34.0522, longitude: -118.2437 });
        geo = "far-los-angeles";
      } catch (e) { l.log("geo-grant-error", { error: String(e).slice(0, 200) }); }
      l.log("geolocation-mode", { geo });

      await gotoLang(l, "en", "checkin2");
      const card2 = page.getByRole("button", { name: /Nutwood Structure\. Spaces/i }).first();
      await card2.scrollIntoViewIfNeeded(); await card2.click();
      await page.waitForTimeout(2500);
      await page.getByRole("button", { name: /^save my spot$/i }).first().click();
      await page.waitForTimeout(3000);
      const dlg = await page.evaluate(() => ({
        title: document.title,
        activeText: (document.activeElement?.textContent || "").trim().replace(/\s+/g, " ").slice(0, 120),
        hasSaveAt: [...document.querySelectorAll("button")].some((b) => /save my spot at/i.test(b.textContent || "")),
      }));
      l.log("checkin-dialog", dlg);
      l.assert("checkin-dialog-dom", dlg.hasSaveAt, JSON.stringify(dlg));
      await page.waitForTimeout(4000);
      const saveAt = page.getByRole("button", { name: /save my spot at/i }).first();
      const r2 = await captureWait(l, "save-at-capture-12s", () => saveAt.click(), 12000);
      const s2 = await page.evaluate(() => {
        const alert = document.querySelector('[role="alert"]');
        return {
          alertText: alert?.textContent?.trim() ?? null,
          focusIsAlert: document.activeElement === alert,
          activeText: (document.activeElement?.textContent || "").trim().slice(0, 120),
          saved: /spot is saved|saved.*time left/i.test(document.body.innerText),
        };
      });
      l.log("save-outcome-state", s2);
      l.assert("save-outcome-dom", !!(s2.alertText || s2.saved), JSON.stringify(s2));
      l.spoken.saveOutcome = r2.newPhrases.find((p) => /300 m|share your location|spot is saved/i.test(p)) ?? null;
      l.log("spoken-verdict", l.spoken);
    }

    ev.allPhrases = await phrases();
  } finally {
    ev.finishedAt = new Date().toISOString();
    fs.mkdirSync("test-results", { recursive: true });
    fs.writeFileSync("test-results/sr-evidence-d205.json", JSON.stringify(ev, null, 2));
    console.log("D205-SUMMARY " + JSON.stringify(ev.legs.map((l) => ({ leg: l.leg, spoken: l.spoken, domFails: l.assertions.filter((a) => !a.pass).map((a) => a.name) }))));
  }
  const domFails = ev.legs.flatMap((l) => l.assertions.filter((a) => !a.pass).map((a) => `${l.leg}:${a.name}=${a.detail}`));
  expect(domFails, `DOM failures: ${JSON.stringify(domFails)}`).toEqual([]);
  const atEnter = ev.legs.filter((l) => ["A-control-long-quiet", "B-suppressed-sequential-captures", "C-click-option", "E-second-destination-titan"].includes(l.leg));
  const settled = atEnter.some((l) => l.spoken.headedAtEnter || l.spoken.headedAtTrigger);
  expect(settled, "EN headed-to spoken at Enter/click in at least one D205 leg (A/B/C/E)").toBe(true);
});

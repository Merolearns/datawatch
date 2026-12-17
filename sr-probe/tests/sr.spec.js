// D300 row-52 SR automation attempt (Guidepup real NVDA/VoiceOver,
// GitHub Actions temp branch a161-sr-probe, $0, probe-only, public
// preview URL only, throwaway demo sign-in).
// New vs D161/D185/D205: (1) current live bundle after D281
// label-in-name fix — language-toggle accessible names + spoken;
// (2) VoiceOver headed-to settle NEW variations: clearSpokenPhraseLog
// immediately before Enter (clean single-phrase association),
// itemTextLog dump after Enter, real keystrokes via
// pressSequentially (D205 used fill), interact() leg (EN titan);
// (3) full EN/ES/AR home + sign-in-error + check-in (unauth
// interstitial + demo save alert) spoken capture, verbatim.
// DOM hard-asserted; spoken recorded verbatim per leg; final expect:
// EN headed-to spoken at Enter in >=1 leg (red job + complete
// evidence = honest unsettled, NVDA is control).
import { screenReaderTest as test } from "@guidepup/playwright";
import { expect } from "@playwright/test";
import fs from "node:fs";
import os from "node:os";
import { EXPECT } from "./assertions.mjs";

const URL = "https://smartpark-preview.pages.dev/";
const SIGNIN_RE = /sign in|iniciar sesión|تسجيل الدخول/i;
const SAVE_RE = /save|guardar|حفظ/i;

test("D300 SR EN/ES/AR home/signin/checkin + VO headed-to settle v3", async ({ page, screenReader }) => {
  test.setTimeout(10 * 60 * 1000);
  const ev = { track: "D300", platform: process.platform, osRelease: os.release(), node: process.version, url: URL, startedAt: new Date().toISOString(), legs: [] };
  const phrases = async () => (await screenReader.spokenPhraseLog()).map(String);
  function leg(name) {
    const l = { leg: name, steps: [], assertions: [], spoken: {} };
    l.log = (step, data) => { l.steps.push({ step, ...data }); console.log(`D300 ${name} ${step} ${JSON.stringify(data)}`); };
    l.assert = (n, pass, detail) => { l.assertions.push({ name: n, pass: !!pass, detail: String(detail ?? "") }); l.log(`assert:${n}`, { pass: !!pass, detail: String(detail ?? "") }); return !!pass; };
    ev.legs.push(l); return l;
  }
  async function gotoLang(l, lang, tag) {
    await page.goto(`${URL}?d300=${tag}-${Date.now()}`, { waitUntil: "load", timeout: 60000 });
    await page.evaluate((v) => { try { localStorage.setItem("smartpark-lang", v); } catch {} }, lang);
    await page.reload({ waitUntil: "load", timeout: 60000 });
    await page.locator("#place-search").waitFor({ state: "visible", timeout: 30000 });
    await page.waitForTimeout(3000);
    const meta = await page.evaluate(() => ({
      htmlLang: document.documentElement.lang, dir: document.documentElement.dir,
      scripts: [...document.querySelectorAll("script[src]")].map((s) => s.src.split("/").pop()),
      toggles: [...document.querySelectorAll("button")].filter((b) => ["EN","ES","AR"].includes(b.textContent.trim()))
        .map((b) => ({ visible: b.textContent.trim(), name: b.getAttribute("aria-label") || b.textContent.trim(), pressed: b.getAttribute("aria-pressed") })),
    }));
    l.log("landing", meta); l.meta = meta; return meta;
  }
  async function captureWait(l, label, action, waitMs) {
    const off = (await phrases()).length;
    const cap = await screenReader.capture(async () => { await action(); await page.waitForTimeout(waitMs); })
      .catch((e) => ({ error: String(e).slice(0, 300) }));
    const newPhrases = (await phrases()).slice(off);
    l.log(label, { capture: cap, newPhrases });
    return newPhrases;
  }
  const regions = () => page.evaluate(() => {
    const el = document.querySelector('.picker-selected [role="status"]');
    const bb = document.querySelector('[data-lot-announcer="true"]');
    return { headedText: el?.textContent ?? null, headedLive: el?.getAttribute("aria-live") ?? null, bestBetText: bb?.textContent ?? null, focusId: document.activeElement?.id ?? null };
  });

  try {
    await screenReader.navigateToWebContent().catch((e) => console.log("navigateToWebContent err", String(e).slice(0, 200)));

    for (const lang of ["en", "es", "ar"]) {
      // --- HOME: toggle names (D281) + SR next() traversal spoken
      {
        const l = leg(`${lang}-home`);
        try {
          const meta = await gotoLang(l, lang, `${lang}-home`);
          l.assert("html-lang", meta.htmlLang?.startsWith(lang), meta.htmlLang);
          if (lang === "ar") l.assert("html-dir-rtl", meta.dir === "rtl", meta.dir);
          l.assert("toggles-label-in-name", meta.toggles.length === 3 && meta.toggles.every((t) => t.name.includes(t.visible)), JSON.stringify(meta.toggles));
          const nav = [];
          for (let i = 0; i < 6; i++) {
            const off = (await phrases()).length;
            const r = await screenReader.next().then(() => "ok").catch((e) => String(e).slice(0, 160));
            await page.waitForTimeout(1000);
            const np = (await phrases()).slice(off); nav.push(...np);
            l.log(`next-${i}`, { result: r, newPhrases: np, itemText: await screenReader.itemText().catch(() => null) });
          }
          l.spoken.homeNav = nav;
        } catch (e) { l.log("leg-error", { error: String(e).slice(0, 400) }); l.assert("leg-completed", false, String(e).slice(0, 200)); }
      }

      // --- HEADED-TO: real keystrokes, clear log, Enter capture, itemTextLog, nav-after
      {
        const l = leg(`${lang}-headed-to`);
        try {
          await gotoLang(l, lang, `${lang}-headed`);
          const combo = page.locator("#place-search");
          await combo.focus();
          await combo.pressSequentially("lib", { delay: 120 });
          await expect.poll(() => page.getByRole("option").count(), { timeout: 15000 }).toBeGreaterThan(0);
          const optionTexts = await page.getByRole("option").allTextContents();
          l.log("typed-real-keystrokes", { optionTexts });
          l.assert("option-spaced-dom", optionTexts.includes(EXPECT[lang].optionText), optionTexts.join(" | "));
          await page.waitForTimeout(7000);
          l.log("regions-before", await regions());
          await screenReader.clearSpokenPhraseLog().catch((e) => l.log("clear-log-err", { error: String(e).slice(0, 160) }));
          await screenReader.clearItemTextLog?.().catch(() => {});
          const np = await captureWait(l, "enter-capture-12s-cleared-log", () => combo.press("Enter"), 12000);
          const after = await regions(); l.log("regions-after", after);
          l.assert("headed-to-dom-text", after.headedText === EXPECT[lang].headed, after.headedText);
          l.spoken.headedAtEnter = np.find((p) => EXPECT[lang].headedPhrase.test(p)) ?? null;
          l.spoken.bestBet = np.find((p) => /Best bet:|Mejor opción|أفضل خيار/.test(p)) ?? null;
          l.spoken.itemTextLog = await screenReader.itemTextLog?.().then((x) => x.map(String)).catch((e) => String(e).slice(0, 200));
          l.log("item-text-log", { itemTextLog: l.spoken.itemTextLog, lastSpoken: await screenReader.lastSpokenPhrase().catch(() => null) });
          const nav = [];
          for (let i = 0; i < 5; i++) {
            const off = (await phrases()).length;
            await screenReader.next().catch(() => {});
            await page.waitForTimeout(1000);
            const n2 = (await phrases()).slice(off); nav.push(...n2);
            l.log(`nav-next-${i}`, { newPhrases: n2 });
            if (n2.some((p) => EXPECT[lang].headedPhrase.test(p))) break;
          }
          l.spoken.headedByNavigation = nav.find((p) => EXPECT[lang].headedPhrase.test(p)) ?? null;
          l.log("spoken-verdict", l.spoken);
        } catch (e) { l.log("leg-error", { error: String(e).slice(0, 400) }); l.assert("leg-completed", false, String(e).slice(0, 200)); }
      }

      // --- EN extra: interact() second destination
      if (lang === "en") {
        const l = leg("en-headed-interact-titan");
        try {
          const combo = page.locator("#place-search");
          await combo.focus(); await combo.fill("titan");
          await expect.poll(() => page.getByRole("option").count(), { timeout: 15000 }).toBeGreaterThan(0);
          await page.waitForTimeout(6000);
          const interactRes = await Promise.race([
            screenReader.interact().then(() => "ok").catch((e) => String(e).slice(0, 200)),
            page.waitForTimeout(10000).then(() => "timeout-10s"),
          ]);
          l.log("interact", { result: interactRes, lastSpoken: await screenReader.lastSpokenPhrase().catch(() => null) });
          await screenReader.clearSpokenPhraseLog().catch(() => {});
          const np = await captureWait(l, "enter-after-interact-12s", () => combo.press("Enter"), 12000);
          const after = await regions(); l.log("regions-after", after);
          l.assert("headed-titan-dom", /Headed to Titan/.test(after.headedText ?? ""), after.headedText);
          l.spoken.headedAtEnter = np.find((p) => /Headed to Titan/.test(p)) ?? null;
          await Promise.race([screenReader.stopInteracting().catch(() => {}), page.waitForTimeout(5000)]);
          l.log("spoken-verdict", l.spoken);
        } catch (e) { l.log("leg-error", { error: String(e).slice(0, 400) }); l.assert("leg-completed", false, String(e).slice(0, 200)); }
      }

      // --- SIGN-IN error spoken
      {
        const l = leg(`${lang}-signin-error`);
        try {
          await gotoLang(l, lang, `${lang}-signin`);
          await page.getByRole("button", { name: SIGNIN_RE }).first().click();
          await page.locator("#auth-email").waitFor({ state: "visible", timeout: 15000 });
          await page.waitForTimeout(2500);
          l.assert("no-bot-check-visible", !(await page.evaluate(() => /turnstile|captcha|verify you are human/i.test(document.body.innerHTML))), "body scan");
          await page.locator("#auth-email").fill("not-an-email");
          await page.locator("#auth-password").fill("whatever12345");
          await page.waitForTimeout(3000);
          await screenReader.clearSpokenPhraseLog().catch(() => {});
          const np = await captureWait(l, "invalid-email-submit-10s", () => page.getByRole("button", { name: SIGNIN_RE }).last().click(), 10000);
          const s = await page.evaluate(() => ({
            focusId: document.activeElement?.id ?? null,
            ariaInvalid: document.getElementById("auth-email")?.getAttribute("aria-invalid"),
            errorText: document.getElementById("auth-email-error")?.textContent?.trim() ?? null,
          }));
          l.log("invalid-email-state", s);
          l.assert("invalid-email-dom", s.focusId === "auth-email" && s.ariaInvalid === "true" && !!s.errorText, JSON.stringify(s));
          l.spoken.invalidEmailError = np.find((p) => s.errorText && p.includes(s.errorText.replace(/\.$/, ""))) ?? np.find((p) => /valid email|correo|بريد/i.test(p)) ?? null;
          l.log("spoken-verdict", l.spoken);
        } catch (e) { l.log("leg-error", { error: String(e).slice(0, 400) }); l.assert("leg-completed", false, String(e).slice(0, 200)); }
      }

      // --- CHECK-IN: unauth interstitial, then demo auth + far-geo save alert
      {
        const l = leg(`${lang}-checkin`);
        try {
          await gotoLang(l, lang, `${lang}-checkin`);
          const card = page.getByRole("button", { name: /Nutwood Structure/ }).first();
          await card.scrollIntoViewIfNeeded(); await card.click();
          await page.waitForTimeout(2500);
          const btnNames = await page.evaluate(() => [...document.querySelectorAll("button")].map((b) => (b.getAttribute("aria-label") || b.textContent || "").trim()).filter(Boolean));
          l.log("lot-dialog-buttons", { btnNames });
          await screenReader.clearSpokenPhraseLog().catch(() => {});
          const np1 = await captureWait(l, "unauth-save-click-10s", () => page.getByRole("button", { name: SAVE_RE }).first().click(), 10000);
          const s1 = await page.evaluate(() => ({
            hasEmailField: !!document.getElementById("auth-email"),
            activeTag: document.activeElement?.tagName,
            activeText: (document.activeElement?.textContent || "").trim().replace(/\s+/g, " ").slice(0, 160),
            bodyHasNutwood: document.body.innerText.includes("Nutwood"),
          }));
          l.log("unauth-state", s1);
          l.assert("unauth-interstitial-dom", s1.hasEmailField && s1.bodyHasNutwood, JSON.stringify(s1));
          l.spoken.unauthInterstitial = np1.find((p) => /Nutwood/.test(p)) ?? null;

          await page.locator("#auth-email").fill("d300-probe@example.com");
          await page.locator("#auth-password").fill("probe-pass-12345");
          await page.getByRole("button", { name: SIGNIN_RE }).last().click();
          await page.waitForTimeout(3000);
          try {
            await page.context().grantPermissions(["geolocation"], { origin: URL });
            await page.context().setGeolocation({ latitude: 34.0522, longitude: -118.2437 });
          } catch (e) { l.log("geo-grant-error", { error: String(e).slice(0, 200) }); }
          await gotoLang(l, lang, `${lang}-checkin2`);
          const card2 = page.getByRole("button", { name: /Nutwood Structure/ }).first();
          await card2.scrollIntoViewIfNeeded(); await card2.click();
          await page.waitForTimeout(2500);
          await page.getByRole("button", { name: SAVE_RE }).first().click();
          await page.waitForTimeout(3000);
          const dlgBtns = await page.evaluate(() => [...document.querySelectorAll("button")].map((b) => (b.getAttribute("aria-label") || b.textContent || "").trim()).filter(Boolean));
          l.log("checkin-dialog-buttons", { dlgBtns });
          await page.waitForTimeout(3000);
          await screenReader.clearSpokenPhraseLog().catch(() => {});
          // confirm button = last save-matching button (Save my spot at <lot>)
          const saveBtns = page.getByRole("button", { name: SAVE_RE });
          const np2 = await captureWait(l, "save-confirm-12s", () => saveBtns.last().click(), 12000);
          const s2 = await page.evaluate(() => {
            const alert = document.querySelector('[role="alert"]');
            return { alertText: alert?.textContent?.trim() ?? null, focusIsAlert: document.activeElement === alert,
              activeText: (document.activeElement?.textContent || "").trim().replace(/\s+/g, " ").slice(0, 160) };
          });
          l.log("save-outcome-state", s2);
          l.assert("save-outcome-dom", !!s2.alertText, JSON.stringify(s2));
          l.spoken.saveAlert = np2.find((p) => /300|location|ubicación|موقع/i.test(p)) ?? null;
          l.log("spoken-verdict", l.spoken);
        } catch (e) { l.log("leg-error", { error: String(e).slice(0, 400) }); l.assert("leg-completed", false, String(e).slice(0, 200)); }
      }
    }
    ev.allPhrases = await phrases();
  } finally {
    ev.finishedAt = new Date().toISOString();
    fs.mkdirSync("test-results", { recursive: true });
    fs.writeFileSync("test-results/sr-evidence-d300.json", JSON.stringify(ev, null, 2));
    console.log("D300-SUMMARY " + JSON.stringify(ev.legs.map((l) => ({ leg: l.leg, spoken: l.spoken, domFails: l.assertions.filter((a) => !a.pass).map((a) => a.name) }))));
  }
  const domFails = ev.legs.flatMap((l) => l.assertions.filter((a) => !a.pass).map((a) => `${l.leg}:${a.name}=${a.detail}`));
  expect(domFails, `DOM failures: ${JSON.stringify(domFails)}`).toEqual([]);
  const enHeaded = ev.legs.filter((l) => ["en-headed-to", "en-headed-interact-titan"].includes(l.leg));
  expect(enHeaded.some((l) => l.spoken.headedAtEnter), "EN headed-to spoken at Enter in >=1 D300 leg").toBe(true);
});

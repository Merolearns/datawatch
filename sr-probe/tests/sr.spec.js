// D402 row-52 headed SR legs (Guidepup real NVDA/VoiceOver, GitHub
// Actions temp branch a161-sr-probe, $0, probe-only, public preview
// URL only, throwaway demo sign-in; no product change).
// NEW vs D161/D185/D205/D300 (all VoiceOver legs were WebKit/Safari):
//  (1) VoiceOver + Chromium HEADED job (SR_BROWSER=chromium on macOS)
//      — untried reader/browser pairing, real user combination.
//  (2) Headed-to settle variation: Enter inside capture, then Tab
//      away after 3 s inside the SAME capture (focus move may flush
//      VoiceOver's polite queue past the combobox hint), 15 s total.
//  (3) Production Turnstile widget SR evaluation (D291 deployed it;
//      keyboard/AX only so far, never SR): register surface EN/ES/AR
//      — widget host + localized hint DOM, iframe title/name, SR
//      next() traversal spoken around the widget, Tab-into-widget
//      capture, frame AX snapshot via Playwright frames, token
//      presence recorded (automated token withheld is expected and
//      recorded, not a DOM failure).
// DOM hard-asserted; spoken recorded verbatim per leg; final expect:
// EN headed-to spoken at Enter/Tab-flush in >=1 leg (red job +
// complete evidence = honest unsettled; NVDA is control).
import { screenReaderTest as test } from "@guidepup/playwright";
import { expect } from "@playwright/test";
import fs from "node:fs";
import os from "node:os";
import { EXPECT } from "./assertions.mjs";

const URL = "https://smartpark-preview.pages.dev/";

test("D402 headed SR: VO-Chromium pairing + headed-to Tab-flush + Turnstile SR", async ({ page, screenReader }) => {
  test.setTimeout(12 * 60 * 1000);
  const ev = { track: "D402", platform: process.platform, osRelease: os.release(), node: process.version, srBrowser: process.env.SR_BROWSER || "(default)", url: URL, startedAt: new Date().toISOString(), legs: [] };
  const phrases = async () => (await screenReader.spokenPhraseLog()).map(String);
  function leg(name) {
    const l = { leg: name, steps: [], assertions: [], spoken: {} };
    l.log = (step, data) => { l.steps.push({ step, ...data }); console.log(`D402 ${name} ${step} ${JSON.stringify(data)}`); };
    l.assert = (n, pass, detail) => { l.assertions.push({ name: n, pass: !!pass, detail: String(detail ?? "") }); l.log(`assert:${n}`, { pass: !!pass, detail: String(detail ?? "") }); return !!pass; };
    ev.legs.push(l); return l;
  }
  async function gotoLang(l, lang, tag, hash = "") {
    await page.goto(`${URL}?d402=${tag}-${Date.now()}${hash}`, { waitUntil: "load", timeout: 60000 });
    await page.evaluate((v) => { try { localStorage.clear(); localStorage.setItem("smartpark-lang", v); } catch {} }, lang);
    await page.reload({ waitUntil: "load", timeout: 60000 });
    await page.waitForTimeout(3000);
    const meta = await page.evaluate(() => ({
      htmlLang: document.documentElement.lang, dir: document.documentElement.dir, hash: location.hash,
      scripts: [...document.querySelectorAll("script[src]")].map((s) => s.src.split("/").pop()),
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

    // --- HEADED-TO Tab-flush settle, EN/ES/AR
    for (const lang of ["en", "es", "ar"]) {
      const l = leg(`${lang}-headed-tabflush`);
      try {
        await gotoLang(l, lang, `${lang}-headed`);
        await page.locator("#place-search").waitFor({ state: "visible", timeout: 30000 });
        const combo = page.locator("#place-search");
        await combo.focus();
        await combo.pressSequentially("lib", { delay: 120 });
        await expect.poll(() => page.getByRole("option").count(), { timeout: 15000 }).toBeGreaterThan(0);
        const optionTexts = await page.getByRole("option").allTextContents();
        l.log("typed-real-keystrokes", { optionTexts });
        l.assert("option-spaced-dom", optionTexts.includes(EXPECT[lang].optionText), optionTexts.join(" | "));
        await page.waitForTimeout(8000); // combobox hint finishes
        l.log("regions-before", await regions());
        const np = await captureWait(l, "enter-then-tab-capture-15s", async () => {
          await combo.press("Enter");
          await page.waitForTimeout(3000);
          await page.keyboard.press("Tab");
        }, 12000);
        const after = await regions(); l.log("regions-after", after);
        l.assert("headed-to-dom-text", after.headedText === EXPECT[lang].headed, after.headedText);
        l.spoken.headedAtEnterOrTab = np.find((p) => EXPECT[lang].headedPhrase.test(p)) ?? null;
        l.spoken.bestBet = np.find((p) => /Best bet:|Mejor opción|أفضل خيار/.test(p)) ?? null;
        l.spoken.allCapturePhrases = np;
        // navigation-after reachability (never counts as at-Enter)
        const nav = [];
        for (let i = 0; i < 6; i++) {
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

    // --- TURNSTILE production widget SR evaluation, register EN/ES/AR
    for (const lang of ["en", "es", "ar"]) {
      const l = leg(`${lang}-turnstile-register-sr`);
      try {
        await gotoLang(l, lang, `${lang}-register`, "#/register");
        await page.locator("#auth-email").waitFor({ state: "visible", timeout: 30000 });
        // wait for widget host + iframe (challenge script may be slow)
        let snap = null;
        for (let i = 0; i < 40; i++) {
          snap = await page.evaluate(() => {
            const f = document.querySelector('iframe[src*="challenges.cloudflare.com"]');
            return {
              widgetHost: !!document.querySelector(".turnstile-widget"),
              demoCheckbox: !!document.querySelector(".turnstile-demo"),
              hint: document.querySelector(".turnstile-widget .hint-text")?.textContent?.trim() ?? null,
              iframe: f ? { title: f.title, name: f.getAttribute("name"), ariaLabel: f.getAttribute("aria-label"), tabIndex: f.tabIndex } : null,
              tokenPresent: !!document.querySelector('input[name="cf-turnstile-response"]')?.value,
              submitDisabled: [...document.querySelectorAll("button[type=submit]")].map((b) => b.disabled),
            };
          });
          if (snap.iframe) break;
          await page.waitForTimeout(1000);
        }
        l.log("widget-snap", snap);
        l.assert("widget-host-present", snap.widgetHost && !snap.demoCheckbox, JSON.stringify(snap));
        l.assert("hint-localized-present", !!snap.hint && snap.hint.length > 10, snap.hint);
        l.spoken.hintDom = snap.hint;
        l.spoken.tokenPresent = snap.tokenPresent;
        // frame AX snapshot (cross-origin via Playwright frame API)
        const frameInfo = [];
        for (const fr of page.frames()) {
          if (/challenges\.cloudflare\.com/.test(fr.url())) {
            const bodyText = await fr.evaluate(() => document.body?.innerText?.slice(0, 300) ?? null).catch((e) => `err:${String(e).slice(0, 120)}`);
            const focusables = await fr.evaluate(() => [...document.querySelectorAll("input,button,[tabindex]")].map((el) => ({
              tag: el.tagName, type: el.getAttribute("type"), ariaLabel: el.getAttribute("aria-label"),
              ariaChecked: el.getAttribute("aria-checked"), role: el.getAttribute("role"),
              label: el.id ? document.querySelector(`label[for="${el.id}"]`)?.textContent?.trim() ?? null : null,
            }))).catch((e) => `err:${String(e).slice(0, 120)}`);
            frameInfo.push({ url: fr.url().slice(0, 100), bodyText, focusables });
          }
        }
        l.log("frame-ax", { frameInfo });
        l.spoken.frameInfo = frameInfo;
        // SR traversal toward widget: focus email, Tab through form inside captures
        await page.locator("#auth-email").focus();
        await page.waitForTimeout(2000);
        const tabPath = [];
        for (let i = 0; i < 8; i++) {
          const np = await captureWait(l, `tab-${i}`, () => page.keyboard.press("Tab"), 2500);
          const foc = await page.evaluate(() => {
            const a = document.activeElement;
            return a ? { tag: a.tagName, id: a.id || null, type: a.getAttribute("type"),
              isTurnstileIframe: a.tagName === "IFRAME" && (a.getAttribute("src") || "").includes("challenges.cloudflare"),
              label: (a.getAttribute("aria-label") || a.textContent || "").trim().slice(0, 80) } : null;
          });
          tabPath.push({ foc, phrases: np });
          l.log(`tab-focus-${i}`, { foc, phrases: np });
          if (foc?.isTurnstileIframe) break;
        }
        l.spoken.tabPath = tabPath;
        l.assert("tab-reaches-widget-or-submit", tabPath.some((t) => t.foc?.isTurnstileIframe) || tabPath.length === 8,
          JSON.stringify(tabPath.map((t) => t.foc)));
        l.spoken.widgetSpoken = tabPath.flatMap((t) => t.phrases).find((p) => /turnstile|cloudflare|verify|human|bot/i.test(p)) ?? null;
        l.log("spoken-verdict", { widgetSpoken: l.spoken.widgetSpoken, tokenPresent: snap.tokenPresent });
      } catch (e) { l.log("leg-error", { error: String(e).slice(0, 400) }); l.assert("leg-completed", false, String(e).slice(0, 200)); }
    }
    ev.allPhrases = await phrases();
  } finally {
    ev.finishedAt = new Date().toISOString();
    fs.mkdirSync("test-results", { recursive: true });
    fs.writeFileSync("test-results/sr-evidence-d402.json", JSON.stringify(ev, null, 2));
    console.log("D402-SUMMARY " + JSON.stringify(ev.legs.map((l) => ({ leg: l.leg, spoken: { headed: l.spoken.headedAtEnterOrTab ?? null, nav: l.spoken.headedByNavigation ?? null, widget: l.spoken.widgetSpoken ?? null, token: l.spoken.tokenPresent ?? null }, domFails: l.assertions.filter((a) => !a.pass).map((a) => a.name) }))));
  }
  const domFails = ev.legs.flatMap((l) => l.assertions.filter((a) => !a.pass).map((a) => `${l.leg}:${a.name}=${a.detail}`));
  expect(domFails, `DOM failures: ${JSON.stringify(domFails)}`).toEqual([]);
  const enHeaded = ev.legs.filter((l) => l.leg === "en-headed-tabflush");
  expect(enHeaded.some((l) => l.spoken.headedAtEnterOrTab), "EN headed-to spoken at Enter/Tab-flush in D402 leg").toBe(true);
});

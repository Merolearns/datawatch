// A188 Guidepup v3 rerun: proves the A162 fixes are SPOKEN by real
// NVDA (Windows/Chromium) and real VoiceOver (macOS/WebKit), which
// A162's headless MutationObserver capture could not prove.
// Changes vs A146 v2 spec:
//  - Search leg: type "lib", press Enter DIRECTLY (active index 0 =
//    Pollak Library). A146 pressed ArrowDown first and landed on
//    Titan Shops, so the Pollak announcement was never triggered.
//  - Live-region wait: poll the spoken-phrase log up to 20 s for the
//    "Headed to Pollak Library" utterance (A146 captured it in
//    neither SR; A162 made the region always-mounted so the text is
//    a mutation inside a pre-existing region).
//  - Hard assertions: option DOM text exactly "Pollak Library Study"
//    (no "LibraryStudy" run-together in DOM or spoken log) and the
//    headed-to phrase present in the spoken log (EN hard; ES/AR
//    spoken soft — a runner without an ES/AR voice is an environment
//    BLOCKED-voice leg, not an app fail; DOM assertions stay hard).
//  - ES/AR legs added via localStorage smartpark-lang (same route
//    A162 used live), abbreviated: search + announcement + dialog.
//  - Evidence per language leg + live bundle script names recorded.
import { screenReaderTest as test } from "@guidepup/playwright";
import { expect } from "@playwright/test";
import fs from "node:fs";
import os from "node:os";
import { EXPECT, checkOptions, checkSpoken } from "./assertions.mjs";

const URL = "https://smartpark-preview.pages.dev/";
const active = (page) =>
  page.evaluate(() => {
    const a = document.activeElement;
    return a
      ? {
          tag: a.tagName,
          id: a.id || null,
          label: a.getAttribute("aria-label") || a.textContent?.trim().slice(0, 120),
          role: a.getAttribute("role"),
        }
      : null;
  });

async function runLeg(page, screenReader, lang, { full }) {
  const ev = {
    track: "A188",
    lang,
    platform: process.platform,
    osRelease: os.release(),
    node: process.version,
    url: URL,
    startedAt: new Date().toISOString(),
    steps: [],
    assertions: [],
    phrases: [],
  };
  const log = (step, data) => {
    ev.steps.push({ step, ...data });
    console.log(`SR-EVIDENCE ${lang} ${step} ${JSON.stringify(data)}`);
  };
  const assert = (name, pass, detail) => {
    ev.assertions.push({ name, pass: !!pass, detail: String(detail ?? "") });
    log(`assert:${name}`, { pass: !!pass, detail: String(detail ?? "") });
    return !!pass;
  };
  const delta = async (fn) => {
    const before = (await screenReader.spokenPhraseLog()).length;
    const cap = await screenReader
      .capture(fn)
      .catch((e) => ({ error: String(e).slice(0, 300) }));
    await page.waitForTimeout(2000);
    const all = await screenReader.spokenPhraseLog();
    return { capture: cap, newPhrases: all.slice(before) };
  };
  // Poll the phrase log until `re` is spoken or the window closes.
  const waitForPhrase = async (re, timeoutMs = 20000) => {
    const t0 = Date.now();
    for (;;) {
      const phrases = await screenReader.spokenPhraseLog();
      const hit = phrases.find((p) => re.test(String(p)));
      if (hit) return { spoken: true, phrase: hit, waitedMs: Date.now() - t0 };
      if (Date.now() - t0 > timeoutMs)
        return { spoken: false, phrase: null, waitedMs: Date.now() - t0 };
      await page.waitForTimeout(500);
    }
  };

  try {
    await page.addInitScript((l) => {
      try {
        localStorage.setItem("smartpark-lang", l);
      } catch {}
    }, lang);
    await page.goto(`${URL}?a188=${lang}-${Date.now()}`, {
      waitUntil: "load",
      timeout: 60000,
    });
    const combo = page.locator("#place-search");
    await combo.waitFor({ state: "visible", timeout: 30000 });
    await page.waitForTimeout(3000); // lazy ES/AR table lands
    const meta = await page.evaluate(() => ({
      htmlLang: document.documentElement.lang,
      dir: document.documentElement.dir,
      scripts: [...document.querySelectorAll("script[src]")].map((s) =>
        s.src.split("/").pop(),
      ),
    }));
    log("landing", { title: await page.title(), ...meta });
    assert("html-lang", meta.htmlLang?.startsWith(lang), meta.htmlLang);
    if (lang === "ar") assert("html-dir-rtl", meta.dir === "rtl", meta.dir);

    if (full) {
      await screenReader.navigateToWebContent();
      const headings = [];
      for (let i = 0; i < 4; i++) {
        await screenReader.nextHeading();
        headings.push(await screenReader.lastSpokenPhrase());
      }
      log("headings", { headings });
    }

    // --- Search leg: the A162 proof. Enter directly, no ArrowDown.
    const comboLabel = await combo.evaluate((e) => e.getAttribute("aria-label") || document.querySelector(`label[for="${e.id}"]`)?.textContent?.trim() || e.closest("label")?.textContent?.trim() || "");
    assert("combobox-name", EXPECT[lang].comboName.test(comboLabel ?? ""), comboLabel);
    log("search-focus", await delta(() => combo.focus()));
    await combo.fill("lib");
    const opts = page.getByRole("option");
    await expect
      .poll(() => opts.count(), { timeout: 15000 })
      .toBeGreaterThan(0);
    await page.waitForTimeout(1500);
    const optionTexts = await opts.allTextContents();
    const optionArias = await opts.evaluateAll((els) =>
      els.map((e) => e.getAttribute("aria-label")),
    );
    log("search-typed", { optionTexts, optionArias });
    const optCheck = checkOptions(optionTexts, lang);
    assert("option-spaced-dom", optCheck.spaced, optCheck.detail);
    assert(
      "option-aria-spaced",
      optionArias.includes(EXPECT[lang].optionAria),
      optionArias.join(" | "),
    );
    const regionBefore = await page.evaluate(() => {
      const el = document.querySelector('.picker-selected [role="status"]');
      return el
        ? { text: el.textContent, live: el.getAttribute("aria-live"), atomic: el.getAttribute("aria-atomic") }
        : null;
    });
    log("live-region-before-enter", regionBefore ?? { missing: true });
    assert(
      "live-region-preexists-empty",
      regionBefore && regionBefore.text === "" && regionBefore.live === "polite",
      JSON.stringify(regionBefore),
    );

    log("search-enter", await delta(() => combo.press("Enter"))); // active index 0 = Pollak Library
    const heard = await waitForPhrase(EXPECT[lang].headedPhrase);
    log("headed-to-spoken-wait", heard);
    const regionAfter = await page.evaluate(() => {
      const el = document.querySelector('.picker-selected [role="status"]');
      return { text: el?.textContent ?? null, focusId: document.activeElement?.id };
    });
    log("live-region-after-enter", regionAfter);
    assert("headed-to-dom-text", regionAfter.text === EXPECT[lang].headed, regionAfter.text);
    assert("focus-stays-combobox", regionAfter.focusId === "place-search", regionAfter.focusId);
    if (lang === "en") {
      assert("headed-to-SPOKEN", heard.spoken, heard.phrase ?? "not in phrase log within 20s");
    } else {
      // Soft: missing ES/AR voice on the runner = BLOCKED-voice
      // environment leg (A130 rule), recorded, not an app fail.
      const pass = assert("headed-to-SPOKEN-soft", heard.spoken, heard.phrase ?? "not spoken — check runner ES/AR voice");
      expect.soft(pass, `${lang} headed-to spoken (soft: voice-dependent)`).toBe(true);
    }

    // --- Lot dialog leg (EN full; ES/AR dialog is manual-session leg).
    if (full) try {
      const card = page.getByRole("button", { name: /spaces free/i }).first();
      await card.scrollIntoViewIfNeeded();
      const d = await delta(() => card.click());
      const close = page.getByRole("button", { name: EXPECT[lang].closeName }).first();
      log("lot-dialog", {
        dialogOpen: await close.isVisible().catch(() => false),
        active: await active(page),
        ...d,
      });
      log("lot-escape", {
        ...(await delta(() => page.keyboard.press("Escape"))),
        dialogStillOpen: await close.isVisible().catch(() => false),
        active: await active(page),
      });
    } catch (e) {
      log("lot-error", { error: String(e).slice(0, 500) });
    }

    if (full) {
      try {
        const more = page.getByRole("button", { name: /^more/i }).first();
        const d = await delta(() => more.click());
        log("more-menu", { expanded: await more.getAttribute("aria-expanded"), active: await active(page), ...d });
        log("more-escape", {
          ...(await delta(() => page.keyboard.press("Escape"))),
          expanded: await more.getAttribute("aria-expanded"),
          active: await active(page),
        });
      } catch (e) {
        log("more-error", { error: String(e).slice(0, 500) });
      }
    }

    ev.phrases = await screenReader.spokenPhraseLog();
    const spoken = checkSpoken(ev.phrases, lang);
    assert("no-run-together-spoken", !spoken.runTogetherSpoken, ev.phrases.join(" || ").slice(0, 400));
    if (lang === "en") assert("headed-to-in-final-log", spoken.headedSpoken, "");
  } finally {
    ev.finishedAt = new Date().toISOString();
    fs.mkdirSync("test-results", { recursive: true });
    fs.writeFileSync(
      `test-results/sr-evidence-${lang}.json`,
      JSON.stringify(ev, null, 2),
    );
  }

  const hardFails = ev.assertions.filter(
    (a) => !a.pass && !a.name.endsWith("-soft"),
  );
  expect(hardFails, `hard assertion failures: ${JSON.stringify(hardFails)}`).toEqual([]);
  expect(ev.phrases.length).toBeGreaterThan(0);
}

test("A188 v3 EN: Pollak Library Study spaced + Headed to spoken", async ({ page, screenReader }) => {
  test.setTimeout(5 * 60 * 1000);
  await runLeg(page, screenReader, "en", { full: true });
});

test("A188 v3 ES: Pollak Library Estudio + Con destino a spoken (soft)", async ({ page, screenReader }) => {
  test.setTimeout(5 * 60 * 1000);
  await runLeg(page, screenReader, "es", { full: false });
});

test("A188 v3 AR: Pollak Library دراسة + متجه إلى spoken (soft)", async ({ page, screenReader }) => {
  test.setTimeout(5 * 60 * 1000);
  await runLeg(page, screenReader, "ar", { full: false });
});

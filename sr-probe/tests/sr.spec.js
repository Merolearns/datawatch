// D185 focused isolation rerun (EN only): why was "Headed to Pollak
// Library" absent from NVDA + VoiceOver phrase logs in D161 runs 1-2,
// while NVDA spoke the competing "Best bet: Eastside North"?
// Local DOM timing (finish-D185/inspect-live.log, live bundle
// index-CDgRb-0Y.js): headed-to region mutates first, best-bet region
// [data-lot-announcer] mutates ~162 ms later; both polite/atomic.
// Leg A (control): unmodified page. D185 run 1 proved Guidepup's
//   phrase log records nothing outside capture()/SR commands (both
//   legs, both readers, empty logs incl. control best-bet), so v2
//   wraps Enter in capture() with a 10 s wait INSIDE the capture
//   action, keeping the capture window open for queued polite
//   announcements instead of closing on the first phrase (D161's
//   capture returned on best-bet / "lib").
// Leg B (isolated): fresh page; PROBE-ONLY suppression of the
//   competing best-bet region (aria-live="off" on
//   [data-lot-announcer="true"] before Enter; DOM text still
//   asserted to mutate, so the app behaviour is unchanged, only its
//   live announcement is silenced in the probe). No product change.
// Leg C (diagnostic, only if B not spoken): probe re-sets the
//   headed-to region text after a settle delay to test whether the
//   region is speakable at all by this reader. C is NOT product
//   proof; it separates region-mechanism failure from Enter-moment
//   interruption.
// Hard assertions: DOM texts exact both legs, suppression applied,
// focus stays combobox, no run-together. Spoken outcomes are
// recorded per leg; the test fails only if Leg B headed-to is NOT
// spoken (the isolation question), so a green run = isolation proof.
import { screenReaderTest as test } from "@guidepup/playwright";
import { expect } from "@playwright/test";
import fs from "node:fs";
import os from "node:os";
import { EXPECT } from "./assertions.mjs";

const URL = "https://smartpark-preview.pages.dev/";
const HEADED = EXPECT.en.headed;
const BEST_BET = /Best bet:/;

async function runLeg(page, screenReader, name, { suppress, assertive=false, navigate=false }) {
  const ev = { leg: name, suppress, assertive, navigate, steps: [], assertions: [] };
  const log = (step, data) => {
    ev.steps.push({ step, ...data });
    console.log(`D185 ${name} ${step} ${JSON.stringify(data)}`);
  };
  const assert = (n, pass, detail) => {
    ev.assertions.push({ name: n, pass: !!pass, detail: String(detail ?? "") });
    log(`assert:${n}`, { pass: !!pass, detail: String(detail ?? "") });
    return !!pass;
  };
  const offset = (await screenReader.spokenPhraseLog()).length;

  await page.goto(`${URL}?d185=${name}-${Date.now()}`, {
    waitUntil: "load",
    timeout: 60000,
  });
  const combo = page.locator("#place-search");
  await combo.waitFor({ state: "visible", timeout: 30000 });
  await page.waitForTimeout(3000);
  const meta = await page.evaluate(() => ({
    htmlLang: document.documentElement.lang,
    scripts: [...document.querySelectorAll("script[src]")].map((s) =>
      s.src.split("/").pop(),
    ),
  }));
  log("landing", meta);

  if (suppress) {
    const sup = await page.evaluate(() => {
      const el = document.querySelector('[data-lot-announcer="true"]');
      if (!el) return { found: false };
      const before = {
        live: el.getAttribute("aria-live"),
        role: el.getAttribute("role"),
        text: el.textContent,
      };
      el.setAttribute("aria-live", "off");
      el.setAttribute("data-d185-suppressed", "true");
      return { found: true, before, afterLive: el.getAttribute("aria-live") };
    });
    log("suppress-best-bet", sup);
    assert("suppression-applied", sup.found && sup.afterLive === "off", JSON.stringify(sup));
  }

  if (assertive) {
    const as = await page.evaluate(() => {
      const el = document.querySelector('.picker-selected [role="status"]');
      if (!el) return { found: false };
      const before = el.getAttribute("aria-live");
      el.setAttribute("aria-live", "assertive");
      return { found: true, before, after: el.getAttribute("aria-live") };
    });
    log("probe-only-assertive-diagnostic", as);
  }
  await combo.focus();
  await combo.fill("lib");
  const opts = page.getByRole("option");
  await expect.poll(() => opts.count(), { timeout: 15000 }).toBeGreaterThan(0);
  await page.waitForTimeout(1500);
  const optionTexts = await opts.allTextContents();
  log("search-typed", { optionTexts });
  assert("option-spaced-dom", optionTexts.includes(EXPECT.en.optionText), optionTexts.join(" | "));

  if (navigate) {
    const nav = await screenReader.navigateToWebContent()
      .then(() => "ok").catch((e) => String(e).slice(0, 200));
    log("navigate-to-web-content", { nav, focusId: await page.evaluate(() => document.activeElement?.id ?? null) });
    await combo.focus().catch(() => {});
    await page.waitForTimeout(1000);
  }
  const regionBefore = await page.evaluate(() => {
    const el = document.querySelector('.picker-selected [role="status"]');
    const bb = document.querySelector('[data-lot-announcer="true"]');
    return {
      headedText: el?.textContent ?? null,
      headedLive: el?.getAttribute("aria-live") ?? null,
      bestBetText: bb?.textContent ?? null,
      bestBetLive: bb?.getAttribute("aria-live") ?? null,
    };
  });
  log("regions-before-enter", regionBefore);
  assert("headed-region-preexists-empty", regionBefore.headedText === "" && regionBefore.headedLive === (assertive ? "assertive" : "polite"), JSON.stringify(regionBefore));

  // Enter inside capture(), wait inside the action so the capture
  // window stays open for queued announcements.
  const cap = await screenReader
    .capture(async () => {
      await combo.press("Enter");
      await page.waitForTimeout(10000);
    })
    .catch((e) => ({ error: String(e).slice(0, 300) }));
  log("search-enter-capture", cap);
  const t0 = Date.now();
  let newPhrases = [];
  let headedSpoken = null;
  let bestBetSpoken = null;
  while (Date.now() - t0 < 10000) {
    await page.waitForTimeout(500);
    newPhrases = (await screenReader.spokenPhraseLog()).slice(offset);
    headedSpoken = newPhrases.find((p) => EXPECT.en.headedPhrase.test(String(p))) ?? null;
    bestBetSpoken = newPhrases.find((p) => BEST_BET.test(String(p))) ?? null;
    if (headedSpoken) break;
    if (bestBetSpoken && Date.now() - t0 > 4000) break;
  }
  const regionAfter = await page.evaluate(() => {
    const el = document.querySelector('.picker-selected [role="status"]');
    const bb = document.querySelector('[data-lot-announcer="true"]');
    return {
      headedText: el?.textContent ?? null,
      bestBetText: bb?.textContent ?? null,
      bestBetLive: bb?.getAttribute("aria-live") ?? null,
      focusId: document.activeElement?.id ?? null,
    };
  });
  log("regions-after-enter", regionAfter);
  log("spoken-window", { waitedMs: Date.now() - t0, newPhrases, headedSpoken, bestBetSpoken });
  assert("headed-to-dom-text", regionAfter.headedText === HEADED, regionAfter.headedText);
  assert("best-bet-dom-text-mutated", BEST_BET.test(regionAfter.bestBetText ?? ""), regionAfter.bestBetText);
  assert("focus-stays-combobox", regionAfter.focusId === "place-search", regionAfter.focusId);
  assert("headed-to-SPOKEN", !!headedSpoken, headedSpoken ?? "not in phrase log within window");
  ev.headedSpoken = headedSpoken;
  ev.bestBetSpoken = bestBetSpoken;
  ev.newPhrases = newPhrases;
  ev.meta = meta;
  return ev;
}

test("D185 EN headed-to isolation: control vs best-bet-suppressed", async ({ page, screenReader }) => {
  test.setTimeout(5 * 60 * 1000);
  const ev = {
    track: "D185",
    platform: process.platform,
    osRelease: os.release(),
    node: process.version,
    url: URL,
    startedAt: new Date().toISOString(),
    legs: [],
  };
  try {
    await screenReader.navigateToWebContent().catch((e) =>
      console.log("navigateToWebContent err", String(e).slice(0, 200)),
    );
    const a = await runLeg(page, screenReader, "A-control", { suppress: false });
    ev.legs.push(a);
    const b = await runLeg(page, screenReader, "B-isolated", { suppress: true });
    ev.legs.push(b);

    if (!b.headedSpoken) {
      const b2 = await runLeg(page, screenReader, "B2-isolated-navigate", { suppress: true, navigate: true });
      ev.legs.push(b2);
      if (!b2.headedSpoken) {
        const d = await runLeg(page, screenReader, "D-assertive-diagnostic", { suppress: true, assertive: true, navigate: true });
        ev.legs.push(d);
      }
    }
    if (!ev.legs.some((l) => l.headedSpoken)) {
      // Leg C diagnostic: is the headed-to region speakable at all
      // when its text is re-set in a quiet moment? Probe-manufactured
      // utterance; NOT product proof.
      const offset = (await screenReader.spokenPhraseLog()).length;
      await page.evaluate(() => {
        const el = document.querySelector('.picker-selected [role="status"]');
        if (el) el.textContent = "";
      });
      await page.waitForTimeout(3000);
      const capC = await screenReader
        .capture(async () => {
          await page.evaluate((t) => {
            const el = document.querySelector('.picker-selected [role="status"]');
            if (el) el.textContent = t;
          }, HEADED);
          await page.waitForTimeout(8000);
        })
        .catch((e) => ({ error: String(e).slice(0, 300) }));
      console.log(`D185 C-capture ${JSON.stringify(capC)}`);
      const phrases = (await screenReader.spokenPhraseLog()).slice(offset);
      ev.legC = {
        diagnosticOnly: true,
        phrases,
        headedSpoken:
          phrases.find((p) => EXPECT.en.headedPhrase.test(String(p))) ?? null,
      };
      console.log(`D185 C-diagnostic ${JSON.stringify(ev.legC)}`);
    }
    ev.allPhrases = await screenReader.spokenPhraseLog();
  } finally {
    ev.finishedAt = new Date().toISOString();
    fs.mkdirSync("test-results", { recursive: true });
    fs.writeFileSync("test-results/sr-evidence-d185-en.json", JSON.stringify(ev, null, 2));
  }
  const b = ev.legs.find((l) => ["B-isolated", "B2-isolated-navigate"].includes(l.leg) && l.headedSpoken)
    ?? ev.legs.find((l) => l.leg === "B-isolated");
  const domFails = ev.legs.flatMap((l) =>
    l.assertions.filter((x) => !x.pass && x.name !== "headed-to-SPOKEN"),
  );
  expect(domFails, `DOM/suppression failures: ${JSON.stringify(domFails)}`).toEqual([]);
  expect(b?.headedSpoken, "Leg B (best-bet suppressed) headed-to spoken").toBeTruthy();
});

// D20 full-flow SR probe (row 52, Dec 20): Guidepup NVDA (Windows) and
// VoiceOver (macOS) walk the CORE FLOWS on the live build, EN/ES/AR:
//  F1 live counts announcement, F2 find a lot (headed-to, as D458),
//  F3 permit choice, F4 add a class (schedule), F5 My lots (star a lot),
//  F6 saved car (demo sign-in -> Save where I parked -> parked-car panel).
// DOM outcomes are hard-recorded per flow; spoken phrases are captured
// per flow and searched for that flow's own words (names read from the
// live DOM in the page's own language, so ES/AR are checked against
// what the page actually says, not translations we invented).
// Nothing here fakes a human sitting: every leg is labelled automation.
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

const LANGS = (process.env.SR_LANGS || "en,es,ar").split(",");
for (const ONLY_LANG of LANGS) {
test(`D20 full flows SR ${ONLY_LANG}`, async ({ page, screenReader }) => {
  test.setTimeout(16 * 60 * 1000);
  const ev = { track: "D20-fullflow", platform: process.platform, osRelease: os.release(), node: process.version,
    srBrowser: process.env.SR_BROWSER || "(default)", url: URL, startedAt: new Date().toISOString(), langs: {} };
  const phrases = async () => { const r = await race(() => screenReader.spokenPhraseLog(), 15000, "phrases"); return r.ok ? r.v.map(String) : []; };
  const save = () => { fs.mkdirSync("test-results", { recursive: true });
    fs.writeFileSync(`test-results/fullflow-evidence-${ONLY_LANG}.json`, JSON.stringify(ev, null, 1)); };

  async function gotoLang(lang, hash = "") {
    await page.goto(`${URL}?d20=${lang}-${Date.now()}${hash}`, { waitUntil: "load", timeout: 60000 });
    await page.evaluate((v) => { try { localStorage.clear(); localStorage.setItem("smartpark-lang", v); } catch {} }, lang);
    await page.reload({ waitUntil: "load", timeout: 60000 });
    await page.waitForTimeout(6000);
    return page.evaluate(() => ({ htmlLang: document.documentElement.lang, dir: document.documentElement.dir,
      bundle: [...document.querySelectorAll("script[src]")].map((s) => s.src.split("/").pop()).find((s) => s.startsWith("index-")) || "?" }));
  }
  const liveTexts = () => page.evaluate(() =>
    [...document.querySelectorAll('[aria-live],[role="status"],[role="alert"]')].map((e) => (e.innerText || "").trim()).filter(Boolean));
  const bodyHas = (re) => page.evaluate((src) => new RegExp(src, "i").test(document.body.innerText || ""), re.source);

  for (const lang of [ONLY_LANG]) {
    const L = { meta: null, flows: {} };
    ev.langs[lang] = L;
    const flow = async (name, fn) => {
      const f = { steps: [], spokenNew: [], spokenHits: {} };
      L.flows[name] = f;
      const off = (await phrases().catch(() => [])).length;
      try { await fn(f); } catch (e) { f.error = String(e).slice(0, 400); }
      await page.waitForTimeout(2500).catch(() => {});
      f.spokenNew = (await phrases().catch(() => [])).slice(off);
      save();
      return f;
    };
    const hear = (f, label, re) => { f.spokenHits[label] = f.spokenNew.some((p) => re.test(p)); };

    try { L.meta = await gotoLang(lang); } catch (e) { L.meta = { error: String(e).slice(0, 200) }; }
    await race(() => screenReader.navigateToWebContent(), 20000, "nav").catch(() => {});

    // F1 live counts: SR lands, live region carries a real count.
    await flow("live-counts", async (f) => {
      const live = await liveTexts();
      f.steps.push({ live });
      f.domCountAnnouncer = live.find((t) => /\d[\d,]*\s/.test(t) && t.length < 200) || null;
      f.pass = !!f.domCountAnnouncer;
      // walk a few SR steps so the SR actually voices page content
      await race(async () => screenReader.capture(async () => {
        for (let i = 0; i < 3; i++) { await screenReader.next(); await page.waitForTimeout(600); }
      }), 40000, "cap-f1").catch(() => {});
      f.spokenNew = (await phrases()).slice(-40);
      hear(f, "any-count-or-lot-word", /Nutwood|Eastside|State College|spaces|espacios|مساح|مواقف/);
    });

    // F2 find a lot (D458 headed flow, native act()).
    await flow("find-a-lot", async (f) => {
      await page.locator("#place-search").waitFor({ state: "visible", timeout: 30000 });
      const combo = page.locator("#place-search");
      await combo.focus();
      await combo.pressSequentially("lib", { delay: 120 });
      await expect.poll(() => page.getByRole("option").count(), { timeout: 15000 }).toBeGreaterThan(0);
      const optionTexts = await page.getByRole("option").allTextContents();
      f.steps.push({ optionTexts });
      f.optionDom = optionTexts.includes(EXPECT[lang].optionText);
      await page.waitForTimeout(5000);
      let foundAt = -1;
      for (let i = 0; i < 8; i++) {
        const item = await race(() => screenReader.itemText(), 8000, "itemText");
        const last = await race(() => screenReader.lastSpokenPhrase(), 8000, "lastSpoken");
        const seen = `${item.v ?? ""} | ${last.v ?? ""}`;
        if (/Pollak Library/.test(seen) && /(Study|Estudio|دراسة)/.test(seen) && !/Titan/.test(seen)) { foundAt = i; break; }
        const move = /Titan Shops/.test(seen) ? "previous" : "next";
        await race(() => screenReader[move](), 10000, move);
        await page.waitForTimeout(900);
      }
      f.optionFoundBySrNav = foundAt >= 0;
      await race(async () => screenReader.capture(async () => {
        if (foundAt >= 0) await race(() => screenReader.act(), 15000, "act");
        else await combo.press("Enter");
        await page.waitForTimeout(7000);
      }), 40000, "cap-f2").catch(() => {});
      let headed = await page.evaluate(() => document.querySelector('.picker-selected [role="status"]')?.textContent ?? null);
      if (headed !== EXPECT[lang].headed) { // Enter fallback, recorded separately
        await combo.focus().catch(() => {});
        await race(async () => screenReader.capture(async () => { await combo.press("Enter"); await page.waitForTimeout(7000); }), 40000, "cap-f2b").catch(() => {});
        headed = await page.evaluate(() => document.querySelector('.picker-selected [role="status"]')?.textContent ?? null);
        f.enterFallbackUsed = true;
      }
      f.headedDom = headed; f.pass = headed === EXPECT[lang].headed;
      f.spokenNew = (await phrases()).slice(-60);
      hear(f, "headed-spoken", EXPECT[lang].headedPhrase);
      await page.keyboard.press("Escape").catch(() => {});
    });

    // F3 permit choice: the three permit buttons after the search area.
    await flow("permit-choice", async (f) => {
      const info = await page.evaluate(() => {
        const btns = [...document.querySelectorAll("button")].filter((e) => e.offsetParent !== null);
        const permit = btns.filter((e) => e.getAttribute("aria-pressed") !== null &&
          /student|faculty|visitor|estudiante|docente|visitante|طالب|هيئة|زائر/i.test(e.getAttribute("aria-label") || e.innerText || ""));
        return permit.map((e) => ({ name: (e.getAttribute("aria-label") || e.innerText || "").trim().slice(0, 60), pressed: e.getAttribute("aria-pressed") }));
      });
      f.steps.push({ permitButtons: info });
      if (!info.length) { f.pass = false; f.error = "no permit buttons found"; return; }
      const first = page.getByRole("button", { name: new RegExp(info[0].name.slice(0, 12).replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "i") }).first();
      await first.scrollIntoViewIfNeeded().catch(() => {});
      await race(async () => screenReader.capture(async () => { await first.focus(); await page.waitForTimeout(1500); await first.press("Enter"); await page.waitForTimeout(4000); }), 30000, "cap-f3").catch(() => {});
      const after = await page.evaluate(() => {
        const b = [...document.querySelectorAll("button")].find((e) => e.getAttribute("aria-pressed") !== null &&
          /student|estudiante|طالب/i.test(e.getAttribute("aria-label") || e.innerText || ""));
        const ls = {}; for (const k of Object.keys(localStorage)) if (/permit/i.test(k)) ls[k] = localStorage.getItem(k);
        return { pressed: b?.getAttribute("aria-pressed") ?? null, ls };
      });
      f.steps.push({ after });
      f.pass = after.pressed === "true" || Object.keys(after.ls).length > 0;
      f.spokenNew = (await phrases()).slice(-40);
      hear(f, "permit-name-spoken", new RegExp(info[0].name.slice(0, 10).replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "i"));
    });

    // F4 class schedule: add a class with title + Monday.
    await flow("class-schedule", async (f) => {
      const title = page.locator("#smart-schedule-title");
      await title.scrollIntoViewIfNeeded();
      await title.fill("SR Probe Class");
      await page.locator("#smart-schedule-day-MO").check().catch(async () => { await page.locator('label[for="smart-schedule-day-MO"]').click(); });
      const addBtn = page.evaluate(() => {
        const b = [...document.querySelectorAll("button")].find((e) => /add class|agregar clase|إضافة/i.test(e.innerText || ""));
        if (b) { b.setAttribute("data-d20-add", "1"); return (b.innerText || "").trim(); } return null;
      });
      f.steps.push({ addBtn: await addBtn });
      await race(async () => screenReader.capture(async () => {
        await page.locator("[data-d20-add]").focus(); await page.waitForTimeout(1200);
        await page.locator("[data-d20-add]").press("Enter"); await page.waitForTimeout(4000);
      }), 30000, "cap-f4").catch(() => {});
      f.classListed = await bodyHas(/SR Probe Class/);
      f.pass = f.classListed;
      f.spokenNew = (await phrases()).slice(-40);
      hear(f, "class-title-spoken", /SR Probe Class/);
    });

    // F5 My lots: star Nutwood, then open My lots view.
    await flow("my-lots", async (f) => {
      const star = page.getByRole("button", { name: /Nutwood/i }).filter({ hasNotText: /Available|Disponible|متاح/ }).last();
      // language-agnostic: the aria-pressed toggle whose name mentions Nutwood
      const marked = await page.evaluate(() => {
        const b = [...document.querySelectorAll("button")].find((e) => e.getAttribute("aria-pressed") !== null && /Nutwood/i.test(e.getAttribute("aria-label") || e.innerText || ""));
        if (b) { b.setAttribute("data-d20-star", "1"); return { name: (b.getAttribute("aria-label") || "").slice(0, 70), pressed: b.getAttribute("aria-pressed") }; } return null;
      });
      f.steps.push({ star: marked });
      if (!marked) { f.pass = false; f.error = "no Nutwood star toggle"; return; }
      await race(async () => screenReader.capture(async () => {
        await page.locator("[data-d20-star]").scrollIntoViewIfNeeded().catch(() => {});
        await page.locator("[data-d20-star]").focus(); await page.waitForTimeout(1200);
        await page.locator("[data-d20-star]").press("Enter"); await page.waitForTimeout(3000);
      }), 30000, "cap-f5").catch(() => {});
      const pressed = await page.evaluate(() => document.querySelector("[data-d20-star]")?.getAttribute("aria-pressed"));
      await page.evaluate(() => { location.hash = "#/my-lots"; });
      await page.waitForTimeout(4000);
      const inMyLots = await bodyHas(/Nutwood Structure/);
      const emptyStillShown = await bodyHas(/No favorite lots yet|Sin lotes favoritos|لا مواقف مفضلة/);
      f.steps.push({ pressed, inMyLots, emptyStillShown });
      f.pass = pressed === "true" && inMyLots && !emptyStillShown;
      f.spokenNew = (await phrases()).slice(-40);
      hear(f, "nutwood-spoken", /Nutwood/);
      await page.evaluate(() => { location.hash = ""; });
      await page.waitForTimeout(3000);
    });

    // F6 saved car: demo sign-in, lot dialog, Save where I parked.
    await flow("saved-car", async (f) => {
      await page.goto(`${URL}?d20=${lang}-car-${Date.now()}#/signin`, { waitUntil: "load", timeout: 60000 });
      await page.waitForTimeout(5000);
      await page.locator("#auth-email").fill("sr-probe@example.com");
      await page.locator("#auth-password").fill("demo-probe-1234");
      await page.locator('button[type="submit"]').click();
      await page.waitForTimeout(4000);
      f.signedIn = await page.evaluate(() => !!localStorage.getItem("smartpark-mock-user"));
      f.steps.push({ signedIn: f.signedIn });
      if (!f.signedIn) { f.pass = false; f.error = "demo sign-in failed"; return; }
      await page.goto(`${URL}?d20=${lang}-car2-${Date.now()}`, { waitUntil: "load", timeout: 60000 });
      await page.waitForTimeout(6000);
      const lotBtn = page.getByRole("button", { name: /^Nutwood Structure/i }).first();
      await lotBtn.scrollIntoViewIfNeeded().catch(() => {});
      await lotBtn.click();
      await page.waitForTimeout(2500);
      const dlgBtns = await page.evaluate(() => {
        const d = document.querySelector('[role="dialog"],dialog[open]');
        return d ? [...d.querySelectorAll("button")].map((e) => (e.getAttribute("aria-label") || e.innerText || "").trim().slice(0, 60)) : [];
      });
      f.steps.push({ dialogButtons: dlgBtns });
      const saveBtn = page.locator('[role="dialog"] button, dialog button').filter({ hasText: /parked|estacion|ركن|أوقفت|وقوف/i }).first();
      if (!(await saveBtn.count().catch(() => 0))) { f.pass = false; f.error = "no save-parked button in dialog"; return; }
      await race(async () => screenReader.capture(async () => { await saveBtn.focus(); await page.waitForTimeout(1200); await saveBtn.press("Enter"); await page.waitForTimeout(5000); }), 35000, "cap-f6").catch(() => {});
      // a note/level form may follow: fill first dialog text field, confirm
      const note = page.locator('[role="dialog"] input[type="text"], [role="dialog"] textarea, dialog input[type="text"], dialog textarea').first();
      if (await note.count().catch(() => 0)) { await note.fill("Level 3").catch(() => {}); f.steps.push({ noteFilled: true }); }
      const confirm = page.locator('[role="dialog"] button, dialog button').filter({ hasText: /^(save|guardar|حفظ|check in|registrar|تسجيل)/i }).first();
      if (await confirm.count().catch(() => 0)) { await confirm.click().catch(() => {}); await page.waitForTimeout(3000); f.steps.push({ confirmClicked: true }); }
      await page.evaluate(() => { location.hash = "#/saved-spot"; });
      await page.waitForTimeout(4000);
      await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
      await page.waitForTimeout(1500);
      const panel = await page.evaluate(() => { const t = document.body.innerText || ""; const i = t.search(/My parked car|Mi auto estacionado|سيارتي المتوقفة|auto estacionado/i); return i >= 0 ? t.slice(i, i + 420) : ""; });
      f.steps.push({ panel });
      f.pass = /Nutwood/.test(panel);
      f.spokenNew = (await phrases()).slice(-50);
      hear(f, "nutwood-spoken", /Nutwood/);
    });
    save();
  }
  ev.finishedAt = new Date().toISOString();
  save();
  // Hard gate stays modest: evidence file written; per-flow pass/fail is data.
  expect(ev.langs.en?.meta?.bundle || "").toMatch(/^index-/);
});
}

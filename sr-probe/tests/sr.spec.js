// D458 row-52 NEW-evidence attempt, different lawful routes only:
//  (1) Native SR activation: SR cursor navigated to the combobox
//      option, then screenReader.act() (VoiceOver VO+Space / NVDA
//      default action) — prior tracks used Enter/click/interact+Enter,
//      never act() on the option itself. EN/ES/AR.
//  (2) SR output-log capture independent of Guidepup phrase log:
//      macOS VoiceOver caption-panel window text via System Events
//      polled during the capture; Windows NVDA log files + Speech
//      Viewer window text via UIA, searched for the headed-to text.
//  (3) Alternative browser channel: Firefox jobs (NVDA+Firefox,
//      VoiceOver+Firefox) alongside Chromium/WebKit controls.
//  (4) Register/Turnstile EN leg per pairing (token presence in
//      Firefox pairings is new; recorded, not DOM-asserted).
// DOM hard-asserted; spoken/log verbatim; final expect EN headed-to
// captured at activation (phrase log OR SR output log) in >=1 leg.
import { screenReaderTest as test } from "@guidepup/playwright";
import { expect } from "@playwright/test";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { execFile } from "node:child_process";
import { EXPECT } from "./assertions.mjs";

const URL = "https://smartpark-preview.pages.dev/";
const run = (cmd, args, timeout = 8000) => new Promise((res) => {
  execFile(cmd, args, { timeout, maxBuffer: 1024 * 1024 }, (e, stdout, stderr) =>
    res({ ok: !e, out: String(stdout || "").slice(0, 4000), err: String(stderr || e?.message || "").slice(0, 500) }));
});
const race = (p, ms, label) => Promise.race([
  Promise.resolve().then(p).then((v) => ({ ok: true, v })).catch((e) => ({ ok: false, err: String(e).slice(0, 300) })),
  new Promise((r) => setTimeout(() => r({ ok: false, err: `${label} timeout ${ms}ms` }), ms)),
]);

// OS-level screenshot (caption panel / speech viewer visual capture)
async function osShot(name) {
  fs.mkdirSync("test-results", { recursive: true });
  const file = `test-results/shot-${name}.png`;
  if (process.platform === "darwin") return { file, ...(await run("screencapture", ["-x", file], 15000)) };
  if (process.platform === "win32") {
    const ps = "Add-Type -AssemblyName System.Windows.Forms,System.Drawing; " +
      "$b=[System.Windows.Forms.SystemInformation]::VirtualScreen; " +
      "$bmp=New-Object System.Drawing.Bitmap $b.Width,$b.Height; " +
      "$g=[System.Drawing.Graphics]::FromImage($bmp); " +
      "$g.CopyFromScreen($b.Left,$b.Top,0,0,$bmp.Size); " +
      `$bmp.Save('${file.replaceAll("/", "\\")}'); Write-Output saved`;
    return { file, ...(await run("powershell.exe", ["-NoProfile", "-NonInteractive", "-Command", ps], 20000)) };
  }
  return { file, ok: false, out: "", err: "unsupported platform" };
}
// --- SR output-log capture (route 2) ---
async function macCaptionDump() {
  const jxa = `
    const se = Application("System Events");
    let out = [];
    for (const proc of se.processes()) {
      let name = ""; try { name = proc.name(); } catch (e) {}
      if (!/VoiceOver/.test(name)) continue;
      out.push("PROC:" + name);
      for (const w of proc.windows()) {
        try { out.push("WIN:" + w.name()); } catch (e) {}
        try { for (const s of w.staticTexts()) out.push("TEXT:" + s.value()); } catch (e) { out.push("ERR:" + e); }
        try { for (const g of w.groups()) for (const s of g.staticTexts()) out.push("GTEXT:" + s.value()); } catch (e) {}
        try { for (const a of w.textAreas()) out.push("AREA:" + a.value()); } catch (e) {}
      }
    }
    out.join("\\n");`;
  return run("osascript", ["-l", "JavaScript", "-e", jxa]);
}
function winNvdaLogPaths() {
  const roots = [process.env.TEMP, process.env.TMP, process.env.APPDATA && path.join(process.env.APPDATA, "nvda"),
    process.env.LOCALAPPDATA && path.join(process.env.LOCALAPPDATA, "nvda")].filter(Boolean);
  const found = [];
  for (const r of roots) for (const n of ["nvda.log", "nvda-old.log"]) {
    const p = path.join(r, n);
    try { const s = fs.statSync(p); found.push({ path: p, size: s.size }); } catch {}
  }
  return found;
}
function winLogSearch(re) {
  const hits = [];
  for (const f of winNvdaLogPaths()) {
    try {
      const txt = fs.readFileSync(f.path, "utf8").slice(-512 * 1024);
      for (const line of txt.split(/\r?\n/)) if (re.test(line)) hits.push({ path: f.path, line: line.slice(0, 400) });
    } catch (e) { hits.push({ path: f.path, error: String(e).slice(0, 200) }); }
  }
  return hits;
}
async function winSpeechViewerDump() {
  const ps = [
    "Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes;",
    "$root=[System.Windows.Automation.AutomationElement]::RootElement;",
    "$wins=$root.FindAll([System.Windows.Automation.TreeScope]::Children,[System.Windows.Automation.Condition]::TrueCondition);",
    "foreach($w in $wins){ $n=$w.Current.Name; if($n -match 'NVDA|Speech'){",
    " Write-Output \"WIN:$n\";",
    " $els=$w.FindAll([System.Windows.Automation.TreeScope]::Descendants,[System.Windows.Automation.Condition]::TrueCondition);",
    " foreach($e in $els){ if($e.Current.Name){ Write-Output (\"NAME:\"+$e.Current.Name) }; try{ $v=$e.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern); if($v){ Write-Output (\"VAL:\"+$v.Current.Value) } }catch{};",
    "  try{ $t=$e.GetCurrentPattern([System.Windows.Automation.TextPattern]::Pattern); if($t){ Write-Output (\"TEXT:\"+$t.DocumentRange.GetText(2000)) } }catch{} } } }",
  ].join(" ");
  return run("powershell.exe", ["-NoProfile", "-NonInteractive", "-Command", ps], 20000);
}

test("D458 headed SR: native act() + SR output-log + Firefox pairings", async ({ page, screenReader }) => {
  test.setTimeout(14 * 60 * 1000);
  const ev = { track: "D458", platform: process.platform, osRelease: os.release(), node: process.version,
    srBrowser: process.env.SR_BROWSER || "(default)", url: URL, startedAt: new Date().toISOString(), legs: [] };
  const phrases = async () => (await screenReader.spokenPhraseLog()).map(String);
  function leg(name) {
    const l = { leg: name, steps: [], assertions: [], spoken: {} };
    l.log = (step, data) => { l.steps.push({ step, ...data }); console.log(`D458 ${name} ${step} ${JSON.stringify(data).slice(0, 900)}`); };
    l.assert = (n, pass, detail) => { l.assertions.push({ name: n, pass: !!pass, detail: String(detail ?? "") }); l.log(`assert:${n}`, { pass: !!pass, detail: String(detail ?? "").slice(0, 300) }); return !!pass; };
    ev.legs.push(l); return l;
  }
  async function gotoLang(l, lang, tag, hash = "") {
    await page.goto(`${URL}?d458=${tag}-${Date.now()}${hash}`, { waitUntil: "load", timeout: 60000 });
    await page.evaluate((v) => { try { localStorage.clear(); localStorage.setItem("smartpark-lang", v); } catch {} }, lang);
    await page.reload({ waitUntil: "load", timeout: 60000 });
    await page.waitForTimeout(3000);
    const meta = await page.evaluate(() => ({ htmlLang: document.documentElement.lang, dir: document.documentElement.dir,
      hash: location.hash, scripts: [...document.querySelectorAll("script[src]")].map((s) => s.src.split("/").pop()) }));
    l.log("landing", meta); l.meta = meta; return meta;
  }
  const regions = () => page.evaluate(() => {
    const el = document.querySelector('.picker-selected [role="status"]');
    return { headedText: el?.textContent ?? null, headedLive: el?.getAttribute("aria-live") ?? null,
      focusId: document.activeElement?.id ?? null };
  });
  // Poll SR output log while an action+capture runs; returns snapshots.
  async function withLogPoll(l, lang, fn) {
    const snaps = [];
    let stop = false;
    const poller = (async () => {
      while (!stop) {
        if (process.platform === "darwin") {
          const d = await macCaptionDump();
          snaps.push({ t: Date.now(), caption: d.out, err: d.err || undefined });
        } else if (process.platform === "win32") {
          snaps.push({ t: Date.now(), logHits: winLogSearch(EXPECT[lang].headedPhrase), logPaths: winNvdaLogPaths() });
        }
        await page.waitForTimeout(1500).catch(() => {});
      }
    })();
    try { return { result: await fn(), snaps }; }
    finally { stop = true; await Promise.race([poller, page.waitForTimeout(9000)]); }
  }
  const logHit = (lang, snaps, extra = "") => {
    const re = EXPECT[lang].headedPhrase;
    if (re.test(extra)) return extra.match(new RegExp(`.{0,60}${re.source}.{0,60}`))?.[0] ?? "hit";
    for (const s of snaps) {
      if (s.caption && re.test(s.caption)) return s.caption.split("\n").find((x) => re.test(x))?.slice(0, 400);
      if (s.logHits?.length) return s.logHits[0].line;
    }
    return null;
  };

  try {
    // SR environment probe (caption prefs / NVDA log locations)
    const envLeg = leg("sr-env-probe");
    if (process.platform === "darwin") {
      const d = await run("defaults", ["read", "com.apple.VoiceOver4/default"]);
      envLeg.log("vo-defaults-caption-lines", { lines: d.out.split("\n").filter((x) => /caption/i.test(x)), err: d.err });
      envLeg.log("caption-dump-baseline", await macCaptionDump());
    } else if (process.platform === "win32") {
      envLeg.log("nvda-log-paths", { paths: winNvdaLogPaths() });
      envLeg.log("speech-viewer-baseline", await winSpeechViewerDump());
    }
    await race(() => screenReader.navigateToWebContent(), 20000, "navigateToWebContent");

    for (const lang of ["en", "es", "ar"]) {
      const l = leg(`${lang}-headed-native-act`);
      try {
        await gotoLang(l, lang, `${lang}-act`);
        await page.locator("#place-search").waitFor({ state: "visible", timeout: 30000 });
        const combo = page.locator("#place-search");
        await combo.focus();
        await combo.pressSequentially("lib", { delay: 120 });
        await expect.poll(() => page.getByRole("option").count(), { timeout: 15000 }).toBeGreaterThan(0);
        const optionTexts = await page.getByRole("option").allTextContents();
        l.log("typed-real-keystrokes", { optionTexts });
        l.assert("option-spaced-dom", optionTexts.includes(EXPECT[lang].optionText), optionTexts.join(" | "));
        await page.waitForTimeout(6000); // combobox hint finishes

        // Route 1: SR-cursor navigation to the option, then act().
        let foundAt = -1; const navTrail = [];
        for (let i = 0; i < 8; i++) {
          const item = await race(() => screenReader.itemText(), 8000, "itemText");
          const last = await race(() => screenReader.lastSpokenPhrase(), 8000, "lastSpoken");
          const seen = `${item.v ?? ""} | ${last.v ?? ""}`;
          navTrail.push({ i, seen: seen.slice(0, 200) });
          if (/Pollak Library/.test(seen) && /(Study|Estudio|دراسة)/.test(seen) && !/Titan/.test(seen)) { foundAt = i; break; }
          const move = /Titan Shops/.test(seen) ? "previous" : "next";
          navTrail.push({ i, move });
          const r = await race(() => screenReader[move](), 10000, move);
          navTrail.push({ i, moveOk: r.ok, moveErr: r.err });
          await page.waitForTimeout(900);
        }
        l.log("sr-nav-to-option", { foundAt, navTrail });
        l.spoken.optionFoundBySrNav = foundAt >= 0;

        const off = (await phrases()).length;
        let actResult = null;
        const { snaps } = await withLogPoll(l, lang, async () => {
          const shots = [];
          const cap = await race(async () => screenReader.capture(async () => {
            const timers = [2500, 6000, 11000].map((ms, i) =>
              setTimeout(() => { osShot(`${lang}-act-${i}`).then((s) => shots.push(s)); }, ms));
            if (foundAt >= 0) {
              actResult = await race(() => screenReader.act(), 15000, "act");
            } else {
              actResult = { ok: false, err: "option not reached by SR nav; Enter fallback" };
              await combo.press("Enter");
            }
            await page.waitForTimeout(12000);
            timers.forEach(clearTimeout);
          }), 45000, "capture-act");
          await page.waitForTimeout(2500);
          shots.push(await osShot(`${lang}-act-final`));
          l.log("os-screenshots", { shots: shots.map((s) => ({ file: s.file, ok: s.ok, err: s.err })) });
          await page.keyboard.press("Escape").catch(() => {});
          l.log("act-capture", { actResult, capture: cap.ok ? cap.v : cap.err });
          return cap;
        });
        const np = (await phrases()).slice(off);
        const after = await regions(); l.log("regions-after-act", after);
        // If act() did not select (DOM headed unset), Enter fallback in
        // its own capture, recorded separately — never conflated.
        let fallbackPhrases = null, fallbackSnaps = [];
        if (after.headedText !== EXPECT[lang].headed) {
          l.log("act-did-not-select-enter-fallback", { headedText: after.headedText });
          await combo.focus().catch(() => {});
          const off2 = (await phrases()).length;
          const fb = await withLogPoll(l, lang, async () => {
            await race(async () => screenReader.capture(async () => {
              await combo.press("Enter"); await page.waitForTimeout(12000);
            }), 45000, "capture-enter");
          });
          fallbackSnaps = fb.snaps;
          fallbackPhrases = (await phrases()).slice(off2);
          l.log("enter-fallback", { phrases: fallbackPhrases, regions: await regions() });
        }
        const finalRegions = await regions();
        l.assert("headed-to-dom-text", finalRegions.headedText === EXPECT[lang].headed, finalRegions.headedText);
        let viewer = "";
        if (process.platform === "win32") {
          const v = await winSpeechViewerDump(); viewer = v.out;
          l.log("speech-viewer-after", v);
        }
        l.spoken.headedAtActPhraseLog = np.find((p) => EXPECT[lang].headedPhrase.test(p)) ?? null;
        l.spoken.headedAtActSrLog = logHit(lang, snaps, viewer);
        l.spoken.headedAtEnterFallbackPhraseLog = fallbackPhrases?.find((p) => EXPECT[lang].headedPhrase.test(p)) ?? null;
        l.spoken.headedAtEnterFallbackSrLog = fallbackPhrases ? logHit(lang, fallbackSnaps, viewer) : null;
        l.spoken.allActCapturePhrases = np;
        l.spoken.captionSnapshots = snaps.map((s) => ({ t: s.t, caption: s.caption?.slice(0, 600), logHits: s.logHits, err: s.err })).slice(-12);
        l.log("spoken-verdict", { actPhrase: l.spoken.headedAtActPhraseLog, actLog: l.spoken.headedAtActSrLog,
          enterPhrase: l.spoken.headedAtEnterFallbackPhraseLog, enterLog: l.spoken.headedAtEnterFallbackSrLog, foundAt });
      } catch (e) { l.log("leg-error", { error: String(e).slice(0, 400) }); l.assert("leg-completed", false, String(e).slice(0, 200)); }
    }

    // Register / Turnstile EN leg for this pairing (token new in Firefox)
    const l = leg("en-turnstile-register-sr");
    try {
      await gotoLang(l, "en", "en-register", "#/register");
      await page.locator("#auth-email").waitFor({ state: "visible", timeout: 30000 });
      let snap = null;
      for (let i = 0; i < 15; i++) {
        snap = await page.evaluate(() => {
          const f = document.querySelector('iframe[src*="challenges.cloudflare.com"]');
          return { widgetHost: !!document.querySelector(".turnstile-widget"),
            demoCheckbox: !!document.querySelector(".turnstile-demo"),
            hint: document.querySelector(".turnstile-widget .hint-text")?.textContent?.trim() ?? null,
            iframe: f ? { title: f.title, name: f.getAttribute("name"), ariaLabel: f.getAttribute("aria-label") } : null,
            tokenPresent: !!document.querySelector('input[name="cf-turnstile-response"]')?.value,
            submitDisabled: [...document.querySelectorAll("button[type=submit]")].map((b) => b.disabled) };
        });
        if (snap.iframe) break;
        await page.waitForTimeout(1000);
      }
      l.log("widget-snap", snap);
      l.assert("widget-host-present", snap.widgetHost && !snap.demoCheckbox, JSON.stringify(snap));
      l.assert("hint-present", !!snap.hint && snap.hint.length > 10, snap.hint);
      l.spoken.tokenPresent = snap.tokenPresent;
      await page.locator("#auth-email").focus();
      await page.waitForTimeout(2000);
      const tabPath = [];
      for (let i = 0; i < 8; i++) {
        const off = (await phrases()).length;
        await race(async () => screenReader.capture(async () => {
          await page.keyboard.press("Tab"); await page.waitForTimeout(2500);
        }), 20000, "capture-tab");
        const foc = await page.evaluate(() => { const a = document.activeElement;
          return a ? { tag: a.tagName, id: a.id || null, type: a.getAttribute("type"),
            isTurnstileIframe: a.tagName === "IFRAME" && (a.getAttribute("src") || "").includes("challenges.cloudflare"),
            label: (a.getAttribute("aria-label") || a.textContent || "").trim().slice(0, 80) } : null; });
        const np = (await phrases()).slice(off);
        tabPath.push({ foc, phrases: np }); l.log(`tab-focus-${i}`, { foc, phrases: np });
        if (foc?.isTurnstileIframe) break;
      }
      l.spoken.tabPath = tabPath;
      l.spoken.widgetSpoken = tabPath.flatMap((t) => t.phrases).find((p) => /turnstile|cloudflare|verify|human|bot/i.test(p)) ?? null;
      // Native checkbox activation (real-user Space on the spoken
      // checkbox stop; own site, no solver, form NOT submitted).
      const widgetTab = tabPath.findIndex((t) => t.phrases.some((p) => /Verify you are human/.test(p)));
      l.spoken.widgetTabIndex = widgetTab;
      if (widgetTab >= 0) {
        // Tab back from wherever the walk ended to the checkbox stop:
        // walk was 8 tabs from email; checkbox was stop widgetTab.
        const back = tabPath.length - 1 - widgetTab;
        for (let i = 0; i < back; i++) { await page.keyboard.press("Shift+Tab"); await page.waitForTimeout(600); }
        const off3 = (await phrases()).length;
        await race(async () => screenReader.capture(async () => {
          await page.keyboard.press("Space"); await page.waitForTimeout(30000);
        }), 40000, "capture-turnstile-space");
        l.spoken.turnstileSpacePhrases = (await phrases()).slice(off3);
        l.log("turnstile-screenshot", await osShot("en-turnstile-after-space"));
        l.log("turnstile-space", { back, phrases: l.spoken.turnstileSpacePhrases });
      }
      const snap2 = await page.evaluate(() => ({
        tokenPresent: !!document.querySelector('input[name="cf-turnstile-response"]')?.value,
        submitDisabled: [...document.querySelectorAll("button[type=submit]")].map((b) => b.disabled) }));
      l.spoken.tokenPresentAfterTabs = snap2.tokenPresent;
      l.log("spoken-verdict", { widgetSpoken: l.spoken.widgetSpoken, token: snap.tokenPresent, tokenAfter: snap2.tokenPresent, submitDisabled: snap2.submitDisabled });
    } catch (e) { l.log("leg-error", { error: String(e).slice(0, 400) }); l.assert("leg-completed", false, String(e).slice(0, 200)); }
    ev.allPhrases = await phrases();
  } finally {
    ev.finishedAt = new Date().toISOString();
    fs.mkdirSync("test-results", { recursive: true });
    fs.writeFileSync("test-results/sr-evidence-d458.json", JSON.stringify(ev, null, 2));
    console.log("D458-SUMMARY " + JSON.stringify(ev.legs.map((x) => ({ leg: x.leg,
      spoken: { actPhrase: x.spoken.headedAtActPhraseLog ?? null, actLog: x.spoken.headedAtActSrLog ?? null,
        enterPhrase: x.spoken.headedAtEnterFallbackPhraseLog ?? null, enterLog: x.spoken.headedAtEnterFallbackSrLog ?? null,
        widget: x.spoken.widgetSpoken ?? null, token: x.spoken.tokenPresent ?? null },
      domFails: x.assertions.filter((a) => !a.pass).map((a) => a.name) }))));
  }
  const domFails = ev.legs.flatMap((x) => x.assertions.filter((a) => !a.pass).map((a) => `${x.leg}:${a.name}=${a.detail}`));
  expect(domFails, `DOM failures: ${JSON.stringify(domFails)}`).toEqual([]);
  const en = ev.legs.filter((x) => x.leg === "en-headed-native-act");
  expect(en.some((x) => x.spoken.headedAtActPhraseLog || x.spoken.headedAtActSrLog ||
    x.spoken.headedAtEnterFallbackPhraseLog || x.spoken.headedAtEnterFallbackSrLog),
    "EN headed-to captured at activation (phrase or SR output log) in D458 leg").toBe(true);
});

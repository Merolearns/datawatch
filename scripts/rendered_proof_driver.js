"use strict";
/* Track AP rendered-proof CDP driver.
 *
 * Connects to a headless Chromium shell over the DevTools protocol
 * (browser WebSocket URL passed in the config file), logs in through
 * the real form, then audits each configured page at each width:
 * horizontal overflow, tap-target sizes, real Tab-key traversal with
 * focus-indicator checks, forced-colors emulation, reduced-motion
 * emulation, print-media emulation, and print-to-PDF for the pages
 * that ask for it. Prints one JSON document on stdout; progress goes
 * to stderr. No dependencies: Node 22+ global WebSocket and fetch.
 */
const fs = require("fs");
const path = require("path");

const config = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));

/* Vendored QR decoder (jsQR 1.4.0, Apache-2.0; see
 * vendor/jsQR.LICENSE). Injected into the share page to decode a
 * screenshot of the printed QR code from rendered pixels. */
const JSQR_SOURCE = fs.readFileSync(
  path.join(__dirname, "vendor", "jsQR.js"), "utf8");

let nextId = 1;
const pending = new Map();
let ws;

function send(method, params, sessionId) {
  const id = nextId++;
  const msg = { id, method, params: params || {} };
  if (sessionId) msg.sessionId = sessionId;
  return new Promise((resolve, reject) => {
    pending.set(id, { resolve, reject, method });
    ws.send(JSON.stringify(msg));
  });
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function evaluate(sessionId, expression) {
  const res = await send("Runtime.evaluate", {
    expression,
    returnByValue: true,
    awaitPromise: true,
  }, sessionId);
  if (res.exceptionDetails) {
    throw new Error("evaluate failed: " +
      JSON.stringify(res.exceptionDetails).slice(0, 400));
  }
  return res.result.value;
}

async function navigate(sessionId, url) {
  await send("Page.navigate", { url }, sessionId);
  for (let i = 0; i < 100; i++) {
    const state = await evaluate(sessionId, "document.readyState");
    if (state === "complete") break;
    await sleep(100);
  }
  await sleep(80);
}

/* In-page audit: overflow offenders and interactive-element inventory. */
const AUDIT_JS = `(() => {
  const vw = window.innerWidth;
  function describe(el) {
    let s = el.tagName.toLowerCase();
    if (el.id) s += "#" + el.id;
    const cls = (el.className && el.className.baseVal !== undefined)
      ? el.className.baseVal : el.className;
    if (typeof cls === "string" && cls.trim()) {
      s += "." + cls.trim().split(/\\s+/).slice(0, 3).join(".");
    }
    const label = (el.getAttribute && (el.getAttribute("aria-label") ||
      el.textContent || "")).trim().replace(/\\s+/g, " ").slice(0, 48);
    if (label) s += " [" + label + "]";
    return s;
  }
  function visible(el) {
    const st = getComputedStyle(el);
    if (st.display === "none" || st.visibility === "hidden") return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  }
  function inScroller(el) {
    let node = el.parentElement;
    while (node && node !== document.body) {
      const st = getComputedStyle(node);
      if (/(auto|scroll)/.test(st.overflowX)) return true;
      node = node.parentElement;
    }
    return false;
  }
  function clipped(el) {
    // Screen-reader-only pattern: tiny box, clipped, off-flow.
    const st = getComputedStyle(el);
    return st.position === "absolute" &&
      (st.clip !== "auto" || st.clipPath !== "none") &&
      el.getBoundingClientRect().width <= 2;
  }
  const overflow = [];
  for (const el of document.querySelectorAll("body *")) {
    if (!visible(el) || clipped(el)) continue;
    const r = el.getBoundingClientRect();
    // Fully offscreen-left is the skip-link pattern, verified
    // visible on focus by the Tab traversal; only partial or
    // right-side overflow pushes the page sideways.
    if ((r.right > vw + 1 || (r.left < -1 && r.right > 0)) &&
        !inScroller(el)) {
      // Skip descendants of an already-reported offender.
      if (overflow.some((o) => o.el.contains(el))) continue;
      overflow.push({ el, item: {
        element: describe(el),
        left: Math.round(r.left), right: Math.round(r.right),
        width: Math.round(r.width),
      }});
      if (overflow.length >= 12) break;
    }
  }
  const interactive = [];
  const selector = "a[href], button, input, select, textarea, summary," +
    " [tabindex]";
  for (const el of document.querySelectorAll(selector)) {
    if (el.disabled) continue;
    const ti = el.getAttribute("tabindex");
    if (ti !== null && parseInt(ti, 10) < 0) continue;
    if (!visible(el)) continue;
    let r = el.getBoundingClientRect();
    let viaLabel = false;
    if ((el.type === "checkbox" || el.type === "radio")) {
      const label = el.closest("label") ||
        (el.id && document.querySelector('label[for="' + el.id + '"]'));
      if (label && visible(label)) {
        r = label.getBoundingClientRect();
        viaLabel = true;
      }
    }
    const inlineLink = el.tagName === "A" &&
      !el.classList.contains("btn") && !el.classList.contains("card") &&
      !!el.closest("p, li, td, dd, figcaption");
    interactive.push({
      element: describe(el),
      kind: inlineLink ? "inline-link" : "control",
      width: Math.round(r.width * 10) / 10,
      height: Math.round(r.height * 10) / 10,
      viaLabel,
    });
  }
  // Focusable inventory (track AT): every element Tab could land
  // on, tagged with a proof id the traversal reports back, so the
  // classifier can name anything Tab never reaches. Details are
  // expanded before the audit, so collapsed content counts.
  // Radio groups contribute one Tab stop by HTML rules; the rest
  // are arrow-key reachable and carry that reason as allowlist.
  const focusable = [];
  const radioStops = new Set();
  const radioGroups = new Map();
  for (const el of document.querySelectorAll(
      'input[type="radio"]:not([disabled])')) {
    const key = (el.form ? el.form.id || "form" : "noform") +
      "|" + el.name;
    if (!radioGroups.has(key)) radioGroups.set(key, []);
    radioGroups.get(key).push(el);
  }
  for (const group of radioGroups.values()) {
    radioStops.add(group.find((el) => el.checked) || group[0]);
  }
  let proofSeq = 0;
  for (const el of document.querySelectorAll(selector)) {
    const id = proofSeq++;
    el.dataset.proofId = String(id);
    if (el.disabled) continue;
    const ti = el.getAttribute("tabindex");
    let tabbable = true;
    let reason = null;
    if (ti !== null && parseInt(ti, 10) < 0) {
      tabbable = false;
      reason = "tabindex-negative";
    } else if (el.type === "radio" && !radioStops.has(el)) {
      tabbable = false;
      reason = "radio-group-arrow-keys";
    } else if (!visible(el)) {
      tabbable = false;
      reason = "not-visible";
    }
    focusable.push({ id, element: describe(el), tabbable, reason });
  }
  // Hit-testing: primary controls must actually receive the tap
  // at their center, not sit under a sticky bar or overlay.
  const covered = [];
  const primaries = [...document.querySelectorAll(
    ".btn, button, input[type=submit], input[type=button]")]
    .filter((el) => !el.disabled && visible(el)).slice(0, 40);
  for (const el of primaries) {
    el.scrollIntoView({ block: "center" });
    const r = el.getBoundingClientRect();
    // Sample five points: a sticky bar can cover most of a
    // control while leaving its center exposed.
    const points = [[0.5, 0.5], [0.25, 0.25], [0.75, 0.25],
                    [0.25, 0.75], [0.75, 0.75]];
    for (const [fx, fy] of points) {
      const hit = document.elementFromPoint(
        r.left + r.width * fx, r.top + r.height * fy);
      const ok = hit && (hit === el || el.contains(hit) ||
        (hit.closest && hit.closest("label") &&
         hit.closest("label").contains(el)));
      if (!ok) {
        covered.push({ element: describe(el),
          hit: hit ? describe(hit) : "nothing" });
        break;
      }
    }
  }
  window.scrollTo(0, 0);
  // Blind spots (track AV): content the inventory and Tab
  // traversal cannot see. Shadow DOM and iframes hide their
  // controls from querySelectorAll, canvas controls are pixels,
  // ARIA-role widgets without tabindex never enter the
  // inventory selector, and interactive nodes injected by
  // script after load may appear in states the audit never
  // visits. Each must be allowlisted with a reason in the
  // harness or it is a defect.
  const blindSpots = [];
  for (const el of document.querySelectorAll("body *")) {
    if (el.shadowRoot) {
      blindSpots.push({ kind: "shadow-dom", element: describe(el) });
    }
  }
  for (const el of document.querySelectorAll("iframe, frame")) {
    blindSpots.push({ kind: "iframe",
      element: describe(el) + " src=" +
        (el.getAttribute("src") || "(none)") });
  }
  for (const el of document.querySelectorAll("canvas")) {
    blindSpots.push({ kind: "canvas", element: describe(el) });
  }
  const roleSelector = '[role="button"], [role="link"],' +
    ' [role="menuitem"], [role="tab"], [role="checkbox"],' +
    ' [role="radio"], [role="switch"], [role="slider"],' +
    ' [role="spinbutton"], [role="combobox"], [role="listbox"],' +
    ' [role="option"], [role="treeitem"], [role="gridcell"],' +
    ' [role="textbox"], [role="searchbox"], [role="menu"],' +
    ' [role="menubar"], [role="dialog"], [role="alertdialog"],' +
    ' [contenteditable], [onclick], [draggable="true"]';
  for (const el of document.querySelectorAll(roleSelector)) {
    if (!el.matches(selector)) {
      blindSpots.push({ kind: "aria-role-not-inventoried",
        element: describe(el) });
    }
  }
  for (const item of window.__proofInjected || []) {
    blindSpots.push({ kind: "script-injected-interactive",
      element: item });
  }
  return {
    covered,
    focusable,
    blindSpots,
    radioGroups: [...radioGroups.entries()].map(([key, group]) => ({
      name: key.split("|").slice(1).join("|"),
      options: group.length,
    })),
    bodyText: (document.body.innerText || "").slice(0, 6000),
    url: location.pathname,
    title: document.title,
    innerWidth: vw,
    scrollWidth: document.documentElement.scrollWidth,
    overflow: overflow.map((o) => o.item),
    interactive,
  };
})()`;

const FOCUS_STATE_JS = `(() => {
  const el = document.activeElement;
  if (!el || el === document.body) return null;
  const st = getComputedStyle(el);
  const r = el.getBoundingClientRect();
  let s = el.tagName.toLowerCase();
  if (el.id) s += "#" + el.id;
  const cls = typeof el.className === "string" ? el.className : "";
  if (cls.trim()) s += "." + cls.trim().split(/\\s+/).slice(0, 3).join(".");
  const label = (el.getAttribute("aria-label") || el.textContent || "")
    .trim().replace(/\\s+/g, " ").slice(0, 40);
  let bg = "rgb(255, 255, 255)";
  let node = el.parentElement;
  while (node && node !== document.documentElement) {
    const c = getComputedStyle(node).backgroundColor;
    if (c && c !== "transparent" && !c.endsWith(", 0)")) { bg = c; break; }
    node = node.parentElement;
  }
  return {
    proofId: el.dataset && el.dataset.proofId !== undefined
      ? parseInt(el.dataset.proofId, 10) : null,
    element: s + (label ? " [" + label + "]" : ""),
    outlineStyle: st.outlineStyle,
    outlineWidth: st.outlineWidth,
    outlineColor: st.outlineColor,
    boxShadow: st.boxShadow,
    background: bg,
    inViewport: r.bottom > 0 && r.top < window.innerHeight &&
      r.right > 0 && r.left < window.innerWidth,
    width: Math.round(r.width), height: Math.round(r.height),
  };
})()`;

async function tabTraversal(sessionId, maxTabs) {
  await evaluate(sessionId,
    "window.scrollTo(0, 0); if (document.activeElement)" +
    " document.activeElement.blur(); true");
  const stops = [];
  const seen = new Set();
  for (let i = 0; i < maxTabs; i++) {
    await send("Input.dispatchKeyEvent", {
      type: "keyDown", key: "Tab", code: "Tab",
      windowsVirtualKeyCode: 9, nativeVirtualKeyCode: 9,
    }, sessionId);
    await send("Input.dispatchKeyEvent", {
      type: "keyUp", key: "Tab", code: "Tab",
      windowsVirtualKeyCode: 9, nativeVirtualKeyCode: 9,
    }, sessionId);
    await sleep(15);
    const state = await evaluate(sessionId, FOCUS_STATE_JS);
    if (!state) break;
    // Focus wrapped back to an element already visited: the
    // traversal is complete. Proof ids make this exact even
    // when many controls share a description.
    if (state.proofId !== null && seen.has(state.proofId)) break;
    if (state.proofId !== null) seen.add(state.proofId);
    stops.push(state);
  }
  return stops;
}

/* Radio arrow-key exercise (track AV). The traversal allowlists
 * non-stop radio options as arrow-key reachable; this proves it:
 * focus the group's Tab stop, ArrowDown through every option
 * (focus and checked must move together and wrap to the start),
 * then ArrowUp wraps to the last option and ArrowDown returns.
 * Returns raw steps; the classifier judges the sequence. */
const RADIO_GROUPS_JS = `(() => {
  function visible(el) {
    const st = getComputedStyle(el);
    if (st.display === "none" || st.visibility === "hidden") return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  }
  const groups = new Map();
  for (const el of document.querySelectorAll(
      'input[type="radio"]:not([disabled])')) {
    if (!visible(el)) continue;
    const key = (el.form ? el.form.id || "form" : "noform") +
      "|" + el.name;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(el);
  }
  const entries = [...groups.entries()];
  return {
    totalGroups: entries.length,
    groups: entries.slice(0, 10).map(([key, group]) => ({
      name: key.split("|").slice(1).join("|"),
      optionIds: group.map((el) =>
        parseInt(el.dataset.proofId, 10)),
      values: group.map((el) => el.value),
      checkedIndex: group.findIndex((el) => el.checked),
    })),
  };
})()`;

const RADIO_STATE_JS = `(() => {
  const el = document.activeElement;
  return {
    focusId: el && el.dataset && el.dataset.proofId !== undefined
      ? parseInt(el.dataset.proofId, 10) : null,
    focusChecked: !!(el && el.type === "radio" && el.checked),
  };
})()`;

async function pressKey(sessionId, key, code, vk) {
  await send("Input.dispatchKeyEvent", {
    type: "keyDown", key, code,
    windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk,
  }, sessionId);
  await send("Input.dispatchKeyEvent", {
    type: "keyUp", key, code,
    windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk,
  }, sessionId);
  await sleep(15);
}

async function radioExercise(sessionId) {
  const found = await evaluate(sessionId, RADIO_GROUPS_JS);
  const results = [];
  for (const group of found.groups) {
    const start = group.checkedIndex >= 0 ? group.checkedIndex : 0;
    await evaluate(sessionId,
      "document.querySelector('[data-proof-id=\"" +
      group.optionIds[start] + "\"]').focus(); true");
    const steps = [];
    const record = async (key) => {
      const state = await evaluate(sessionId, RADIO_STATE_JS);
      steps.push({
        key,
        focusIndex: group.optionIds.indexOf(state.focusId),
        focusChecked: state.focusChecked,
      });
    };
    await record("focus");
    // Full ArrowDown cycle back to the start option.
    for (let i = 0; i < group.optionIds.length; i++) {
      await pressKey(sessionId, "ArrowDown", "ArrowDown", 40);
      await record("ArrowDown");
    }
    await pressKey(sessionId, "ArrowUp", "ArrowUp", 38);
    await record("ArrowUp");
    await pressKey(sessionId, "ArrowDown", "ArrowDown", 40);
    await record("ArrowDown");
    // Left/Right are part of the native radio pattern too.
    await pressKey(sessionId, "ArrowRight", "ArrowRight", 39);
    await record("ArrowRight");
    await pressKey(sessionId, "ArrowLeft", "ArrowLeft", 37);
    await record("ArrowLeft");
    results.push({
      name: group.name,
      options: group.optionIds.length,
      startIndex: start,
      steps,
    });
  }
  // Cap is reported, never silent: the classifier fails when
  // groups exist beyond the exercise cap.
  return { groups: results, totalGroups: found.totalGroups };
}

async function auditPage(sessionId, page, viewport) {
  const width = viewport.width;
  const mobile = !!viewport.mobile;
  await send("Emulation.setDeviceMetricsOverride", {
    width, height: viewport.height,
    deviceScaleFactor: viewport.dsf || 1, mobile,
  }, sessionId);
  await send("Emulation.setTouchEmulationEnabled",
    { enabled: mobile }, sessionId);
  await navigate(sessionId, config.base + page.path);
  // Expand every collapsed details section so the inventory and
  // the Tab traversal cover content a keyboard user reaches by
  // opening them (track AT).
  const detailsOpened = await evaluate(sessionId, `(() => {
    let opened = 0;
    for (const el of document.querySelectorAll("details")) {
      if (!el.open) { el.open = true; opened++; }
    }
    return opened;
  })()`);
  const audit = await evaluate(sessionId, AUDIT_JS);
  const tabs = await tabTraversal(sessionId,
    viewport.fullTabs ? 400 : 25);
  // Arrow-key proof for radio groups on full-Tab viewports.
  // Runs before the skip-link activation and the reload that
  // follows it, so the changed checked option is discarded.
  const radio = viewport.fullTabs
    ? await radioExercise(sessionId) : null;
  // Activate the skip link for real: it must move focus to main.
  const skip = await evaluate(sessionId, `(() => {
    const link = document.querySelector(".skip-link");
    if (!link) return null;
    link.focus();
    link.click();
    return {
      href: link.getAttribute("href"),
      activeId: document.activeElement
        ? document.activeElement.id : null,
      hash: location.hash,
    };
  })()`);
  await navigate(sessionId, config.base + page.path);

  // Forced-colors emulation.
  await send("Emulation.setEmulatedMedia", {
    media: "",
    features: [{ name: "forced-colors", value: "active" }],
  }, sessionId);
  await sleep(80);
  const forced = await evaluate(sessionId, `(() => {
    const body = getComputedStyle(document.body);
    const btn = document.querySelector("button, .btn");
    const link = document.querySelector("a[href]");
    const bs = btn ? getComputedStyle(btn) : null;
    const ls = link ? getComputedStyle(link) : null;
    const borderless = [...document.querySelectorAll("button, .btn")]
      .filter((el) => {
        const st = getComputedStyle(el);
        return st.display !== "none" &&
          el.getClientRects().length &&
          (st.borderTopStyle === "none" ||
           st.borderTopWidth === "0px");
      }).length;
    return {
      matches: matchMedia("(forced-colors: active)").matches,
      bodyColor: body.color, bodyBackground: body.backgroundColor,
      buttonBorder: bs ? bs.borderTopStyle + " " + bs.borderTopWidth : null,
      borderlessButtons: borderless,
      linkDecoration: ls ? ls.textDecorationLine : null,
    };
  })()`);
  const forcedTabs = await tabTraversal(sessionId, 6);
  await send("Emulation.setEmulatedMedia",
    { media: "", features: [] }, sessionId);

  // Reduced-motion emulation.
  await send("Emulation.setEmulatedMedia", {
    media: "",
    features: [{ name: "prefers-reduced-motion", value: "reduce" }],
  }, sessionId);
  await sleep(80);
  const motionJs = `(() => {
    const btn = document.querySelector(".btn, button");
    // Scan every element, not one button: keyframe animations and
    // transitions anywhere must collapse under reduced motion.
    let maxMs = 0;
    const parse = (value) => value.split(",").forEach((part) => {
      part = part.trim();
      const n = parseFloat(part);
      if (!isNaN(n)) {
        maxMs = Math.max(maxMs, part.endsWith("ms") ? n : n * 1000);
      }
    });
    const scanAll = %SCAN%;
    for (const el of document.querySelectorAll(
        scanAll ? "body *" : ".btn, button")) {
      const st = getComputedStyle(el);
      parse(st.transitionDuration);
      parse(st.animationDuration);
    }
    return {
      matches: matchMedia("(prefers-reduced-motion: reduce)").matches,
      transitionDuration: btn
        ? getComputedStyle(btn).transitionDuration : null,
      maxDurationMs: Math.round(maxMs * 1000) / 1000,
      scrollBehavior: getComputedStyle(document.documentElement)
        .scrollBehavior,
    };
  })()`.replace("%SCAN%", viewport.motion ? "true" : "false");
  const motion = await evaluate(sessionId, motionJs);
  await send("Emulation.setEmulatedMedia",
    { media: "", features: [] }, sessionId);

  // Print-media emulation.
  await send("Emulation.setEmulatedMedia",
    { media: "print", features: [] }, sessionId);
  await sleep(80);
  const print = await evaluate(sessionId, `(() => {
    const nav = document.querySelector("nav, header nav, .site-nav");
    const identity = document.querySelector(".print-identity");
    const body = getComputedStyle(document.body);
    const qr = document.querySelector(".qr-code");
    return {
      qrWidth: qr && qr.getClientRects().length
        ? Math.round(qr.getBoundingClientRect().width) : null,
      // Rects, not computed display: the nav sits inside the
      // print-hidden topbar, so its own display stays flex while
      // nothing renders.
      navDisplay: nav && nav.getClientRects().length
        ? getComputedStyle(nav).display : "none",
      identityDisplay: identity && identity.getClientRects().length
        ? getComputedStyle(identity).display : "none",
      bodyBackground: body.backgroundColor,
      bodyColor: body.color,
    };
  })()`);
  // QR decode proof (track AT): screenshot the printed QR code
  // under print emulation and decode it from rendered pixels
  // with the vendored jsQR, inside the page. The payload must
  // equal the share link printed beside it.
  let qrDecode = null;
  if (page.name === "share" && viewport.label === "desktop") {
    const spot = await evaluate(sessionId, `(() => {
      const qr = document.querySelector(".qr-code");
      const link = document.querySelector(".share-identity-url a");
      if (!qr || !link) return null;
      qr.scrollIntoView({ block: "center" });
      const r = qr.getBoundingClientRect();
      // Screenshot clip coordinates are document-relative, not
      // viewport-relative, so add the scroll offset.
      return {
        x: r.left + window.scrollX, y: r.top + window.scrollY,
        width: r.width, height: r.height,
        expected: link.href,
      };
    })()`);
    if (spot) {
      const shot = await send("Page.captureScreenshot", {
        format: "png",
        captureBeyondViewport: true,
        clip: {
          x: spot.x, y: spot.y,
          width: spot.width, height: spot.height, scale: 3,
        },
      }, sessionId);
      fs.writeFileSync(path.join(config.outDir, "share-qr.png"),
        Buffer.from(shot.data, "base64"));
      await evaluate(sessionId, JSQR_SOURCE + "\ntrue");
      const payload = await evaluate(sessionId, `(async () => {
        const img = new Image();
        img.src = "data:image/png;base64,${shot.data}";
        await img.decode();
        const canvas = document.createElement("canvas");
        canvas.width = img.naturalWidth;
        canvas.height = img.naturalHeight;
        const ctx = canvas.getContext("2d");
        ctx.drawImage(img, 0, 0);
        const data = ctx.getImageData(
          0, 0, canvas.width, canvas.height);
        const code = window.jsQR(
          data.data, canvas.width, canvas.height);
        return {
          payload: code ? code.data : null,
          width: canvas.width, height: canvas.height,
        };
      })()`);
      qrDecode = { ...payload, expected: spot.expected };
    }
  }
  await send("Emulation.setEmulatedMedia",
    { media: "", features: [] }, sessionId);

  let screenshot = null;
  if (config.screenshotDir) {
    const shot = await send("Page.captureScreenshot",
      { format: "png" }, sessionId);
    screenshot = page.name + "-" + viewport.label + ".png";
    fs.writeFileSync(path.join(config.screenshotDir, screenshot),
      Buffer.from(shot.data, "base64"));
  }

  let pdf = null;
  if (page.pdf && viewport.label === "desktop") {
    const res = await send("Page.printToPDF", {
      printBackground: true, preferCSSPageSize: true,
    }, sessionId);
    const bytes = Buffer.from(res.data, "base64");
    const file = page.name + "-chromium.pdf";
    fs.writeFileSync(path.join(config.outDir, file), bytes);
    pdf = { file, bytes: bytes.length };
  }

  return { page: page.name, width, viewport: viewport.label,
           fullTabs: !!viewport.fullTabs, detailsOpened,
           audit, tabs, radio, skip, forced,
           forcedTabs, motion, print, qrDecode, screenshot, pdf };
}

async function main() {
  ws = new WebSocket(config.browserWs);
  await new Promise((resolve, reject) => {
    ws.addEventListener("open", resolve, { once: true });
    ws.addEventListener("error", reject, { once: true });
  });
  ws.addEventListener("message", (event) => {
    const msg = JSON.parse(event.data);
    if (msg.id && pending.has(msg.id)) {
      const { resolve, reject, method } = pending.get(msg.id);
      pending.delete(msg.id);
      if (msg.error) reject(new Error(method + ": " +
        JSON.stringify(msg.error)));
      else resolve(msg.result || {});
    }
  });

  const { targetId } = await send("Target.createTarget",
    { url: "about:blank" });
  const { sessionId } = await send("Target.attachToTarget",
    { targetId, flatten: true });
  await send("Page.enable", {}, sessionId);
  await send("Runtime.enable", {}, sessionId);
  // Blind-spot observer (track AV): record interactive nodes
  // script injects after the load event. Parser-inserted and
  // synchronous content is inventoried by the audit itself;
  // post-load injection can appear in states the audit never
  // visits, so it must be allowlisted with a reason.
  await send("Page.addScriptToEvaluateOnNewDocument", {
    source: `(() => {
      window.__proofInjected = [];
      const selector = "a[href], button, input, select," +
        " textarea, summary, [tabindex], [role='button']," +
        " [role='link'], [contenteditable]";
      let loaded = false;
      window.addEventListener("load", () => { loaded = true; });
      const describe = (el) => {
        let s = el.tagName.toLowerCase();
        if (el.id) s += "#" + el.id;
        const label = (el.getAttribute("aria-label") ||
          el.textContent || "").trim()
          .replace(/\\s+/g, " ").slice(0, 48);
        return label ? s + " [" + label + "]" : s;
      };
      const record = (node) => {
        if (!loaded || node.nodeType !== 1) return;
        const hits = [];
        if (node.matches && node.matches(selector)) hits.push(node);
        if (node.querySelectorAll) {
          hits.push(...node.querySelectorAll(selector));
        }
        for (const el of hits) {
          const item = describe(el);
          if (!window.__proofInjected.includes(item) &&
              window.__proofInjected.length < 20) {
            window.__proofInjected.push(item);
          }
        }
      };
      new MutationObserver((mutations) => {
        for (const mutation of mutations) {
          for (const node of mutation.addedNodes) record(node);
          // Attribute changes can make an existing node
          // interactive without adding anything.
          if (loaded && mutation.type === "attributes" &&
              mutation.target.matches &&
              mutation.target.matches(selector)) {
            record(mutation.target);
          }
        }
      }).observe(document, {
        childList: true, subtree: true, attributes: true,
        attributeFilter: ["tabindex", "role", "contenteditable",
          "hidden", "disabled", "href"],
      });
    })();`,
  }, sessionId);

  const viewportsFor = (page) => config.viewports.filter(
    (v) => !page.viewports || page.viewports.includes(v.label));
  const results = [];
  for (const page of config.pages.filter((p) => !p.auth && !p.auth2)) {
    for (const viewport of viewportsFor(page)) {
      console.error("audit " + page.name + " @" + viewport.label);
      results.push(await auditPage(sessionId, page, viewport));
    }
  }

  // Log in through the real form so authenticated pages render.
  await send("Emulation.setDeviceMetricsOverride", {
    width: 1280, height: 900, deviceScaleFactor: 1, mobile: false,
  }, sessionId);
  await navigate(sessionId, config.base + "/login");
  await evaluate(sessionId, `(() => {
    document.querySelector('[name="username"]').value =
      ${JSON.stringify(config.username)};
    document.querySelector('[name="password"]').value =
      ${JSON.stringify(config.password)};
    document.querySelector("form").requestSubmit();
    return true;
  })()`);
  let afterLogin = "/login";
  for (let i = 0; i < 50 && afterLogin.startsWith("/login"); i++) {
    await sleep(100);
    afterLogin = await evaluate(sessionId, "location.pathname");
  }
  if (afterLogin.startsWith("/login")) {
    throw new Error("login failed, still on " + afterLogin);
  }

  for (const page of config.pages.filter((p) => p.auth)) {
    for (const viewport of viewportsFor(page)) {
      console.error("audit " + page.name + " @" + viewport.label);
      results.push(await auditPage(sessionId, page, viewport));
    }
  }

  // Second account with no datasets: empty-state pages.
  if (config.pages.some((p) => p.auth2)) {
    await navigate(sessionId, config.base + "/");
    await evaluate(sessionId, `(() => {
      const form = document.querySelector(
        'form[action$="/logout"], form[action="/logout"]');
      if (form) form.requestSubmit();
      return !!form;
    })()`);
    // Wait until the logout actually lands (form gone), or the
    // in-flight logout can clear the second login's session.
    for (let i = 0; i < 50; i++) {
      const loggedOut = await evaluate(sessionId,
        "!document.querySelector('form[action$=logout]')");
      if (loggedOut) break;
      await sleep(100);
    }
    await navigate(sessionId, config.base + "/login");
    await evaluate(sessionId, `(() => {
      document.querySelector('[name="username"]').value =
        ${JSON.stringify(config.username2)};
      document.querySelector('[name="password"]').value =
        ${JSON.stringify(config.password)};
      document.querySelector("form").requestSubmit();
      return true;
    })()`);
    let after2 = "/login";
    for (let i = 0; i < 50 && after2.startsWith("/login"); i++) {
      await sleep(100);
      after2 = await evaluate(sessionId, "location.pathname");
    }
    if (after2.startsWith("/login")) {
      throw new Error("second login failed, still on " + after2);
    }
    for (const page of config.pages.filter((p) => p.auth2)) {
      for (const viewport of viewportsFor(page)) {
        console.error("audit " + page.name + " @" + viewport.label);
        results.push(await auditPage(sessionId, page, viewport));
      }
    }
  }
  const version = await send("Browser.getVersion", {});
  console.log(JSON.stringify({ browser: version.product, results }));
  ws.close();
}

main().catch((err) => {
  console.error("driver failed: " + err.message);
  process.exit(1);
});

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
const eventWaiters = new Map();
let ws;

function waitEvent(method, timeoutMs) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(
      () => reject(new Error("timed out waiting for " + method)),
      timeoutMs || 10000);
    if (!eventWaiters.has(method)) eventWaiters.set(method, []);
    eventWaiters.get(method).push((params) => {
      clearTimeout(timer);
      resolve(params);
    });
  });
}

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
  // Non-pixel invariants (track JF, threads-uiux report):
  // clipped text and text contrast. These survive intentional
  // restyles where pixel diffs turn into bulk-accept. Only
  // elements carrying their own direct text are judged, so a
  // container is never blamed for a child. Form fields are
  // exempt from clipping: their value scrolls by design.
  // Disabled controls are exempt from contrast (WCAG inactive
  // component exception); backgrounds with an image or
  // gradient layer cannot be judged from computed style and
  // are skipped, never guessed.
  const clippedText = [];
  const textContrast = [];
  // Caps and skips must fail visibly (track JF review): a
  // truncated or skipped audit is incomplete, never a pass.
  let clippedTruncated = 0;
  let contrastTruncated = 0;
  let contrastSkippedBackground = 0;
  const contrastSeen = new Set();
  function directText(el) {
    for (const node of el.childNodes) {
      if (node.nodeType === 3 && node.textContent.trim()) return true;
    }
    return false;
  }
  function alphaOf(color) {
    const m = /rgba?\\(\\s*[\\d.]+[, ]\\s*[\\d.]+[, ]\\s*[\\d.]+(?:[,/]\\s*([\\d.]+%?))?\\s*\\)/
      .exec(color || "");
    if (!m) return 1;
    if (m[1] === undefined) return 1;
    return m[1].endsWith("%") ? parseFloat(m[1]) / 100
      : parseFloat(m[1]);
  }
  for (const el of document.querySelectorAll("body *")) {
    if (el.namespaceURI !== "http://www.w3.org/1999/xhtml") continue;
    if (!visible(el) || clipped(el) || !directText(el)) continue;
    const st = getComputedStyle(el);
    if (st.opacity === "0") continue;
    if (!/^(INPUT|TEXTAREA|SELECT|OPTION)$/.test(el.tagName)) {
      const clipX = /^(hidden|clip)$/.test(st.overflowX) &&
        el.scrollWidth > el.clientWidth + 1;
      const clipY = /^(hidden|clip)$/.test(st.overflowY) &&
        el.scrollHeight > el.clientHeight + 1;
      // Ellipsis with the full text in title is a designed
      // truncation a person can still read in full.
      const title = (el.getAttribute("title") || "").trim();
      const designed = st.textOverflow === "ellipsis" && title &&
        title === (el.textContent || "").trim()
          .replace(/\s+/g, " ");
      if ((clipX || clipY) && !designed) {
        if (clippedText.length >= 12) clippedTruncated++;
        else clippedText.push({
          element: describe(el),
          axis: clipX && clipY ? "both" : clipX ? "x" : "y",
          scrollWidth: el.scrollWidth, clientWidth: el.clientWidth,
          scrollHeight: el.scrollHeight,
          clientHeight: el.clientHeight,
        });
      }
    }
    if (el.closest("[disabled], [aria-disabled='true']")) continue;
    const layers = [];
    let node = el;
    let judgeable = true;
    while (node && node !== document.documentElement) {
      const nst = getComputedStyle(node);
      if (nst.backgroundImage && nst.backgroundImage !== "none") {
        judgeable = false;
        break;
      }
      const bg = nst.backgroundColor;
      if (bg && alphaOf(bg) > 0) {
        layers.push(bg);
        if (alphaOf(bg) >= 1) break;
      }
      node = node.parentElement;
    }
    if (!judgeable) { contrastSkippedBackground++; continue; }
    if (!layers.length) continue;
    const fontSize = parseFloat(st.fontSize) || 16;
    const fontWeight = parseInt(st.fontWeight, 10) || 400;
    // Ancestor opacity blends text toward the background;
    // carry the product so the classifier composites it.
    let opacity = 1;
    for (let n = el; n && n !== document.documentElement;
         n = n.parentElement) {
      opacity *= parseFloat(getComputedStyle(n).opacity) || 0;
    }
    const key = [st.color, layers.join("|"), fontSize,
      fontWeight, opacity].join(";");
    if (contrastSeen.has(key)) continue;
    contrastSeen.add(key);
    if (textContrast.length >= 60) contrastTruncated++;
    else textContrast.push({
      element: describe(el), color: st.color, layers,
      fontSize, fontWeight, opacity,
    });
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
    clippedText,
    textContrast,
    clippedTruncated,
    contrastTruncated,
    contrastSkippedBackground,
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
    // Wait for focus to actually move: on a loaded runner a
    // fixed 15ms read can return the previous stop, which the
    // cycle check below would mistake for a completed walk.
    let state = null;
    for (let w = 0; w < 50; w++) {
      await sleep(15);
      state = await evaluate(sessionId, FOCUS_STATE_JS);
      if (!state) break;
      if (state.proofId === null || !seen.has(state.proofId)) break;
      if (stops.length && state.element !==
          stops[stops.length - 1].element) break;
    }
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
    // Enter only activates buttons and links when the event
    // carries its text, as a real keyboard sends.
    text: key === "Enter" ? "\r" : undefined,
    windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk,
  }, sessionId);
  await send("Input.dispatchKeyEvent", {
    type: "keyUp", key, code,
    windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk,
  }, sessionId);
  await sleep(15);
}

/* Shift+Tab (track AZ): real modifier key events, as a
 * keyboard user sends them. */
async function pressShiftTab(sessionId) {
  await send("Input.dispatchKeyEvent", {
    type: "keyDown", key: "Shift", code: "ShiftLeft",
    windowsVirtualKeyCode: 16, nativeVirtualKeyCode: 16,
    modifiers: 8,
  }, sessionId);
  await send("Input.dispatchKeyEvent", {
    type: "keyDown", key: "Tab", code: "Tab",
    windowsVirtualKeyCode: 9, nativeVirtualKeyCode: 9,
    modifiers: 8,
  }, sessionId);
  await send("Input.dispatchKeyEvent", {
    type: "keyUp", key: "Tab", code: "Tab",
    windowsVirtualKeyCode: 9, nativeVirtualKeyCode: 9,
    modifiers: 8,
  }, sessionId);
  await send("Input.dispatchKeyEvent", {
    type: "keyUp", key: "Shift", code: "ShiftLeft",
    windowsVirtualKeyCode: 16, nativeVirtualKeyCode: 16,
  }, sessionId);
  await sleep(15);
}

async function pressCtrlA(sessionId) {
  await send("Input.dispatchKeyEvent", {
    type: "keyDown", key: "a", code: "KeyA",
    windowsVirtualKeyCode: 65, nativeVirtualKeyCode: 65,
    modifiers: 2,
  }, sessionId);
  await send("Input.dispatchKeyEvent", {
    type: "keyUp", key: "a", code: "KeyA",
    windowsVirtualKeyCode: 65, nativeVirtualKeyCode: 65,
    modifiers: 2,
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


/* Accessibility-tree capture (track AW). Roles and accessible
 * names for primary controls, straight from Chromium's tree:
 * what a screen reader would announce, not what the markup
 * intends. The classifier fails on missing or duplicate names. */
const AX_ROLES = new Set([
  "button", "link", "textbox", "combobox", "checkbox", "radio",
  "switch", "slider", "spinbutton", "searchbox", "menuitem",
  "tab",
]);

async function axTree(sessionId) {
  await send("Accessibility.enable", {}, sessionId);
  const res = await send("Accessibility.getFullAXTree", {}, sessionId);
  const controls = [];
  for (const node of res.nodes || []) {
    if (node.ignored) continue;
    const role = node.role && node.role.value;
    if (!AX_ROLES.has(role)) continue;
    controls.push({
      role,
      name: ((node.name && node.name.value) || "").trim(),
    });
  }
  return controls;
}

/* Keyboard-only task completion (track AW). One account walks
 * the core loop with nothing but Tab, Shift+Tab, arrows, Space,
 * Enter, and typing: sign in, create a dataset from a vendor
 * template, add a contract column with the add-row button,
 * save, upload a file through the file picker, read the run
 * result, create a share link, and revoke it. Focus is asserted
 * after every step. Navigation to the starting page is the one
 * non-keyboard act, like opening the site. Each step records
 * ok/detail/focus; the classifier judges completeness. */
const FOCUS_INFO_JS = `(() => {
  const el = document.activeElement;
  if (!el || el === document.body) return { tag: "body" };
  return {
    tag: el.tagName.toLowerCase(),
    id: el.id || "",
    name: el.getAttribute("name") || "",
    type: el.getAttribute("type") || "",
    text: (el.textContent || "").trim().replace(/\\s+/g, " ")
      .slice(0, 60),
    ariaLabel: el.getAttribute("aria-label") || "",
    value: "value" in el ? String(el.value).slice(0, 80) : "",
    href: el.getAttribute("href") || "",
  };
})()`;

async function focusInfo(sessionId) {
  return evaluate(sessionId, FOCUS_INFO_JS);
}

async function tabUntil(sessionId, testExpr, maxTabs) {
  const limit = maxTabs || 220;
  for (let tabs = 0; tabs <= limit; tabs++) {
    const hit = await evaluate(sessionId,
      "(() => { const el = document.activeElement;" +
      " return !!el && el !== document.body && (" +
      testExpr + "); })()");
    if (hit) {
      return { found: true, tabs, focus: await focusInfo(sessionId) };
    }
    await pressKey(sessionId, "Tab", "Tab", 9);
  }
  return { found: false, tabs: limit,
           focus: await focusInfo(sessionId) };
}

async function typeText(sessionId, text) {
  for (const ch of text) {
    await send("Input.dispatchKeyEvent", {
      type: "keyDown", key: ch, text: ch,
    }, sessionId);
    await send("Input.dispatchKeyEvent", {
      type: "keyUp", key: ch,
    }, sessionId);
  }
  await sleep(30);
}

async function waitFor(sessionId, expr, timeoutMs) {
  const deadline = Date.now() + (timeoutMs || 10000);
  let value = null;
  while (Date.now() < deadline) {
    try {
      value = await evaluate(sessionId, expr);
    } catch (err) {
      // Mid-navigation documents can lack a body; keep waiting.
      value = null;
    }
    if (value) return value;
    await sleep(100);
  }
  return value;
}

async function waitPath(sessionId, pattern, timeoutMs) {
  const deadline = Date.now() + (timeoutMs || 10000);
  let path = "";
  while (Date.now() < deadline) {
    path = await evaluate(sessionId, "location.pathname");
    if (new RegExp(pattern).test(path)) return path;
    await sleep(100);
  }
  return path;
}

async function keyboardTask(sessionId) {
  const steps = [];
  const step = async (name, ok, detail) => {
    steps.push({ name, ok: !!ok, detail: detail || "",
                 focus: await focusInfo(sessionId) });
    if (!ok) throw new Error(name + ": " + detail);
  };
  try {
    await send("Emulation.setDeviceMetricsOverride", {
      width: 1280, height: 900, deviceScaleFactor: 1,
      mobile: false,
    }, sessionId);
    // Sign out of the audit account by keyboard first.
    await navigate(sessionId, config.base + "/");
    let hit = await tabUntil(sessionId,
      'el.tagName === "BUTTON" && el.textContent.trim() === "Log out"');
    await step("find-log-out", hit.found,
      "tabbed " + hit.tabs + " stops");
    await pressKey(sessionId, "Enter", "Enter", 13);
    const loggedOut = await waitFor(sessionId,
      "!document.querySelector('form[action$=logout]')");
    await step("log-out", loggedOut, "logout form gone");

    // Sign in as the task account, keyboard only.
    await navigate(sessionId, config.base + "/login");
    hit = await tabUntil(sessionId, 'el.id === "username"');
    await step("focus-username", hit.found,
      "tabbed " + hit.tabs + " stops");
    await typeText(sessionId, config.taskUsername);
    await pressKey(sessionId, "Tab", "Tab", 9);
    let focus = await focusInfo(sessionId);
    await step("tab-to-password", focus.id === "password",
      "focus on " + (focus.id || focus.tag));
    await typeText(sessionId, config.password);
    hit = await tabUntil(sessionId,
      'el.tagName === "BUTTON" && el.type === "submit"');
    await step("focus-log-in", hit.found,
      "tabbed " + hit.tabs + " stops");
    await pressKey(sessionId, "Enter", "Enter", 13);
    let path = await waitPath(sessionId, "^/$");
    const dash = await waitFor(sessionId,
      "document.body && document.body.innerText" +
      ".includes('New dataset')");
    await step("sign-in", path === "/" && dash,
      "landed on " + path);

    // Create a dataset from a vendor template.
    hit = await tabUntil(sessionId,
      'el.tagName === "A" && el.getAttribute("href") === "/datasets/new"');
    await step("focus-new-dataset", hit.found,
      "tabbed " + hit.tabs + " stops");
    await pressKey(sessionId, "Enter", "Enter", 13);
    path = await waitPath(sessionId, "^/datasets/new$");
    await step("open-builder", path === "/datasets/new",
      "landed on " + path);
    hit = await tabUntil(sessionId, 'el.id === "template_pick"');
    await step("focus-template", hit.found,
      "tabbed " + hit.tabs + " stops");
    const arrows = await evaluate(sessionId, `(() => {
      const sel = document.getElementById("template_pick");
      const target = [...sel.options].findIndex(
        (o) => o.value === "quickbooks-customers");
      return target - sel.selectedIndex;
    })()`);
    for (let i = 0; i < Math.abs(arrows); i++) {
      await pressKey(sessionId,
        arrows > 0 ? "ArrowDown" : "ArrowUp",
        arrows > 0 ? "ArrowDown" : "ArrowUp", arrows > 0 ? 40 : 38);
    }
    focus = await focusInfo(sessionId);
    await step("pick-template",
      focus.value === "quickbooks-customers",
      "select value " + focus.value);
    await pressKey(sessionId, "Tab", "Tab", 9);
    focus = await focusInfo(sessionId);
    await step("tab-to-variant",
      focus.id === "template_variant_pick",
      "focus on " + (focus.id || focus.tag));
    await pressKey(sessionId, "ArrowDown", "ArrowDown", 40);
    focus = await focusInfo(sessionId);
    await step("pick-required-only", focus.value === "required",
      "variant " + focus.value);
    hit = await tabUntil(sessionId,
      'el.tagName === "BUTTON" && ' +
      'el.textContent.trim() === "Use this template"');
    await step("focus-use-template", hit.found,
      "tabbed " + hit.tabs + " stops");
    await pressKey(sessionId, "Enter", "Enter", 13);
    await waitFor(sessionId,
      "document.body.innerText.includes('draft to review')");
    const draft = await evaluate(sessionId, `(() => ({
      rows: document.querySelectorAll("#columns .col-row").length,
      heading: document.body.innerText
        .includes("draft to review"),
    }))()`);
    await step("template-draft",
      draft.rows === 1 && draft.heading,
      draft.rows + " column rows, draft heading " + draft.heading);

    // Name it, add a column with the add-row button, save.
    hit = await tabUntil(sessionId, 'el.id === "dataset_name"');
    await step("focus-dataset-name", hit.found,
      "tabbed " + hit.tabs + " stops");
    await typeText(sessionId, "Keyboard proof dataset");
    hit = await tabUntil(sessionId, 'el.id === "add-col"');
    await step("focus-add-column", hit.found,
      "tabbed " + hit.tabs + " stops");
    await pressKey(sessionId, " ", "Space", 32);
    await sleep(150);
    const added = await evaluate(sessionId, `(() => {
      const rows = document.querySelectorAll("#columns .col-row");
      const live = document.getElementById("builder-live");
      return {
        rows: rows.length,
        focusInNewRow: rows.length > 1 &&
          rows[rows.length - 1].contains(document.activeElement),
        focusName: document.activeElement
          ? document.activeElement.getAttribute("name") : null,
        announced: live ? live.textContent.trim() : "",
        polite: live ? live.getAttribute("aria-live") : null,
      };
    })()`);
    await step("add-column",
      added.rows === 2 && added.focusInNewRow &&
        added.focusName === "col_name" && !!added.announced &&
        added.polite === "polite",
      added.rows + " rows, focus " + added.focusName +
        " in new row " + added.focusInNewRow +
        ", announced " + JSON.stringify(added.announced));
    await typeText(sessionId, "proof_note");
    focus = await focusInfo(sessionId);
    await step("name-new-column", focus.value === "proof_note",
      "column name value " + focus.value);
    hit = await tabUntil(sessionId,
      'el.tagName === "BUTTON" && el.name === "action" && ' +
      'el.value === "save"');
    await step("focus-save", hit.found,
      "tabbed " + hit.tabs + " stops");
    await pressKey(sessionId, "Enter", "Enter", 13);
    path = await waitPath(sessionId, "^/datasets/\\d+$");
    const saved = await waitFor(sessionId,
      "document.body && document.body.innerText" +
      ".includes('Keyboard proof dataset')");
    await step("save-dataset",
      /^\/datasets\/\d+$/.test(path) && saved,
      "landed on " + path);

    // Upload a file through the keyboard-opened file picker.
    hit = await tabUntil(sessionId, 'el.id === "csv_file"');
    await step("focus-file-input", hit.found,
      "tabbed " + hit.tabs + " stops");
    await send("Page.setInterceptFileChooserDialog",
      { enabled: true }, sessionId);
    const chooser = waitEvent("Page.fileChooserOpened", 10000);
    await pressKey(sessionId, "Enter", "Enter", 13);
    const opened = await chooser;
    // Page.handleFileChooser is absent in this headless shell;
    // setting the files on the chooser's input node is the
    // supported equivalent of picking in the dialog.
    await send("DOM.setFileInputFiles", {
      files: [config.taskCsv],
      backendNodeId: opened.backendNodeId,
    }, sessionId);
    await send("Page.setInterceptFileChooserDialog",
      { enabled: false }, sessionId);
    await sleep(150);
    const picked = await evaluate(sessionId, `(() => {
      const input = document.getElementById("csv_file");
      return input && input.files.length === 1
        ? input.files[0].name : "";
    })()`);
    await step("pick-file", picked.endsWith(".csv"),
      "picked " + (picked || "nothing"));
    hit = await tabUntil(sessionId,
      'el.tagName === "BUTTON" && ' +
      'el.textContent.trim() === "Run check"');
    await step("focus-run-check", hit.found,
      "tabbed " + hit.tabs + " stops");
    await pressKey(sessionId, "Enter", "Enter", 13);
    path = await waitPath(sessionId, "^/runs/\\d+$");
    await waitFor(sessionId,
      "!!document.querySelector('.score-banner')");
    const result = await evaluate(sessionId, `(() => {
      const banner = document.querySelector(".score-banner");
      return banner ? banner.textContent.trim()
        .replace(/\\s+/g, " ") : "";
    })()`);
    await step("read-run-result",
      /^\/runs\/\d+$/.test(path) &&
        /\d+\.\d+\/100/.test(result) && result.includes("Pass"),
      "landed on " + path + ", banner " +
        JSON.stringify(result.slice(0, 60)));

    // Create a share link, then revoke it.
    hit = await tabUntil(sessionId,
      'el.tagName === "BUTTON" && ' +
      'el.textContent.trim() === "Create share link"');
    await step("focus-create-share", hit.found,
      "tabbed " + hit.tabs + " stops");
    await pressKey(sessionId, "Enter", "Enter", 13);
    await waitFor(sessionId,
      "!!document.getElementById('new-share-url')");
    const shareUrl = await evaluate(sessionId, `(() => {
      const input = document.getElementById("new-share-url");
      return input ? input.value : "";
    })()`);
    focus = await focusInfo(sessionId);
    await step("create-share-link",
      shareUrl.includes("/share/") &&
        focus.id === "new-share-url",
      "share URL shown once, focus on " +
        (focus.id || focus.tag));
    hit = await tabUntil(sessionId,
      'el.tagName === "BUTTON" && ' +
      'el.textContent.trim().startsWith("Revoke")');
    await step("focus-revoke", hit.found,
      "tabbed " + hit.tabs + " stops");
    await pressKey(sessionId, "Enter", "Enter", 13);
    await waitFor(sessionId,
      "document.body.innerText.includes('Revoked')");
    const revoked = await evaluate(sessionId, `(() => ({
      status: document.body.innerText.includes("Revoked"),
      revokeButtons: [...document.querySelectorAll("button")]
        .filter((b) => b.textContent.trim()
          .startsWith("Revoke")).length,
    }))()`);
    focus = await focusInfo(sessionId);
    await step("revoke-share-link",
      revoked.status && revoked.revokeButtons === 0 &&
        focus.id === "share-heading",
      "status Revoked " + revoked.status +
        ", revoke buttons left " + revoked.revokeButtons +
        ", focus on " + (focus.id || focus.tag));
  } catch (err) {
    steps.push({ name: "task-aborted", ok: false,
                 detail: err.message, focus: null });
  }
  return { steps };
}

/* Crisis-state traversal (track BD): expired-form, lockout,
 * and draft-banner states get the same forward Tab inventory,
 * Shift+Tab reverse mirror, and tab-stop bound as audited
 * pages. Runs AUDIT_JS first so proof ids exist, then walks
 * forward and backwards through the first stops. */
async function crisisAudit(sessionId, name) {
  await evaluate(sessionId, AUDIT_JS);
  // Start from the first inventoried stop: blurring a focused
  // heading leaves the sequential starting point mid-page, and
  // headless Tab past the last stop exits to body instead of
  // wrapping, so a mid-page start misses the recovery links.
  await evaluate(sessionId,
    "(() => { const el = document.querySelector(" +
    "'[data-proof-id=\"0\"]'); if (el) el.focus(); " +
    "return true; })()");
  const tabs = await tabTraversal(sessionId, 400);
  // Full reverse walk from the last stop (track BD reviewer
  // fix): the first-12 mirror left later controls untested.
  const forward = tabs.map((t) => t.proofId)
    .filter((id) => id !== null);
  let reverse = null;
  if (forward.length >= 3) {
    // Start the reverse walk at the second-to-last stop:
    // Shift+Tab from the wrapped first stop exits to body in
    // headless Chrome instead of wrapping to the last stop.
    await evaluate(sessionId,
      "document.querySelector('[data-proof-id=\"" +
      forward[forward.length - 2] + "\"]').focus(); true");
    const backward = [forward[forward.length - 2]];
    for (let i = 0; i < forward.length - 2; i++) {
      await pressShiftTab(sessionId);
      const state = await evaluate(sessionId, FOCUS_STATE_JS);
      backward.push(state ? state.proofId : null);
    }
    reverse = { forward, backward };
  }
  return {
    name, tabStops: tabs.length, reverse,
    elements: tabs.map((t) => t.element),
  };
}

/* Keyboard failure recovery (track AZ). The messy paths a
 * keyboard user actually hits: wrong password, a builder
 * validation error, a failed check with a warning to
 * acknowledge, and a session expiring mid-builder with the
 * draft restored after re-login. Focus is asserted after
 * every step, same as the happy-path task. */
/* True server-side invalidation (track BC): sign in over
 * plain HTTP as the same user (a second session, like
 * another device) and change the password there. The
 * session_version bump rejects this browser's session on
 * its next request even though its cookie is untouched,
 * which cookie clearing cannot prove. */
async function rotatePasswordElsewhere(username, current, next) {
  let cookie = "";
  const capture = (res) => {
    const set = res.headers.getSetCookie
      ? res.headers.getSetCookie() : [];
    for (const line of set) {
      const pair = line.split(";")[0];
      const name = pair.split("=")[0];
      cookie = cookie.split("; ")
        .filter((c) => c && !c.startsWith(name + "="))
        .concat(pair).join("; ");
    }
  };
  const csrfOf = (html) =>
    (html.match(/name="csrf_token" value="([^"]+)"/) || [])[1];
  const get = async (path) => {
    const res = await fetch(config.base + path,
      { headers: cookie ? { Cookie: cookie } : {} });
    capture(res);
    return res.text();
  };
  const post = async (path, fields) => {
    const res = await fetch(config.base + path, {
      method: "POST", redirect: "manual",
      headers: { Cookie: cookie,
        "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams(fields),
    });
    capture(res);
    return { status: res.status, text: await res.text() };
  };
  let html = await get("/login");
  await post("/login", { username, password: current,
    csrf_token: csrfOf(html) });
  html = await get("/account");
  const res = await post("/account/password", {
    current_password: current, new_password: next,
    confirm_password: next, csrf_token: csrfOf(html),
  });
  return res.status === 200 &&
    res.text.includes("Password changed");
}

async function keyboardRecovery(sessionId) {
  const steps = [];
  const crisis = [];
  const step = async (name, ok, detail) => {
    steps.push({ name, ok: !!ok, detail: detail || "",
                 focus: await focusInfo(sessionId) });
    if (!ok) throw new Error(name + ": " + detail);
  };
  try {
    await send("Emulation.setDeviceMetricsOverride", {
      width: 1280, height: 900, deviceScaleFactor: 1,
      mobile: false,
    }, sessionId);

    // Wrong password: error summary takes focus, the
    // username survives, and the summary link jumps to the
    // password field.
    await navigate(sessionId, config.base + "/login");
    let hit = await tabUntil(sessionId, 'el.id === "username"');
    await typeText(sessionId, config.taskUsername);
    await pressKey(sessionId, "Tab", "Tab", 9);
    await typeText(sessionId, "wrong-password-proof");
    hit = await tabUntil(sessionId,
      'el.tagName === "BUTTON" && el.type === "submit"');
    await pressKey(sessionId, "Enter", "Enter", 13);
    await waitFor(sessionId,
      "!!document.getElementById('error-summary')");
    await sleep(150);
    let state = await evaluate(sessionId, `(() => ({
      focusId: document.activeElement
        ? document.activeElement.id : "",
      username: document.getElementById("username").value,
      summary: document.getElementById("error-summary")
        .textContent.replace(/\\s+/g, " ").trim(),
    }))()`);
    await step("wrong-password",
      state.focusId === "error-summary" &&
        state.username === config.taskUsername &&
        state.summary.includes("Wrong username or password"),
      "focus " + state.focusId + ", username kept " +
        JSON.stringify(state.username));
    hit = await tabUntil(sessionId,
      'el.tagName === "A" && el.getAttribute("href") === "#password"');
    await pressKey(sessionId, "Enter", "Enter", 13);
    await sleep(150);
    let focus = await focusInfo(sessionId);
    await step("error-summary-link", hit.found &&
      focus.id === "password",
      "tabbed " + hit.tabs + " stops, focus on " +
        (focus.id || focus.tag));
    await typeText(sessionId, config.password);
    hit = await tabUntil(sessionId,
      'el.tagName === "BUTTON" && el.type === "submit"');
    await pressKey(sessionId, "Enter", "Enter", 13);
    let path = await waitPath(sessionId, "^/$");
    await step("fix-password", path === "/",
      "landed on " + path);

    // Failed check: read the failure, follow the manage
    // link, acknowledge the warning by keyboard.
    await navigate(sessionId,
      config.base + "/runs/" + config.recoveryRunId);
    const banner = await evaluate(sessionId, `(() => {
      const el = document.querySelector(".score-banner");
      return el ? el.textContent.trim()
        .replace(/\\s+/g, " ") : "";
    })()`);
    await step("open-failed-run",
      banner.includes("Fail") &&
        banner.includes("/100"),
      "banner " + JSON.stringify(banner.slice(0, 60)));
    hit = await tabUntil(sessionId,
      'el.tagName === "A" && el.textContent.trim() === ' +
      '"Manage warning acknowledgements"');
    await step("focus-manage-acknowledgements", hit.found,
      "tabbed " + hit.tabs + " stops");
    await pressKey(sessionId, "Enter", "Enter", 13);
    path = await waitPath(sessionId,
      "^/datasets/" + config.recoveryDatasetId + "$");
    hit = await tabUntil(sessionId,
      'el.tagName === "BUTTON" && ' +
      'el.textContent.trim() === "Acknowledge"');
    await pressKey(sessionId, "Enter", "Enter", 13);
    await waitFor(sessionId,
      "[...document.querySelectorAll('.badge')]" +
      ".some((b) => b.textContent.trim() === 'acknowledged')");
    await sleep(150);
    state = await evaluate(sessionId, `(() => ({
      focusId: document.activeElement
        ? document.activeElement.id : "",
      badge: [...document.querySelectorAll(".badge")]
        .some((b) => b.textContent.trim() === "acknowledged"),
      ackButtons: [...document.querySelectorAll("button")]
        .filter((b) => b.textContent.trim() === "Acknowledge")
        .length,
      error: (document.querySelector(".error") || {})
        .textContent || "",
      path: location.pathname + location.hash,
    }))()`);
    await step("acknowledge-warning",
      path === "/datasets/" + config.recoveryDatasetId &&
        hit.found && state.badge && state.ackButtons === 1 &&
        state.focusId === "warning-acknowledgements",
      "badge " + state.badge + ", acknowledge buttons left " +
        state.ackButtons + ", focus on " + state.focusId +
        ", path " + state.path + ", error " +
        JSON.stringify(state.error.trim().slice(0, 120)));

    // Builder validation error: duplicate column name.
    await navigate(sessionId, config.base + "/datasets/new");
    hit = await tabUntil(sessionId, 'el.id === "dataset_name"');
    await pressCtrlA(sessionId);
    await typeText(sessionId, "Recovery builder");
    hit = await tabUntil(sessionId, 'el.id === "add-col"');
    await pressKey(sessionId, " ", "Space", 32);
    await sleep(150);
    await typeText(sessionId, "order_id");
    hit = await tabUntil(sessionId,
      'el.tagName === "BUTTON" && el.name === "action" && ' +
      'el.value === "save"');
    await pressKey(sessionId, "Enter", "Enter", 13);
    await waitFor(sessionId,
      "!!document.getElementById('error-summary')");
    await sleep(150);
    state = await evaluate(sessionId, `(() => {
      const summary = document.getElementById("error-summary");
      const link = summary.querySelector("a");
      return {
        focusId: document.activeElement
          ? document.activeElement.id : "",
        text: summary.textContent.replace(/\\s+/g, " ").trim(),
        href: link ? link.getAttribute("href") : "",
      };
    })()`);
    await step("builder-duplicate-column",
      state.focusId === "error-summary" &&
        state.text.includes("listed twice") &&
        /^#col-name-\d+$/.test(state.href),
      "focus " + state.focusId + ", link " + state.href +
        ", summary " + JSON.stringify(state.text.slice(0, 80)));
    const targetId = state.href.slice(1);
    hit = await tabUntil(sessionId,
      'el.tagName === "A" && el.getAttribute("href") === ' +
      JSON.stringify(state.href));
    await pressKey(sessionId, "Enter", "Enter", 13);
    await sleep(150);
    focus = await focusInfo(sessionId);
    await step("error-link-to-field", hit.found &&
      focus.id === targetId && focus.value === "order_id",
      "focus on " + focus.id + " value " +
        JSON.stringify(focus.value));
    await pressCtrlA(sessionId);
    await typeText(sessionId, "recovery_note");
    hit = await tabUntil(sessionId,
      'el.tagName === "BUTTON" && el.name === "action" && ' +
      'el.value === "save"');
    await pressKey(sessionId, "Enter", "Enter", 13);
    path = await waitPath(sessionId, "^/datasets/\\d+$");
    await step("fix-duplicate-column",
      /^\/datasets\/\d+$/.test(path),
      "landed on " + path);

    // Session expiry mid-builder: draft survives, re-login
    // returns to the builder, Restore puts the work back.
    await navigate(sessionId, config.base + "/datasets/new");
    hit = await tabUntil(sessionId, 'el.id === "dataset_name"');
    await pressCtrlA(sessionId);
    await typeText(sessionId, "Recovery draft dataset");
    await sleep(800);
    const drafted = await evaluate(sessionId, `(() => {
      const keys = Object.keys(localStorage)
        .filter((k) => k.startsWith("datawatch-builder-draft:"));
      return keys.some((k) =>
        localStorage.getItem(k)
          .includes("Recovery draft dataset"));
    })()`);
    await step("draft-before-expiry", drafted,
      "draft in localStorage " + drafted);
    await send("Network.enable", {}, sessionId);
    await send("Network.clearBrowserCookies", {}, sessionId);
    await navigate(sessionId, config.base + "/datasets/new");
    path = await evaluate(sessionId, "location.pathname");
    const search = await evaluate(sessionId, "location.search");
    await step("session-expired",
      path === "/login" &&
        decodeURIComponent(search).includes("/datasets/new"),
      "landed on " + path + search);
    hit = await tabUntil(sessionId, 'el.id === "username"');
    await typeText(sessionId, config.taskUsername);
    await pressKey(sessionId, "Tab", "Tab", 9);
    await typeText(sessionId, config.password);
    hit = await tabUntil(sessionId,
      'el.tagName === "BUTTON" && el.type === "submit"');
    await pressKey(sessionId, "Enter", "Enter", 13);
    path = await waitPath(sessionId, "^/datasets/new$");
    await step("relogin", path === "/datasets/new",
      "landed on " + path);
    hit = await tabUntil(sessionId,
      'el.tagName === "BUTTON" && ' +
      'el.textContent.trim() === "Restore draft"');
    await pressKey(sessionId, "Enter", "Enter", 13);
    await sleep(200);
    state = await evaluate(sessionId, `(() => ({
      name: document.getElementById("dataset_name").value,
      focusId: document.activeElement
        ? document.activeElement.id : "",
    }))()`);
    await step("restore-draft", hit.found &&
      state.name === "Recovery draft dataset" &&
      state.focusId === "dataset_name",
      "dataset name " + JSON.stringify(state.name) +
        ", focus on " + state.focusId);
    // Track BC: true expiry and lockout paths. The helpers
    // below reuse the same keyboard acts as the steps above.
    const keyboardLogin = async (username, password) => {
      await tabUntil(sessionId, 'el.id === "username"');
      await pressCtrlA(sessionId);
      await typeText(sessionId, username);
      await pressKey(sessionId, "Tab", "Tab", 9);
      await pressCtrlA(sessionId);
      await typeText(sessionId, password);
      await tabUntil(sessionId,
        'el.tagName === "BUTTON" && el.type === "submit"');
      await pressKey(sessionId, "Enter", "Enter", 13);
    };
    const clearCookies = async () => {
      await send("Network.enable", {}, sessionId);
      await send("Network.clearBrowserCookies", {}, sessionId);
    };
    const draftState = () => evaluate(sessionId, `(() => ({
      banner: !!document.querySelector(
        'section[aria-label="Unsaved builder draft"]'),
      name: (document.getElementById("dataset_name") || {})
        .value || "",
      keys: Object.keys(localStorage).filter((k) =>
        k.startsWith("datawatch-builder-draft:")),
    }))()`);
    const restoreDraft = async () => {
      const found = await tabUntil(sessionId,
        'el.tagName === "BUTTON" && ' +
        'el.textContent.trim() === "Restore draft"');
      await pressKey(sessionId, "Enter", "Enter", 13);
      await sleep(250);
      const after = await evaluate(sessionId, `(() => ({
        name: document.getElementById("dataset_name").value,
        focusId: document.activeElement
          ? document.activeElement.id : "",
      }))()`);
      return { found: found.found, ...after };
    };

    // True server-side invalidation mid-builder: the
    // password changes in a second session, this browser's
    // cookie stays intact, and the next builder request is
    // rejected by the server, not by a missing cookie.
    const rotated = config.password + "-rotated-proof";
    await pressCtrlA(sessionId);
    await typeText(sessionId, "True expiry draft");
    await sleep(800);
    let draftedBc = await evaluate(sessionId, `(() =>
      Object.keys(localStorage)
        .filter((k) => k.startsWith("datawatch-builder-draft:"))
        .some((k) => localStorage.getItem(k)
          .includes("True expiry draft")))()`);
    await step("draft-before-invalidation", draftedBc,
      "draft in localStorage " + draftedBc);
    const rotatedOk = await rotatePasswordElsewhere(
      config.taskUsername, config.password, rotated);
    const cookieJar = await send("Network.getCookies",
      { urls: [config.base] }, sessionId);
    const cookieIntact = (cookieJar.cookies || [])
      .some((c) => c.name === "session" && c.value);
    await navigate(sessionId, config.base + "/datasets/new");
    path = await evaluate(sessionId, "location.pathname");
    const nextSearch = await evaluate(sessionId,
      "location.search");
    const signedOutNotice = await evaluate(sessionId,
      "document.body.textContent.includes(" +
      "'You were signed out')");
    await step("true-session-invalidated",
      rotatedOk && cookieIntact && path === "/login" &&
        signedOutNotice &&
        decodeURIComponent(nextSearch)
          .includes("/datasets/new"),
      "password rotated elsewhere " + rotatedOk +
        ", session cookie intact " + cookieIntact +
        ", signed-out notice " + signedOutNotice +
        ", landed on " + path + nextSearch);
    await keyboardLogin(config.taskUsername, rotated);
    path = await waitPath(sessionId, "^/datasets/new$");
    await step("relogin-after-invalidation",
      path === "/datasets/new", "landed on " + path);
    let restored = await restoreDraft();
    await step("restore-after-invalidation",
      restored.found &&
        restored.name === "True expiry draft" &&
        restored.focusId === "dataset_name",
      "dataset name " + JSON.stringify(restored.name) +
        ", focus on " + restored.focusId);

    // Different user, same browser, no logout (the shared
    // computer case): the draft is keyed to its owner, so
    // the next user is never offered it, and it is still
    // there when the owner returns.
    await sleep(700);
    await clearCookies();
    await navigate(sessionId, config.base + "/login");
    await keyboardLogin(config.username2, config.password);
    path = await waitPath(sessionId, "^/$");
    await navigate(sessionId, config.base + "/datasets/new");
    await sleep(300);
    state = await draftState();
    const ownerKey = state.keys.some((k) =>
      k.includes(":" + config.taskUsername + ":"));
    await step("different-user-no-draft",
      path === "/" && !state.banner &&
        state.name !== "True expiry draft" && ownerKey,
      "banner offered " + state.banner + ", builder name " +
        JSON.stringify(state.name) +
        ", owner draft kept " + ownerKey);
    await clearCookies();
    await navigate(sessionId,
      config.base + "/login?next=/datasets/new");
    await keyboardLogin(config.taskUsername, rotated);
    path = await waitPath(sessionId, "^/datasets/new$");
    restored = await restoreDraft();
    await step("owner-draft-still-offered",
      path === "/datasets/new" && restored.found &&
        restored.name === "True expiry draft",
      "dataset name " + JSON.stringify(restored.name));

    // The 48-hour boundary, both sides: just inside is
    // offered, just past is discarded and deleted.
    await sleep(700);
    const ageDraft = (msAgo) => evaluate(sessionId, `(() => {
      const key = "datawatch-builder-draft:" +
        ${JSON.stringify(config.taskUsername)} +
        ":/datasets/new";
      const raw = localStorage.getItem(key);
      if (!raw) return false;
      const draft = JSON.parse(raw);
      draft.saved_at = new Date(Date.now() - ${msAgo})
        .toISOString();
      localStorage.setItem(key, JSON.stringify(draft));
      return true;
    })()`);
    let aged = await ageDraft(48 * 3600 * 1000 - 5 * 60 * 1000);
    await navigate(sessionId, config.base + "/datasets/new");
    await sleep(300);
    state = await draftState();
    await step("draft-inside-48h", aged && state.banner,
      "banner offered at 47h55m " + state.banner);
    crisis.push(await crisisAudit(sessionId, "draft-banner"));
    aged = await ageDraft(48 * 3600 * 1000 + 5 * 60 * 1000);
    await navigate(sessionId, config.base + "/datasets/new");
    await sleep(300);
    state = await draftState();
    await step("draft-past-48h-discarded",
      aged && !state.banner &&
        !state.keys.some((k) =>
          k.includes(":" + config.taskUsername + ":")),
      "banner offered at 48h05m " + state.banner +
        ", draft keys left " + state.keys.length);

    // Stale CSRF: the token no longer matches the session
    // (form sat open past its lifetime). The submit must
    // land on a focused, plain-language expired-form page,
    // and the typed work must come back through the draft.
    hit = await tabUntil(sessionId, 'el.id === "dataset_name"');
    await pressCtrlA(sessionId);
    await typeText(sessionId, "Stale form draft");
    await sleep(800);
    await evaluate(sessionId, `(() => {
      document.querySelector(
        '#contract-builder input[name="csrf_token"]')
        .value = "stale-token-proof";
      return true;
    })()`);
    hit = await tabUntil(sessionId,
      'el.tagName === "BUTTON" && el.name === "action" && ' +
      'el.value === "save"');
    await pressKey(sessionId, "Enter", "Enter", 13);
    await waitFor(sessionId,
      "!!document.getElementById('error-heading')");
    await sleep(200);
    state = await evaluate(sessionId, `(() => ({
      focusId: document.activeElement
        ? document.activeElement.id : "",
      heading: document.getElementById("error-heading")
        .textContent.trim(),
      body: document.body.textContent
        .replace(/\\s+/g, " "),
    }))()`);
    await step("stale-csrf-message",
      state.focusId === "error-heading" &&
        state.heading === "That form has expired" &&
        state.body.includes("nothing changed") &&
        state.body.includes("builder draft"),
      "focus " + state.focusId + ", heading " +
        JSON.stringify(state.heading));
    crisis.push(await crisisAudit(sessionId, "expired-form"));
    hit = await tabUntil(sessionId,
      'el.tagName === "A" && el.textContent.trim() === ' +
      '"Return to your datasets"');
    await pressKey(sessionId, "Enter", "Enter", 13);
    path = await waitPath(sessionId, "^/$");
    hit = await tabUntil(sessionId,
      'el.tagName === "A" && ' +
      'el.getAttribute("href") === "/datasets/new"');
    await pressKey(sessionId, "Enter", "Enter", 13);
    path = await waitPath(sessionId, "^/datasets/new$");
    restored = await restoreDraft();
    hit = await tabUntil(sessionId,
      'el.tagName === "BUTTON" && el.name === "action" && ' +
      'el.value === "save"');
    await pressKey(sessionId, "Enter", "Enter", 13);
    path = await waitPath(sessionId, "^/datasets/\\d+$");
    await step("stale-csrf-recovery",
      restored.found &&
        restored.name === "Stale form draft" &&
        /^\/datasets\/\d+$/.test(path),
      "restored " + JSON.stringify(restored.name) +
        ", saved to " + path);

    // Clone double submit (track BF): posting the same
    // clone form twice (double click, or a retry after the
    // success response was lost) must land on the one clone
    // the first submit created, and the already-saved
    // notice must take focus so keyboard users hear why.
    const cloneReplay = await evaluate(sessionId, `(async () => {
      const form = document.querySelector(
        'form[action$="/clone"]');
      if (!form) return { error: "no clone form" };
      const body = new URLSearchParams(new FormData(form));
      // redirect manual yields an opaque response in the
      // browser (status 0, no Location), so follow the
      // redirect and read the final URL instead.
      const post = () => fetch(form.action, {
        method: "POST", body,
        headers: { "Content-Type":
          "application/x-www-form-urlencoded" },
      }).then((res) => {
        const url = new URL(res.url);
        return {
          status: res.status,
          location: url.pathname + url.search,
        };
      });
      const first = await post();
      const second = await post();
      return { first, second };
    })()`);
    await step("clone-double-submit-replay",
      cloneReplay.first && cloneReplay.second &&
        cloneReplay.first.location &&
        cloneReplay.second.location.split("?")[0] ===
          cloneReplay.first.location.split("?")[0] &&
        cloneReplay.second.location.includes(
          "notice=already-"),
      JSON.stringify(cloneReplay));
    if (cloneReplay.second && cloneReplay.second.location) {
      await navigate(sessionId,
        config.base + cloneReplay.second.location);
      await waitFor(sessionId,
        "document.activeElement && " +
        "document.activeElement.id === 'page-notice'");
      state = await evaluate(sessionId, `(() => ({
        focusId: document.activeElement
          ? document.activeElement.id : "",
        notice: (document.getElementById("page-notice") || {})
          .textContent || "",
      }))()`);
    } else {
      state = { focusId: "", notice: "" };
    }
    await step("replay-notice-focus",
      state.focusId === "page-notice" &&
        state.notice.includes("no duplicate"),
      "focus " + state.focusId + ", notice " +
        JSON.stringify(state.notice.slice(0, 60)));

    // Login lockout: five wrong passwords lock the
    // (account, address) pair; even the correct password
    // is refused with a focused, plain message, the reset
    // link is reachable by keyboard, and another account
    // still signs in from the same browser.
    await navigate(sessionId, config.base + "/");
    hit = await tabUntil(sessionId,
      'el.tagName === "BUTTON" && ' +
      'el.textContent.trim() === "Log out"');
    await pressKey(sessionId, "Enter", "Enter", 13);
    await waitFor(sessionId,
      "!document.querySelector('form[action$=logout]')");
    await navigate(sessionId, config.base + "/login");
    for (let attempt = 0; attempt < 5; attempt++) {
      await tabUntil(sessionId, 'el.id === "username"');
      await pressCtrlA(sessionId);
      await typeText(sessionId, config.lockoutUsername);
      await pressKey(sessionId, "Tab", "Tab", 9);
      await pressCtrlA(sessionId);
      await typeText(sessionId, "wrong-password-proof");
      await tabUntil(sessionId,
        'el.tagName === "BUTTON" && el.type === "submit"');
      await pressKey(sessionId, "Enter", "Enter", 13);
      await waitFor(sessionId,
        "!!document.getElementById('error-summary')");
      await sleep(150);
    }
    await tabUntil(sessionId, 'el.id === "password"');
    await pressCtrlA(sessionId);
    await typeText(sessionId, config.password);
    await tabUntil(sessionId,
      'el.tagName === "BUTTON" && el.type === "submit"');
    await pressKey(sessionId, "Enter", "Enter", 13);
    await waitFor(sessionId,
      "!!document.getElementById('error-summary')");
    // app.js focuses the summary on load; under load that
    // can land after the element exists, so wait for the
    // focus itself, not a fixed sleep.
    await waitFor(sessionId,
      "document.activeElement && " +
      "document.activeElement.id === 'error-summary'");
    state = await evaluate(sessionId, `(() => ({
      focusId: document.activeElement
        ? document.activeElement.id : "",
      username: document.getElementById("username").value,
      summary: document.getElementById("error-summary")
        .textContent.replace(/\\s+/g, " ").trim(),
      path: location.pathname,
    }))()`);
    await step("login-lockout-message",
      state.path === "/login" &&
        state.focusId === "error-summary" &&
        state.username === config.lockoutUsername &&
        state.summary.includes(
          "Too many failed login attempts") &&
        state.summary.includes("15 minutes"),
      "focus " + state.focusId + ", summary " +
        JSON.stringify(state.summary.slice(0, 90)));
    crisis.push(await crisisAudit(sessionId, "lockout"));
    hit = await tabUntil(sessionId,
      'el.tagName === "A" && el.textContent.trim() === ' +
      '"Forgot your password?"');
    await pressKey(sessionId, "Enter", "Enter", 13);
    path = await waitPath(sessionId, "^/password-reset$");
    const resetBody = await evaluate(sessionId,
      "document.body.textContent.replace(/\\s+/g, ' ')");
    await step("lockout-reset-link",
      hit.found && path === "/password-reset" &&
        resetBody.includes("Reset your password"),
      "landed on " + path);
    await navigate(sessionId, config.base + "/login");
    await keyboardLogin(config.taskUsername, rotated);
    path = await waitPath(sessionId, "^/$");
    await step("lockout-other-account-signs-in",
      path === "/", "landed on " + path);

    // Admin displacement (track BS): type in the reply box,
    // restore the older parked version, and prove the typed
    // text was parked instead of lost. Exercises the app.js
    // carry-field matching in a real browser.
    await navigate(sessionId, config.base + "/");
    hit = await tabUntil(sessionId,
      'el.tagName === "BUTTON" && ' +
      'el.textContent.trim() === "Log out"');
    await pressKey(sessionId, "Enter", "Enter", 13);
    await waitFor(sessionId,
      "!document.querySelector('form[action$=logout]')");
    await navigate(sessionId, config.base + "/login");
    await keyboardLogin(config.adminUsername, config.password);
    path = await waitPath(sessionId, "^/$");
    await navigate(sessionId, config.base + "/admin/support");
    await sleep(300);
    // Track CV: a second real conversation (track CS)
    // sits below the main thread, and its restore
    // buttons are the next tab stops after the main
    // note box. Scope every displacement predicate to
    // the main section, or tabbing forward restores
    // the second thread's version and the typed text
    // in the main boxes is never parked.
    const inMainSection =
      '(() => { const section = ' +
      'el.closest("section[data-conversation]"); ' +
      'const head = section ? ' +
      'section.querySelector("h2") : null; ' +
      'return !!head && head.textContent.trim() === ' +
      '"Proof support thread"; })()';
    hit = await tabUntil(sessionId,
      'el.tagName === "TEXTAREA" && el.name === "body" && ' +
      'el.closest("form").action.includes("/reply") && ' +
      inMainSection);
    await pressCtrlA(sessionId);
    await typeText(sessionId, "Typed in the reply box, unparked.");
    // Cross-kind (track BU): unsaved note text must park
    // too when a reply version is restored.
    hit = await tabUntil(sessionId,
      'el.tagName === "TEXTAREA" && el.name === "body" && ' +
      'el.closest("form").action.includes("/note") && ' +
      inMainSection);
    await pressCtrlA(sessionId);
    await typeText(sessionId, "Typed in the note box, unparked.");
    hit = await tabUntil(sessionId,
      'el.tagName === "BUTTON" && el.textContent.trim() === ' +
      '"Restore this version instead" && ' +
      '(el.getAttribute("aria-label") || "")' +
      '.startsWith("Restore reply version") && ' +
      inMainSection);
    await pressKey(sessionId, "Enter", "Enter", 13);
    await waitFor(sessionId,
      "document.body.textContent.includes(" +
      "'nothing you typed was lost')");
    state = await evaluate(sessionId, `(() => {
      const sections = Array.from(document.querySelectorAll(
        "section[data-conversation]"));
      const main = sections.find((section) => {
        const head = section.querySelector("h2");
        return head && head.textContent.trim() ===
          "Proof support thread";
      });
      const reply = main ? main.querySelector(
        'form[action*="/reply"] textarea[name="body"]')
        : null;
      return {
        body: document.body.textContent.replace(/\\s+/g, " "),
        reply: reply ? reply.value : "",
      };
    })()`);
    await step("admin-displacement-parked",
      state.body.includes("nothing you typed was lost") &&
        state.body.includes(
          "Typed in the reply box, unparked.") &&
        state.body.includes(
          "Typed in the note box, unparked.") &&
        state.body.includes(
          "reply box and the note box") &&
        state.reply === "Older parked reply version.",
      "reply box " + JSON.stringify(state.reply) +
        " typed-present " + state.body.includes(
          "Typed in the reply box, unparked.") +
        " notice " + state.body.includes(
          "nothing you typed was lost"));

    // Stale paste (track BW): paste the reply box text
    // into the preserve field, then clear the box. The
    // unchanged paste must clear itself with a status
    // line, so it is not parked again as a stale version.
    // Track CX: the note draft block renders before the
    // reply block (drafts order by kind), so the first
    // preserve summary in the main section belongs to
    // the note restore form. Opening that one leaves
    // the reply carry inside a closed disclosure, never
    // tabbable, and the paste below lands nowhere.
    // Pick the summary whose own form holds the reply
    // carry field.
    hit = await tabUntil(sessionId,
      'el.tagName === "SUMMARY" && ' +
      'el.textContent.includes("preserve text") && ' +
      '!!el.closest("form") && !!el.closest("form")' +
      '.querySelector("[data-current-body=\\"reply\\"]") && ' +
      inMainSection);
    const summaryHit = hit.found;
    await pressKey(sessionId, "Enter", "Enter", 13);
    hit = await tabUntil(sessionId,
      'el.tagName === "TEXTAREA" && ' +
      'el.getAttribute("data-current-body") === "reply" && ' +
      inMainSection);
    const carryHit = hit.found;
    await typeText(sessionId, "Older parked reply version.");
    // The paste must actually sit in the carry field,
    // with no status line yet, before the box clear:
    // an empty carry afterwards is then proof the
    // stale-paste guard cleared it, not that the paste
    // never landed.
    state = await evaluate(sessionId, `(() => {
      const sections = Array.from(document.querySelectorAll(
        "section[data-conversation]"));
      const main = sections.find((section) => {
        const head = section.querySelector("h2");
        return head && head.textContent.trim() ===
          "Proof support thread";
      });
      const carry = main ? main.querySelector(
        '[data-current-body="reply"]') : null;
      const carryForm = carry
        ? carry.closest("form") : null;
      const status = carryForm ? carryForm.querySelector(
        "[data-carry-status]") : null;
      // Track DB: sibling note form status, captured
      // before the clear so the step can prove the
      // reply clear left it unchanged.
      const sibling = main ? main.querySelector(
        '[data-current-body="note"]') : null;
      const siblingForm = sibling
        ? sibling.closest("form") : null;
      const siblingStatus = siblingForm
        ? siblingForm.querySelector(
          "[data-carry-status]") : null;
      // Sentinel: an empty sibling status staying
      // empty would prove nothing, so plant known
      // text the reply clear must not disturb.
      if (siblingStatus) {
        siblingStatus.textContent = "Sibling sentinel.";
      }
      return {
        carry: carry ? carry.value : "missing",
        status: status ? status.textContent : "",
        siblingStatus: siblingStatus
          ? siblingStatus.textContent : "missing",
        siblingValue: sibling ? sibling.value : "missing",
      };
    })()`);
    const siblingStatusBefore = state.siblingStatus;
    const siblingValueBefore = state.siblingValue;
    const pasteReady =
      state.carry === "Older parked reply version." &&
      state.status === "" &&
      siblingStatusBefore !== "missing";
    hit = await tabUntil(sessionId,
      'el.tagName === "TEXTAREA" && el.name === "body" && ' +
      'el.closest("form").action.includes("/reply") && ' +
      inMainSection);
    await pressCtrlA(sessionId);
    await pressKey(sessionId, "Backspace", "Backspace", 8);
    await sleep(100);
    state = await evaluate(sessionId, `(() => {
      const sections = Array.from(document.querySelectorAll(
        "section[data-conversation]"));
      const main = sections.find((section) => {
        const head = section.querySelector("h2");
        return head && head.textContent.trim() ===
          "Proof support thread";
      });
      const carry = main ? main.querySelector(
        '[data-current-body="reply"]') : null;
      const carryForm = carry
        ? carry.closest("form") : null;
      const status = carryForm ? carryForm.querySelector(
        "[data-carry-status]") : null;
      // Track CZ: the status line must be visible, not
      // only present in the DOM: rendered box with
      // height, not display:none or visibility:hidden.
      // The preserve disclosure is open in this step,
      // so a hidden status would mean the operator
      // never sees why the paste cleared.
      const style = status
        ? getComputedStyle(status) : null;
      // Track DD: the status must be rendered and
      // reachable in the viewport, not only present
      // in the DOM. The
      // operator just cleared the reply box, which can
      // leave the status above the fold; scroll it
      // into view the way the operator would, then
      // require real intersection. The pre-scroll
      // reading is reported in the step detail.
      const intersects = (r) => !!r && r.bottom > 0 &&
        r.top < window.innerHeight && r.right > 0 &&
        r.left < window.innerWidth;
      const statusInViewportBefore = status
        ? intersects(status.getBoundingClientRect())
        : false;
      if (status && !statusInViewportBefore) {
        status.scrollIntoView({ block: "nearest" });
      }
      const rect = status
        ? status.getBoundingClientRect() : null;
      const sibling = main ? main.querySelector(
        '[data-current-body="note"]') : null;
      const siblingForm = sibling
        ? sibling.closest("form") : null;
      const siblingStatus = siblingForm
        ? siblingForm.querySelector(
          "[data-carry-status]") : null;
      return {
        carry: carry ? carry.value : "missing",
        status: status ? status.textContent : "",
        siblingStatus: siblingStatus
          ? siblingStatus.textContent : "missing",
        siblingValue: sibling ? sibling.value : "missing",
        statusVisible: !!rect && rect.height > 0 &&
          rect.width > 0 && style.display !== "none" &&
          style.visibility !== "hidden" &&
          Number(style.opacity) > 0,
        statusInViewportBefore,
        statusInViewport: intersects(rect),
      };
    })()`);
    await step("admin-stale-paste-cleared",
      summaryHit && carryHit && pasteReady &&
        state.carry === "" && state.statusVisible &&
        state.statusInViewport &&
        state.siblingStatus === siblingStatusBefore &&
        state.siblingValue === siblingValueBefore &&
        state.status.includes(
          "Paste cleared because the reply box was cleared"),
      "summary-hit " + summaryHit +
        " carry-hit " + carryHit +
        " paste-ready " + pasteReady +
        " carry " + JSON.stringify(state.carry) +
        " status " + JSON.stringify(state.status) +
        " sibling-status " +
        JSON.stringify(state.siblingStatus) +
        " status-visible " + state.statusVisible +
        " status-in-viewport " +
        state.statusInViewport +
        " (before scroll " +
        state.statusInViewportBefore + ")");

    // Clear propagation and cross-form sync (track BZ):
    // the seeded discarded version gives this conversation
    // two reply preserve fields, one in the discarded undo
    // form and one in the message restore form. Clearing
    // one must clear the other, and a paste left only in
    // the discarded form must still be parked when the
    // restore button in the message form is clicked.
    await evaluate(sessionId,
      "document.querySelectorAll('details')" +
      ".forEach((d) => { d.open = true; }); true");
    const focusReplyCarry = async (index) => {
      await evaluate(sessionId,
        "(() => { const mainId = Array.from(document" +
        ".querySelectorAll('section[data-conversation]'))" +
        ".find((section) => { const head =" +
        "section.querySelector('h2'); return head &&" +
        "head.textContent.trim() ===" +
        "'Proof support thread'; })" +
        ".getAttribute('data-conversation');" +
        "document.querySelectorAll(" +
        "'[data-conversation=\"' + mainId + '\"] " +
        "[data-current-body=\"reply\"]')[" + index +
        "].focus(); return true; })()");
    };
    await focusReplyCarry(0);
    await typeText(sessionId, "Paste to clear everywhere.");
    await focusReplyCarry(1);
    await typeText(sessionId, "Paste to clear everywhere.");
    // Both fields must be distinct forms holding the
    // paste before the clear, or the step proves nothing.
    state = await evaluate(sessionId, `(() => {
      const mainId = Array.from(document.querySelectorAll(
        "section[data-conversation]")).find((section) => {
        const head = section.querySelector("h2");
        return head && head.textContent.trim() ===
          "Proof support thread";
      }).getAttribute("data-conversation");
      const carries = document.querySelectorAll(
        '[data-conversation="' + mainId +
        '"] [data-current-body="reply"]');
      return {
        count: carries.length,
        values: Array.from(carries).map((c) => c.value),
        actions: Array.from(carries).map((c) => {
          const form = c.closest("form");
          return form ? form.getAttribute("action") : "";
        }),
      };
    })()`);
    const distinctForms = state.count === 2 &&
      state.values.every(
        (v) => v === "Paste to clear everywhere.") &&
      state.actions[0].includes("draft-undiscard") &&
      state.actions[1].includes("draft-restore");
    await focusReplyCarry(0);
    await pressCtrlA(sessionId);
    await pressKey(sessionId, "Backspace", "Backspace", 8);
    await sleep(100);
    state = await evaluate(sessionId, `(() => {
      const mainId = Array.from(document.querySelectorAll(
        "section[data-conversation]")).find((section) => {
        const head = section.querySelector("h2");
        return head && head.textContent.trim() ===
          "Proof support thread";
      }).getAttribute("data-conversation");
      const carries = document.querySelectorAll(
        '[data-conversation="' + mainId +
        '"] [data-current-body="reply"]');
      return {
        count: carries.length,
        values: Array.from(carries).map((c) => c.value),
      };
    })()`);
    await step("admin-clear-propagation",
      distinctForms && state.count === 2 &&
        state.values.every((v) => v === ""),
      "reply carry values " +
        JSON.stringify(state.values));
    // Run-unique token, present only in the discarded
    // form's field before submit: after navigation it can
    // only appear on the page as a parked draft version.
    const syncToken = "Cross-form paste " + Date.now() + ".";
    await focusReplyCarry(0);
    await typeText(sessionId, syncToken);
    state = await evaluate(sessionId, `(() => {
      const mainId = Array.from(document.querySelectorAll(
        "section[data-conversation]")).find((section) => {
        const head = section.querySelector("h2");
        return head && head.textContent.trim() ===
          "Proof support thread";
      }).getAttribute("data-conversation");
      const carries = document.querySelectorAll(
        '[data-conversation="' + mainId +
        '"] [data-current-body="reply"]');
      const reply = document.querySelector(
        '[data-conversation="' + mainId +
        '"] form[action*="/reply"] ' +
        'textarea[name="body"]');
      return {
        source: carries[0] ? carries[0].value : "missing",
        destination: carries[1] ? carries[1].value : "missing",
        reply: reply ? reply.value : "missing",
      };
    })()`);
    const syncReady = state.source === syncToken &&
      state.destination === "" && state.reply === "";
    hit = await tabUntil(sessionId,
      'el.tagName === "BUTTON" && el.textContent.trim() === ' +
      '"Restore this version instead" && ' +
      '(el.getAttribute("aria-label") || "")' +
      '.startsWith("Restore reply version") && ' +
      inMainSection);
    await pressKey(sessionId, "Enter", "Enter", 13);
    await waitFor(sessionId,
      "document.body.textContent.includes(" +
      "'nothing you typed was lost')");
    state = await evaluate(sessionId, `(() => {
      const main = Array.from(document.querySelectorAll(
        "section[data-conversation]")).find((section) => {
        const head = section.querySelector("h2");
        return head && head.textContent.trim() ===
          "Proof support thread";
      });
      const reply = main ? main.querySelector(
        'form[action*="/reply"] textarea[name="body"]')
        : null;
      return {
        body: document.body.textContent.replace(/\\s+/g, " "),
        reply: reply ? reply.value : "",
      };
    })()`);
    await step("admin-cross-form-sync",
      syncReady && state.body.includes(syncToken) &&
        state.body.includes("nothing you typed was lost") &&
        state.reply !== "" && state.reply !== syncToken,
      "reply box " + JSON.stringify(state.reply) +
        " paste-present " + state.body.includes(syncToken));

    // Distinct paste rescue (track CB): clearing one
    // preserve field must not erase a different paste in
    // the sibling field, and submitting with two distinct
    // pastes must park both as versions.
    await evaluate(sessionId,
      "document.querySelectorAll('details')" +
      ".forEach((d) => { d.open = true; }); true");
    await focusReplyCarry(0);
    await typeText(sessionId, "First distinct paste.");
    await focusReplyCarry(1);
    await typeText(sessionId, "Second distinct paste.");
    state = await evaluate(sessionId, `(() => {
      const mainId = Array.from(document.querySelectorAll(
        "section[data-conversation]")).find((section) => {
        const head = section.querySelector("h2");
        return head && head.textContent.trim() ===
          "Proof support thread";
      }).getAttribute("data-conversation");
      const carries = document.querySelectorAll(
        '[data-conversation="' + mainId +
        '"] [data-current-body="reply"]');
      return {
        count: carries.length,
        values: Array.from(carries).map((c) => c.value),
      };
    })()`);
    const distinctReady = state.count === 2 &&
      state.values[0] === "First distinct paste." &&
      state.values[1] === "Second distinct paste.";
    await focusReplyCarry(0);
    await pressCtrlA(sessionId);
    await pressKey(sessionId, "Backspace", "Backspace", 8);
    await sleep(100);
    state = await evaluate(sessionId, `(() => {
      const mainId = Array.from(document.querySelectorAll(
        "section[data-conversation]")).find((section) => {
        const head = section.querySelector("h2");
        return head && head.textContent.trim() ===
          "Proof support thread";
      }).getAttribute("data-conversation");
      const carries = document.querySelectorAll(
        '[data-conversation="' + mainId +
        '"] [data-current-body="reply"]');
      const form = carries[0]
        ? carries[0].closest("form") : null;
      const status = form
        ? form.querySelector("[data-carry-status]") : null;
      return {
        values: Array.from(carries).map((c) => c.value),
        status: status ? status.textContent : "",
      };
    })()`);
    await step("admin-distinct-clear-kept",
      distinctReady && state.values[0] === "" &&
        state.values[1] === "Second distinct paste." &&
        state.status.includes(
          "will be saved " +
          "as its own version when you continue"),
      "reply carry values " +
        JSON.stringify(state.values) +
        " status " + JSON.stringify(state.status));
    // Run-unique tokens, one per form, both non-empty and
    // different at submit: both can only appear after
    // navigation as parked draft versions.
    const tokenA = "Distinct paste A " + Date.now() + ".";
    const tokenB = "Distinct paste B " + Date.now() + ".";
    await focusReplyCarry(0);
    await typeText(sessionId, tokenA);
    await focusReplyCarry(1);
    await pressCtrlA(sessionId);
    await typeText(sessionId, tokenB);
    state = await evaluate(sessionId, `(() => {
      const mainId = Array.from(document.querySelectorAll(
        "section[data-conversation]")).find((section) => {
        const head = section.querySelector("h2");
        return head && head.textContent.trim() ===
          "Proof support thread";
      }).getAttribute("data-conversation");
      const carries = document.querySelectorAll(
        '[data-conversation="' + mainId +
        '"] [data-current-body="reply"]');
      return {
        values: Array.from(carries).map((c) => c.value),
        actions: Array.from(carries).map((c) => {
          const form = c.closest("form");
          return form ? form.getAttribute("action") : "";
        }),
      };
    })()`);
    const bothReady = state.values[0] === tokenA &&
      state.values[1] === tokenB &&
      state.actions[0].includes("draft-undiscard") &&
      state.actions[1].includes("draft-restore");
    hit = await tabUntil(sessionId,
      'el.tagName === "BUTTON" && el.textContent.trim() === ' +
      '"Restore this version instead" && ' +
      '(el.getAttribute("aria-label") || "")' +
      '.startsWith("Restore reply version") && ' +
      inMainSection);
    await pressKey(sessionId, "Enter", "Enter", 13);
    await waitFor(sessionId,
      "document.body.textContent.includes(" +
      "'nothing you typed was lost')");
    state = await evaluate(sessionId, `(() => ({
      body: document.body.textContent.replace(/\\s+/g, " "),
    }))()`);
    await step("admin-distinct-sync-both-parked",
      bothReady && state.body.includes(tokenA) &&
        state.body.includes(tokenB) &&
        state.body.includes("nothing you typed was lost") &&
        state.body.includes(
          "Rescued from the discarded versions section"),
      "paste A present " + state.body.includes(tokenA) +
        " paste B present " + state.body.includes(tokenB) +
        " provenance label " + state.body.includes(
          "Rescued from the discarded versions section"));

    // Opposite orientation (track CD): note preserve
    // fields sit as current_body in the note restore
    // form and other_body in the reply restore form.
    // Distinct note pastes in both orientations must
    // park as note versions with provenance labels,
    // never cross into reply.
    await evaluate(sessionId,
      "document.querySelectorAll('details')" +
      ".forEach((d) => { d.open = true; }); true");
    const noteTokenA = "Opposite note paste A " +
      Date.now() + ".";
    const noteTokenB = "Opposite note paste B " +
      Date.now() + ".";
    await evaluate(sessionId,
      "(() => { const main = Array.from(document" +
      ".querySelectorAll('section[data-conversation]'))" +
      ".find((section) => { const head =" +
      "section.querySelector('h2'); return head &&" +
      "head.textContent.trim() ===" +
      "'Proof support thread'; }); const field = main" +
      "? main.querySelector(" +
      "'[data-current-body=\"note\"]') : null;" +
      "if (field) field.focus(); return !!field; })()");
    await typeText(sessionId, noteTokenA);
    await evaluate(sessionId,
      "(() => { const fields = Array.from(" +
      "document.querySelectorAll(" +
      "'[data-other-body=\"note\"]')); const target =" +
      "fields.find((f) => { const form =" +
      "f.closest('form'); const kind = form ?" +
      "form.querySelector('input[name=\"kind\"]') :" +
      "null; const section = f.closest('section');" +
      "const head = section ?" +
      "section.querySelector('h2') : null;" +
      "return kind && kind.value === 'reply' &&" +
      "head && head.textContent.trim() ===" +
      "'Proof support thread' &&" +
      "(form.getAttribute('action') || '')" +
      ".includes('draft-restore'); });" +
      "if (target) target.focus(); return !!target; })()");
    await typeText(sessionId, noteTokenB);
    state = await evaluate(sessionId, `(() => {
      const main = Array.from(document.querySelectorAll(
        "section[data-conversation]")).find((section) => {
        const head = section.querySelector("h2");
        return head && head.textContent.trim() ===
          "Proof support thread";
      });
      const current = main ? main.querySelector(
        '[data-current-body="note"]') : null;
      const others = main ? Array.from(main.querySelectorAll(
        '[data-other-body="note"]')) : [];
      const other = others.find((f) => {
        const form = f.closest("form");
        const kind = form
          ? form.querySelector('input[name="kind"]')
          : null;
        return kind && kind.value === "reply" &&
          (form.getAttribute("action") || "")
            .includes("draft-restore");
      });
      const kindOf = (field) => {
        const form = field ? field.closest("form") : null;
        const kind = form
          ? form.querySelector('input[name="kind"]')
          : null;
        return kind ? kind.value : "";
      };
      return {
        currentValue: current ? current.value : "missing",
        currentKind: kindOf(current),
        otherValue: other ? other.value : "missing",
        otherKind: kindOf(other),
      };
    })()`);
    const oppositeReady =
      state.currentValue === noteTokenA &&
      state.currentKind === "note" &&
      state.otherValue === noteTokenB &&
      state.otherKind === "reply";
    await evaluate(sessionId,
      "(() => { const forms = Array.from(" +
      "document.querySelectorAll('form')); const form =" +
      "forms.find((f) => { const kind =" +
      "f.querySelector('input[name=\"kind\"]');" +
      "const section = f.closest('section');" +
      "const head = section ?" +
      "section.querySelector('h2') : null;" +
      "return kind && kind.value === 'note' &&" +
      "head && head.textContent.trim() ===" +
      "'Proof support thread' &&" +
      "(f.getAttribute('action') || '')" +
      ".includes('draft-restore'); }); const button =" +
      "form ? Array.from(form.querySelectorAll('button'))" +
      ".find((b) => b.textContent.trim() ===" +
      "'Restore this version instead') : null;" +
      "if (button) button.focus(); return !!button; })()");
    await pressKey(sessionId, "Enter", "Enter", 13);
    await waitFor(sessionId,
      "document.body.textContent.includes(" +
      "'nothing you typed was lost')");
    state = await evaluate(sessionId, `(() => ({
      body: document.body.textContent.replace(/\\s+/g, " "),
    }))()`);
    await step("admin-opposite-orientation-rescue",
      oppositeReady && state.body.includes(noteTokenA) &&
        state.body.includes(noteTokenB) &&
        state.body.includes(
          "Rescued from the older versions section") &&
        state.body.includes(
          "Rescued from the keep-text box"),
      "note paste A present " +
        state.body.includes(noteTokenA) +
        " note paste B present " +
        state.body.includes(noteTokenB));

    // Cross-tab clear (track CD): a storage signal from
    // another tab clears identical reply preserve text
    // here, and leaves the same text in a note field
    // alone. The signal carries only a hash.
    await evaluate(sessionId,
      "document.querySelectorAll('details')" +
      ".forEach((d) => { d.open = true; }); true");
    const crossTabText = "Cross-tab paste " +
      Date.now() + ".";
    await focusReplyCarry(0);
    await typeText(sessionId, crossTabText);
    await focusReplyCarry(1);
    await typeText(sessionId, crossTabText);
    await evaluate(sessionId,
      "(() => { const main = Array.from(document" +
      ".querySelectorAll('section[data-conversation]'))" +
      ".find((section) => { const head =" +
      "section.querySelector('h2'); return head &&" +
      "head.textContent.trim() ===" +
      "'Proof support thread'; }); const field = main" +
      "? main.querySelector(" +
      "'[data-current-body=\"note\"]') : null;" +
      "if (field) field.focus(); return !!field; })()");
    await typeText(sessionId, crossTabText);
    await evaluate(sessionId,
      "(async () => { const carry = document" +
      ".querySelector('[data-current-body=\"reply\"]');" +
      "const host = carry.closest('[data-conversation]');" +
      "const salt = document.querySelector(" +
      "'meta[name=\"carry-clear-salt\"]')" +
      ".getAttribute('content');" +
      "const buf = await crypto.subtle.digest(" +
      "'SHA-256', new TextEncoder().encode(" +
      "salt + '\\0' + host.getAttribute(" +
      "'data-conversation') + '\\0reply\\0' +" +
      "carry.value.trim()));" +
      "const hash = Array.from(" +
      "new Uint8Array(buf)).map((b) =>" +
      "('0' + b.toString(16)).slice(-2)).join('');" +
      "window.dispatchEvent(new StorageEvent('storage', {" +
      "key: 'datawatch-carry-clear'," +
      "newValue: JSON.stringify({ conversation:" +
      "host.getAttribute('data-conversation')," +
      "kind: 'reply', hash: hash, nonce: 'proof', " +
      "at: Date.now() }) }));" +
      "return true; })()");
    await sleep(400);
    state = await evaluate(sessionId, `(() => {
      const mainId = Array.from(document.querySelectorAll(
        "section[data-conversation]")).find((section) => {
        const head = section.querySelector("h2");
        return head && head.textContent.trim() ===
          "Proof support thread";
      }).getAttribute("data-conversation");
      const carries = document.querySelectorAll(
        '[data-conversation="' + mainId +
        '"] [data-current-body="reply"]');
      const note = document.querySelector(
        '[data-conversation="' + mainId +
        '"] [data-current-body="note"]');
      const form = carries[0]
        ? carries[0].closest("form") : null;
      const status = form
        ? form.querySelector("[data-carry-status]")
        : null;
      return {
        values: Array.from(carries).map((c) => c.value),
        note: note ? note.value : "missing",
        status: status ? status.textContent : "",
      };
    })()`);
    await step("admin-cross-tab-clear",
      state.values.length === 2 &&
        state.values.every((v) => v === "") &&
        state.note === crossTabText &&
        state.status.includes("Cleared here too"),
      "reply carry values " +
        JSON.stringify(state.values) +
        " note kept " + (state.note === crossTabText) +
        " status " + JSON.stringify(state.status));

    // Undo (track CG): the status line in the first
    // cleared section carries an Undo button; using it
    // puts the text back in that section only.
    await evaluate(sessionId,
      "(() => { const carry = document.querySelector(" +
      "'[data-current-body=\"reply\"]'); const form =" +
      "carry ? carry.closest('form') : null; const btn =" +
      "form ? form.querySelector('[data-carry-undo]')" +
      " : null; if (btn) btn.click(); return !!btn; })()");
    await sleep(200);
    state = await evaluate(sessionId, `(() => {
      const mainId = Array.from(document.querySelectorAll(
        "section[data-conversation]")).find((section) => {
        const head = section.querySelector("h2");
        return head && head.textContent.trim() ===
          "Proof support thread";
      }).getAttribute("data-conversation");
      const carries = document.querySelectorAll(
        '[data-conversation="' + mainId +
        '"] [data-current-body="reply"]');
      const note = document.querySelector(
        '[data-conversation="' + mainId +
        '"] [data-current-body="note"]');
      const form = carries[0]
        ? carries[0].closest("form") : null;
      const status = form
        ? form.querySelector("[data-carry-status]")
        : null;
      return {
        values: Array.from(carries).map((c) => c.value),
        note: note ? note.value : "missing",
        status: status ? status.textContent : "",
        undoLeft: !!(form &&
          form.querySelector("[data-carry-undo]")),
      };
    })()`);
    await step("admin-cross-tab-undo",
      state.values.length === 2 &&
        state.values[0] === crossTabText &&
        state.values[1] === "" &&
        state.note === crossTabText &&
        state.status.includes("Clear undone") &&
        !state.undoLeft,
      "reply carry values " +
        JSON.stringify(state.values) +
        " status " + JSON.stringify(state.status));

    // Second-conversation isolation (track CM): the
    // same salted hash addressed to a different
    // conversation must clear nothing here, so a clear
    // in one thread can never reach another thread
    // holding identical text.
    const isolationText = "Isolation paste " +
      Date.now() + ".";
    await focusReplyCarry(0);
    await pressCtrlA(sessionId);
    await typeText(sessionId, isolationText);
    await focusReplyCarry(1);
    await pressCtrlA(sessionId);
    await typeText(sessionId, isolationText);
    await evaluate(sessionId,
      "(async () => { const carry = document" +
      ".querySelector('[data-current-body=\"reply\"]');" +
      "const host = carry.closest('[data-conversation]');" +
      "const salt = document.querySelector(" +
      "'meta[name=\"carry-clear-salt\"]')" +
      ".getAttribute('content');" +
      "const buf = await crypto.subtle.digest(" +
      "'SHA-256', new TextEncoder().encode(" +
      "salt + '\\0' + String(Number(host" +
      ".getAttribute('data-conversation')) + 999999)" +
      " + '\\0reply\\0' + carry.value.trim()));" +
      "const hash = Array.from(" +
      "new Uint8Array(buf)).map((b) =>" +
      "('0' + b.toString(16)).slice(-2)).join('');" +
      "window.dispatchEvent(new StorageEvent('storage', {" +
      "key: 'datawatch-carry-clear'," +
      "newValue: JSON.stringify({ conversation:" +
      "String(Number(host.getAttribute(" +
      "'data-conversation')) + 999999)," +
      "kind: 'reply', hash: hash, nonce: 'proof-iso', " +
      "at: Date.now() }) }));" +
      "return true; })()");
    await sleep(400);
    state = await evaluate(sessionId, `(() => {
      const mainId = Array.from(document.querySelectorAll(
        "section[data-conversation]")).find((section) => {
        const head = section.querySelector("h2");
        return head && head.textContent.trim() ===
          "Proof support thread";
      }).getAttribute("data-conversation");
      const carries = document.querySelectorAll(
        '[data-conversation="' + mainId +
        '"] [data-current-body="reply"]');
      return {
        values: Array.from(carries).map((c) => c.value),
      };
    })()`);
    await step("admin-cross-tab-isolation",
      state.values.length === 2 &&
        state.values.every(
          (v) => v === isolationText),
      "reply carry values " +
        JSON.stringify(state.values));

    // Stale-salt hint (track CO): a signal whose salt
    // fingerprint does not match this tab (a tab left
    // open across a re-sign-in) clears nothing and
    // shows the reload hint instead of staying silent.
    await evaluate(sessionId,
      "(() => { const carry = document" +
      ".querySelector('[data-current-body=\"reply\"]');" +
      "const host = carry.closest('[data-conversation]');" +
      "window.dispatchEvent(new StorageEvent('storage', {" +
      "key: 'datawatch-carry-clear'," +
      "newValue: JSON.stringify({ conversation:" +
      "host.getAttribute('data-conversation')," +
      "kind: 'reply', hash: '0'.repeat(64)," +
      "nonce: 'proof-stale-salt'," +
      "salt_fp: '0000000000000000'," +
      "at: Date.now() }) }));" +
      "return true; })()");
    await sleep(400);
    state = await evaluate(sessionId, `(() => {
      const mainId = Array.from(document.querySelectorAll(
        "section[data-conversation]")).find((section) => {
        const head = section.querySelector("h2");
        return head && head.textContent.trim() ===
          "Proof support thread";
      }).getAttribute("data-conversation");
      const carries = document.querySelectorAll(
        '[data-conversation="' + mainId +
        '"] [data-current-body="reply"]');
      const form = carries[0]
        ? carries[0].closest("form") : null;
      const status = form
        ? form.querySelector("[data-carry-status]")
        : null;
      return {
        values: Array.from(carries).map((c) => c.value),
        status: status ? status.textContent : "",
      };
    })()`);
    await step("admin-stale-salt-hint",
      state.values.length === 2 &&
        state.values.every(
          (v) => v === isolationText) &&
        state.status.includes("older sign-in") &&
        state.status.includes("reload this tab"),
      "reply carry values " +
        JSON.stringify(state.values) +
        " status " + JSON.stringify(state.status));

    // Per-section stale hint (tracks CQ/CS): a second
    // real conversation section on the same page gets
    // its own hint even after the first section showed
    // one. Track CS seeds that second thread with
    // parked reply versions of its own, so this proves
    // two production-rendered sections, not a clone.
    await evaluate(sessionId,
      "(() => { const sections = Array.from(document" +
      ".querySelectorAll('section[data-conversation]'));" +
      "const second = sections.find((section) => {" +
      "const head = section.querySelector('h2');" +
      "return head && head.textContent.trim() ===" +
      "'Second proof support thread'; });" +
      "if (!second) return false;" +
      "second.querySelectorAll(" +
      "'[data-current-body=\"reply\"], " +
      "[data-other-body=\"reply\"]')" +
      ".forEach((el) => { el.value = " +
      "'Second held reply text.'; });" +
      "window.dispatchEvent(new StorageEvent('storage', {" +
      "key: 'datawatch-carry-clear'," +
      "newValue: JSON.stringify({ conversation:" +
      "second.getAttribute('data-conversation')," +
      "kind: 'reply', hash: '0'.repeat(64)," +
      "nonce: 'proof-stale-salt-2'," +
      "salt_fp: '0000000000000000'," +
      "at: Date.now() }) }));" +
      "return true; })()");
    await sleep(400);
    state = await evaluate(sessionId, `(() => {
      const sections = document.querySelectorAll(
        "[data-conversation]");
      const hints = [];
      sections.forEach((section) => {
        const status = section.querySelector(
          "[data-carry-status]");
        if (status && status.textContent.includes(
            "older sign-in")) {
          hints.push(section.getAttribute(
            "data-conversation"));
        }
      });
      const second = Array.from(sections).find(
        (section) => {
          const head = section.querySelector("h2");
          return head && head.textContent.trim() ===
            "Second proof support thread";
        });
      const secondCarries = second
        ? Array.from(second.querySelectorAll(
            '[data-current-body="reply"]'))
        : [];
      return {
        hints: hints,
        secondId: second
          ? second.getAttribute("data-conversation")
          : "",
        secondValues: secondCarries.map(
          (c) => c.value),
        secondRestore: !!(second && second.querySelector(
          "button[aria-label^='Restore reply version']")),
      };
    })()`);
    await step("admin-stale-salt-two-sections",
      new Set(state.hints).size >= 2 &&
        state.hints.includes(state.secondId) &&
        state.secondValues.length >= 1 &&
        state.secondValues.every(
          (v) => v === "Second held reply text.") &&
        state.secondRestore,
      "hint sections " + JSON.stringify(state.hints) +
        " second values " +
        JSON.stringify(state.secondValues));

    // Two real tabs (track CH): the synthetic storage
    // event above proves the receiver, not the sender.
    // A second tab on the same origin shares cookies and
    // localStorage with this one, so clearing identical
    // preserve text here must clear it there through the
    // real storage event, a different paste there must
    // survive, and Undo there must restore only there.
    const twoTabText = "Two-tab paste " + Date.now() + ".";
    const twoTabDistinct = "Two-tab distinct paste " +
      Date.now() + ".";
    const { targetId: tabBTarget } = await send(
      "Target.createTarget", { url: "about:blank" });
    const { sessionId: tabB } = await send(
      "Target.attachToTarget",
      { targetId: tabBTarget, flatten: true });
    try {
      await send("Page.enable", {}, tabB);
      await send("Runtime.enable", {}, tabB);
      await navigate(tabB, config.base + "/admin/support");
      await evaluate(tabB,
        "document.querySelectorAll('details')" +
        ".forEach((d) => { d.open = true; }); true");
      const focusTabBCarry = async (index) => {
        await evaluate(tabB,
          "(() => { const mainId = Array.from(document" +
          ".querySelectorAll('section[data-conversation]'))" +
          ".find((section) => { const head =" +
          "section.querySelector('h2'); return head &&" +
          "head.textContent.trim() ===" +
          "'Proof support thread'; })" +
          ".getAttribute('data-conversation');" +
          "document.querySelectorAll(" +
          "'[data-conversation=\"' + mainId + '\"] " +
          "[data-current-body=\"reply\"]')[" + index +
          "].focus(); return true; })()");
      };
      await focusTabBCarry(0);
      await typeText(tabB, twoTabText);
      await focusTabBCarry(1);
      await typeText(tabB, twoTabDistinct);
      // Focus stays in the distinct field, so the
      // identical field is not being edited when the
      // signal arrives and must clear.
      let tabBState = await evaluate(tabB, `(() => {
        const mainId = Array.from(
          document.querySelectorAll(
          "section[data-conversation]")).find(
          (section) => {
          const head = section.querySelector("h2");
          return head && head.textContent.trim() ===
            "Proof support thread";
        }).getAttribute("data-conversation");
        const carries = document.querySelectorAll(
          '[data-conversation="' + mainId +
          '"] [data-current-body="reply"]');
        return {
          values: Array.from(carries).map((c) => c.value),
          path: location.pathname,
        };
      })()`);
      const tabBReady = tabBState.path === "/admin/support" &&
        tabBState.values.length === 2 &&
        tabBState.values[0] === twoTabText &&
        tabBState.values[1] === twoTabDistinct;
      // Record real storage events in the receiving
      // tab, so the step proves the event crossed tabs
      // and caused the clear, not a reload or a poll.
      await evaluate(tabB,
        "window.__proofCarryClearEvents = 0;" +
        "window.addEventListener('storage', (e) => {" +
        "if (e.key === 'datawatch-carry-clear' &&" +
        "e.newValue) window.__proofCarryClearEvents++;" +
        "}); true");
      // Sender tab: put the same text in the first reply
      // preserve field, then clear it for real. The
      // input handler broadcasts the hash; no synthetic
      // event is dispatched anywhere in this scenario.
      await focusReplyCarry(0);
      await pressCtrlA(sessionId);
      await typeText(sessionId, twoTabText);
      // Both tabs hold the identical text immediately
      // before the clear, or the step proves nothing.
      state = await evaluate(sessionId, `(() => {
        const mainId = Array.from(
          document.querySelectorAll(
          "section[data-conversation]")).find(
          (section) => {
          const head = section.querySelector("h2");
          return head && head.textContent.trim() ===
            "Proof support thread";
        }).getAttribute("data-conversation");
        const carries = document.querySelectorAll(
          '[data-conversation="' + mainId +
          '"] [data-current-body="reply"]');
        return {
          values: Array.from(carries).map((c) => c.value),
        };
      })()`);
      const senderReady = state.values[0] === twoTabText;
      await pressCtrlA(sessionId);
      await pressKey(sessionId, "Backspace", "Backspace", 8);
      // Hashing is async and the storage event crosses
      // tabs, so poll the receiving tab briefly.
      for (let i = 0; i < 30; i++) {
        tabBState = await evaluate(tabB, `(() => {
          const mainId = document.querySelector(
            "[data-conversation]").getAttribute(
            "data-conversation");
          const carries = document.querySelectorAll(
            '[data-conversation="' + mainId +
            '"] [data-current-body="reply"]');
          const form = carries[0]
            ? carries[0].closest("form") : null;
          const status = form
            ? form.querySelector("[data-carry-status]")
            : null;
          return {
            values: Array.from(carries).map((c) => c.value),
            status: status ? status.textContent : "",
            undo: !!(form &&
              form.querySelector("[data-carry-undo]")),
            events: window.__proofCarryClearEvents || 0,
          };
        })()`);
        if (tabBState.values[0] === "") break;
        await sleep(100);
      }
      state = await evaluate(sessionId, `(() => {
        const mainId = Array.from(
          document.querySelectorAll(
          "section[data-conversation]")).find(
          (section) => {
          const head = section.querySelector("h2");
          return head && head.textContent.trim() ===
            "Proof support thread";
        }).getAttribute("data-conversation");
        const carries = document.querySelectorAll(
          '[data-conversation="' + mainId +
          '"] [data-current-body="reply"]');
        return {
          values: Array.from(carries).map((c) => c.value),
        };
      })()`);
      await step("admin-two-tab-clear",
        tabBReady && senderReady &&
          tabBState.events >= 1 &&
          state.values[0] === "" &&
          tabBState.values.length === 2 &&
          tabBState.values[0] === "" &&
          tabBState.values[1] === twoTabDistinct &&
          tabBState.status.includes("Cleared here too") &&
          tabBState.undo,
        "sender values " + JSON.stringify(state.values) +
          " receiver values " +
          JSON.stringify(tabBState.values) +
          " storage events " + tabBState.events +
          " receiver status " +
          JSON.stringify(tabBState.status));
      // Bring the receiving tab to front so background
      // timer throttling cannot eat the Undo window.
      await send("Target.activateTarget",
        { targetId: tabBTarget }).catch(() => {});
      // Undo in the receiving tab restores the text
      // there only; the sender tab stays cleared.
      await evaluate(tabB,
        "(() => { const carry = document.querySelector(" +
        "'[data-current-body=\"reply\"]'); const form =" +
        "carry ? carry.closest('form') : null; const btn =" +
        "form ? form.querySelector('[data-carry-undo]')" +
        " : null; if (btn) btn.click(); return !!btn; })()");
      // Wait through a propagation interval so a delayed
      // rebroadcast into the sender tab cannot pass
      // unnoticed.
      await sleep(700);
      tabBState = await evaluate(tabB, `(() => {
        const mainId = Array.from(
          document.querySelectorAll(
          "section[data-conversation]")).find(
          (section) => {
          const head = section.querySelector("h2");
          return head && head.textContent.trim() ===
            "Proof support thread";
        }).getAttribute("data-conversation");
        const carries = document.querySelectorAll(
          '[data-conversation="' + mainId +
          '"] [data-current-body="reply"]');
        const form = carries[0]
          ? carries[0].closest("form") : null;
        const status = form
          ? form.querySelector("[data-carry-status]")
          : null;
        return {
          values: Array.from(carries).map((c) => c.value),
          status: status ? status.textContent : "",
          undoLeft: !!(form &&
            form.querySelector("[data-carry-undo]")),
        };
      })()`);
      state = await evaluate(sessionId, `(() => {
        const mainId = Array.from(
          document.querySelectorAll(
          "section[data-conversation]")).find(
          (section) => {
          const head = section.querySelector("h2");
          return head && head.textContent.trim() ===
            "Proof support thread";
        }).getAttribute("data-conversation");
        const carries = document.querySelectorAll(
          '[data-conversation="' + mainId +
          '"] [data-current-body="reply"]');
        return {
          values: Array.from(carries).map((c) => c.value),
        };
      })()`);
      await step("admin-two-tab-undo",
        tabBState.values.length === 2 &&
          tabBState.values[0] === twoTabText &&
          tabBState.values[1] === twoTabDistinct &&
          tabBState.status.includes("Clear undone") &&
          !tabBState.undoLeft &&
          state.values[0] === "",
        "sender values " + JSON.stringify(state.values) +
          " receiver values " +
          JSON.stringify(tabBState.values) +
          " receiver status " +
          JSON.stringify(tabBState.status));
    } finally {
      await send("Target.closeTarget",
        { targetId: tabBTarget }).catch(() => {});
    }

    // Admin tab-stop bound (track BU): grouped restore
    // forms keep one preserve disclosure per kind list, so
    // the seeded admin page stays within its bound.
    await evaluate(sessionId, AUDIT_JS);
    // Start from the first inventoried stop: focus sits in
    // the reply box after the stale-paste step, and headless
    // Tab past the last stop exits instead of wrapping.
    await evaluate(sessionId,
      "(() => { const el = document.querySelector(" +
      "'[data-proof-id=\"0\"]'); if (el) el.focus(); " +
      "return true; })()");
    const adminTabs = await tabTraversal(sessionId, 400);
    // Track DI: held-text versions parked by earlier
    // steps each add a restore and a discard stop
    // after the restores; count them by name so the
    // post-restore invariant can account the delta.
    let heldParkedVersions = 0;
    // Track DD: actual count measured 69 locally;
    // bound is actual plus/minus six so a control
    // explosion or collapse fails, not only a
    // runaway page.
    await step("admin-tab-stops",
      adminTabs.length >= 63 && adminTabs.length <= 75,
      adminTabs.length +
        " tab stops on admin support (bound 63-75)");

    // Second conversation restore (track CZ), after
    // the tab-stop bound: restoring parks more
    // versions and reloads the page, which would
    // change the stop count and close disclosures
    // the two-tab scenario types into. restoring
    // the older parked version in the second thread
    // puts that exact text in the second reply box and
    // leaves the main reply box untouched. Until now
    // only the button's presence was proven; a restore
    // wired to the wrong conversation would pass that.
    state = await evaluate(sessionId, `(() => {
      const sections = Array.from(document.querySelectorAll(
        "section[data-conversation]"));
      const bySubject = (subject) => sections.find(
        (section) => {
          const head = section.querySelector("h2");
          return head && head.textContent.trim() === subject;
        });
      const replyOf = (section) => {
        const box = section ? section.querySelector(
          'form[action*="/reply"] textarea[name="body"]')
          : null;
        return box ? box.value : "missing";
      };
      const main = bySubject("Proof support thread");
      const second = bySubject(
        "Second proof support thread");
      // Track DE: exact restore labels. The seed parks
      // older, middle, and newest inside one minute,
      // so two restore buttons share a minute; their
      // labels must still differ by version number,
      // seconds, and preview snippet.
      const labels = second ? Array.from(
        second.querySelectorAll(
          "button[aria-label^='Restore reply version']"))
        .map((b) => b.getAttribute("aria-label")) : [];
      const parked = second ? Array.from(
        second.textContent.matchAll(
          /version parked\\s+(\\d{4}-\\d{2}-\\d{2} \\d{2}:\\d{2}(?::\\d{2})?)\\s+UTC/g))
        .map((m) => m[1]) : [];
      return {
        mainReply: replyOf(main),
        mainRestoreCount: main ? main.querySelectorAll(
          "button[aria-label^='Restore']").length : -1,
        secondReply: replyOf(second),
        secondReplyLabels: labels,
        secondParked: parked,
      };
    })()`);
    const mainReplyBefore = state.mainReply;
    const secondReplyLabels = state.secondReplyLabels;
    const secondParked = state.secondParked;
    const mainRestoreCountBefore =
      state.mainRestoreCount;
    const secondReplyBefore = state.secondReply;
    const inSecondSection =
      '(() => { const section = ' +
      'el.closest("section[data-conversation]"); ' +
      'const head = section ? ' +
      'section.querySelector("h2") : null; ' +
      'return !!head && head.textContent.trim() === ' +
      '"Second proof support thread"; })()';
    hit = await tabUntil(sessionId,
      'el.tagName === "BUTTON" && el.textContent.trim() === ' +
      '"Restore this version instead" && ' +
      '(el.getAttribute("aria-label") || "")' +
      '.startsWith("Restore reply version") && ' +
      '(el.getAttribute("aria-label") || "")' +
      '.includes("Older second parked reply version.") && ' +
      inSecondSection);
    const secondRestoreHit = hit.found;
    // Track DG: read label and section in one evaluate.
    // Separate reads can straddle a focus shift and
    // report a correct restore as out of section.
    const secondRestoreFocus = await evaluate(sessionId,
      "(() => { const el = document.activeElement;" +
      " const section = el ? el.closest(" +
      "'section[data-conversation]') : null;" +
      " const head = section ?" +
      " section.querySelector('h2') : null;" +
      " return { label: el ? el.getAttribute(" +
      "'aria-label') : null, inSection: !!head &&" +
      " head.textContent.trim() ===" +
      " 'Second proof support thread' }; })()");
    const secondRestoreLabel = secondRestoreFocus.label;
    const secondRestoreInSection =
      secondRestoreFocus.inSection;
    // Marker dies with the pre-restore document, so
    // the wait below proves the value survived the
    // reload, not an optimistic pre-reload update.
    await evaluate(sessionId,
      "window.__proofPreRestore = true; true");
    await pressKey(sessionId, "Enter", "Enter", 13);
    await waitFor(sessionId,
      "(() => { const sections = Array.from(document" +
      ".querySelectorAll('section[data-conversation]'));" +
      "const second = sections.find((section) => {" +
      "const head = section.querySelector('h2');" +
      "return head && head.textContent.trim() ===" +
      "'Second proof support thread'; });" +
      "const box = second ? second.querySelector(" +
      "'form[action*=\"/reply\"] textarea[name=\"body\"]')" +
      " : null;" +
      "const live = second ? second.querySelector(" +
      "'[data-restore-live]') : null;" +
      "return !window.__proofPreRestore && !!box &&" +
      "box.value ===" +
      "'Older second parked reply version.' && !!live &&" +
      "live.textContent.includes('restored into this box');" +
      " })()");
    state = await evaluate(sessionId, `(() => {
      const sections = Array.from(document.querySelectorAll(
        "section[data-conversation]"));
      const bySubject = (subject) => sections.find(
        (section) => {
          const head = section.querySelector("h2");
          return head && head.textContent.trim() === subject;
        });
      const replyOf = (section) => {
        const box = section ? section.querySelector(
          'form[action*="/reply"] textarea[name="body"]')
          : null;
        return box ? box.value : "missing";
      };
      const second = bySubject(
        "Second proof support thread");
      const main = bySubject("Proof support thread");
      return {
        mainReply: replyOf(main),
        mainRestoreCount: main ? main.querySelectorAll(
          "button[aria-label^='Restore']").length : -1,
        secondReply: replyOf(second),
        secondReplyLabelsAfter: second ? Array.from(
          second.querySelectorAll(
            "button[aria-label^='Restore reply version']"))
          .map((b) => b.getAttribute("aria-label")) : [],
        secondText: second
          ? second.textContent.replace(/\\s+/g, " ")
          : "",
        // Track DK: focus lands in the restored box
        // and the status beside it names the version.
        restoreFocused: (() => {
          const box = second ? second.querySelector(
            'form[action*="/reply"] ' +
            'textarea[name="body"]') : null;
          return !!box &&
            document.activeElement === box &&
            box.hasAttribute("data-restore-focus");
        })(),
        restoreAnnouncement: (() => {
          const el = second ? second.querySelector(
            '[data-restore-live]') : null;
          return el ? el.textContent.trim() : "";
        })(),
        // Track DO: announcement lands after focus
        // settles, measured by the timestamps app.js
        // stamps on the box and the live region.
        restoreOrder: (() => {
          const box = second ? second.querySelector(
            '[data-restore-focused-at]') : null;
          const live = second ? second.querySelector(
            '[data-restore-announced-at]') : null;
          if (!box || !live) { return "missing"; }
          const focused = parseFloat(box.getAttribute(
            "data-restore-focused-at"));
          const announced = parseFloat(live.getAttribute(
            "data-restore-announced-at"));
          return announced > focused
            ? "focus-first" : "announce-first";
        })(),
      };
    })()`);
    const secondReplyLabelOk =
      secondReplyLabels.length === 2 &&
      new Set(secondReplyLabels).size === 2 &&
      secondReplyLabels.includes(secondRestoreLabel) &&
      /^Restore reply version #\d+ instead: Older second parked reply version\. \(parked \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} UTC\)$/
        .test(secondRestoreLabel || "") &&
      secondReplyLabels.every((label) =>
        /^Restore reply version #\d+ instead: (Older|Middle) second parked reply version\. \(parked \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} UTC\)$/
          .test(label)) &&
      secondReplyLabels.some((label) =>
        label.includes("Older second parked reply") &&
        /:\d{2}:05 UTC/.test(label)) &&
      secondReplyLabels.some((label) =>
        label.includes("Middle second parked reply") &&
        /:\d{2}:25 UTC/.test(label)) &&
      secondReplyLabels[0].match(
        /\d{4}-\d{2}-\d{2} \d{2}:\d{2}/)[0] ===
        secondReplyLabels[1].match(
          /\d{4}-\d{2}-\d{2} \d{2}:\d{2}/)[0] &&
      secondParked.length > 0;
    await step("admin-second-restore",
      secondRestoreHit && secondRestoreInSection &&
        secondReplyLabelOk &&
        secondReplyBefore ===
          "Newest second parked reply version." &&
        state.secondReply ===
          "Older second parked reply version." &&
        state.mainReply === mainReplyBefore &&
        state.mainRestoreCount ===
          mainRestoreCountBefore &&
        state.secondText.includes(
          "Newest second parked reply version.") &&
        // Track DH: earlier steps park the held reply
        // text as its own version, so labels-after may
        // carry that extra named label beside Middle
        // and Newest. Older must be gone (it is now
        // current), Middle and Newest must remain, and
        // every other label must be the held text.
        !state.secondReplyLabelsAfter.some((label) =>
          label.includes(
            "Older second parked reply version.")) &&
        state.secondReplyLabelsAfter.some((label) =>
          label.includes(
            "Middle second parked reply version.")) &&
        state.secondReplyLabelsAfter.some((label) =>
          label.includes(
            "Newest second parked reply version.")) &&
        state.secondReplyLabelsAfter.every((label) =>
          label.includes(
            "Middle second parked reply version.") ||
          label.includes(
            "Newest second parked reply version.") ||
          label.includes("Second held reply text.")) &&
        state.secondReplyLabelsAfter.filter((label) =>
          label.includes(
            "Second held reply text.")).length <= 1 &&
        state.secondReplyLabelsAfter.filter((label) =>
          label.includes(
            "Middle second parked reply version."))
          .length === 1 &&
        state.secondReplyLabelsAfter.filter((label) =>
          label.includes(
            "Newest second parked reply version."))
          .length === 1 &&
        state.restoreFocused &&
        state.restoreOrder === "focus-first" &&
        /^Reply version #\d+ restored into this box: Older second parked reply version\.$/
          .test(state.restoreAnnouncement),
      "restore-hit " + secondRestoreHit +
        " restore-focused " + state.restoreFocused +
        " restore-order " + state.restoreOrder +
        " announcement " +
        JSON.stringify(state.restoreAnnouncement) +
        " in-section " + secondRestoreInSection +
        " label-ok " + secondReplyLabelOk +
        " labels " + JSON.stringify(secondReplyLabels) +
        " labels-after " +
        JSON.stringify(state.secondReplyLabelsAfter) +
        " main-restore-count " +
        mainRestoreCountBefore + "->" +
        state.mainRestoreCount +
        " restore-label " +
        JSON.stringify(secondRestoreLabel) +
        " parked " + JSON.stringify(secondParked) +
        " second-before " +
        JSON.stringify(secondReplyBefore) +
        " second-after " +
        JSON.stringify(state.secondReply) +
        " main-before " +
        JSON.stringify(mainReplyBefore) +
        " main-after " +
        JSON.stringify(state.mainReply));
    heldParkedVersions +=
      state.secondReplyLabelsAfter.filter((label) =>
        label.includes("Second held reply text.")).length;
    // Second conversation note restore (track DB):
    // same proof for the note kind. Restoring the
    // older parked note version in the second thread
    // puts that exact text in the second note box and
    // leaves the main note box and main restore
    // buttons untouched.
    state = await evaluate(sessionId, `(() => {
      const sections = Array.from(document.querySelectorAll(
        "section[data-conversation]"));
      const bySubject = (subject) => sections.find(
        (section) => {
          const head = section.querySelector("h2");
          return head && head.textContent.trim() === subject;
        });
      const noteForms = (section) => section
        ? Array.from(section.querySelectorAll("form"))
          .filter((f) => {
            const action = f.getAttribute("action") || "";
            return action.includes("/note") &&
              !action.includes("corrects");
          }) : [];
      const noteOf = (section) => {
        const form = noteForms(section)[0];
        const box = form ? form.querySelector(
          'textarea[name="body"]') : null;
        return box ? box.value : "missing";
      };
      const main = bySubject("Proof support thread");
      const second = bySubject(
        "Second proof support thread");
      const labels = second ? Array.from(
        second.querySelectorAll(
          "button[aria-label^='Restore note version']"))
        .map((b) => b.getAttribute("aria-label")) : [];
      const parked = second ? Array.from(
        second.textContent.matchAll(
          /version parked\\s+(\\d{4}-\\d{2}-\\d{2} \\d{2}:\\d{2}(?::\\d{2})?)\\s+UTC/g))
        .map((m) => m[1]) : [];
      return {
        mainNote: noteOf(main),
        mainRestoreCount: main ? main.querySelectorAll(
          "button[aria-label^='Restore']").length : -1,
        secondNote: noteOf(second),
        secondNoteForms: noteForms(second).length,
        mainNoteForms: noteForms(main).length,
        secondNoteLabels: labels,
        secondParked: parked,
      };
    })()`);
    const mainNoteBefore = state.mainNote;
    const secondNoteLabels = state.secondNoteLabels;
    const secondNoteParked = state.secondParked;
    const mainNoteRestoreCountBefore =
      state.mainRestoreCount;
    const secondNoteBefore = state.secondNote;
    // The reply restore reload closed every
    // disclosure; reopen so the note restore button
    // is tabbable.
    await evaluate(sessionId,
      "document.querySelectorAll('details')" +
      ".forEach((d) => { d.open = true; }); true");
    hit = await tabUntil(sessionId,
      'el.tagName === "BUTTON" && el.textContent.trim() === ' +
      '"Restore this version instead" && ' +
      '(el.getAttribute("aria-label") || "")' +
      '.startsWith("Restore note version") && ' +
      '(el.getAttribute("aria-label") || "")' +
      '.includes("Older second parked note version.") && ' +
      inSecondSection);
    const secondNoteRestoreHit = hit.found;
    const secondNoteRestoreFocus =
      await evaluate(sessionId,
        "(() => { const el = document.activeElement;" +
        " const section = el ? el.closest(" +
        "'section[data-conversation]') : null;" +
        " const head = section ?" +
        " section.querySelector('h2') : null;" +
        " return { label: el ? el.getAttribute(" +
        "'aria-label') : null, inSection: !!head &&" +
        " head.textContent.trim() ===" +
        " 'Second proof support thread' }; })()");
    const secondNoteRestoreLabel =
      secondNoteRestoreFocus.label;
    const secondNoteRestoreInSection =
      secondNoteRestoreFocus.inSection;
    await evaluate(sessionId,
      "window.__proofPreNoteRestore = true; true");
    await pressKey(sessionId, "Enter", "Enter", 13);
    await waitFor(sessionId,
      "(() => { const sections = Array.from(document" +
      ".querySelectorAll('section[data-conversation]'));" +
      "const second = sections.find((section) => {" +
      "const head = section.querySelector('h2');" +
      "return head && head.textContent.trim() ===" +
      "'Second proof support thread'; });" +
      "const form = second ? Array.from(" +
      "second.querySelectorAll('form')).find((f) => {" +
      "const action = f.getAttribute('action') || '';" +
      "return action.includes('/note') &&" +
      "!action.includes('corrects'); }) : null;" +
      "const box = form ? form.querySelector(" +
      "'textarea[name=\"body\"]') : null;" +
      "const live = second ? second.querySelector(" +
      "'[data-restore-live]') : null;" +
      "return !window.__proofPreNoteRestore && !!box &&" +
      "box.value ===" +
      "'Older second parked note version.' && !!live &&" +
      "live.textContent.includes('restored into this box');" +
      " })()");
    state = await evaluate(sessionId, `(() => {
      const sections = Array.from(document.querySelectorAll(
        "section[data-conversation]"));
      const bySubject = (subject) => sections.find(
        (section) => {
          const head = section.querySelector("h2");
          return head && head.textContent.trim() === subject;
        });
      const noteForms = (section) => section
        ? Array.from(section.querySelectorAll("form"))
          .filter((f) => {
            const action = f.getAttribute("action") || "";
            return action.includes("/note") &&
              !action.includes("corrects");
          }) : [];
      const noteOf = (section) => {
        const form = noteForms(section)[0];
        const box = form ? form.querySelector(
          'textarea[name="body"]') : null;
        return box ? box.value : "missing";
      };
      const second = bySubject(
        "Second proof support thread");
      const main = bySubject("Proof support thread");
      return {
        mainNote: noteOf(main),
        mainRestoreCount: main ? main.querySelectorAll(
          "button[aria-label^='Restore']").length : -1,
        secondNote: noteOf(second),
        secondNoteForms: noteForms(second).length,
        mainNoteForms: noteForms(main).length,
        secondNoteLabelsAfter: second ? Array.from(
          second.querySelectorAll(
            "button[aria-label^='Restore note version']"))
          .map((b) => b.getAttribute("aria-label")) : [],
        secondText: second
          ? second.textContent.replace(/\\s+/g, " ")
          : "",
        restoreFocused: (() => {
          const form = noteForms(second)[0];
          const box = form ? form.querySelector(
            'textarea[name="body"]') : null;
          return !!box &&
            document.activeElement === box &&
            box.hasAttribute("data-restore-focus");
        })(),
        restoreAnnouncement: (() => {
          const el = second ? second.querySelector(
            '[data-restore-live][id$="-note"]')
            : null;
          return el ? el.textContent.trim() : "";
        })(),
        restoreOrder: (() => {
          const box = second ? second.querySelector(
            '[data-restore-focused-at]') : null;
          const live = second ? second.querySelector(
            '[data-restore-announced-at]') : null;
          if (!box || !live) { return "missing"; }
          const focused = parseFloat(box.getAttribute(
            "data-restore-focused-at"));
          const announced = parseFloat(live.getAttribute(
            "data-restore-announced-at"));
          return announced > focused
            ? "focus-first" : "announce-first";
        })(),
      };
    })()`);
    const secondNoteLabelOk =
      secondNoteLabels.length === 2 &&
      new Set(secondNoteLabels).size === 2 &&
      secondNoteLabels.includes(secondNoteRestoreLabel) &&
      /^Restore note version #\d+ instead: Older second parked note version\. \(parked \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} UTC\)$/
        .test(secondNoteRestoreLabel || "") &&
      secondNoteLabels.every((label) =>
        /^Restore note version #\d+ instead: (Older|Middle) second parked note version\. \(parked \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} UTC\)$/
          .test(label)) &&
      secondNoteLabels.some((label) =>
        label.includes("Older second parked note") &&
        /:\d{2}:05 UTC/.test(label)) &&
      secondNoteLabels.some((label) =>
        label.includes("Middle second parked note") &&
        /:\d{2}:25 UTC/.test(label)) &&
      secondNoteLabels[0].match(
        /\d{4}-\d{2}-\d{2} \d{2}:\d{2}/)[0] ===
        secondNoteLabels[1].match(
          /\d{4}-\d{2}-\d{2} \d{2}:\d{2}/)[0] &&
      secondNoteParked.length > 0;
    await step("admin-second-note-restore",
      secondNoteRestoreHit &&
        secondNoteRestoreInSection &&
        secondNoteLabelOk &&
        state.secondNoteForms === 1 &&
        state.mainNoteForms === 1 &&
        secondNoteBefore ===
          "Newest second parked note version." &&
        state.secondNote ===
          "Older second parked note version." &&
        state.mainNote === mainNoteBefore &&
        state.mainRestoreCount ===
          mainNoteRestoreCountBefore &&
        state.secondText.includes(
          "Newest second parked note version.") &&
        // Track DH: same labels-after audit as the
        // reply step. Older gone, Middle and Newest
        // remain, any extra label must be held text.
        !state.secondNoteLabelsAfter.some((label) =>
          label.includes(
            "Older second parked note version.")) &&
        state.secondNoteLabelsAfter.some((label) =>
          label.includes(
            "Middle second parked note version.")) &&
        state.secondNoteLabelsAfter.some((label) =>
          label.includes(
            "Newest second parked note version.")) &&
        state.secondNoteLabelsAfter.every((label) =>
          label.includes(
            "Middle second parked note version.") ||
          label.includes(
            "Newest second parked note version.") ||
          label.includes("held")) &&
        state.secondNoteLabelsAfter.filter((label) =>
          label.includes("held")).length <= 1 &&
        state.secondNoteLabelsAfter.filter((label) =>
          label.includes(
            "Middle second parked note version."))
          .length === 1 &&
        state.secondNoteLabelsAfter.filter((label) =>
          label.includes(
            "Newest second parked note version."))
          .length === 1 &&
        state.restoreFocused &&
        state.restoreOrder === "focus-first" &&
        /^Note version #\d+ restored into this box: Older second parked note version\.$/
          .test(state.restoreAnnouncement),
      "restore-hit " + secondNoteRestoreHit +
        " restore-focused " + state.restoreFocused +
        " restore-order " + state.restoreOrder +
        " announcement " +
        JSON.stringify(state.restoreAnnouncement) +
        " in-section " + secondNoteRestoreInSection +
        " label-ok " + secondNoteLabelOk +
        " labels " + JSON.stringify(secondNoteLabels) +
        " labels-after " +
        JSON.stringify(state.secondNoteLabelsAfter) +
        " note-forms " + state.secondNoteForms +
        "/" + state.mainNoteForms +
        " main-restore-count " +
        mainNoteRestoreCountBefore + "->" +
        state.mainRestoreCount +
        " restore-label " +
        JSON.stringify(secondNoteRestoreLabel) +
        " parked " + JSON.stringify(secondNoteParked) +
        " second-before " +
        JSON.stringify(secondNoteBefore) +
        " second-after " +
        JSON.stringify(state.secondNote) +
        " main-before " +
        JSON.stringify(mainNoteBefore) +
        " main-after " +
        JSON.stringify(state.mainNote));
    heldParkedVersions +=
      state.secondNoteLabelsAfter.filter((label) =>
        label.includes("held")).length;
    // The restore reload closed every disclosure;
    // reopen them so the page ends in the same state
    // earlier scenarios left it in, then bound tab
    // stops on the expanded post-restore DOM: both
    // restores parked extra versions, so the count
    // grows past the pre-restore bound and needs its
    // own ceiling (track DB).
    await evaluate(sessionId,
      "document.querySelectorAll('details')" +
      ".forEach((d) => { d.open = true; }); true");
    await evaluate(sessionId, AUDIT_JS);
    await evaluate(sessionId,
      "(() => { const el = document.querySelector(" +
      "'[data-proof-id=\"0\"]'); if (el) el.focus(); " +
      "return true; })()");
    const postTabs = await tabTraversal(sessionId, 400);
    // Track DE/DI: three seeded versions per kind in
    // the second thread, so a restore swaps which
    // version is current without changing the older
    // count. Each named held-text version parked by
    // earlier steps adds its restore and discard
    // stops, so post equals pre plus two per held
    // version, never an unexplained delta.
    await step("admin-post-restore-tab-stops",
      postTabs.length >= 65 && postTabs.length <= 77 &&
        postTabs.length ===
          adminTabs.length + 2 * heldParkedVersions,
      "pre " + adminTabs.length +
        " post " + postTabs.length +
        " held-parked " + heldParkedVersions +
        " tab stops on admin support after restores" +
        " (bound 65-77, post = pre + 2 x held)");

    // Track DT: the unaccepted account walks the
    // beta-accept gate keyboard-only. Sign out of the
    // admin session, sign in as proof-unaccepted (seeded
    // acceptance-required, never accepted), and the
    // sign-in itself must land on the gate.
    await navigate(sessionId, config.base + "/");
    hit = await tabUntil(sessionId,
      'el.tagName === "BUTTON" && ' +
      'el.textContent.trim() === "Log out"');
    await pressKey(sessionId, "Enter", "Enter", 13);
    await waitFor(sessionId,
      "!document.querySelector('form[action$=logout]')");
    await navigate(sessionId, config.base + "/login");
    hit = await tabUntil(sessionId, 'el.id === "username"');
    await typeText(sessionId, config.unacceptedUsername);
    await pressKey(sessionId, "Tab", "Tab", 9);
    await typeText(sessionId, config.password);
    hit = await tabUntil(sessionId,
      'el.tagName === "BUTTON" && el.type === "submit"');
    await pressKey(sessionId, "Enter", "Enter", 13);
    path = await waitPath(sessionId, "^/beta-accept$");
    const gate = await evaluate(sessionId, `(() => {
      const beta = document.querySelector(
        'input[name="accept_beta"]');
      const limits = document.querySelector(
        'input[name="accept_limits"]');
      const labelOf = (input) => input && input.closest("label")
        ? input.closest("label").textContent
            .trim().replace(/\\s+/g, " ") : "";
      return {
        heading: document.body.innerText
          .includes("Before your first dataset"),
        betaLabel: labelOf(beta),
        limitsLabel: labelOf(limits),
        betaChecked: !!(beta && beta.checked),
        limitsChecked: !!(limits && limits.checked),
        betaLabels: beta && beta.labels ? beta.labels.length : 0,
        limitsLabels: limits && limits.labels
          ? limits.labels.length : 0,
      };
    })()`);
    await step("beta-accept-lands",
      path === "/beta-accept" && gate.heading &&
        gate.betaLabel.includes("I accept the beta terms") &&
        gate.betaLabel.includes("synthetic or") &&
        gate.limitsLabel.includes(
          "email alerts are not enabled yet") &&
        !gate.betaChecked && !gate.limitsChecked &&
        gate.betaLabels === 1 && gate.limitsLabels === 1,
      "landed on " + path + ", heading " + gate.heading +
        ", beta label " + JSON.stringify(gate.betaLabel) +
        ", limits label " +
        JSON.stringify(gate.limitsLabel));

    // Partial acceptance: tick only the beta box and
    // submit. The error state must name the fix, keep
    // the user on the gate, and leave both boxes
    // unticked so nothing is silently half-accepted.
    hit = await tabUntil(sessionId,
      'el.tagName === "INPUT" && el.name === "accept_beta"');
    await pressKey(sessionId, " ", "Space", 32);
    hit = await tabUntil(sessionId,
      'el.tagName === "BUTTON" && ' +
      'el.textContent.trim() === "Accept and continue"');
    await pressKey(sessionId, "Enter", "Enter", 13);
    await waitFor(sessionId,
      "!!document.querySelector('[role=\"alert\"]')");
    const partial = await evaluate(sessionId, `(() => {
      const alert = document.querySelector('[role="alert"]');
      const beta = document.querySelector(
        'input[name="accept_beta"]');
      const limits = document.querySelector(
        'input[name="accept_limits"]');
      return {
        path: location.pathname,
        alert: alert ? alert.textContent.trim() : "",
        betaChecked: !!(beta && beta.checked),
        limitsChecked: !!(limits && limits.checked),
        alertFocused: document.activeElement ===
          document.getElementById("error-summary"),
        limitsInvalid: limits
          ? limits.getAttribute("aria-invalid") : null,
        limitsDescribedBy: limits
          ? limits.getAttribute("aria-describedby") : null,
        betaInvalid: beta
          ? beta.getAttribute("aria-invalid") : null,
      };
    })()`);
    await step("beta-partial-error",
      partial.path === "/beta-accept" &&
        partial.alert.includes("Tick both boxes") &&
        partial.betaChecked && !partial.limitsChecked &&
        partial.alertFocused &&
        partial.limitsInvalid === "true" &&
        partial.limitsDescribedBy === "error-summary" &&
        partial.betaInvalid === null,
      "path " + partial.path + ", alert " +
        JSON.stringify(partial.alert) + ", checked " +
        partial.betaChecked + "/" + partial.limitsChecked +
        ", alert focused " + partial.alertFocused);

    // The error state itself must stay keyboard-crossable
    // within its recorded bound, recovery controls
    // reachable, Shift+Tab mirroring forward (judged in
    // crisis_defects; the step names the count here).
    // Phone width for the error traversal (track DT
    // review): the gate is a first-run page, so its
    // error state must cross at 375px too.
    await send("Emulation.setDeviceMetricsOverride", {
      width: 375, height: 812, deviceScaleFactor: 2,
      mobile: true,
    }, sessionId);
    const betaCrisis = await crisisAudit(
      sessionId, "beta-partial-error");
    crisis.push(betaCrisis);
    await send("Emulation.setDeviceMetricsOverride", {
      width: 1280, height: 900, deviceScaleFactor: 1,
      mobile: false,
    }, sessionId);
    // Exact ordered focus inventory (track DT review):
    // a count bound alone would mirror duplicated or
    // polluted stops faithfully in reverse.
    // crisisAudit focuses proof-id 0 (the skip link)
    // first, so the recorded walk starts after it.
    const expectedStops = [
      "a.brand [DataWatch]",
      "a [Free checker]",
      "a.user [proof-unaccepted]",
      "a [Alerts]", "a [Support]", "a [Account]",
      "button.nav-logout [Log out]",
      "a [beta terms (version 2)]",
      "a [pilot data terms]",
      "input", "input",
      "button.btn.btn-primary [Accept and continue]",
      "a [API]", "a [Changelog]", "a [Privacy]",
      "a [Terms]", "a [Beta terms]",
      "a [Account help]", "a [Accessibility]",
      "a [Contact]",
    ];
    const sequenceOk = JSON.stringify(betaCrisis.elements) ===
      JSON.stringify(expectedStops);
    await step("beta-error-traversal",
      betaCrisis.tabStops >= 17 && betaCrisis.tabStops <= 23 &&
        sequenceOk,
      betaCrisis.tabStops +
        " tab stops on partial-acceptance error state" +
        " at 375px (bound 17-23), sequence " +
        (sequenceOk ? "exact"
          : JSON.stringify(betaCrisis.elements)));

    // Tick the remaining box by keyboard from the top
    // of the page (the traversal ended at the last
    // stop; the beta box stayed ticked through the
    // error render).
    await evaluate(sessionId,
      "(() => { const el = document.querySelector(" +
      "'[data-proof-id=\"0\"]'); if (el) el.focus(); " +
      "return true; })()");
    hit = await tabUntil(sessionId,
      'el.tagName === "INPUT" && el.name === "accept_limits"');
    await pressKey(sessionId, " ", "Space", 32);
    const both = await evaluate(sessionId, `(() => ({
      beta: document.querySelector(
        'input[name="accept_beta"]').checked,
      limits: document.querySelector(
        'input[name="accept_limits"]').checked,
    }))()`);
    await step("beta-accept-both",
      both.beta && both.limits,
      "checked " + both.beta + "/" + both.limits);
    hit = await tabUntil(sessionId,
      'el.tagName === "BUTTON" && ' +
      'el.textContent.trim() === "Accept and continue"');
    await pressKey(sessionId, "Enter", "Enter", 13);
    path = await waitPath(sessionId, "^/$");
    const dashAfter = await waitFor(sessionId,
      "document.body && document.body.innerText" +
      ".includes('New dataset')");
    const gateGone = await evaluate(sessionId,
      "!document.body.innerText" +
      ".includes('Before your first dataset')");
    await pressKey(sessionId, "Tab", "Tab", 9);
    const firstStop = await focusInfo(sessionId);
    await step("beta-accept-dashboard",
      path === "/" && dashAfter && gateGone &&
        firstStop.text === "Skip to content",
      "landed on " + path + ", dashboard " + dashAfter +
        ", gate gone " + gateGone + ", first tab stop " +
        JSON.stringify(firstStop.text));

  } catch (err) {
    steps.push({ name: "recovery-aborted", ok: false,
                 detail: err.message, focus: null });
  }
  return { steps, crisis };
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
  // Accessibility tree (track AW): primary-control roles and
  // names on the core pages, desktop width.
  const ax = (config.axPages || []).includes(page.name) &&
      viewport.label === "desktop"
    ? await axTree(sessionId) : null;
  const tabs = await tabTraversal(sessionId,
    viewport.fullTabs ? 400 : 25);
  // Arrow-key proof for radio groups on full-Tab viewports.
  // Runs before the skip-link activation and the reload that
  // follows it, so the changed checked option is discarded.
  const radio = viewport.fullTabs
    ? await radioExercise(sessionId) : null;
  // Shift+Tab reverse traversal (tracks AZ/BC) on builder,
  // run, login, and dataset: focus the twelfth forward stop,
  // then walk backwards and record the sequence for the
  // classifier.
  let reverse = null;
  if (viewport.fullTabs &&
      ["builder", "run", "login", "dataset"]
        .includes(page.name)) {
    const forward = tabs.map((t) => t.proofId)
      .filter((id) => id !== null).slice(0, 12);
    if (forward.length >= 6) {
      await evaluate(sessionId,
        "document.querySelector('[data-proof-id=\"" +
        forward[forward.length - 1] + "\"]').focus(); true");
      const backward = [];
      for (let i = 0; i < forward.length - 1; i++) {
        await pressShiftTab(sessionId);
        const state = await evaluate(sessionId,
          FOCUS_STATE_JS);
        backward.push(state ? state.proofId : null);
      }
      reverse = { forward, backward };
    }
  }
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
           audit, ax, tabs, radio, reverse, skip, forced,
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
    // The builder warns before leaving with unsaved work
    // (beforeunload). A keyboard user confirms leaving; the
    // harness accepts the dialog the same way, or navigation
    // hangs forever in headless Chromium.
    if (msg.method === "Page.javascriptDialogOpening") {
      send("Page.handleJavaScriptDialog", { accept: true },
        msg.sessionId).catch(() => {});
    }
    if (msg.method && eventWaiters.has(msg.method)) {
      const waiters = eventWaiters.get(msg.method);
      eventWaiters.delete(msg.method);
      for (const waiter of waiters) waiter(msg.params || {});
    }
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
    (v) => (!page.viewports || page.viewports.includes(v.label)) &&
      (!axOnly || v.label === "desktop"));
  const wanted = (page) => !axOnly ||
    (config.axPages || []).includes(page.name);
  const results = [];
  // Local iteration aid: DATAWATCH_RENDERED_TASK_ONLY=1 skips
  // the page audits and runs only the keyboard task. CI never
  // sets it; the full gate always audits first.
  const taskOnly = !!config.taskOnly;
  const axOnly = !!config.axOnly;
  for (const page of taskOnly ? []
      : config.pages.filter(
          (p) => !p.auth && !p.auth2 && !p.auth3 && wanted(p))) {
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

  for (const page of taskOnly ? []
      : config.pages.filter((p) => p.auth && wanted(p))) {
    for (const viewport of viewportsFor(page)) {
      console.error("audit " + page.name + " @" + viewport.label);
      results.push(await auditPage(sessionId, page, viewport));
    }
  }

  // Extra accounts: empty-state pages (auth2) and the
  // blocked beta-accept gate (auth3, track DT review:
  // audit the blocked state, not an accepted variant).
  for (const [flag, username] of taskOnly ? []
      : [["auth2", config.username2],
         ["auth3", config.unaccepted2Username]]) {
    if (!config.pages.some((p) => p[flag] && wanted(p))) {
      continue;
    }
    await navigate(sessionId, config.base + "/");
    await evaluate(sessionId, `(() => {
      const form = document.querySelector(
        'form[action$="/logout"], form[action="/logout"]');
      if (form) form.requestSubmit();
      return !!form;
    })()`);
    // Wait until the logout actually lands (form gone), or the
    // in-flight logout can clear the next login's session.
    for (let i = 0; i < 50; i++) {
      const loggedOut = await evaluate(sessionId,
        "!document.querySelector('form[action$=logout]')");
      if (loggedOut) break;
      await sleep(100);
    }
    await navigate(sessionId, config.base + "/login");
    await evaluate(sessionId, `(() => {
      document.querySelector('[name="username"]').value =
        ${JSON.stringify(username)};
      document.querySelector('[name="password"]').value =
        ${JSON.stringify(config.password)};
      document.querySelector("form").requestSubmit();
      return true;
    })()`);
    let after = "/login";
    for (let i = 0; i < 50 && after.startsWith("/login"); i++) {
      await sleep(100);
      after = await evaluate(sessionId, "location.pathname");
    }
    if (after.startsWith("/login")) {
      throw new Error(flag + " login failed, still on " + after);
    }
    for (const page of config.pages.filter(
        (p) => p[flag] && wanted(p))) {
      for (const viewport of viewportsFor(page)) {
        console.error("audit " + page.name + " @" + viewport.label);
        results.push(await auditPage(sessionId, page, viewport));
      }
    }
  }
  // Keyboard-only task completion (track AW), after the audits
  // so its dataset cannot pollute the audited pages.
  console.error("keyboard task");
  const task = axOnly ? null : await keyboardTask(sessionId);
  console.error("keyboard recovery");
  const recovery = axOnly ? null
    : await keyboardRecovery(sessionId);
  const version = await send("Browser.getVersion", {});
  console.log(JSON.stringify(
    { browser: version.product, results, task, recovery }));
  ws.close();
}

main().catch((err) => {
  console.error("driver failed: " + err.message);
  process.exit(1);
});

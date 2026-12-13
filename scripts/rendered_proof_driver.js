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
  await sleep(150);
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
  return {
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
  return {
    element: s + (label ? " [" + label + "]" : ""),
    outlineStyle: st.outlineStyle,
    outlineWidth: st.outlineWidth,
    boxShadow: st.boxShadow,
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
  let previous = null;
  for (let i = 0; i < maxTabs; i++) {
    await send("Input.dispatchKeyEvent", {
      type: "keyDown", key: "Tab", code: "Tab",
      windowsVirtualKeyCode: 9, nativeVirtualKeyCode: 9,
    }, sessionId);
    await send("Input.dispatchKeyEvent", {
      type: "keyUp", key: "Tab", code: "Tab",
      windowsVirtualKeyCode: 9, nativeVirtualKeyCode: 9,
    }, sessionId);
    await sleep(30);
    const state = await evaluate(sessionId, FOCUS_STATE_JS);
    if (!state) break;
    const key = state.element + "|" + stops.length;
    if (previous === state.element && stops.length > 1 &&
        stops[0].element === state.element) break;
    stops.push(state);
    previous = state.element;
    void key;
  }
  return stops;
}

async function auditPage(sessionId, page, width) {
  const mobile = width <= 480;
  await send("Emulation.setDeviceMetricsOverride", {
    width, height: mobile ? 812 : 900,
    deviceScaleFactor: mobile ? 2 : 1, mobile,
  }, sessionId);
  await send("Emulation.setTouchEmulationEnabled",
    { enabled: mobile }, sessionId);
  await navigate(sessionId, config.base + page.path);
  const audit = await evaluate(sessionId, AUDIT_JS);
  const tabs = await tabTraversal(sessionId, 220);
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
  const motion = await evaluate(sessionId, `(() => {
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
    for (const el of document.querySelectorAll("body *")) {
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
  })()`);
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
  await send("Emulation.setEmulatedMedia",
    { media: "", features: [] }, sessionId);

  let screenshot = null;
  if (config.screenshotDir) {
    const shot = await send("Page.captureScreenshot",
      { format: "png" }, sessionId);
    screenshot = page.name + "-" + width + ".png";
    fs.writeFileSync(path.join(config.screenshotDir, screenshot),
      Buffer.from(shot.data, "base64"));
  }

  let pdf = null;
  if (page.pdf && width === config.widths[0]) {
    const res = await send("Page.printToPDF", {
      printBackground: true, preferCSSPageSize: true,
    }, sessionId);
    const bytes = Buffer.from(res.data, "base64");
    const file = page.name + "-chromium.pdf";
    fs.writeFileSync(path.join(config.outDir, file), bytes);
    pdf = { file, bytes: bytes.length };
  }

  return { page: page.name, width, audit, tabs, skip, forced,
           forcedTabs, motion, print, screenshot, pdf };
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

  const results = [];
  for (const page of config.pages.filter((p) => !p.auth)) {
    for (const width of config.widths) {
      console.error("audit " + page.name + " @" + width);
      results.push(await auditPage(sessionId, page, width));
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
  await sleep(600);
  const afterLogin = await evaluate(sessionId, "location.pathname");
  if (afterLogin.startsWith("/login")) {
    throw new Error("login failed, still on " + afterLogin);
  }

  for (const page of config.pages.filter((p) => p.auth)) {
    for (const width of config.widths) {
      console.error("audit " + page.name + " @" + width);
      results.push(await auditPage(sessionId, page, width));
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

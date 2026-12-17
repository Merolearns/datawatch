// A188 pure assertion helpers (no Guidepup import) so the exact
// pass/fail logic can be unit-tested on any OS, including Linux.
// A spoken-phrase PASS here is only ever computed from a real
// NVDA/VoiceOver phrase log captured on Windows/macOS; unit tests
// feed it recorded/synthetic logs to validate the logic only.
export const EXPECT = {
  en: {
    comboName: /search places/i,
    optionText: "Pollak Library Study",
    optionAria: "Pollak Library, Study",
    headed: "Headed to Pollak Library — best lots below.",
    headedPhrase: /Headed to Pollak Library/,
    closeName: /close lot details/i,
  },
  es: {
    comboName: /buscar lugares/i,
    optionText: "Pollak Library Estudio",
    optionAria: "Pollak Library, Estudio",
    headed: "Con destino a Pollak Library — mejores estacionamientos abajo.",
    headedPhrase: /Con destino a Pollak Library/,
    closeName: /cerrar detalles/i,
  },
  ar: {
    comboName: /البحث عن أماكن/,
    optionText: "Pollak Library دراسة",
    optionAria: "Pollak Library, دراسة",
    headed: "متجه إلى Pollak Library — أفضل المواقف أدناه.",
    headedPhrase: /متجه إلى Pollak Library/,
    closeName: /إغلاق تفاصيل/,
  },
};

// The A146 run-together defect, in any language leg. A235: also
// the Titan Shops half of that defect — "(Bookstore)Food" passed
// checkOptions whenever the Pollak option was spaced.
export const RUN_TOGETHER =
  /Library(Study|Estudio|دراسة)|\(Bookstore\)Food|PollakLibrary|Headedto/;

export const phraseLogContains = (phrases, re) =>
  phrases.some((p) => re.test(String(p)));

// DOM option texts: Pollak option exactly spaced, nothing run together.
export function checkOptions(optionTexts, lang) {
  return {
    spaced:
      optionTexts.includes(EXPECT[lang].optionText) &&
      !optionTexts.some((t) => RUN_TOGETHER.test(t)),
    detail: optionTexts.join(" | "),
  };
}

// Spoken log: headed-to announcement present, run-together absent.
export function checkSpoken(phrases, lang) {
  return {
    headedSpoken: phraseLogContains(phrases, EXPECT[lang].headedPhrase),
    runTogetherSpoken: phraseLogContains(phrases, RUN_TOGETHER),
  };
}

// --- A235 Orca transcript regression pin (PARTIAL evidence only) ---
// A226 captured a real Orca (Linux) spoken transcript. Orca is not
// NVDA and not VoiceOver: this pin only stops that partial
// evidence, and the assertion logic itself, from silently
// regressing. It never closes the NVDA/VoiceOver spoken gap
// (row 52 stays PARTIAL). Unlike checkSpoken (loose on purpose:
// NVDA/VoiceOver may split phrases), the Orca pin is exact —
// whole-utterance equality, in order — so a truncated, negated,
// reordered, or run-together transcript fails.
export const ORCA_EXPECT = {
  loaded: "Finished loading SmartPark — CSUF Parking.",
  option: "Pollak Library, Study.",
  headed: EXPECT.en.headed,
};

// Orca --debug-file lines:
//   HH:MM:SS.micro - SPEECH OUTPUT: '<utterance>' {...}
export function parseOrcaTranscript(text) {
  return [...String(text).matchAll(/SPEECH OUTPUT: '([^']*)'/g)].map(
    (m) => m[1],
  );
}

export function checkOrcaTranscript(utterances) {
  const list = utterances.map(String);
  const failures = [];
  const at = (exact) => list.indexOf(exact);
  if (list.length === 0) failures.push("empty transcript");
  if (at(ORCA_EXPECT.loaded) < 0) failures.push("loaded utterance missing");
  if (at(ORCA_EXPECT.option) < 0)
    failures.push("exact spaced option utterance missing");
  if (at(ORCA_EXPECT.headed) < 0)
    failures.push("exact headed-to utterance missing");
  if (
    at(ORCA_EXPECT.loaded) >= 0 &&
    at(ORCA_EXPECT.option) >= 0 &&
    at(ORCA_EXPECT.loaded) > at(ORCA_EXPECT.option)
  )
    failures.push("option spoken before page loaded");
  if (
    at(ORCA_EXPECT.option) >= 0 &&
    at(ORCA_EXPECT.headed) >= 0 &&
    at(ORCA_EXPECT.option) > at(ORCA_EXPECT.headed)
  )
    failures.push("headed-to spoken before option");
  if (list.some((u) => RUN_TOGETHER.test(u)))
    failures.push("run-together utterance present");
  return { pass: failures.length === 0, failures };
}

// --- A235 packet Node 24 guard ---
// @guidepup/guidepup 0.41.0 + @guidepup/setup 0.30.0 declare
// engines node>=24. A226 fixed the packet copy to Node 24 but the
// repo copy stayed on 22 (workflows + config) with no engines
// field, so a dispatch would have run unsupported. This guard
// fails if any leg drifts back.
// Job header (2-space indent key under `jobs:`) governing the
// line at `index`, or null. Lets wiring checks prove two pin
// steps sit in two different jobs, so deleting/softening one
// job's leg is caught by the surviving leg running the pin.
function jobOf(text, index) {
  const before = String(text).slice(0, index);
  const headers = [...before.matchAll(/^ {2}([A-Za-z0-9_-]+):\s*$/gm)];
  return headers.length ? headers[headers.length - 1][1] : null;
}

// A249: main CI wiring for the drift guard. ci.yml (push to
// main + PR) is repo-only — it is not a packet file and cannot
// be parity-compared — so the pin itself verifies its wiring:
// exactly 2 exact pin steps in 2 different jobs (deleting one
// is caught immediately by the other job's pin run), no
// --write-manifest (regen in CI masks drift), no
// continue-on-error anywhere (a softened gate is not a gate;
// adding one deliberately means updating this guard + manifest
// + packet in the same change), no if:false on/above a pin
// step or in its job header. Before A249 ci.yml ran no pin at
// all and the SR workflows trigger only on dispatch / the
// a188-sr-probe branch, so a drifted packet file landing on
// main was detected by no CI run. A253: residual variants
// (trigger narrowing, any if:/shell:/environment:, runs-on/
// strategy/timeout softening, checkout ref, stub step, fake
// block-scalar pin line, duplicate keys) passed that guard
// 23/23, so trigger, pin steps, and pin job headers are now
// pinned in exact shape with blanket key bans.
export function checkCiWiring(ciText) {
  const failures = [];
  if (typeof ciText !== "string" || ciText.length === 0)
    return { pass: false, failures: ["ci.yml missing/empty in repo layout"] };
  const lines = ciText.split("\n");
  const meaningful = (l) => l.trim() !== "" && !/^\s*#/.test(l);
  const norm = (l) => l.replace(/\s+#.*$/, "").trim();
  // A253 residual variants (probe: 23/23 passed the A249 guard):
  // trigger narrowing, any if: expression/position/quoting,
  // shell:/env stubbing, runs-on/environment/strategy/timeout
  // softening, checkout ref pinning, a stub step overwriting
  // the pin, a fake pin line inside a block scalar, and
  // duplicate run:/job keys. The wiring is therefore pinned
  // in exact shape; changing it deliberately means updating
  // this guard + manifest + packet in the same change.
  if (/--write-manifest/.test(ciText))
    failures.push("ci.yml: --write-manifest in CI would mask packet drift");
  if (/continue-on-error/.test(ciText))
    failures.push("ci.yml: continue-on-error softens a gate step");
  // Blanket key bans (same philosophy as continue-on-error):
  // any if: can disable a step/job, shell:/defaults: can
  // no-op every run step, environment: can approval-gate a
  // job, NODE_OPTIONS/BASH_ENV can stub the pin process.
  for (const [re, why] of [
    [/^\s*['"]?if['"]?\s*:/m, "if: condition can disable a gate step/job"],
    [/^\s*['"]?shell['"]?\s*:/m, "shell: override can no-op a gate step"],
    [/^\s*['"]?defaults['"]?\s*:/m, "defaults: can rewire every run step"],
    [/^\s*['"]?environment['"]?\s*:/m, "environment: can approval-gate a job"],
    [/^ {4}['"]?uses['"]?\s*:/m, "job-level uses: replaces steps with a reusable workflow"],
    [/NODE_OPTIONS|BASH_ENV/, "NODE_OPTIONS/BASH_ENV can stub the pin process"],
  ])
    if (re.test(ciText)) failures.push(`ci.yml: ${why}`);
  // Trigger pinned exactly: push to main (docs-only paths-ignore
  // only) + pull_request to main. Narrowing branches, dropping
  // PR, adding sr-probe/** or **.yml to paths-ignore, or going
  // workflow_dispatch-only all fail here.
  const onStarts = lines.map((l, i) => (/^on:\s*$/.test(l) ? i : -1)).filter((i) => i >= 0);
  const jobsStarts = lines.map((l, i) => (/^jobs:\s*$/.test(l) ? i : -1)).filter((i) => i >= 0);
  if (onStarts.length !== 1) failures.push(`ci.yml: expected exactly 1 top-level on:, got ${onStarts.length}`);
  if (jobsStarts.length !== 1) failures.push(`ci.yml: expected exactly 1 top-level jobs:, got ${jobsStarts.length}`);
  if (onStarts.length === 1) {
    let end = lines.length;
    for (let j = onStarts[0] + 1; j < lines.length; j++)
      if (/^[A-Za-z"'][^ ]*:/.test(lines[j])) { end = j; break; }
    const onLines = lines.slice(onStarts[0], end).filter(meaningful).map(norm);
    const wantOn = [
      "on:", "push:", "branches: [main]", "paths-ignore:",
      '- "**.md"', '- "docs/**"', "pull_request:", "branches: [main]",
    ];
    if (JSON.stringify(onLines) !== JSON.stringify(wantOn))
      failures.push(`ci.yml: trigger block drifted from pinned push-main + PR shape: ${onLines.join(" / ")}`);
  }
  // Pin steps pinned exactly: name line + run line, nothing
  // else in the step (no if/env/shell/duplicate run: before
  // or after), at exact step indentation (a lookalike line
  // inside a block scalar is deeper and does not count).
  const PIN_NAME = "      - name: Orca pin + sr-probe drift guard (A249, partial evidence only)";
  const PIN_RUN = "        run: node sr-probe/tests/orca-pin.mjs";
  const pinIdx = lines.map((l, i) => (l === PIN_RUN ? i : -1)).filter((i) => i >= 0);
  if (pinIdx.length !== 2)
    failures.push(
      `ci.yml: expected exactly 2 exact orca-pin run steps (two jobs), got ${pinIdx.length}`,
    );
  // No other executable mention of the pin: a stub/cp/sed/rm
  // step naming it (comments excepted) is tampering.
  for (const l of lines)
    if (l.includes("orca-pin") && l !== PIN_RUN && !/^\s*#/.test(l))
      failures.push(`ci.yml: non-step orca-pin mention (stub/tamper?): ${l.trim()}`);
  const prevMeaningful = (i) => { for (let j = i - 1; j >= 0; j--) if (meaningful(lines[j])) return j; return -1; };
  const nextMeaningful = (i) => { for (let j = i + 1; j < lines.length; j++) if (meaningful(lines[j])) return j; return -1; };
  const pinJobs = [];
  for (const i of pinIdx) {
    const p = prevMeaningful(i);
    if (p < 0 || lines[p] !== PIN_NAME)
      failures.push(`ci.yml: orca-pin step at line ${i + 1} is not the exact pinned name+run step`);
    const n = nextMeaningful(i);
    if (n >= 0 && !/^ {6}- /.test(lines[n]) && !/^ {0,2}\S/.test(lines[n]))
      failures.push(`ci.yml: extra key after orca-pin run at line ${i + 1}: ${lines[n].trim()}`);
    let jobStart = -1;
    for (let j = i; j >= 0; j--)
      if (/^ {2}[A-Za-z0-9_-]+:\s*$/.test(lines[j])) { jobStart = j; break; }
    pinJobs.push(jobStart >= 0 ? lines[jobStart].trim().slice(0, -1) : null);
    // Pin job body: exactly one plain checkout before the pin,
    // no ref:/path:/sparse-checkout tampering (a ref: main
    // checkout would check main, not the PR, in PR runs).
    let jobEnd = lines.length;
    for (let j = jobStart + 1; j < lines.length; j++)
      if (/^ {2}[A-Za-z0-9_-]+:\s*$/.test(lines[j]) || /^[A-Za-z"'][^ ]*:/.test(lines[j])) { jobEnd = j; break; }
    const jobLines = jobStart >= 0 ? lines.slice(jobStart, jobEnd) : [];
    const checkouts = jobLines.filter((l) => l === "      - uses: actions/checkout@v4").length;
    if (checkouts !== 1)
      failures.push(`ci.yml: pin job at line ${jobStart + 1} expected exactly 1 plain checkout step, got ${checkouts}`);
    for (const l of jobLines)
      if (/^\s*['"]?(ref|path|sparse-checkout|sparse-checkout-cone-mode)['"]?\s*:/.test(l))
        failures.push(`ci.yml: checkout tampering key in pin job: ${l.trim()}`);
  }
  if (pinIdx.length === 2 && JSON.stringify([...pinJobs].sort()) !== JSON.stringify(["test-scripts", "test-web"]))
    failures.push(`ci.yml: orca-pin steps must sit in test-scripts + test-web, got ${pinJobs.join(",")}`);
  // Pin job headers pinned exactly (name/runs-on/timeout/steps):
  // self-hosted runs-on, environment, strategy matrix, needs,
  // container, or a 1-minute timeout all drift the header.
  const wantHeaders = {
    "test-scripts": ["test-scripts:", "name: Gate + checker unit tests (Node + Python)", "runs-on: ubuntu-latest", "timeout-minutes: 15", "steps:"],
    "test-web": ["test-web:", "name: Vitest (SPA)", "runs-on: ubuntu-latest", "timeout-minutes: 15", "steps:"],
  };
  for (const [job, want] of Object.entries(wantHeaders)) {
    const starts = lines.map((l, i) => (l === `  ${job}:` ? i : -1)).filter((i) => i >= 0);
    if (starts.length !== 1) {
      failures.push(`ci.yml: expected exactly 1 ${job} job (duplicate job key?), got ${starts.length}`);
      continue;
    }
    const header = [];
    for (let j = starts[0]; j < lines.length; j++) {
      if (meaningful(lines[j])) header.push(norm(lines[j]));
      if (/^\s*steps:\s*$/.test(lines[j])) break;
    }
    if (JSON.stringify(header) !== JSON.stringify(want))
      failures.push(`ci.yml: ${job} header drifted from pinned shape: ${header.join(" / ")}`);
  }
  return { pass: failures.length === 0, failures };
}

export function checkPacketNode24({ workflowTexts, packageJson, configText }) {
  const failures = [];
  workflowTexts.forEach((text, i) => {
    const versions = [...String(text).matchAll(/node-version:\s*"?(\d+)"?/g)].map(
      (m) => Number(m[1]),
    );
    if (versions.length < 2)
      failures.push(`workflow ${i}: expected >=2 node-version pins, got ${versions.length}`);
    for (const v of versions)
      if (v < 24) failures.push(`workflow ${i}: node-version ${v} < 24`);
    // A249 CI-wiring pin: a bare mention of orca-pin.mjs is not
    // wiring. Each SR workflow has 2 jobs and each must run the
    // exact pin command before install, unsoftened — echo,
    // continue-on-error, if:false, a deleted job leg, a
    // --write-manifest regen step (which would mask drift in
    // CI), or pin-after-install all fail here, in-pin, even
    // before the manifest hash leg is consulted.
    const wf = String(text);
    const pinLines = [...wf.matchAll(/^\s*run: node tests\/orca-pin\.mjs\s*$/gm)];
    if (pinLines.length !== 2)
      failures.push(
        `workflow ${i}: expected exactly 2 exact orca-pin run steps (one per job), got ${pinLines.length}`,
      );
    if (/--write-manifest/.test(wf))
      failures.push(`workflow ${i}: --write-manifest in CI would mask packet drift`);
    if (/continue-on-error/.test(wf))
      failures.push(`workflow ${i}: continue-on-error softens a gate step`);
    if (/^\s*if:\s*(\$\{\{\s*)?false\b/m.test(wf))
      failures.push(`workflow ${i}: if:false disables a step`);
    const installs = [...wf.matchAll(/^\s*- run: npm install\b/gm)];
    if (installs.length < 2)
      failures.push(`workflow ${i}: expected >=2 npm install steps, got ${installs.length}`);
    else if (
      pinLines.length === 2 &&
      !(pinLines[0].index < installs[0].index && pinLines[1].index < installs[1].index)
    )
      failures.push(`workflow ${i}: orca-pin must run before npm install in each job`);
    if (pinLines.length === 2 && jobOf(wf, pinLines[0].index) === jobOf(wf, pinLines[1].index))
      failures.push(`workflow ${i}: both orca-pin steps in one job (other job ungated)`);
  });
  const engines = packageJson?.engines?.node ?? "";
  const floor = /^>=\s*(\d+)$/.exec(String(engines).trim());
  if (!floor || Number(floor[1]) < 24)
    failures.push(`package.json engines.node "${engines}" is not >=24`);
  if (/Node 22/.test(String(configText)))
    failures.push("playwright.config.js still says Node 22");
  if (!/Node >=24/.test(String(configText)))
    failures.push("playwright.config.js missing Node >=24 note");
  if (!/orca-chromium-PARTIAL/.test(String(configText)))
    failures.push("playwright.config.js linux leg not labelled orca-chromium-PARTIAL");
  return { pass: failures.length === 0, failures };
}

// --- A241 packet/repo drift guard ---
// The dispatch packet (finish-A188/packet/, copied verbatim to a
// repo root) and this repo carry the same 7 files. A226 edited
// only the packet and the repo silently stayed behind; A235
// re-synced by hand and guarded Node 24, but a one-copy edit to
// the spec, a workflow runner, a Guidepup version, the config
// device, or the pin transcript still passed the pin (A241
// probe: 5 of 6 drift-only mutations exited 0). So every packet
// file's sha256 is pinned in packet-manifest.json (the manifest
// itself is the 8th parity file): editing any one file in
// either copy without re-syncing both copies and regenerating
// the manifest fails the pin wherever it runs. A249: regen is
// itself guarded — `--write-manifest --parity <otherRoot>`
// refuses unless both copies already agree on every packet
// file (manifest excluded) and writes the identical manifest
// to both, so a one-copy edit can no longer be blessed by an
// unguarded regen (A249 probe: drift + regen exited 0, a
// missing file regen wrote a null pin, regen ignored guard
// failures and junk args). `--parity <otherRoot>`
// byte-compares the two copies directly. Hash maps are
// {posixPath: sha256hex}; callers hash, these stay pure.
export const PACKET_FILES = [
  ".github/workflows/a188-sr.yml",
  ".github/workflows/a188-sr-selfhosted.yml",
  "sr-probe/package.json",
  "sr-probe/playwright.config.js",
  "sr-probe/tests/sr.spec.js",
  "sr-probe/tests/assertions.mjs",
  "sr-probe/tests/orca-pin.mjs",
];
export const PACKET_MANIFEST = "sr-probe/tests/packet-manifest.json";
export const PACKET_PARITY_FILES = [...PACKET_FILES, PACKET_MANIFEST];
const SHA256_RE = /^[0-9a-f]{64}$/;

export function checkPacketManifest(hashes, manifest) {
  const failures = [];
  if (!manifest || typeof manifest !== "object")
    return { pass: false, failures: ["packet manifest missing/not an object"] };
  if (manifest.algorithm !== "sha256")
    failures.push(`packet manifest algorithm "${manifest.algorithm}" is not sha256`);
  const pinned = manifest.files ?? {};
  for (const f of PACKET_FILES) {
    if (!SHA256_RE.test(String(hashes?.[f] ?? "")))
      failures.push(`${f}: missing/malformed sha256 (file absent?)`);
    else if (!SHA256_RE.test(String(pinned[f] ?? "")))
      failures.push(`${f}: missing/malformed manifest pin`);
    else if (hashes[f] !== pinned[f])
      failures.push(`${f}: drifted from packet manifest pin`);
  }
  for (const f of Object.keys(pinned))
    if (!PACKET_FILES.includes(f))
      failures.push(`${f}: manifest pin for unknown packet file`);
  return { pass: failures.length === 0, failures };
}

// Two copies (packet vs repo) as hash maps. Every parity file
// must exist in both and match; any extra file present in only
// one copy is drift too (a new probe file added to one copy).
export function checkPacketParity(a, b) {
  const failures = [];
  const keys = new Set([
    ...PACKET_PARITY_FILES,
    ...Object.keys(a ?? {}),
    ...Object.keys(b ?? {}),
  ]);
  for (const f of [...keys].sort()) {
    const ha = a?.[f];
    const hb = b?.[f];
    if (!SHA256_RE.test(String(ha ?? "")))
      failures.push(`${f}: missing in first copy`);
    else if (!SHA256_RE.test(String(hb ?? "")))
      failures.push(`${f}: missing in second copy`);
    else if (ha !== hb) failures.push(`${f}: packet/repo copies differ`);
  }
  return { pass: failures.length === 0, failures };
}

# UI/UX state matrix and screenshot critique

Frozen Dec 17, 2026 from the threads-uiux design research
report (owner order via Venture Studio HQ): a frozen state
matrix screenshotted before and after every styling pass,
non-pixel invariant checks that stay green through intentional
restyles, design-system tokens as brief context before building,
and a screenshot-and-critique loop where the reviewer is never
the author. This doc is the DataWatch application. It records
what the existing rendered-proof harness already covers, the
invariants added with it, and the gaps that remain honest gaps
instead of claimed coverage.

## Design-system tokens (brief context)

Single source: the `:root` block in `static/style.css`.
Tropical Aqua primary `#00b3a6`, button `#007e7a` (AA on white
button ink), Glacier info `#5baff9`, amber warning and red fail
semantics unchanged from the previous palette. Every hex
literal in the stylesheet lives in `:root` (plus its print
remap); templates and chart code carry no hard-coded colors.
`tests/test_palette_ah.py` pins the token values, the AA text
pairs, and the no-hard-coded-colors rule. Type is two stacks
declared once in the stylesheet: system sans for UI,
`ui-monospace` stack for code and values. There is no gradient
and no WebGL anywhere in the console; motion is transform and
opacity only, with a reduced-motion instant fallback. Any
styling brief starts from these tokens, never from a blank
palette: that is what stops the default purple-gradient look.

## The frozen matrix

Axes: route, viewport, theme, state. The harness
(`scripts/rendered_proof.py` plus
`scripts/rendered_proof_driver.js`) runs in CI on every push
and fails the build on defects. Screenshots for every
page-viewport combination land in the proof output directory
(`<page>-<viewport>.png`).

### Routes

Audited pages: landing, login, checker, share (logged out);
dashboard, builder, dataset, run, digest (logged in);
not-found, expired-share, empty-dashboard, beta-accept, and
pilot-data-terms states. Crisis states reached mid-recovery
(expired form, lockout, draft banner, partial beta acceptance)
are walked by the recovery script with recorded tab-stop
bounds. Routes not in the matrix yet are listed under gaps.

### Viewports

Desktop 1280x900, phone 375x812, small phone 320x700,
landscape phone 812x375, and 200% zoom (640 CSS px). Full
Tab traversal and the motion scan run on desktop and phone;
state pages run at desktop and small.

### Theme

One theme: dark slate with Tropical Aqua. There is no light
theme toggle, so the theme axis is the three renderings the
product actually ships: screen, forced-colors (emulated,
buttons keep borders, links underlined, focus visible), and
print (token remap to paper values, identity block, QR decode
from pixels, PDF text on-page in two engines). A future light
theme joins the matrix as a new axis value before it ships,
not after.

### States

- Empty: empty dashboard (second account, seeded dataset must
  not leak into it), expired share, 404.
- Error: crisis states above, dirty run with violations on
  dataset, run, and share pages.
- Long name: the seeded dataset name is 63 characters (the
  matrix case is at least 60) and the seeded dirty file carries
  a long unbroken note value that must wrap instead of pushing
  the page sideways.
- Loading: server-rendered pages have no data-loading state;
  the loading surfaces are the navigation skeleton handoff on
  dashboard and dataset (aria-busy on main, skeleton bars) and
  button-to-progress on submit. These are transitions-kit
  behavior, covered by their own tests, not screenshot states.
  Recorded here so nobody claims a loading screenshot exists.

Executed cells today: 55 page-viewport combinations (9 pages
at 5 viewports, 5 state pages at 2). Forced-colors, reduced
motion, and print assertions ride on those cells rather than
multiplying them; the critique screenshots are the same cells.
Documented cells are the matrix above; executed cells are what
the harness ran; a route added to the app does not enter the
matrix until it is added to the harness inventory and this doc.

## Invariants (non-pixel, restyle-proof)

Checked on every audited page-viewport combination:

- No horizontal overflow: document scroll width within the
  viewport, and no element extending past it outside a
  scrollable ancestor (no element box exceeding its container
  sideways).
- No self-clipped text: an element carrying its own text must
  not hide part of it behind its own `overflow: hidden` or
  `clip` on either axis. Form fields (input, textarea, select,
  option; never button) are exempt because their value scrolls
  by design, designed ellipsis is exempt only when `title`
  equals the full text, and the screen-reader-only exemption
  matches the computed visually-hidden pattern, not a class
  name. Text clipped by an ancestor, pseudo-element content,
  and SVG or canvas text are not covered; this is a
  self-clipping audit, not a general guarantee. Added
  Dec 17, 2026 (track JF).
- Text contrast at or above WCAG AA: 4.5:1, 3:1 for large
  text (at least 24px, or at least 18.66px bold), measured on
  computed color over the effective background layers.
  Disabled controls are exempt (WCAG inactive-component
  exception). Foreground alpha and ancestor opacity composite
  over the background. Image or gradient backgrounds cannot
  be judged from computed style, so they are counted and fail
  the audit as incomplete, never silently skipped; sample caps
  fail the same way. Added Dec 17, 2026 (track JF). Static token-pair AA
  stays pinned in `tests/test_palette_ah.py`; this invariant
  catches the pairings a restyle actually renders.
- Focus indicator present on every Tab stop, contrasting at
  least 3:1, inside the viewport; skip link first and working.
- Tap targets at least 44px (inline prose links 24px),
  primary controls hit-testable at five points, not covered
  by sticky bars.
- Forced-colors and reduced-motion emulation engage;
  accessibility tree names on primary controls; inventory
  blind spots (shadow DOM, iframes, canvas, uninventoried
  ARIA roles, script-injected interactives) fail unless
  allowlisted with a reason a reviewer can judge.

Pixel diffs are deliberately not a gate: during a legitimate
restyle they turn into bulk-accept. Screenshots are for the
critique loop below; invariants are the gate.

## Screenshot-and-critique loop

For every styling pass, in order:

1. Before: run the harness, keep the screenshots. The frozen
   matrix is the before picture; a state that is not in the
   matrix gets added to it first, with its tab-stop bound.
2. Build from the token brief above. Copy-in components over
   runtime libraries; pin anything copied; no-license sources
   are rejected, never copied.
3. After: run the harness again. Invariants must be green;
   a red invariant is a defect in the restyle, not a reason
   to loosen the check.
4. Critique: a reviewer who did not author the change reads
   the before/after screenshots (landing and dashboard at
   minimum, plus every page the pass touched) and sends it
   back if the design looks off: hierarchy, spacing rhythm,
   alignment, one primary action per view, no samey card
   wall. The builder does not grade their own screenshots.
5. Record the critique outcome in the track report: defects
   found and fixed, or none found, stated plainly.

First run of the loop (Dec 17, 2026, track JF): landing and
dashboard screenshots from the local harness run were reviewed
against the matrix; outcome recorded in the track report.

## Gaps (honest, not covered)

- Routes outside the matrix: account, account-help, support,
  admin pages, examples and template checker pages, API docs,
  accessibility page, changelog, beta terms, dataset delete,
  email and digest variants beyond the one digest page. They
  get the static token and template rules, not rendered proof.
- No real screen-reader session and no real iPhone, Safari, or
  VoiceOver pass. Emulation is not a device.
- No light theme exists to matrix. Forced-colors and print
  are the alternate renderings covered.
- Loading skeletons are behavior-tested, not screenshotted.
- Text contrast cannot judge image or gradient backgrounds
  (none exist in the console today; one appearing fails the
  audit as incomplete until it gets its own check) and does
  not judge placeholder text, which the token pair test covers
  statically. Hover, visited, and active state contrast,
  icons, and chart marks are outside the invariant.
- The 60-character case is a dataset name. A 60-character
  username, tag, or column name is not seeded.

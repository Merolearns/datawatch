# Rendered accessibility checks (sampled)

Generated 2026-12-14 by `scripts/rendered_proof.py` against a
scratch loopback instance with seeded data (long dataset
name, dirty run with violations, share link). Engine:
HeadlessChrome/159.0.8154.6 headless shell via the DevTools protocol,
plus WeasyPrint for print-to-PDF text proof.

## What was checked

- Pages: landing, checker, share (logged out), dashboard,
  builder, dataset, run, digest (logged in) at desktop
  1280px, phone 375px, small 320px, landscape 812x375,
  and 200% zoom (640 CSS px); 404, expired share, and
  empty dashboard states at desktop and 320px.
- Horizontal overflow: document scroll width and every
  element extending past the viewport outside a scrollable
  ancestor.
- Tap targets: controls at least 44px tall (label box for
  checkbox and radio), inline prose links at least 24px.
- Hit-testing: primary controls receive the tap at their
  center (elementFromPoint), not covered by sticky bars.
- Focus indicator contrast at least 3:1 against the
  background behind the focused element.
- Keyboard: real Tab-key traversal, skip link first, every
  stop shows an outline or shadow indicator and sits in the
  viewport. Details sections are expanded first, and on
  desktop and phone every tabbable element must be reached
  or carry an allowlist reason (radio groups are reached
  with arrow keys after one Tab stop).
- Radio arrow keys: every visible radio group is exercised
  for real on desktop and phone. ArrowDown must cycle
  focus and checked together through every option and
  wrap; ArrowUp must wrap back. This proves the traversal
  allowlist reason instead of assuming it.
- Inventory blind spots: shadow DOM, iframes, canvas,
  ARIA-role widgets outside the inventory selector, and
  interactive nodes injected by script after load fail
  the proof unless allowlisted with a reason.
- QR decode: the printed share QR code is screenshotted
  under print emulation and decoded from pixels with the
  vendored jsQR; the payload must equal the printed link.
- Chromium PDF text: identity block, verification code,
  print date and page furniture, share expiry,
  extracted with the stdlib parser in scripts/pdf_text.py.
- PDF on-page visibility: identity text runs carry page
  coordinates in both engines (Chromium through the
  stdlib parser's matrix tracking, WeasyPrint through
  pypdf) and must sit inside the page MediaBox, so text
  rendered off-page cannot pass on presence alone.
- Forced-colors emulation: media engages, buttons keep a
  border, links underlined, focus indicator present.
- Reduced-motion emulation: button transitions compute to
  zero duration.
- Print media: navigation hidden, identity block visible on
  run and share; Chromium print-to-PDF produced for both.
- Accessibility tree: primary controls on landing,
  builder, dataset, run, and share announce a role and
  a page-unique name in Chromium's tree.
- Shift+Tab reverse traversal on builder and run must
  walk the forward stops in exact reverse, and every
  page stays within its recorded tab-stop bound.
- Keyboard failure recovery: wrong password, builder
  validation error (summary focused, link jumps to
  the field), failed check acknowledged, and session
  expiry with builder draft restore after re-login.
- Keyboard-only task: sign in, create a dataset from a
  vendor template, add a contract column with the
  add-row button, save, upload through the file picker,
  read the run result, create and revoke a share link,
  with focus asserted after every step.
- WeasyPrint PDF text: identity block, verification code,
  server print date, margin-box page furniture, share link
  with expiry and QR caption.

## Results

46 page-viewport combinations run: eight
pages at all five viewports plus three error/empty
states at desktop and 320px. Zero defects below means
zero defects found by these checks in the combinations
run, not a claim that the pages are defect-free.

- landing @desktop: PASS; 38 tab stops reaching 38/38 tabbable elements (2 allowlisted), 38 interactive elements, scrollWidth 1265/1280
- landing @phone: PASS; 38 tab stops reaching 38/38 tabbable elements (2 allowlisted), 38 interactive elements, scrollWidth 375/375
- landing @small: PASS; 25 tab stops reaching 25/38 tabbable elements (2 allowlisted), 38 interactive elements, scrollWidth 320/320
- landing @landscape: PASS; 25 tab stops reaching 25/38 tabbable elements (2 allowlisted), 38 interactive elements, scrollWidth 812/812
- landing @zoom200: PASS; 25 tab stops reaching 25/38 tabbable elements (2 allowlisted), 38 interactive elements, scrollWidth 625/640
- checker @desktop: PASS; 36 tab stops reaching 36/36 tabbable elements (2 allowlisted), 36 interactive elements, scrollWidth 1265/1280
- checker @phone: PASS; 36 tab stops reaching 36/36 tabbable elements (2 allowlisted), 36 interactive elements, scrollWidth 375/375
- checker @small: PASS; 25 tab stops reaching 25/36 tabbable elements (2 allowlisted), 36 interactive elements, scrollWidth 320/320
- checker @landscape: PASS; 25 tab stops reaching 25/36 tabbable elements (2 allowlisted), 36 interactive elements, scrollWidth 812/812
- checker @zoom200: PASS; 25 tab stops reaching 25/36 tabbable elements (2 allowlisted), 36 interactive elements, scrollWidth 625/640
- share @desktop: PASS; 5 tab stops reaching 5/5 tabbable elements (1 allowlisted), 5 interactive elements, scrollWidth 1265/1280
  QR decode: payload matches printed share link (397px screenshot)
- share @phone: PASS; 5 tab stops reaching 5/5 tabbable elements (1 allowlisted), 5 interactive elements, scrollWidth 375/375
- share @small: PASS; 5 tab stops reaching 5/5 tabbable elements (1 allowlisted), 5 interactive elements, scrollWidth 320/320
- share @landscape: PASS; 5 tab stops reaching 5/5 tabbable elements (1 allowlisted), 5 interactive elements, scrollWidth 812/812
- share @zoom200: PASS; 5 tab stops reaching 5/5 tabbable elements (1 allowlisted), 5 interactive elements, scrollWidth 625/640
- not-found @desktop: PASS; 13 tab stops reaching 13/13 tabbable elements (1 allowlisted), 13 interactive elements, scrollWidth 1280/1280
- not-found @small: PASS; 13 tab stops reaching 13/13 tabbable elements (1 allowlisted), 13 interactive elements, scrollWidth 320/320
- expired-share @desktop: PASS; 1 tab stops reaching 1/1 tabbable elements (1 allowlisted), 1 interactive elements, scrollWidth 1280/1280
- expired-share @small: PASS; 1 tab stops reaching 1/1 tabbable elements (1 allowlisted), 1 interactive elements, scrollWidth 320/320
- dashboard @desktop: PASS; 27 tab stops reaching 27/27 tabbable elements (3 allowlisted), 27 interactive elements, scrollWidth 1265/1280
- dashboard @phone: PASS; 27 tab stops reaching 27/27 tabbable elements (3 allowlisted), 27 interactive elements, scrollWidth 375/375
- dashboard @small: PASS; 25 tab stops reaching 25/27 tabbable elements (3 allowlisted), 27 interactive elements, scrollWidth 320/320
- dashboard @landscape: PASS; 25 tab stops reaching 25/27 tabbable elements (3 allowlisted), 27 interactive elements, scrollWidth 812/812
- dashboard @zoom200: PASS; 25 tab stops reaching 25/27 tabbable elements (3 allowlisted), 27 interactive elements, scrollWidth 625/640
- builder @desktop: PASS; 142 tab stops reaching 142/142 tabbable elements (8 allowlisted), 142 interactive elements, scrollWidth 1265/1280
- builder @phone: PASS; 142 tab stops reaching 142/142 tabbable elements (8 allowlisted), 142 interactive elements, scrollWidth 375/375
- builder @small: PASS; 25 tab stops reaching 25/142 tabbable elements (8 allowlisted), 142 interactive elements, scrollWidth 320/320
- builder @landscape: PASS; 25 tab stops reaching 25/142 tabbable elements (8 allowlisted), 142 interactive elements, scrollWidth 812/812
- builder @zoom200: PASS; 25 tab stops reaching 25/142 tabbable elements (8 allowlisted), 142 interactive elements, scrollWidth 625/640
- dataset @desktop: PASS; 51 tab stops reaching 51/51 tabbable elements (13 allowlisted), 53 interactive elements, scrollWidth 1265/1280
  radio retention_mode: 3 options arrow-key cycled with wrap, focus and checked together
- dataset @phone: PASS; 51 tab stops reaching 51/51 tabbable elements (13 allowlisted), 53 interactive elements, scrollWidth 375/375
  radio retention_mode: 3 options arrow-key cycled with wrap, focus and checked together
- dataset @small: PASS; 25 tab stops reaching 24/51 tabbable elements (13 allowlisted), 53 interactive elements, scrollWidth 320/320
- dataset @landscape: PASS; 25 tab stops reaching 25/51 tabbable elements (13 allowlisted), 53 interactive elements, scrollWidth 812/812
- dataset @zoom200: PASS; 25 tab stops reaching 25/51 tabbable elements (13 allowlisted), 53 interactive elements, scrollWidth 625/640
- run @desktop: PASS; 18 tab stops reaching 18/18 tabbable elements (5 allowlisted), 18 interactive elements, scrollWidth 1265/1280
- run @phone: PASS; 19 tab stops reaching 18/18 tabbable elements (5 allowlisted), 18 interactive elements, scrollWidth 375/375
- run @small: PASS; 19 tab stops reaching 18/18 tabbable elements (5 allowlisted), 18 interactive elements, scrollWidth 320/320
- run @landscape: PASS; 18 tab stops reaching 18/18 tabbable elements (5 allowlisted), 18 interactive elements, scrollWidth 812/812
- run @zoom200: PASS; 18 tab stops reaching 18/18 tabbable elements (5 allowlisted), 18 interactive elements, scrollWidth 625/640
- digest @desktop: PASS; 15 tab stops reaching 15/15 tabbable elements (2 allowlisted), 15 interactive elements, scrollWidth 1280/1280
- digest @phone: PASS; 15 tab stops reaching 15/15 tabbable elements (2 allowlisted), 15 interactive elements, scrollWidth 375/375
- digest @small: PASS; 15 tab stops reaching 15/15 tabbable elements (2 allowlisted), 15 interactive elements, scrollWidth 320/320
- digest @landscape: PASS; 15 tab stops reaching 15/15 tabbable elements (2 allowlisted), 15 interactive elements, scrollWidth 812/812
- digest @zoom200: PASS; 15 tab stops reaching 15/15 tabbable elements (2 allowlisted), 15 interactive elements, scrollWidth 625/640
- empty-dashboard @desktop: PASS; 23 tab stops reaching 23/23 tabbable elements (4 allowlisted), 23 interactive elements, scrollWidth 1265/1280
- empty-dashboard @small: PASS; 23 tab stops reaching 23/23 tabbable elements (4 allowlisted), 23 interactive elements, scrollWidth 320/320

## Keyboard-only task completion

- find-log-out: ok (tabbed 7 stops)
- log-out: ok (logout form gone)
- focus-username: ok (tabbed 6 stops)
- tab-to-password: ok (focus on password)
- focus-log-in: ok (tabbed 1 stops)
- sign-in: ok (landed on /)
- focus-new-dataset: ok (tabbed 9 stops)
- open-builder: ok (landed on /datasets/new)
- focus-template: ok (tabbed 8 stops)
- pick-template: ok (select value quickbooks-customers)
- tab-to-variant: ok (focus on template_variant_pick)
- pick-required-only: ok (variant required)
- focus-use-template: ok (tabbed 1 stops)
- template-draft: ok (1 column rows, draft heading true)
- focus-dataset-name: ok (tabbed 19 stops)
- focus-add-column: ok (tabbed 35 stops)
- add-column: ok (2 rows, focus col_name in new row true, announced "Column 2 added; 2 columns total. Name the new column.")
- name-new-column: ok (column name value proof_note)
- focus-save: ok (tabbed 35 stops)
- save-dataset: ok (landed on /datasets/3)
- focus-file-input: ok (tabbed 18 stops)
- pick-file: ok (picked keyboard-proof.csv)
- focus-run-check: ok (tabbed 2 stops)
- read-run-result: ok (landed on /runs/4, banner "100.0/100: Pass")
- focus-create-share: ok (tabbed 11 stops)
- create-share-link: ok (share URL shown once, focus on new-share-url)
- focus-revoke: ok (tabbed 3 stops)
- revoke-share-link: ok (status Revoked true, revoke buttons left 0, focus on share-heading)

## Keyboard failure recovery

- wrong-password: ok (focus error-summary, username kept "proof-task")
- error-summary-link: ok (tabbed 1 stops, focus on password)
- fix-password: ok (landed on /)
- open-failed-run: ok (banner "93.8/100: Fail")
- focus-manage-acknowledgements: ok (tabbed 12 stops)
- acknowledge-warning: ok (badge true, acknowledge buttons left 1, focus on warning-acknowledgements, path /datasets/2#warning-acknowledgements, error "")
- builder-duplicate-column: ok (focus error-summary, link #col-name-6, summary "There is a problem Column 'order_id' is listed twice. Go to the field that needs")
- error-link-to-field: ok (focus on col-name-6 value "order_id")
- fix-duplicate-column: ok (landed on /datasets/4)
- draft-before-expiry: ok (draft in localStorage true)
- session-expired: ok (landed on /login?next=/datasets/new)
- relogin: ok (landed on /datasets/new)
- restore-draft: ok (dataset name "Recovery draft dataset", focus on dataset_name)

## Defects

None found by these checks in this run.

## Defects this proof found and fixed (first run)

- Dataset page laid out 664px wide on a 375px phone: the
  trend chart SVG carries a fixed 640px width and had no
  max-width cap. Fixed with an svg max-width rule.
- Tap targets under the floor: brand link 30-36px, footer
  links 41px, summary toggles 24px, checkbox and radio
  labels 23-26px, tag-remove button 36px, inline prose
  and list links 16-17px. All raised to 44px controls and
  24px inline links.
- Forced-colors: the borderless logout and tag-remove
  buttons outranked the forced-colors button border rule
  and lost their boundary. Selectors added there.
- Track AQ extensions (320px, landscape, 200% zoom, 404,
  expired share, empty dashboard, hit-testing, focus
  contrast) found: share-page focus ring at 2.63:1 on
  the light share background (now button teal, CanvasText
  in forced colors); expired-share page had no skip link
  or main landmark (added); scrollable tables are
  keyboard-focusable in Chromium but had a 1.14:1 default
  ring (now the brand ring). The proof runs in CI
  through the test suite; see docs/rendered-proof-ci.md.

## WeasyPrint print-to-PDF

- run: 3 page(s), 2869 extracted characters, all expected strings present
- share: 3 page(s), 1843 extracted characters, all expected strings present

## Chromium print-to-PDF text

- run: 3 page(s), 2311 extracted characters, verification code DW-JH7K-HBJU, all expected strings present
- share: 3 page(s), 1561 extracted characters, verification code DW-JH7K-HBJU, all expected strings present

## Honest engine limits

- Headless Chromium forced-colors emulation is not a real
  Windows High Contrast session; system color values are
  Chromium defaults, not a user's theme.
- 375px device emulation is not a real phone: no real
  touch, no mobile browser chrome, no iOS Safari quirks.
- Tab traversal and the keyboard task prove
  reachability, a visible indicator, and task
  completion; they do not prove screen-reader
  announcement quality or reading order sense. The
  file picker step uses CDP file-chooser interception,
  not an operating-system dialog.
- QR decode uses a screenshot under print emulation at
  desktop width, decoded by jsQR; a physical printout
  scanned by a phone camera, real-printer scaling, and
  Safari or Firefox printing are still unproven. The
  printed page states link expiry and that anyone
  holding it can open the report until then.
- Margin-box furniture is asserted in both WeasyPrint and
  Chromium PDF text. Chromium renders margin boxes and
  counters but not string-set, so the margin title and
  date are WeasyPrint-only; the identity block carries a
  paper-only print date line so Chromium printouts are
  dated too. Other print engines may omit furniture.
- Traversal completeness covers elements present in the
  DOM with details expanded. Interactive nodes injected
  by script after load are flagged as blind spots. The
  keyboard task exercises the builder add-row button
  for real; other action-triggered injection (add-rule,
  add-list, promote) is not exercised.
- PDF positions are text-run origins inside the page box
  (CropBox where present); they do not prove glyphs are
  not clipped by a clipping path, covered by later
  paint, rendered invisible (rendering mode, opacity,
  optional content), or colored to match the paper.
- Accessibility-tree assertions cover primary-control
  roles and names on five pages at desktop width. They
  are not a screen-reader session: announcement order,
  states, relationships, and live-region timing in a
  real reader (VoiceOver, NVDA, JAWS) are unproven.
- Radio exercise focuses the group programmatically;
  that Tab reaches the group's stop is proven by the
  traversal completeness check. Shift+Tab reverse
  traversal is asserted on builder and run from a
  programmatically focused stop; exit past the first
  stop into browser chrome is not exercised.
- Session expiry is simulated by clearing cookies,
  not by waiting out a real session lifetime, and
  the recovery scripts are still an emulated browser,
  not a screen-reader session.

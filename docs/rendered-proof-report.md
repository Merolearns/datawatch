# Rendered accessibility checks (sampled)

Generated 2026-12-13 by `scripts/rendered_proof.py` against a
scratch loopback instance with seeded data (long dataset
name, dirty run with violations, share link). Engine:
HeadlessChrome/159.0.8154.6 headless shell via the DevTools protocol,
plus WeasyPrint for print-to-PDF text proof.

## What was checked

- Pages: landing, checker, share (logged out), dashboard,
  builder, dataset, run, digest (logged in), at 1280px and
  375px widths.
- Horizontal overflow: document scroll width and every
  element extending past the viewport outside a scrollable
  ancestor.
- Tap targets: controls at least 44px tall (label box for
  checkbox and radio), inline prose links at least 24px.
- Keyboard: real Tab-key traversal, skip link first, every
  stop shows an outline or shadow indicator and sits in the
  viewport.
- Forced-colors emulation: media engages, buttons keep a
  border, links underlined, focus indicator present.
- Reduced-motion emulation: button transitions compute to
  zero duration.
- Print media: navigation hidden, identity block visible on
  run and share; Chromium print-to-PDF produced for both.
- WeasyPrint PDF text: identity block, verification code,
  server print date, margin-box page furniture, share link
  with expiry and QR caption.

## Results

- landing @1280px: PASS; 37 tab stops, 37 interactive elements, scrollWidth 1265/1280
- landing @375px: PASS; 37 tab stops, 37 interactive elements, scrollWidth 375/375
- checker @1280px: PASS; 35 tab stops, 35 interactive elements, scrollWidth 1265/1280
- checker @375px: PASS; 35 tab stops, 35 interactive elements, scrollWidth 375/375
- share @1280px: PASS; 5 tab stops, 5 interactive elements, scrollWidth 1265/1280
- share @375px: PASS; 5 tab stops, 5 interactive elements, scrollWidth 375/375
- dashboard @1280px: PASS; 26 tab stops, 26 interactive elements, scrollWidth 1265/1280
- dashboard @375px: PASS; 26 tab stops, 26 interactive elements, scrollWidth 375/375
- builder @1280px: PASS; 106 tab stops, 141 interactive elements, scrollWidth 1265/1280
- builder @375px: PASS; 106 tab stops, 141 interactive elements, scrollWidth 375/375
- dataset @1280px: PASS; 50 tab stops, 52 interactive elements, scrollWidth 1265/1280
- dataset @375px: PASS; 50 tab stops, 52 interactive elements, scrollWidth 375/375
- run @1280px: PASS; 17 tab stops, 17 interactive elements, scrollWidth 1265/1280
- run @375px: PASS; 18 tab stops, 17 interactive elements, scrollWidth 375/375
- digest @1280px: PASS; 14 tab stops, 14 interactive elements, scrollWidth 1280/1280
- digest @375px: PASS; 14 tab stops, 14 interactive elements, scrollWidth 375/375

## Defects

None found in this run.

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

## WeasyPrint print-to-PDF

- run: 3 page(s), 2403 extracted characters, all expected strings present
- share: 3 page(s), 1777 extracted characters, all expected strings present

## Honest engine limits

- Headless Chromium forced-colors emulation is not a real
  Windows High Contrast session; system color values are
  Chromium defaults, not a user's theme.
- 375px device emulation is not a real phone: no real
  touch, no mobile browser chrome, no iOS Safari quirks.
- Tab traversal proves reachability and a visible
  indicator; it does not prove screen-reader announcement
  quality or reading order sense.
- QR presence is asserted as inline SVG in the share HTML
  and its caption in PDF text; the code was not decoded
  from rendered pixels.
- Margin-box furniture is asserted through WeasyPrint,
  which supports @page margin boxes; Chromium print-to-PDF
  output was produced and sized but its text was not
  extracted.

# Launch gate re-score, December 15, 2026 (track DN)

Scope: current main d22c4a0, 1824 tests, live beta at the nip.io
host. This re-scores the seven gates from the December 13, 2026
review against code and docs in this repository only. Scores are
readiness percentages, not quality grades: 100 means nothing on
that gate blocks the next launch step. Every score below names
its evidence and its remaining gap. No users, revenue, or pilot
signal is claimed; none exists yet.

## Scores

| Gate | Dec 13 | Dec 15 | Move reason |
| --- | --- | --- | --- |
| Pen-test | 91 | 85 | Webhook signing, step-up, overlap purge |
| Seven-point | 86 | 83 | Signing docs, ops visibility, focus proof |
| Abuse and scale | 64 | 70 | Signing, purge heartbeat, CI speed fix |
| Break tests | 78 | 79 | Two-conversation, same-minute, live region |
| Network failure | 75 | 73 | Half-open probes, backfill, partial purge |
| Legal | 56 | 57 | Wording kept truthful, substance unchanged |
| Readiness | 63 | 64 | Ops visibility, signing, purge recovery |

## 1. Pen-test: 85

Evidence: cross-user 404 matrix over every object route family;
API keys, share tokens, and email tokens hashed and shown once;
source auth header host-bound and never rendered or exported;
per-IP and per-account login brakes with IPv6 /64 bucketing;
PBKDF2 at 600,000 iterations with rehash on login; CSP nonce,
HSTS, frame and content-type headers, authenticated no-store;
SSRF-safe fetch (HTTPS 443 only, IP pinning, redirect
revalidation); CSV formula-injection hardening; pip-audit gate
in CI; per-dataset webhook signing secrets encrypted at rest
with fingerprint, rotation overlap, step-up password on rotate
and revoke, fail-closed delivery when a secret cannot decrypt,
and daily purge of expired overlap secrets with ops visibility.

Gap: no independent external pen test has run. The score is
self-assessed from tests and review, which caps it below the
December 13 figure despite stronger controls: internal tests
prove the controls the team remembered to build, and both
checker reviewers capped this gate in the low-to-mid 80s
until independent validation exists. Read this gate as an
internal security review, not a pen-test result. An
authenticated external scan of auth, upload parsing, and SSRF
egress is a must-fix before public beta, not before a named
closed pilot. Workflow
Actions are tag-pinned, not SHA-pinned; the paste-ready pins in
docs/ci-hardening.md still wait on a web UI edit the current
token cannot push.

## 2. Seven-point: 83

Evidence: truthful landing and pricing copy (free during beta,
planned pricing labeled); public API docs verified against code
including signature verification example; accessibility
statement with named limits; support route in product with
operator replies, redaction, and rate limits; changelog kept
current with one entry per date enforced by test; rendered
proof harness in CI covering widths, zoom, forced colors,
print, keyboard task and recovery flows; restore buttons named
with version, seconds, and preview; focus returns to the
restored box with a live-region announcement.

Gap: no real screen-reader session and no real-phone pass;
checks run in an emulated browser and the statement says so,
which caps this gate in the low 80s however complete the
internal checklist is.
Email-dependent flows (verification, reset, alert email) are
built but dark, so the product cannot yet recover a locked-out
user by email.

## 3. Abuse and scale: 70

Evidence: docs/hidden-cost-audit.md is current and specific.
Hard stops everywhere volume could become cost: checker
concurrency and hourly caps, ingest per-key and per-account
caps, account quotas that block growth and never delete, mail
daily cap persisted in the database, webhook hourly caps
persisted with backfill after outage, per-address edge cap,
circuit breakers with decay and half-open probes for mail and
webhooks, bounded queues that drop with a log line, idempotent
creates, and a CI suite fast enough to stay inside its
10-minute job timeout after the test-hashing fix.

Gap: no CDN, WAF, or DDoS absorption in front of the single
VPS; the app-level cap blunts a flood only after it reaches
the box. The Caddy 8 MB body cap snippet still needs an
operator append, validate, and reload. One container, one
SQLite database, one worker process: vertical headroom is
measured (load proof, December 12) but there is no horizontal
path yet, and none is needed at pilot scale.

## 4. Break tests: 79

Evidence: 1824 tests; rendered proof gate in CI with keyboard
task proof, failure recovery scripts, crisis traversal forward
and reverse, two real conversations on the admin page, restore
proof for reply and note kinds, same-minute label distinctness,
exact tab-stop bounds with held-version accounting, stale-salt
hint, cross-tab clear, displacement parking, and clause-level
failure diagnostics. Parser caps on rows, columns, cells,
decompression, and JSON pre-scan bounds are test-pinned.

Gap: harness proof is emulated Chromium only. Real Safari,
real phone hardware, and slow-network behavior remain
unverified. Pin tests are partly syntactic; the rendered gate
is the behavioral evidence and it runs one browser engine.

## 5. Network failure: 73

Evidence: webhook fair queue with per-dataset and global caps,
persisted circuit breakers, half-open probe with
generation-bound outcomes, exact dropped counters with plain
reasons, fallback admission backfill with lifetime totals,
mail probe with salted idempotency key, signing fail-closed
instead of unsigned downgrade, purge partial record with
ownership fencing, heartbeat, bounded hourly retry, and ops
page distinction between in-progress, interrupted, and stuck.
Backups nightly with verify and restore drill tooling; uptime
workflow opens a deduped issue and closes it on recovery.

Gap: off-host backup copy is not configured; backups exist on
the same host only, so there is no disaster recovery yet, and
every run logs that warning. Dropped alerts are dropped, not
replayed, by design and disclosed with exact counters; for a
recurring-validation product alert delivery is core loop, so
email dark plus no replay caps this gate in the low 70s.
Pilot users must explicitly accept webhook or in-app alerts,
or email flips on first.
A restart during a database outage can forget pending fallback
admissions, a stated bound in the audit doc.

## 6. Legal: 57

Evidence: privacy, terms, and beta terms drafts are versioned,
dated, plainly marked draft pending owner and attorney review,
and truthful about beta status, planned pricing, measurement,
retention, and the absence of a business contact address.
Accessibility statement makes no conformance claim. No
marketing send path exists, pinned by test, so no consent
record is owed yet.

Gap: everything substantive is owner-bound. Attorney review
before paid launch, business identity and contact address,
DMCA agent, license pick (LICENSE-DRAFT.md), age-line
approval, and the DataWatch name itself, which is in active
commercial use elsewhere and needs the rename decision before
brand spend. None of this blocks a closed pilot run under
draft beta terms with named participants; all of it blocks
paid launch.

## 7. Readiness: 64

Evidence: deploy workflow with smoke test, healthz, uptime
alerting, ops page covering secret rotation state, mail
breaker, backfill history, overlap counts, purge heartbeat and
stuck warnings; pilot success dashboard with truthful zeros;
onboarding checklist in docs; support thread with internal
notes, correction chains, and draft parking; measurement
funnel headlined by repeat deliveries and stated prices.

Gap: email provider account and domain do not exist, so
verification, reset, and alert email stay dark and the public
address is still a nip.io hostname. No pilot has run, so
readiness for distribution is unproven however complete the
operations surface is.

## Must-fix list

Team-fixable, free, sequenced next:

1. Caddy body-cap snippet: operator append, validate, reload,
   then verify live. Named in the audit doc since track CF.
   Pilot blocker: a ready snippet left unapplied is a known
   hole carried into the pilot for no benefit.
2. Workflow SHA pins via web UI paste from docs/ci-hardening.md.
3. Real-device pass plan executed on whatever hardware is on
   hand, with findings filed as tracks.
4. Off-host backup destination wiring once the owner names one;
   the hook, warning, and restore drill tooling already exist.
   Pilot blocker once other people's files are involved:
   restore from the off-host copy, not only locally.
5. Pilot data terms in the onboarding checklist: synthetic or
   anonymized files until attorney review, and a recorded
   acceptance of the beta terms per participant.
6. Authenticated external scan before public beta.

Owner-bound, money or identity, sequenced last:

1. Rename and domain decision, then domain purchase.
2. Free email provider account under the December 14 signup
   authority, then domain authentication for production send.
3. Pilot outreach approval: channels, copy, wave shape, offer.
4. Business identity, contact address, DMCA agent, license
   pick, age-line approval.
5. Attorney review and payment setup, only at pilot signal.

## Recommendation

Fix the pilot blockers, then closed pilot, then public free
beta, then paid. Three engineering items still gate a credible
pilot: off-host backup restored from off-host, the Caddy body
cap applied and verified, and an explicit alert promise
(webhook or in-app accepted in writing, or email on). With
those closed, a named pilot on synthetic or anonymized files
with recorded beta-terms acceptance is defensible; a neutral
codename for invitations avoids building goodwill on a name
that must be abandoned. Real client files wait for
attorney-reviewed data terms, and public beta waits for the
external scan, rename, domain, and email. The binding constraint is distribution
and identity, not engineering: outreach approval starts the
pilot; rename, domain, and email flip-on gate the public free
beta; attorney review, business identity, and payment setup
gate paid launch and should wait for pilot signal (repeat
deliveries on the same contract plus a stated price).

## Residuals

Scores are self-assessed from repository evidence and describe
internal checklist completion, not externally validated
readiness; no external pen test, screen-reader session, or
real-device pass has run. Abuse and scale 70 is a closed-pilot
score; it is materially lower for public scale.
Legal and readiness scores move only when owner decisions land.
Abuse and scale stays capped until a CDN or WAF tier exists in
front of the VPS, which needs the domain.

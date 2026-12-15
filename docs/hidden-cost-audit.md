# Hidden-cost safety audit (track CF, December 14, 2026)

Owner rule: hard spend caps that stop, rate limits, CDN or WAF
protection, an accessibility gate, access tests with no client
secrets, written consent before marketing contact, and no
self-triggering functions. Safe side always. Free fixes ship now;
anything over $5 stays owner-gated and sequenced last.

DataWatch is self-hosted Flask and SQLite behind Caddy on a shared
VPS. There is no metered cloud spend inside the app today: no paid
API is called, email transport is dark until an owner account and
domain exist, and the container runs with a fixed memory limit.
The caps below are therefore stops on outbound work and provider
volume before either can become a bill.

## 1. Spend caps, rate limits, CDN and WAF: fixed, one gap

Pass, already in place before this audit:

- Free checker: 2 concurrent checks, 600 admitted checks per hour
  across all visitors, 20 per session per hour, plus row, column,
  cell, text, and decompression caps. Nothing is stored.
- Login: per account-and-address, per-address, and aggregate
  account brakes. Signup: hourly and concurrency gates.
- Ingest API: 60 per hour per key, 120 per hour per account,
  invalid-token throttling, 5 MB body cap.
- Account quotas stop growth: 100 datasets, 10,000 runs, and
  250 MB retained source per account. Quotas block, never delete.
- Webhook test sends: 5 per dataset per hour. Support messages:
  5 per hour. Password reset mail: 5 per session and 120 global
  per hour, and token mail caps per user and purpose per hour.
- Scheduled fetch: at most 2 fetches at once, minimum schedule
  interval 15 minutes, HTTPS on port 443 only, pinned public IPs,
  bounded redirects, body, and time.

Fixed in track CF:

- Mail hard daily cap that stops sending before the network call.
  Default 100 per UTC day, matching the Resend free tier daily
  allowance. DATAWATCH_MAIL_DAILY_CAP overrides it, 0 stops all
  mail, and an invalid value falls back to the default instead of
  unlimited. The cap counts attempts and persists in the app
  database (track CI), so a restart cannot refill it; it is a
  spend stop and not a billing record.
- Alert webhook hard hourly caps: 120 dispatches per dataset,
  120 per target host across datasets, and 600 across the app.
  Caps count logical deliveries, each at most two attempts in one
  five-second deadline, and owner test sends count too. Blocked
  dispatches are recorded in the delivery log with the stop
  reason and zero network attempts, and never reach the network.
  Cap state persists in the app database (track CL), so a
  restart cannot refill the hourly budget; the in-process
  counters are only a fallback when the database cannot be read.
  Fallback admissions during an outage are backfilled into the
  persisted guard on recovery (track CN), and the ops page
  notes the last backfill count and time (track CP); pending
  fallback rows
  live in memory, so a restart during an outage can forget them
  and the cap can overshoot by those admissions. That is the
  stated bound, not a hard guarantee across that compound
  failure.
- Manual fetch-now cap: 30 per account per hour, on top of the
  existing concurrency cap. Scheduled checks are unaffected.
- App-level per-address request cap in edge.py: 1,800 requests
  per minute by default, hashed address buckets, static assets,
  favicon, and health checks exempt.
  DATAWATCH_EDGE_RATE_LIMIT_PER_MINUTE overrides it and 0
  disables it for a local load test.
- Caddy snippet now caps request bodies at 8 MB at the edge. The
  app still refuses bodies over 5 MB; the extra room is multipart
  framing around a maximum-size upload. This takes effect when
  the owner or operator next appends the snippet to the shared
  Caddyfile and validates and reloads it; the app caps above do
  not wait for that step.

Gap, owner: there is no CDN, WAF, or DDoS protection in front of
the VPS, and standard Caddy has no rate-limit directive without a
plugin build. The app-level cap blunts a flood after it reaches
the box; it cannot absorb a volumetric attack. Putting a free CDN
or WAF tier in front needs a domain the owner controls, so it is
sequenced with the rename and domain decision. Owner: Amr, domain
word. Cost until then: $0, risk accepted and named here.

## 2. Accessibility gate: pass, one fix

Pass, already gated in CI: keyboard-only core loop and recovery
flows with focus assertions, skip link first, visible focus ring,
radio arrow keys, tab-stop bounds, accessibility-tree name
uniqueness, AA contrast computed in tests, forced-colors and print
inventories over every paint declaration, 320px and 375px widths,
landscape, 200 percent zoom, 44px tap targets, reduced-motion
gating, and status always as text, never color alone. There are
no img elements in templates, so there is no missing alt text;
the trend chart is inline SVG with a role and label.

Fixed in track CF: the score trend chart now links to the run
history table directly below it, and that table carries a caption
naming it as the chart data. The accessibility statement no longer
lists a missing data-table alternative.

Gap, owner: no real screen-reader session (NVDA, JAWS, or
VoiceOver) and no real-phone pass yet; checks run in an emulated
browser. The statement says this plainly and makes no conformance
claim. Owner: Amr, device or tester time. Cost: $0 in code.

## 3. Access tests, no client secrets: fixed

Pass, already in place: owner checks on dataset, run, alert,
share, API key, settings, tags, digest, clone, and retention
routes; API keys and share and email tokens stored hashed and
shown once or never; source auth header stored server-side, bound
to its host, never rendered or exported; webhook and source URLs
never logged; account export excludes secrets; CSP, frame, and
content-type headers on every response; authenticated pages are
no-store.

Fixed in track CF: one cross-user matrix test now covers every
object route family in app, trust, and recurring (dataset read,
contract export, edit, version, delete page, run, run export, API
runs, and every dataset and share write) asserting 404 for a
second signed-in user and no state change behind the 404s.
Support and admin routes are covered by their own suites and were
left to the parallel support track.

Gap, owner: none in code. RLS does not apply because there is no
shared database service; authorization is owner checks in the app
against SQLite, which the matrix test now pins route by route.

## 4. Consent before marketing contact: pass

There is no marketing send path. No SMS, call, newsletter, or
promotional sender exists in the mail, monitor, or trust code,
and a test pins that. The only outbound mail kinds are
transactional: address verification the user asked for, password
reset the user asked for, and per-dataset alert email that stays
off until the owner turns it on for that dataset with a verified
address, with turn-off wording in every alert. Webhooks go only
to a URL the dataset owner saved. Nothing is sent to anyone who
did not ask for that exact message, so no TCPA consent record is
needed until a marketing channel is proposed. Any future
marketing text, call, or email needs written consent recorded
before the first send. Owner: Amr, before any such channel.

## 5. Self-triggering functions: fixed

Pass, already in place: the scheduler is one thread that sleeps
between ticks, so ticks never overlap; a due schedule advances by
its interval instead of bursting to catch up; pattern-blocked and
quota-blocked datasets move forward instead of spinning; freshness,
acknowledgement, rename, and previous-secret alerts dedupe by
claim rows and keys so each event alerts once; alert email claims
exactly one send attempt per alert; ingest and builder, import,
and clone creates are idempotent; mail sends once with no retry;
fetch redirects are bounded; every queue is bounded and drops
with a log line instead of growing.

Fixed in track CF:

- Mail circuit breaker: five consecutive provider failures open
  the circuit for fifteen minutes. Sends stop before the network
  call and are counted, so a broken key cannot be retried by
  every alert.
- Webhook circuit breaker: five consecutive failed deliveries
  open a per-dataset circuit for fifteen minutes. The owner test
  send bypasses the breaker so a fixed endpoint can be proven,
  and its success closes the breaker. It still counts against
  the hourly caps.
- Webhook retry backoff: the second and final attempt waits a
  quarter second, inside the existing five-second deadline.
  Maximum attempts stay at two.

Fixed in track CL:

- Breaker failure decay: a failure older than one hour stops
  counting toward the consecutive threshold for both breakers,
  so five failures spread over days no longer pause a healthy
  endpoint or provider.
- Mail breaker operator reset: the ops page shows the breaker
  state and resume time, and an admin can reset it once the
  provider problem is fixed. The reset is audited with the
  actor; the daily cap still bounds spend.

Blocked work is dropped, not queued for replay: a mail or webhook
stopped by a cap or an open circuit breaker is recorded (delivery
log for webhooks, counters and log lines for mail, ops page counts
for both) and the next new alert sends normally once the cap
resets or the breaker closes. The ops page warns at eighty percent
of the daily mail cap. Pilot-visible limits to state up front:
fifteen-minute minimum schedule interval, thirty manual fetches
per account per hour, one hundred emails a day by default, and the
webhook hourly caps above.

Gap, owner: none in code. A source URL that fails every scheduled
fetch retries at its schedule interval, minimum fifteen minutes,
which is the owner-chosen cadence and is left as designed.

## Verdict lines

- Spend caps and rate limits: fixed. CDN and WAF: gap, owner Amr
  with the domain decision.
- Accessibility gate: pass with chart table fix. Screen-reader
  and real-phone pass: gap, owner Amr.
- Access tests and client secrets: fixed, cross-user matrix
  pinned.
- Consent: pass, no marketing path exists.
- Self-triggering: fixed, circuit breakers and backoff added.

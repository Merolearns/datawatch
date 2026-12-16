# DataWatch

DataWatch validates CSV, XLSX, JSON, and NDJSON uploads against data contracts, profiles
columns, runs scheduled re-checks, and raises threshold alerts.

DataWatch is live at <https://datawatch.40.160.149.104.nip.io/>.

## What it does

- **Free checker** - anyone can check a CSV, XLSX, JSON, or NDJSON file at `/check`
  without an account, against a vendor template (Shopify, HubSpot,
  QuickBooks, Salesforce, Mailchimp, WooCommerce, Xero, NetSuite,
  Klaviyo, Square, Gusto) or a contract inferred from the file. Rows are
  checked in memory and not stored; clean, bad, and violation downloads
  are built in the browser. Saving the contract is where signup happens.
  When an inferred check's headers strongly match a vendor template (all
  must-have columns present, at least 4 matching headers, at least 60% of
  the file's headers explained, and a distinctive column or a clear margin
  over every other template), the result suggests that template checker.
  Generic contact files match several templates equally and get no
  suggestion. Template pages can save the full template contract, or
  required columns only, as a recurring contract through the same claim
  flow.
- **Example contract gallery** - `/examples` holds six example contracts
  for recurring files with no vendor standard (monthly client sales
  export, payroll hours sheet, inventory count, ad spend export, bank
  transactions list, invoice register). Each example page shows the
  contract table, what breaks when the file is wrong, a fictional
  sample file with planted errors to download, the same gated checker
  bound to the example, and save-as-recurring or start-in-builder
  paths. Samples are invented data and labeled as such; examples are
  starting points to edit, not standards, and they never take part in
  vendor template suggestion. Measurement records example saves under
  their own origin, separate from vendor templates.
- **Contract builder** — define columns with a type (`string`, `integer`,
  `number`, `boolean`, `date`, `email`), required/unique flags, min/max,
  regex pattern, allowed values, and optional header aliases. Duplicate
  column names, bad numbers, and invalid regexes are rejected in the form.
- **Header aliases** - a contract column may list up to 5 alternate header
  names (for example, the `email` column may arrive as `Email Address`).
  Matching is exact and case-sensitive, like column names; parsers strip
  header whitespace first. Validation accepts the canonical name or any
  alias, reports which name arrived on the run and share pages and in the
  ingest response (`column_sources`), and errors when the canonical name
  and an alias (or two aliases) appear in one file; values are then
  checked under the canonical name, or the first alias in contract
  order when the canonical name is absent. An alias cannot repeat
  the column name or collide with another column's name or aliases; the
  builder, contract import, and version diff all handle aliases.
  Template and inferred contracts start with no aliases.
- **Duplicate delivery detection** - each run stores the SHA-256 of its
  normalized content: the canonical CSV serialization of the stored
  source text (header names stripped, blank rows dropped, minimal
  quoting, LF line endings), so the same table sent as CSV, XLSX, or
  JSON hashes identically while row order, column order, and exact cell
  text matter. When a manual, API, or URL-fetch delivery matches the
  immediately previous delivery of the same dataset (rejected
  files create no run and are never the comparison point), the run page, share page,
  dashboard, dataset run history, ingest response (`duplicate`,
  `duplicate_of_run_id`), and runs API flag it as a duplicate. It is a
  warning, not an error: the score is unchanged. Scheduled re-checks
  are never flagged and never become the comparison point, idempotent
  API replays create no run, and runs from before this feature carry no
  hash and are never flagged.
- **Template contracts** - dataset creation offers all 14 vendor templates;
  picking one prefills the builder for review, and nothing is saved until
  the user confirms. Both the template page and the builder offer the full
  template (every documented column) or required columns only (columns
  marked needed, plus columns required on every row), with column counts
  disclosed before saving. Required columns only avoids missing-column
  errors for optional columns a delivery never includes; optional columns
  can be added later by editing. Klaviyo has no required-only contract
  because the vendor requires no single column. The full template stays
  the default; nothing is trimmed silently. A saved template contract
  keeps the column rules only; the free checker's vendor cross-row checks
  do not carry over, and columns the deliveries do not include should be
  removed in review because a missing contract column counts as an error.
  Contract-save measurement records the template slug and which variant
  was saved.
- **Onboarding** - a new account gets a three-step guided start, a clearly
  labeled fictional sample bookkeeping dataset with a first run and alert,
  and a start-from-a-good-file flow. Uploaded or pasted sample rows are
  parsed in memory and not stored; conservative inference drafts types and
  rules in the builder, and nothing is saved until the user reviews and
  confirms the contract. The sample can be deleted in one click.
- **Validation engine** — checks every row against the contract: required
  values, types, ranges, patterns, allowed values, uniqueness, and missing
  columns. Every violation names its row, column, rule, and offending value.
- **Warning severity** - each contract column can be set to warning
  instead of error (builder Severity, or `severity` in contract JSON),
  and one rule kind can override the column (`severity_rules` in
  contract JSON, for example allowed values as warning while a missing
  column still fails). Cross-field rules carry their own severity.
  Warning violations are listed and counted separately on the run page,
  share page, dashboard, digest, and API responses; they never fail the
  delivery (the verdict reads Pass with warnings), never put a row in
  the bad-rows export, and weigh a quarter of an error in the score:
  score = 100 x (1 - (errors + 0.25 x warnings) / checks), floored at
  0. A delivery fails only on errors. Warnings alert only when the
  owner sets a warnings threshold in the alert rules (blank, the
  default, means warnings never alert). When the latest run sees a new
  value break a warning-severity allowed list, the dataset page offers
  one-click add to the allowed values, saved as a new contract version
  with an audit entry. Template and example contracts start at error
  severity; duplicate-delivery flags stay warning-only and score-free.
- **Warning acknowledge** - the owner can acknowledge a warning group
  (column, rule, and optionally one exact value) from the dataset page,
  for the next delivery, 30 days, or until the contract changes, with
  an optional note. Only warnings observed on the latest run can be
  acknowledged. Acknowledged warnings stay listed on run and share
  pages, marked acknowledged, but weigh zero in the score and stay out
  of the warnings count that drives badges, digest totals, and warning
  alerts; the excluded count is always shown separately. Any contract
  change reactivates acknowledged warnings, and the owner can revoke
  one at any time. Acknowledging and revoking are audit-logged with
  metadata only, never the value or the note. Each acknowledgement
  covers a volume: up to the greater of twice the acknowledged count
  or that count plus ten warnings per delivery. Warnings past that
  ceiling count as unacknowledged for that run, disclosed on the run
  and share pages and in the digest, and the owner can raise the
  ceiling from the dataset page. Expiring, expired, and
  contract-change-reactivated acknowledgements alert once through
  the usual alert channels, the digest lists upcoming expiries, and
  saving an unchanged contract creates no new version, so it never
  reactivates acknowledgements by accident. Grouped rules can be
  acknowledged for one named group only, so accepting one
  location's warnings never covers another location under the same
  rule; whole-rule acknowledgement stays available and overlaps
  are rejected. The dataset page and digest flag acknowledgements
  whose latest matched volume reached at least 80 percent of their
  ceiling, with the numbers shown, and cosmetic contract saves
  (allowed-list order, explicit-versus-omitted defaults) count as
  unchanged. Total acknowledged warnings per delivery are also
  capped per dataset so per-group ceilings cannot multiply into
  unbounded cover: the owner can set the cap, and unset it
  derives as the total reviewed volume across active
  acknowledgements plus headroom of ten or a quarter of that
  volume, whichever is larger, so one large ceiling cannot fund
  growth in other acknowledgements. A single acknowledgement
  keeps its own ceiling. No cap derives while a legacy
  unlimited acknowledgement is in force; bounding a mixed set
  takes an owner-set cap, which bounds every acknowledgement.
  Cap credit reserves each acknowledgement's reviewed volume
  first and shares the headroom in proportion to growth, so
  excess is attributed to the acknowledgements that grew, not
  to whichever validated last. Each excess warning carries
  exactly one reason (ceiling, then deviation, then aggregate
  cap, then aggregate deviation cap) and counts once as an
  ordinary warning. Total acknowledged absolute deviation per
  delivery is likewise capped per dataset: owner-set, or
  derived as four fifths of the deviation bounds in force
  across several acknowledgements, with a whole-rule
  group-sum acknowledgement contributing the sum of its
  per-group bounds and a single acknowledgement keeping its
  own bound, and no cap derives while a materiality
  percentage widens a bound by the expected total. Past the
  cap the largest credited deviations
  count again first, disclosed on the run, share, and digest
  pages and in API responses. Acknowledging
  a numeric aggregate warning (sum, balance, total band, group
  sum) also records the deviation accepted; a later deviation
  past the greater of twice that or that plus one unit counts
  again, as does a sign flip from shortfall to surplus and a
  non-numeric failure under an acknowledgement that reviewed
  an amount. The same non-numeric failure the owner accepted
  stays acknowledged. The dataset page shows each
  acknowledgement's matched volume for the last five deliveries,
  total ceiling exposure against the aggregate cap, and raise
  controls for ceilings, deviation bounds, and the cap, all
  audit-logged. A whole-rule group-sum acknowledgement bounds
  each observed group by its own deviation; a group never
  observed gets a floor bound of one unit only. An owner-set
  materiality percentage of the expected total widens the
  deviation bound when it is larger. Acknowledgements made
  before these guards record them from the next delivery,
  judged under the old unlimited terms, with an owner alert
  and audit entry; explicit owner-set limits are kept.
  Recorded limits stay provisional for a cadence-scaled
  window (14 days minimum, up to 120: twice the median
  delivery interval plus three days, or the owner-stated
  expected interval when history is thin, so a monthly file
  gets a second delivery before silence confirms limits
  learned from one file): the dataset
  page shows them with confirm, adjust (adjusting may raise
  or lower a limit learned from an anomalous delivery, and
  never raises a per-group bound), and
  roll-back-to-unlimited actions, all audit-logged, excess
  warnings in the meantime say the limits are provisional,
  a reminder alerts 3 days before the date, and silence
  auto-confirms with an alert. A rollback is an explicit
  choice of unlimited, so later deliveries do not re-record
  what the owner rejected; on a scheduled-only dataset the
  forced-review deadline below still applies. A legacy
  acknowledgement on a scheduled-only dataset (enabled
  schedule, no source URL, so only scheduled re-checks of
  the stored file run) gets a review deadline one cadence
  window out (30 days minimum, up to 180), an alert when it
  is set, a warning 7 days before, and then pauses on
  scheduled re-checks, warnings resurfacing, until the
  owner sets explicit limits or a real delivery backfills
  it. The owner can snooze a deadline once for one cadence
  window with a reason recorded, the deadline clears with
  an alert when the dataset stops being scheduled-only,
  and archiving a dataset (for a dead client) stops
  scheduling and freshness and lifecycle alerts while
  keeping all data, with one-click unarchive; review
  deadlines and provisional windows freeze while archived
  and shift by the archived duration on unarchive, so
  remaining time is preserved and archive cycles cannot
  mint fresh windows. A paused acknowledgement is never
  cleared by a configuration change, and clearing keeps
  the snooze marker.
  When aggregate-deviation demotion frees aggregate-cap
  headroom, the next aggregate-excess warnings take the
  freed credit, with priority rotating by rule
  identity: acknowledgements sharing a column and rule
  kind share one queue slot, whose queue time is the
  latest credit-or-creation time among its members, so
  splitting one acknowledgement cannot multiply its
  turns and a fresh split cannot jump ahead; crediting
  any member stamps the whole slot (acknowledgement id
  breaks ties, then validation order within one
  acknowledgement; scheduled re-checks do not move the
  rotation), so the oldest rule does not win every
  delivery. Every
  guard that fired on excess warnings is disclosed, not
  only the precedence winner that counted them: run
  pages, alert messages, webhook payloads, email alerts,
  the digest, share pages, and the ingest and runs APIs
  carry guard counts beside the precedence counts, with
  non-additive wording where they differ (one warning can
  sit under several guards); alerts and share pages carry
  counts only, never acknowledged values or group names.
  Provisional and review-deadline dates keep a cadence
  basis snapshot (history median, stated interval, or
  thin history, with the window days and whether the cap
  or floor set it), shown beside the operative date on
  the dataset page; the date does not move if cadence
  later changes. Every snapshot stamped or cleared is
  kept in an append-only history per acknowledgement
  (basis, window, operative date, event; never
  acknowledged values or group names), retained after
  the date clears, shown collapsed on the dataset page,
  and included in the account export. Digest guard
  totals for deliveries stored before guard reasons
  existed include a derived floor from the stored excess
  detail, labeled derived, so those counts are a
  minimum, never recomputed from raw files.
- **Cross-field rules** - contracts can also check columns against each
  other on the same row, from a small fixed set with no expression
  language: date on or before another date (due date after issue date),
  numeric compare with optional tolerance (clicks not over impressions),
  product equals a total within absolute or relative tolerance (quantity
  x price equals line total, exact decimal arithmetic), and required
  when another column holds a value (paid_at when status is paid).
  Aggregate rules judge the whole file once: a column sums to an
  expected total or to a total column holding one value on every row
  (line items against the invoice total; a total column that disagrees
  with itself is flagged), two columns balance (debits against
  credits), a total or the row count stays in an expected band
  (catches truncated or doubled deliveries), and a value is unique
  within each group (one row per SKU per location). Grouped rules
  judge each group once: a column sums to a constant or to a
  subtotal column within each group (lines against each account's
  subtotal; a subtotal column that disagrees with itself inside a
  group is flagged), and rows per group stay in a band. Grouped
  rules can list expected groups (up to 200): a listed group with
  no counted rows in a delivery is flagged by name, so a missing
  location cannot pass silently, each listed group adds one
  presence check whether it arrived or not, and strict mode also
  flags arrived groups outside the list. Rules expecting the same
  groups can share a named expected list on the contract
  (`expected_lists`, up to 20 lists, referenced by `expected_list`)
  instead of repeating values, so the lists cannot drift; editing
  a list is a contract change (new version, acknowledgements
  reactivated, diff by value) and lists ride in export, import,
  clones, and checker saves. The builder can fill typed groups
  from the last delivery's distinct group values for review, and
  a missing group beside a look-alike arrival (case, spacing, or
  punctuation folded, or a small edit distance) pairs as a likely
  rename in the violation and on the dataset page, where the
  owner can accept it as a new version, accept both names for a
  chosen number of deliveries or days (either name satisfies
  presence, then the old name drops automatically with an
  audit entry and alert), or dismiss the suggestion until the
  contract or list changes; nothing auto-accepts. The builder
  can promote typed groups to a shared named list (other rules
  with identical groups join it), fill a named list from the
  last delivery, and dry run an edited contract against the
  latest delivery in memory, showing the would-be score,
  errors, warnings, and top violation groups beside the
  actual result without saving, versioning, alerting, or
  reactivating anything. Without a list, groups
  are judged as present in the file, and a rule that can judge
  no group fails visibly. Sum, balance, total band, and grouped
  rules can count only rows matching a filter (filter column
  plus up to 10 values, exact match, such as paid invoices
  only; builder values go one per line so commas in values
  work); rows that do not match are disclosed
  separately in `cross_filtered`, never mixed into skipped cells
  (a blank or invalid filter cell counts as skipped, not
  filtered), zero matching rows fail visibly on every filtered
  kind, and a filter value outside the filter column's allowed
  list is rejected at save. Aggregate
  violations are file-level: no row is blamed, the clean/bad split is
  untouched, and the delivery still fails. Each aggregate rule counts
  as one check, grouped rules one check per group judged plus
  one presence check per expected group. Sums follow
  spreadsheet SUM semantics with exact
  decimal arithmetic: blank and type-invalid cells are excluded, the
  violation message discloses how many, and the result counts them in
  `cross_skipped`. A total column blank on every row fails visibly
  instead of skipping, so a control that never ran cannot look like a
  pass. Band bounds are inclusive. Up to
  20 rules per contract, edited in the builder with column pickers. A row
  whose operand is blank or type-invalid is judged by the column rules
  only, never double-flagged; a rule whose column is missing from the
  file is skipped whole because the missing-column error already covers
  it. Rules ride in contract JSON export/import, version diffs, clones,
  and checker save-as-recurring; rule-free contracts keep their exact
  shape. The invoice register and ad spend examples carry one each.
- **Dashboard health overview** - every dataset shows one status word
  (Late, Failing, No data yet, Healthy), last score and delivery,
  freshness state, open alerts, and schedule state, problems first.
  Late mirrors the freshness alert rule, so the dashboard and the alert
  agree. The sample dataset is labeled, sorts last, and never counts
  as a problem. A plain GET search form filters the table server-side by
  dataset name, status (All, Late, Failing, No data yet, Healthy), and
  tag, with the state kept in the URL and a clear-filter action; the
  problem count always covers every dataset.
- **Threshold suggestions and weekly digest** - with at least 5 real
  deliveries, the dataset page suggests alert thresholds from the last 30
  deliveries (score: 10th percentile minus 1 point; errors: 90th
  percentile) and fills the form for review without saving. The weekly
  digest at `/digest` summarizes the last 7 days per dataset (deliveries,
  average score, first-to-last score trend, alerts fired, active share links,
  current Late/Failing status); it is computed on page load and
  nothing is emailed.
- **Dataset tags** - short owner labels (for example one per client),
  normalized to lowercase hyphenated form, at most 10 per dataset and 32
  characters each. Tags show on the dashboard and dataset page, filter
  the dashboard combined with search and status, ride in the account
  export, delete with the dataset, and never appear on share links. The
  sample dataset cannot be tagged.
- **Public changelog** - `/changelog` lists shipped work in plain
  language, newest first, from an in-repo data list (`changelog.py`).
  Beta status is stated plainly; no user or revenue claims.
- **Contract portability** - download any dataset contract as JSON and
  import it from the dashboard to create a dataset with the same rules
  for another client. Imports go through the same validation as builder
  entry, pattern safety included; embedded IDs are ignored and the
  dataset quota applies.
- **Run history** — every run is stored in SQLite with its score, error
  count, and violations. The dataset page shows a score-trend chart and a
  run history table.
- **Accounts** — sign up and log in; each user only sees their own datasets
  and runs. Passwords are hashed with PBKDF2-HMAC-SHA256 at 600,000
  iterations (the count is stored in each hash; older hashes are upgraded
  on the next successful login), and a login for a username that does not
  exist runs the same hashing work as a wrong password.
- **Upload, paste, or sample** - run a check from a CSV or XLSX file
  (first sheet; formula cells use their saved values, formulas are never
  calculated, macros never run), a JSON array of flat objects or NDJSON
  (one flat object per line; nested objects and arrays are refused, a
  key missing from a row counts as a missing value), pasted CSV or JSON
  text, or one of the two bundled samples. Violations download as CSV,
  and run history is available as JSON. XLSX and JSON runs store
  normalized CSV text, so re-checks and downloads behave exactly like a
  CSV run; the original file is not kept.
- **Real-world file formats** - text deliveries decode as UTF-16 (with
  BOM), UTF-8 (with or without BOM), or Windows-1252 when UTF-8 fails;
  binary files are refused plainly. The delimiter is sniffed from the
  header (comma, semicolon, tab, or pipe; a declared CSV content type
  does not force comma) and non-comma deliveries are stored normalized
  as comma CSV. In semicolon files, decimal-comma numbers such as
  1.234,56 normalize to decimal points for checks and downloads, and
  the run page and checker say so; comma files are never guessed at.
  Date columns accept YYYY-MM-DD, plus MM/DD/YYYY or DD/MM/YYYY when
  the contract declares the order (builder Date format, or
  `date_format` in contract JSON) or when one part is over 12 so the
  order is provable; an ambiguous slash date is flagged, never guessed.
- **Run diff** - the run page, share page, ingest response, and runs API
  show what changed versus the previous completed run of the same
  dataset: score, row count, and exact error deltas, new and resolved
  problem types, and the columns whose error counts moved most. Computed
  from stored exact aggregates, so violation-list truncation cannot skew
  it. The first run of a dataset has no diff.
- **Column profiling** — every run profiles each column (min/max/mean/
  median, null %, distinct count, top values, date ranges) on the run page.
- **Scheduled monitoring** — re-check the latest uploaded file on a
  schedule (15 minutes, hourly, 6-hourly, daily) or with Run now, from
  the dataset page.
- **Alerts** — rules that fire when a run scores below a threshold or
  has too many errors; unread alerts show in the nav bar, and each alert
  can be acknowledged from the Alerts page.
- **Contract versions** - editing a contract saves a new immutable
  version; each run records the version it was checked against, and the
  dataset page lists the version history. Cloning copies the current contract
  and any pattern block. A fresh passing check can unblock the clone after
  editing. Dataset deletion requires confirmation.
- **Run retention** - per dataset, keep all runs, the last N runs, or runs
  from the last N days. Older runs are pruned on save and on each
  scheduler tick.
- **Account controls** - an account page to change the password (which
  signs out other sessions), download a JSON export, or delete the account
  and everything it owns. Sessions issued before account epochs were added
  require a fresh sign-in.
- **Privacy and terms** - draft beta privacy notice and terms at
  `/privacy` and `/terms`, linked from every page footer.
- **Audit log** - contract, dataset, retention, and account events are
  recorded with IDs and counts only, never data values or names.

## Example output

The bundled samples are a 60-row orders file (`order_id`, `customer_email`,
`amount`, `status`, `created_at`) run against the orders contract:

| File | Score | Checks | Errors |
| --- | --- | --- | --- |
| `sample_orders_clean.csv` | 100.0/100 (Pass) | 780 | 0 |
| `sample_orders_dirty.csv` | 98.7/100 (Fail) | 775 | 10 |

The dirty file's 10 violations: 2 missing required values, 4 type errors
(bad email, non-numeric amount, bad date, non-integer order id), 1 range
error (negative amount), 2 allowed-value errors, 1 duplicate order id.

![Dashboard](images/02-dashboard.png)
![Contract builder](images/03-builder.png)
![Run report](images/05-run-dirty.png)
![Dataset page with score trend](images/06-dataset-full.png)

## Run it

Requires Python 3.10+.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python app.py
```

Open http://127.0.0.1:5001, sign up, then try the sample bookkeeping
dataset, start a contract from a good file, or use the builder prefilled
with the orders contract.

## Deployment

The deployed address is <https://datawatch.40.160.149.104.nip.io/>.

DataWatch runs as a Docker container on the shared VPS behind Caddy,
following the agent-platform pattern. For deployment details, see
[deploy/README.md](deploy/README.md) and the first-deploy
[deploy/CHECKLIST.md](deploy/CHECKLIST.md). Deployments run from GitHub
Actions (manual trigger) on the `slate-vps` self-hosted runner; no
secrets are needed. A `/healthz` endpoint (app up + SQLite readable)
backs the container healthcheck and the deploy smoke test
(`deploy/smoke-test.py`, also runnable locally against port 5001).

Environment variables:

| Variable | Purpose |
|---|---|
| `DATAWATCH_SECRET` | Flask session secret. Required in production — the deploy script generates it on first install. Without it the app logs a warning and uses an ephemeral secret (sessions do not survive a restart). |
| `DATAWATCH_SECRET_PREVIOUS` | Previous secret during a rotation window. It only verifies one-time form tokens and claim fingerprints issued before rotation; new tokens always use `DATAWATCH_SECRET`. Remove it seven days after rotating. |
| `DATAWATCH_SECRET_KEY_ID` | Label for the current secret generation, carried on form tokens and claim fingerprints (letters, digits, `-`, `_`, up to 32 characters). Defaults to `current`; set a fresh label at each rotation, for example `k2027`. The app refuses to start on an invalid label, or on a label that matches the previous one while a previous secret is configured. Blank means unset. Use a fresh label for every new secret and keep it stable for that secret's life; a UUID is too long. |
| `DATAWATCH_SECRET_PREVIOUS_KEY_ID` | Label matching `DATAWATCH_SECRET_PREVIOUS`, the value `DATAWATCH_SECRET_KEY_ID` had before rotation. Defaults to `previous`. While a previous secret is configured, the app refuses to start on an invalid label here too. |
| `DATAWATCH_SECRET_PREVIOUS_SINCE` | Rotation date (`YYYY-MM-DD`) for `DATAWATCH_SECRET_PREVIOUS`. Startup warns when the previous secret is over seven days old and refuses after fourteen days unless the override below is set. An invalid or future date refuses startup. |
| `DATAWATCH_SECRET_PREVIOUS_OVERRIDE` | Set to `1` only to keep a previous secret past fourteen days. Startup still warns. Remove it with the previous pair. |
| `DATAWATCH_SECRET_PREVIOUS_OVERRIDE_UNTIL` | Last day (`YYYY-MM-DD`) the override may hold the rotation window open. Past it, startup refusal and the live verification cutoff return. An invalid date refuses startup. Remove it with the override. |
| `DATAWATCH_OPS_WEBHOOK_URL` | Optional HTTPS webhook for operator alerts. When the previous secret passes the seven-day rotation window, one plain alert a day goes here with its key id and age, never secret values. Slack incoming webhooks work. |
| `DATAWATCH_DB` | SQLite database path. Defaults to `data/datawatch.db`; the container sets it to `/data/datawatch.db` (the persistent volume). |
| `DATAWATCH_PUBLIC_ORIGIN` | Public HTTPS origin, with no path, query, fragment, or trailing slash. Used for share and report links. |
| `DATAWATCH_NO_SCHEDULER` | Set to `1` to skip the monitoring scheduler thread (tests set this). |
| `DATAWATCH_BASE_URL` | Canonical public origin for the sitemap, robots.txt, and canonical links, for example `https://datawatch.example`. Recommended in production. |
| `DATAWATCH_URL_SCHEME` | Scheme used when `DATAWATCH_BASE_URL` is unset or invalid. Defaults to `https`. Public URLs ignore forwarded headers. |
| `DATAWATCH_MAIL_TRANSPORT` | Email transport: `log` (default, records would-send lines with the recipient domain only and delivers nothing) or `resend`. Email counts as enabled only with `resend` plus the three variables below. |
| `DATAWATCH_RESEND_API_KEY` | Resend API key, read from the environment at send time and never stored. Required for email. |
| `DATAWATCH_MAIL_FROM` | Sender identity for email, for example `DataWatch <alerts@example.com>`. Required for email. |
| `DATAWATCH_MAIL_SYNC` | Set to `1` to deliver email inline instead of through the bounded worker queue (tests set this). |
| `DATAWATCH_ALLOWED_HOSTS` | Comma-separated hostnames allowed in public URLs when there is no valid `DATAWATCH_BASE_URL`. Defaults to `datawatch.40.160.149.104.nip.io,localhost,127.0.0.1`. Allowed requests keep their port. Other requests use the first non-local entry, or the first entry if all are local. |

Set `DATAWATCH_SECRET` to a long random value in production; without it the
app generates an ephemeral secret at startup and sessions do not survive a
restart.

Rotating the secret: set `DATAWATCH_SECRET_PREVIOUS` to the old value,
`DATAWATCH_SECRET_PREVIOUS_SINCE` to the rotation date (`YYYY-MM-DD`),
and
`DATAWATCH_SECRET_PREVIOUS_KEY_ID` to the exact key id the old secret
issued tokens under (that is `current` if you never set
`DATAWATCH_SECRET_KEY_ID`; the `previous` default only matches tokens
issued under that label), set
`DATAWATCH_SECRET` to the new value with a fresh
`DATAWATCH_SECRET_KEY_ID`, then restart. Everyone signs in again (session
cookies were signed with the old secret). For seven days, one-time form
tokens issued before rotation still verify and an identical retry of a
dataset create, contract import, or clone still lands on the dataset the
first submit created instead of conflicting. After seven days, remove the
previous pair; tokens and claims live at most seven days, so nothing
legitimate still needs them. The recorded rotation date (the date the old secret became the
previous secret, in UTC) enforces this: startup warns once the
previous secret is over seven days old and refuses after fourteen
days unless `DATAWATCH_SECRET_PREVIOUS_OVERRIDE=1` (exactly `1`) is
set, and a previous secret equal to the current one refuses startup
because changing only the label is not a rotation. Set a calendar
reminder for the removal date when you rotate. The fourteen-day
limit is also live: past it, the previous secret stops verifying
form tokens and fingerprints in the running process, not only at
the next restart, and one plain log line a day says so. If the
rotation date was never recorded, the first sighting of the
previous secret is stored (a hash only) and starts the same
clocks: seven days of grace to record the date, overdue on the
admin ops page after that, and verification stops fourteen days
after first sighting. The override can carry an expiry date,
`DATAWATCH_SECRET_PREVIOUS_OVERRIDE_UNTIL`; past it the refusal
and the live cutoff return, so a forgotten override cannot hold
the window open forever. The admin ops page at `/admin/ops`
shows the key ids in use, the previous secret age, the
remove-by date, and whether it still verifies, never secret
values. If `DATAWATCH_OPS_WEBHOOK_URL` is set, one plain alert a
day goes there once the previous secret passes seven days, including
after the cutoff stops it verifying, with the key id and age only.
Alternating previous secrets share that one daily alert, which names
every overdue key id. The alert can be snoozed for 1, 3, or 7 days
from `/admin/ops`; snoozing silences the reminder, never the
fourteen-day cutoff, and cannot cover the final two days before
that cutoff unless the override is on. If the recorded rotation
date was erroneously old, `/admin/ops` also records a corrected
date with a reason; the corrected date cannot be later than the
first sighting, so it cannot extend the window. Startup judges a
recorded correction newer than the environment date, so a restart
does not refuse on the corrected date, and warns until the
environment variable is fixed to match. Both ops actions ask for
the admin password again; failed checks are rate limited and
audited.
First-sighting records are purged ninety days after a secret was
last configured, so restoring an old secret cannot reset its age
clock; never resurrect an old secret as the previous pair. An override with no expiry escalates on the ops
page after thirty days, since nothing else ends that exception.
Cleanup removes
`DATAWATCH_SECRET_PREVIOUS`, `DATAWATCH_SECRET_PREVIOUS_KEY_ID`,
`DATAWATCH_SECRET_PREVIOUS_SINCE`, and any override together, then
restart and confirm `/admin/ops` shows no previous secret, so the
next rotation inherits no stale date or override. Do not rotate again inside the seven-day window: there is
only one previous slot, so a second rotation would evict the first
previous secret early (compromise is the exception, and then the
overlap is skipped anyway). Never reuse a key id with a different secret,
and run the same current/previous pair on every instance during the
window. Invalid or duplicate key ids refuse startup with a plain
message naming the variable to fix, rather than silently breaking
verification; fixing a label changes which tokens verify, so do it
in a quiet period and expect already-open forms to need a reload. That overlap is for routine rotation only: if the old secret may
be compromised, skip the previous pair entirely and accept that
outstanding form tokens stop verifying, because anyone holding the old
secret can still sign tokens under its key id while it is configured. Set `DATAWATCH_DEBUG=1` to enable Flask debug mode (off by default).
Uploads are limited to 5 MB.

Edge behavior lives in the app (`edge.py`), not the shared Caddyfile:
plain-HTTP requests to the public host redirect to HTTPS (301 for reads,
308 for writes), loopback and `/healthz` never redirect so the container
healthcheck and deploy smoke test keep working, and every response carries
security headers (CSP with per-request script nonces, frame denial,
nosniff, referrer and permissions policies, HSTS on HTTPS responses).
Caddy terminates TLS and sets `X-Forwarded-Proto`; the app reads it only
from a loopback/private peer and only to decide the redirect and HSTS,
never for auth, client IP, host allowlisting, or URL building.

## API

- `GET /api/datasets/<id>/runs` - JSON list of the newest 20 runs for a
  dataset (login required; 401 when logged out). Each run carries a
  `diff` object versus the previous completed run (score, row, and exact
  error deltas, new/resolved problem types, top column changes), or
  `null` for the first run.

## Phase 2 — monitoring, alerts, profiling

- **Column profiling** — every run now stores per-column stats: row and null
  counts, null %, distinct values, min/max/mean/median for numeric columns,
  earliest/latest for dates, and the five most common values for text
  columns. Shown in a "Column profiles" table on the run page.
- **Scheduled monitoring** — on a dataset page, pick an interval (every 15
  minutes, hourly, every 6 hours, daily) and enable monitoring. While the
  server is running, a background thread re-checks the dataset's latest
  uploaded file on that schedule and saves each re-check as a run. "Run now"
  re-checks it right away. A schedule with no uploaded file yet just waits —
  it never spins.
- **Alerts** — set rules per dataset: alert when a run's score falls below a
  number (0–100), or when its error count goes above a number. Broken rules
  create in-app alerts with the real score or error count in the
  message. A dataset can also opt into email alerts to the owner's
  verified address, once email sending is enabled (see Email below). The nav bar shows the unread count, the dashboard lists recent
  alerts, and each alert can be acknowledged on the Alerts page.

Limit: scheduled checks only run while the server is running. Stop the
server and the schedule pauses; it resumes where it left off when the
server starts again.

## Recurring delivery, API keys, share links, webhooks

Public API documentation lives at `/api-docs`. A dataset source URL may
carry one optional auth header (`Authorization` or `X-API-Key`) for source
systems that need a key; the value is stored server-side like the source
URL, never displayed or exported, bound to the source host it was saved
with (changing the source host clears it unless the value is re-entered
in the same save), sent only to that host, and stripped on a redirect to
a different host.

- **API keys and ingest.** The Account page shows usage counts (datasets,
  contracts with monitoring on, runs this UTC month, active keys, active share
  links) and manages API keys. A new key (`dw_live_...`) is shown once; only its
  SHA-256 hash is stored. Up to 10 active keys per account. Send a CSV,
  XLSX, JSON, or NDJSON file with:

  ```bash
  curl -X POST https://<host>/api/datasets/<id>/ingest \
    -H "Authorization: Bearer dw_live_..." \
    -H "X-Filename: orders.csv" --data-binary @orders.csv
  ```

  For XLSX, send the workbook bytes raw with content type
  `application/vnd.openxmlformats-officedocument.spreadsheetml.sheet`
  (or an `.xlsx` `X-Filename`), or as a multipart `file` or `csv_file`
  part. Only the first sheet is checked; formula cells use their saved
  values. A file declared XLSX that is not a valid workbook is refused
  with 400 and creates no run. For JSON, send a JSON array of flat
  objects raw with content type `application/json` (or an `.json`
  `X-Filename`), NDJSON with `application/x-ndjson` (or `.ndjson`), or
  either as a multipart part; content decides the format, and a file
  declared JSON whose content is not a JSON array or NDJSON is refused
  with 400 and creates no run. The body limit is 5 MB.
  Requests are limited to 60 per hour per key and 120 per hour per account.
  At most two ingests can validate at a time. Rate and concurrency limits
  return 429 with `Retry-After`. An unknown, revoked, or missing key returns
  401. A dataset owned by someone else returns 404.
  The 201 response includes the run ID, score, pass/fail, counts, a
  per-column violation summary, the first 100 violations, a `diff`
  object versus the previous completed run (`null` on the first run),
  and `report_url`.
  To retry safely, send an `Idempotency-Key` of 1 to 200 characters. Within
  seven days, the same account, dataset, and key replay the original 201
  with `Idempotency-Replayed: true`. An in-flight duplicate returns 409.
  Rejected uploads do not consume the idempotency key.
- **Source URL.** Scheduled runs and "Fetch now" can download a dataset's
  CSV, XLSX, JSON, or NDJSON file from an HTTPS URL. The format is
  decided by the file's content and declared content type, never by
  the URL path; a source that declares JSON but returns something else
  is refused and makes no run. They share two concurrent fetch slots. Each account
  can run one manual fetch at a time. Busy manual requests return 429, and
  a due scheduled fetch waits for a later tick if both slots are busy.
  Each fetch has a 10-second total budget, including DNS and redirects. A
  failed fetch makes no run and logs only the error type.
- **Webhook.** DataWatch queues new alerts for delivery by two background
  workers. The queue holds 100 alerts and drops new deliveries when full,
  while the in-app alert stays available. The two delivery attempts share
  a five-second budget. Delivery is best effort and queued items are lost
  on restart. Every attempt outcome is recorded in a per-dataset delivery
  log (newest 50 attempts, up to 90 days, outcome and HTTP status or error
  type only, never the URL or message body) shown on the dataset page,
  and "Send test webhook" posts a clearly labeled test message through
  the same path, at most 5 tests per dataset per hour. Contract version
  history entries link to a plain-language diff of column rules against
  the previous version.
- **Freshness and size alerts.** A saved upload, API ingest, or URL fetch
  with rows counts if it arrives after the previous local deadline and
  at or before the current one. A delivery at 08:55 satisfies a 09:00
  deadline. A delivery at 09:01 still allows that day's missed alert.
  The scheduler checks freshness before starting due fetches on each tick.
  Scheduled re-checks of stored files do not count. UTC offsets are fixed
  and must be updated manually for daylight saving time. A row count
  alert compares the current run with the previous run.
- **Share links.** Create a revocable link that expires after 1, 7, 30,
  or 90 days. Anyone with the link can see violation values and download
  clean and problem rows while the source is available. Share only with
  intended recipients. DataWatch shows the URL once on the run page.
  After runs, DataWatch purges run source files older than 90 days and
  the oldest per-account copies above 100 MB. Run metadata and
  violations stay available. The separate latest file used for scheduled
  re-checks is retained per dataset.

DataWatch uses `DATAWATCH_PUBLIC_ORIGIN` for absolute share and report URLs.
When unset, share links use the request host with HTTPS for non-loopback
hosts. API responses use a relative `report_url` and webhooks supply a
relative `report_path`.

Outbound URLs must use HTTPS on port 443 with a public DNS name. Every DNS
answer must be public. Connections use a checked IP on each redirect hop,
up to three redirects. At most four DNS lookups can be in flight. Pages
show URL hosts only. Saved source and webhook URLs and file data are
plaintext at rest. Restrict access to the database and its backups.
Retention removes live run source fields and does not scrub existing backups.
The same holds for webhook signing rotation overlaps: an expired
previous secret stops signing at its scheduled end and the daily
purge clears it from live records, but a backup taken before
that removal still holds it, encrypted, until the backup itself
rotates out (the newest 14 nightly snapshots are kept). Clearing
a live record is logical removal, not physical erasure of every
database page. Restoring such a backup does not make an expired
secret sign again, because signing checks the overlap end time,
and the next daily purge or signing access clears it; a restore
can still resurrect the then-current secret and undo a later
rotation or revocation, so rotate webhook signing secrets after
any restore.
Rate limits, concurrency limits, and in-flight idempotency use process-local
state and assume the single Gunicorn worker.

## Email

Email plumbing is built but sending is not enabled in production: there
is no mail account or sending domain yet, so no verification,
password-reset, or alert email is sent today, and the site says so
wherever email appears. The default `log` transport records a
structured would-send line with the recipient domain only and reports
not delivered.

What is built, ready to flip on by configuration alone:

- **Optional address.** Signup and the account page accept an email
  address. It is stored unverified, one address per account, and
  changing it requires the current password and resets verification.
- **Verification.** A hashed, single-use token link expires in 30
  minutes; only the confirming POST consumes it, so mail-scanner
  prefetch cannot burn it. Issuing a new link invalidates earlier ones,
  and token mail is capped at five per account per purpose per hour.
  Verification is value-locked: only password reset by email, email
  alerts, and any future email-in require it.
- **Password reset.** The request response is identical whether or not
  a verified account matches the address. The reset link is hashed,
  single-use, and expires in 30 minutes; resetting bumps the session
  version so every other session is signed out, and invalidates all
  outstanding email tokens. While email is disabled the reset page says
  so and points at the GitHub issue tracker instead of pretending.
- **Email alerts.** Each dataset can opt in to email for its new
  score, error, row-count, and freshness alerts, sent to the owner's
  verified address. Dedupe matches in-app alerts, and exactly one send
  attempt is claimed per alert. Delivery is best effort through a
  bounded queue, like webhooks.
- **Transport.** `mailer.py` selects the transport by environment. The
  Resend transport posts to the Resend HTTP API with the key read at
  send time; it is never stored in the database or logs. Logs carry
  the mail kind, recipient domain, and status or error type only, with
  sent/failed/dropped counters. A mail failure never breaks the user
  action that triggered it.
- **Link safety.** Verification and reset links are built only from
  the configured `DATAWATCH_PUBLIC_ORIGIN` (or `DATAWATCH_BASE_URL`),
  never from request headers, and email does not count as enabled
  until that origin is set.

To enable email later: create the mail account and sending domain,
then set `DATAWATCH_MAIL_TRANSPORT=resend`, `DATAWATCH_RESEND_API_KEY`,
`DATAWATCH_MAIL_FROM`, and `DATAWATCH_PUBLIC_ORIGIN` in the deploy
environment and redeploy. No code change is needed.

## Reliability, quotas, and operations runbook

SQLite runs in WAL journal mode (set once in `init_db`, persistent in
the database header; the `-wal` and `-shm` sidecars live beside the
database in the same volume). Every connection sets
`busy_timeout = 5000`, `foreign_keys = ON`, and
`synchronous = NORMAL`, so page reads proceed while the scheduler
writes and a writer waits out a concurrent write instead of failing
instantly in the single-worker deployment.

Per-account beta quotas block new growth only; existing data over a
quota is grandfathered and never deleted by enforcement. The limits
are 100 datasets, 10,000 stored runs, and 250 MB of retained source
files per account (run sources purge to the newest 100 MB after 90
days; last-file copies for scheduled re-checks make up the rest).
Reaching a limit returns a clear error naming the limit and how to get
back under it. The account page shows current usage against each
limit. Account export is capped at the newest 500 datasets, 1,000 run
summaries and 200 contract versions per dataset, and 10,000
measurement events, with totals and truncation markers in the JSON so
a capped export never looks complete. Every capped list can be paged
with its own parameter (for example runs_page=2 or audit_log_page=3;
page 1 is the newest page, ordering is stable newest-first; add
dataset_id to export one dataset alone, which is how every run stays
reachable when the whole-account run budget is spent on earlier
datasets) and the
dated lists can be bounded with since and until dates (UTC,
inclusive), so a truncated list is retrievable in full across pages
or ranges. The export carries a top-level truncation summary naming
every list the file does not fully contain, nested lists such as
per-run violations included, plus the effective range, pages, and
page sizes (export_schema_version 3). The dataset page shows the
acknowledgement refill queue order and which acknowledgements share
one position; orphan refill slots with no acknowledgement rows left
expire after 180 days without an update, audited.

Scheduler guarantee, stated plainly: one scheduler thread ticks every
60 seconds. Validation runs through a shared nonblocking gate with two
slots, also used by manual, API, and checker work. When both slots are
busy, a due scheduled check stays due and retries on the next tick; it
is delayed, never dropped, and it never blocks a request thread
waiting. A check can therefore be late while long validations keep
both slots busy, but no queue builds up behind them. Fetch slots work
the same way. An account at its run quota skips scheduled checks and
the schedule moves to its next interval instead of spinning.

Backups: `deploy/backup.sh` runs nightly at 04:30 UTC on the VPS. It
snapshots the database out of the container with the SQLite backup
API, finalizes the copy into one self-contained file, verifies
integrity and foreign keys, keeps the newest 14 snapshots in
`/srv/datawatch/backups/`, and fails loudly on any error. The same
mechanism is available anywhere through `scripts/backup_db.py`
(`backup`, `verify`, `finalize`, `rotate`, `offhost`,
`restore-drill`). Off-host copy is not configured in this repo: it
needs the owner to approve a destination and command, then set
`DATAWATCH_BACKUP_OFFHOST_CMD` in `/srv/datawatch/backup.env` (mode
600). The snapshot path is appended as the final argument. Until then
every backup run logs a warning that backups exist on this host only,
and a failing hook exits nonzero while keeping the local snapshot.

When the uptime alert fires (the `uptime` workflow opens or comments
on one `DataWatch uptime alert` GitHub issue and closes it on
recovery): check the workflow run linked in the issue, then
`curl https://datawatch.40.160.149.104.nip.io/healthz`, then the
container state and logs on the VPS (`docker ps`,
`docker logs datawatch`), then disk space (`df -h`) and the newest
file in `/srv/datawatch/backups/`. To roll back a bad deploy, re-run
the deploy workflow from the previous known-good commit on `main`;
the deploy rebuilds that exact SHA and re-runs the smoke test.
Backups live in `/srv/datawatch/backups/` on the VPS (newest 14
nightly snapshots) plus the off-host destination once the owner
configures the hook. Prove a snapshot before trusting it:
`python3 scripts/backup_db.py restore-drill --snapshot <path>` copies
it to scratch, verifies it, runs migrations against the copy, and
counts users, datasets, and runs without touching the snapshot.

Capacity, measured locally Dec 12, 2026 (`scripts/load_test.py`,
scratch instance on loopback, never production): with the production
shape (one gunicorn worker, eight threads, SQLite WAL) and a seeded
10-account database, a mixed workload of page views, anonymous
checks, API ingests, and share opens sustained about 19 requests per
second at 8 concurrent clients with p95 near 1 second and no errors,
on a test VM heavily contended by unrelated work, so treat that as a
floor. Past that, the two-job validation gate sheds load with 429s
by design and page latency grows by queueing on the single Python
core. Memory peaked near 121 MB of the 512 MB container limit.
Static assets are versioned and cached for a year. Scaling past one
worker requires moving the process-local gates, rate limiters, and
scheduler leadership to shared storage first; until then one worker
is a correctness requirement, not just a size choice.

## Tests

```bash
python -m pytest tests/ -q
ruff check --select F .
```

<<<<<<< HEAD
The 1899 tests cover engine rules (required/type/range/pattern/allowed/unique/missing
=======
The 1897 tests cover engine rules (required/type/range/pattern/allowed/unique/missing
>>>>>>> bda7556 (refactor: one shared SQLite connection factory (track EF))
column, scoring, BOM and duplicate-header handling), store CRUD, auth
hashing, the SVG trend chart, and the Flask routes end to end (register,
login, dataset creation, sample runs, export, per-user isolation), plus
Phase 2 coverage for profiling math, the scheduler and alert rules, and
the monitoring/alerts routes (including per-user isolation). The suite
also covers login rate limiting, session cookie flags, and scheduler catch-up,
plus trust and control (legacy migration backfill, contract versions and
run pinning, the pattern-block unblock rule, clone, delete, retention,
password change, export, account deletion, legal pages, and https public
URLs), and recurring delivery (the outbound URL guard with private and
metadata addresses, redirects, size and content type limits, IP pinning,
API keys and ingest, share links and downloads, freshness and row count
alerts, and webhook delivery), the free checker template pages for
Shopify, HubSpot, QuickBooks, Salesforce, Mailchimp, WooCommerce, Xero,
NetSuite, Klaviyo, Square, and Gusto imports, edge behavior (HTTPS
redirect with loopback and healthz exemptions, security headers and CSP
nonces, custom error pages, and truthful-copy claims), and reliability
(WAL and connection pragmas, legacy migration, aggregate quotas,
export caps, bounded report queries, backup rotation and restore
drill, and scheduler quota and busy-gate behavior), email plumbing
(log and faked-Resend transports, optional verified address, token
lifecycle and rate caps, enumeration-safe reset, session invalidation,
and opt-in email alerts with single-send claiming), and XLSX on every
delivery path plus run diffs (upload, ingest, and URL fetch parsing
caps, corrupt-workbook refusal, and diff math on run pairs), and
onboarding (guided first run, sample lifecycle and measurement exclusion,
conservative contract inference, authenticated parsing caps, preserved
builder edits, and empty states), template contracts (picker prefill
and save, suggestion match and no-match matrix, template-page save
through registration), and required-only template save plus dashboard
search (variant disclosure counts per template, both save paths and
variants, variant measurement through registration, and the
search/status filter matrix).

## Project layout

```
app.py            Flask app: routes, auth, CSRF, upload handling
edge.py           HTTPS redirect, security headers, error pages, favicon
engine.py         contract validation, CSV/XLSX/JSON parsing, run diff
profile.py        per-column profiling (stdlib only)
monitor.py        shared run execution, alert checks, scheduler thread
onboarding.py     sample dataset and conservative contract-from-sample drafts
mailer.py         email transport interface (log default, Resend ready)
store.py          SQLite persistence (datasets, versions, runs, violations, schedules, alerts, audit log)
trust.py          contract edit/clone/delete, retention, account, and legal routes
recurring.py      account page, API keys, ingest API, recurring settings, share links
events.py         first-party measurement, pilot records, weekly funnel report
netguard.py       outbound HTTPS guard: URL checks, public-IP pinning (stdlib only)
auth.py           PBKDF2 password hashing
charts.py         SVG score-trend chart
templates/        Jinja pages (dashboard, builder, dataset, run, auth, alerts)
scripts/          backup/restore-drill tooling and measurement timing proof
static/style.css  dark amber/teal theme
data/             bundled clean/dirty order samples + generator
tests/            pytest suite
```

## First-party measurement

The suite includes 74 measurement tests in `tests/test_measurement.py`.

`events.py` owns the event schema, strict property allowlists, buckets,
request context, retention, pilot records, and weekly reporting. There is no
third-party analytics. Public measurement surfaces use a random ID inside the
existing Flask session cookie; events store only its SHA-256 hash. No second
cookie is added. Health, static, API, and scheduler requests do not create an
anonymous ID. Account events use the account's organic/pilot source snapshot.

Events cover checker views, successful and failed checks, template
suggestions, actual download click beacons, successful signup, inferred
contract drafts, sample dataset
creation, saved contracts, second contracts, contract runs, repeat-3, share
creation and opens, inserted alerts, pilot stage changes, stated prices, and
recorded pilot payments. Sample contracts, runs, alerts, and share links do
not count as activation, deliveries, alerts, or forwarded reports. Counts,
scores, delivery indexes, and elapsed days are bucketed in events. Properties
cannot include file or
header names, cell values, violation messages, usernames, emails, raw referrer
URLs, share tokens, keys, or source/webhook URLs. Campaign sources are restricted
to `google`, `bing`, `duckduckgo`, `linkedin`, `facebook`, `twitter`, `x`,
`reddit`, `newsletter`, `pilot`, and `organic`; other values are dropped.

Checker observation uses Flask's render signal and keeps only bucketed
results and classified failures. The result response adds a click listener to
existing download buttons. Its same-origin POST to `/measurement/download`
requires the normal CSRF token, a completed check in the last 30 minutes,
a matching template slug, a valid download kind, and fewer than 60 beacons
in the session's rolling hour. Result renders do not count as downloads.
Measurement hook failures log only the error type and preserve the response.
Product-write events commit atomically with the product write on success; a
measurement failure rolls back only its savepoint, never the product write.
Account deletion anonymization stays atomic with the deletion.

First and second contract milestones are lifetime account milestones, even
after dataset deletion. A delivery is a distinct UTC calendar day with a
client-originated run on one contract: manual upload, API ingest, or fetched
file. Scheduled re-checks of the stored file emit a run event but never
advance the delivery counter or repeat-3. Legacy contracts backfill delivery
counters and the repeat-3 marker from existing client-originated run dates;
no backdated repeat-3 event is emitted. Small per-contract counters and a repeat-3 marker survive
run/event retention so a lifetime milestone cannot fire twice. Checker save
origin, the latest known slug, and the template variant survive pending
signup/login in the session;
missing slugs remain null. A forwarded report is an open from a non-owner
session, so a logged-out owner also counts as non-owner. Share opens attribute
to the report owner without linking the viewer's anonymous identity to them.

Run the same text report from the CLI or the admin-only, escaped HTML route:
`GET /admin/measurement?week=2026-12-07`. Logged-out users and non-admins get
404; reports use `Cache-Control: no-store`. Admin is a database flag set only
by CLI. Weeks normalize to Monday 00:00 UTC and compare with the previous
week. Funnel steps count distinct linked actors, split organic/pilot; they
are weekly activity, not a strict signup cohort. Later steps may exceed
earlier ones. Template totals count events. Pilot delivery and forwarding
criteria come from retained events, while labels, hand-fixes, price answers,
and notes come from internal pilot records. Stage comparisons use stage-change
events; the separate current-stage summary reflects current records. Support
questions are not tracked. MRR is unavailable until billing exists; recorded
paid pilot amounts are shown separately in cents.

Examples, using the existing local database:

```bash
python -m events report --db data/datawatch.db --week 2026-12-07 --save-snapshot
python -m events prune --db data/datawatch.db
python -m events set-source --db data/datawatch.db --user-id 12 --source pilot
python -m events set-source --db data/datawatch.db --user-id 12 --source pilot --backfill
python -m events set-admin --db data/datawatch.db --user-id 12
python -m events set-admin --db data/datawatch.db --user-id 12 --revoke
python -m events pilot-upsert --db data/datawatch.db --user-id 12 --label 'Pilot 12' --stage activated --hand-fixes 'Mapping needs review'
python -m events pilot-upsert --db data/datawatch.db --user-id 12 --label 'Pilot 12' --stage priced --stated-price-cents 2900 --price-response stated
python -m events pilot-upsert --db data/datawatch.db --user-id 12 --label 'Pilot 12' --stage paid --paid-amount-cents 2900
python -m events pilot-upsert --db data/datawatch.db --pilot-id 4 --label 'Pilot 12' --stage repeat
python -m events set-decision --db data/datawatch.db --week 2026-12-07 --decision 'No change: await repeat deliveries.'
```

`set-source` and `set-admin` also accept `--username` instead of `--user-id`.
Without backfill, a source change affects future events only. Backfill also
updates anonymous events linked through signup. A pilot with no account can
be recorded without `--user-id`; a unique matching unlinked label updates
that record, and `--pilot-id` updates a specific record when labels repeat. Labels and notes are internal administrative data and never
become event properties. Stage and price events fire only when
recorded values change; the paid-pilot event fires on the first positive
paid amount. Exact stated and paid cents stay in the pilot record; price and
paid events carry only an amount bucket. No billing, outreach, or payment processing occurs.
A decision is shown only when explicitly recorded.

Raw events expire after 13 calendar months, with calendar-day clamping.
Pruning runs on CLI operations and once per app instance on a public
measurement request. Saved weekly aggregates and decisions remain indefinitely.
Save snapshots regularly before raw retention expires. Historical reports
outside raw retention show saved aggregate snapshots, or explicitly unavailable
counts when no snapshot exists. Snapshots preserve aggregate metrics rather
than pilot notes or identities. Dataset deletion nulls event
contract links. Account deletion anonymizes account and linked pre-signup
history and removes identifying pilot fields; stage and price totals remain.
Account exports include measurement source, bucketed events, and pilot data,
without anonymous hashes or credential/token hashes.

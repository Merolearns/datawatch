# DataWatch

DataWatch validates CSV uploads against data contracts, profiles columns,
runs scheduled re-checks, and raises threshold alerts.

DataWatch is live at <https://datawatch.40.160.149.104.nip.io/>.

## What it does

- **Contract builder** — define columns with a type (`string`, `integer`,
  `number`, `boolean`, `date`, `email`), required/unique flags, min/max,
  regex pattern, and allowed values. Duplicate column names, bad numbers,
  and invalid regexes are rejected in the form.
- **Validation engine** — checks every row against the contract: required
  values, types, ranges, patterns, allowed values, uniqueness, and missing
  columns. Every violation names its row, column, rule, and offending value.
- **Run history** — every run is stored in SQLite with its score, error
  count, and violations. The dataset page shows a score-trend chart and a
  run history table.
- **Accounts** — sign up and log in; each user only sees their own datasets
  and runs. Passwords are hashed with PBKDF2-HMAC-SHA256.
- **Upload, paste, or sample** — run a check from a CSV file, pasted CSV
  text, or one of the two bundled samples. Violations download as CSV, and
  run history is available as JSON.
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

Open http://127.0.0.1:5001, sign up, create a dataset (the builder comes
prefilled with the orders contract), and run the dirty sample.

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
| `DATAWATCH_DB` | SQLite database path. Defaults to `data/datawatch.db`; the container sets it to `/data/datawatch.db` (the persistent volume). |
| `DATAWATCH_NO_SCHEDULER` | Set to `1` to skip the monitoring scheduler thread (tests set this). |
| `DATAWATCH_BASE_URL` | Canonical public origin for the sitemap, robots.txt, and canonical links, for example `https://datawatch.example`. Recommended in production. |
| `DATAWATCH_URL_SCHEME` | Scheme used when `DATAWATCH_BASE_URL` is unset or invalid. Defaults to `https`. Public URLs ignore forwarded headers. |
| `DATAWATCH_ALLOWED_HOSTS` | Comma-separated hostnames allowed in public URLs when there is no valid `DATAWATCH_BASE_URL`. Defaults to `datawatch.40.160.149.104.nip.io,localhost,127.0.0.1`. Allowed requests keep their port. Other requests use the first non-local entry, or the first entry if all are local. |

Set `DATAWATCH_SECRET` to a long random value in production; without it the
app generates an ephemeral secret at startup and sessions do not survive a
restart. Set `DATAWATCH_DEBUG=1` to enable Flask debug mode (off by default).
Uploads are limited to 5 MB.

## API

- `GET /api/datasets/<id>/runs` — JSON list of runs for a dataset (login
  required; 401 when logged out).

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
  create in-app alerts (no email) with the real score or error count in the
  message. The nav bar shows the unread count, the dashboard lists recent
  alerts, and each alert can be acknowledged on the Alerts page.

Limit: scheduled checks only run while the server is running. Stop the
server and the schedule pauses; it resumes where it left off when the
server starts again.

## Tests

```bash
python -m pytest tests/ -q
```

The 215 tests cover engine rules (required/type/range/pattern/allowed/unique/missing
column, scoring, BOM and duplicate-header handling), store CRUD, auth
hashing, the SVG trend chart, and the Flask routes end to end (register,
login, dataset creation, sample runs, export, per-user isolation), plus
Phase 2 coverage for profiling math, the scheduler and alert rules, and
the monitoring/alerts routes (including per-user isolation). The suite
also covers login rate limiting, session cookie flags, and scheduler catch-up,
plus trust and control: legacy migration backfill, contract versions and
run pinning, the pattern-block unblock rule, clone, delete, retention,
password change, export, account deletion, legal pages, and https public URLs.

## Project layout

```
app.py            Flask app: routes, auth, CSRF, upload handling
engine.py         contract validation (stdlib only)
profile.py        per-column profiling (stdlib only)
monitor.py        shared run execution, alert checks, scheduler thread
store.py          SQLite persistence (datasets, versions, runs, violations, schedules, alerts, audit log)
trust.py          contract edit/clone/delete, retention, account, and legal routes
auth.py           PBKDF2 password hashing
charts.py         SVG score-trend chart
templates/        Jinja pages (dashboard, builder, dataset, run, auth, alerts)
static/style.css  dark amber/teal theme
data/             bundled clean/dirty order samples + generator
tests/            pytest suite
```

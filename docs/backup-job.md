# Backup job wiring

The nightly backup job (`deploy/backup.sh`, 04:30 UTC) snapshots
the database, verifies it, keeps the newest 14, and pushes an
encrypted off-host copy once a destination is approved. Template:
`deploy/backup-job.example`. Encrypted push and restore drill:
`docs/offhost-backup.md`.

## What every run records

Each run merges `last_run_at` and `last_result` (`ok` or
`failed`, plus `last_error_stage` on failure) into the status
JSON at `DATAWATCH_BACKUP_STATUS_PATH` (default
`/srv/datawatch/backup-status.json`), alongside the
`last_local_at` and `last_offhost_at` fields the backup scripts
maintain. The ops page shows last run, result, and a warning
when the last run failed. Times, stage names, and results only;
never secrets.

## Failure alert

When `DATAWATCH_BACKUP_ALERT_WEBHOOK_URL` is set in
`/srv/datawatch/backup.env`, a failed run POSTs one plain JSON
alert (job, result, stage, time) to that webhook. No snapshot
contents, paths beyond the job name, passphrase, or tokens are
sent. Without the webhook, failure is visible in the backup log
and on the ops page only, which is passive; wiring the webhook
is part of enabling the job.

## Enable steps (once the owner approves a destination)

1. Create the destination (private repository, bucket with
   versioning or object lock, or second host) per
   `docs/offhost-backup.md`.
2. Create `/srv/datawatch/backup.env` (mode 600) from
   `deploy/backup-job.example`: off-host command, passphrase
   escrowed separately from the destination, status path, and
   alert webhook URL. Values live only in that file.
3. Point the app at the status file: set
   `DATAWATCH_BACKUP_STATUS_PATH` in the app environment to the
   same path, readable by the app.
4. Install the cron line from the template in the operator user
   crontab (04:30 UTC, log appended to
   `/srv/datawatch/backup.log`).
5. Run the job once by hand; confirm exit 0, the status JSON
   shows `last_result` ok with fresh local and off-host times,
   and the ops page shows the run with no backup warning.
6. Prove failure alerting once: point the off-host command at a
   failing command in a scratch env copy, run, confirm one alert
   arrives and the ops page warns, then restore the real command
   and run clean again.
7. Run the restore drill from the off-host copy
   (`docs/offhost-backup.md`) before trusting it, then monthly.

Until step 1 is approved, backups exist on this host only and
the ops page warning is the honest state.

## Operator details

- Cron runs as the operator user who owns `/srv/datawatch/`,
  in UTC, with an absolute script path (no PATH assumptions).
  Wrap the cron command in `flock -n /srv/datawatch/backup.lock`
  so a manual run and the nightly run never overlap.
- The status JSON must be writable by the backup user and
  readable by the app; keep the directory owned by the operator
  user and the file mode 644 (times and results only).
- Manual-run success means: exit 0, a non-zero snapshot in
  `/srv/datawatch/backups/`, the encrypted copy present at the
  destination, and the ops page last-run time updated with
  result ok and no backup warning. The ops page also warns
  when the last run is over 36 hours old, so a dead cron does
  not look healthy.
- Retention: the newest 14 local snapshots are kept; rotation
  runs only after the off-host step succeeds. Destination
  retention follows the destination versioning or lifecycle
  rule chosen at enable time.
- Webhook URL and destination credentials live only in
  `backup.env` (mode 600); never paste them into the ops page,
  tickets, or logs. The alert webhook must be HTTPS.
- Restore drills restore into an isolated scratch database,
  verify integrity and a sample read, and never restore over
  production; record the drill date and result with the
  closeout evidence.

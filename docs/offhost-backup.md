# Encrypted off-host backups

Local snapshots (14 rotating, verified) protect against a bad
deploy or a corrupted database. They do not protect against losing
the host. The off-host copy closes that gap: each snapshot is
encrypted before it leaves, with a checksum manifest, so the
destination never holds readable customer data.

## How it works

`scripts/offhost_backup.py push --snapshot PATH --dest DIR`
encrypts the snapshot with openssl AES-256-CBC plus PBKDF2, writes
`NAME.db.enc` and `NAME.db.manifest.json` to the destination, and
updates `backup-status.json` beside the snapshot with the last
local and last off-host times. The ops page reads that file through
`DATAWATCH_BACKUP_STATUS_PATH` and warns when no off-host copy is
recorded or the last one is over 36 hours old.

The passphrase comes from `DATAWATCH_BACKUP_PASSPHRASE` in the
backup environment. It is never stored in this repo, never passed
on a command line, and never logged. Without it the push refuses
rather than sending plaintext. Keep a copy of the passphrase
somewhere that survives losing the host, or the off-host copies
are unrecoverable by design.

## Free destination options

Pick one; the owner approves the destination before any copy
leaves the host.

1. Private GitHub repository: push into a checkout of a private
   repo, then commit and push with the existing GitHub access.
   Encrypted files only; watch repository size as snapshots grow.
2. S3-compatible object storage with a free tier: set
   `DATAWATCH_BACKUP_OFFHOST_CMD` (see `scripts/backup_db.py`) to
   the provider upload command for the encrypted file and manifest,
   or mount the bucket and use it as `--dest`.
3. A second host or home machine over rsync/SSH: `--dest` a synced
   directory, or the off-host command an rsync of the encrypted
   file and manifest.

Whichever destination is chosen, the same two files travel: the
`.enc` ciphertext and its `.manifest.json`. Nothing readable
leaves the host.

## Restore drill from the off-host copy

Run this after the first push and then on a schedule, from a
machine other than the backup host if possible:

```
DATAWATCH_BACKUP_PASSPHRASE=... python scripts/offhost_backup.py \
    restore-drill --encrypted NAME.db.enc \
    --manifest NAME.db.manifest.json
```

The drill verifies the ciphertext checksum against the manifest,
decrypts to scratch, verifies the plaintext checksum, runs
integrity and foreign-key checks, applies app migrations to the
copy, and counts core rows. The off-host files are never modified.
A checksum mismatch or wrong passphrase fails loudly and restores
nothing.

## Owner step remaining

Approve one destination above, create it (private repo, bucket, or
second host), set `DATAWATCH_BACKUP_PASSPHRASE` and
`DATAWATCH_BACKUP_STATUS_PATH` in the backup environment, wire the
push into the nightly backup job, and run the restore drill once
from the off-host copy. Until then the ops page warning is the
honest state: backups exist on this host only.

## Operational notes

- Escrow the passphrase in a password manager separate from the
  backup destination. A lost passphrase means unrecoverable
  backups, by design. When rotating it, keep the old passphrase
  until every backup encrypted with it has aged out.
- Confirm the destination is actually off-host and private before
  the first push; a synced folder that has not synced, or a
  repository accidentally public, fails silently otherwise.
- Off-host retention needs its own pruning and deletion
  protection. A synced folder or rsync target propagates deletion
  faithfully; a private repository keeps history but grows; object
  storage with versioning or object lock is the strongest option.
- The manifest is authenticated with an HMAC keyed from the
  passphrase, so a replaced manifest or ciphertext fails the
  drill. Rolling back to an older valid pair is still possible for
  someone with destination write access; versioning or object lock
  at the destination is the guard, and the drill prints the
  snapshot name and creation time to check freshness.
- Run the drill monthly and after any schema or backup change,
  always from the off-host copy, not a local snapshot. The drill
  deletes its scratch plaintext when it finishes.
- The ops page warning is passive. Wire the nightly job failure
  into the existing alert route so a dead job is heard about
  before the 36-hour threshold, not discovered on the ops page.

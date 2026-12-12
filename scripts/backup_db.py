"""Consistent SQLite backups with verification, rotation, and a
restore drill. No credentials and no destinations live in this repo.

Usage:
  python scripts/backup_db.py backup --db /data/datawatch.db \
      --dir /srv/datawatch/backups --keep 14
  python scripts/backup_db.py verify --snapshot PATH
  python scripts/backup_db.py restore-drill --snapshot PATH
  python scripts/backup_db.py rotate --dir DIR --keep 14
  python scripts/backup_db.py offhost --snapshot PATH

Off-host copy: set DATAWATCH_BACKUP_OFFHOST_CMD to a command the owner
has approved (for example an rsync or object-storage upload command).
The snapshot path is appended as the final argument. When the variable
is unset, backups stay on this host only and the script says so loudly.
A failing hook exits nonzero; the local snapshot is kept either way.
"""

import argparse
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def log(message):
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[datawatch-backup {stamp}] {message}", flush=True)


def verify_snapshot(path):
    """Integrity and foreign-key checks on a read-only snapshot."""
    if not os.path.isfile(path) or os.path.getsize(path) == 0:
        raise ValueError(f"snapshot missing or empty: {path}")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        result = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            raise ValueError(f"integrity_check failed for {path}: {result}")
        violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise ValueError(
                f"foreign_key_check found {len(violations)} violations in {path}"
            )
    finally:
        conn.close()


def finalize_snapshot(path):
    """Make a snapshot a single self-contained file.

    The source database runs in WAL mode, so a raw backup copy inherits
    WAL and sprouts -wal/-shm sidecars wherever it is opened. Checkpoint
    and switch the copy back to rollback-journal mode, verify it, and
    remove any sidecars, so rotation and off-host copies move one file.
    """
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("PRAGMA journal_mode = DELETE")
    finally:
        conn.close()
    for suffix in ("-wal", "-shm"):
        if os.path.exists(path + suffix):
            os.unlink(path + suffix)
    verify_snapshot(path)


def rotate(directory, keep):
    """Keep the newest `keep` datawatch-*.db snapshots, delete the rest."""
    if keep < 1:
        raise ValueError("keep must be at least 1")
    names = sorted(
        name
        for name in os.listdir(directory)
        if name.startswith("datawatch-") and name.endswith(".db")
    )
    removed = []
    for name in names[:-keep] if len(names) > keep else []:
        os.unlink(os.path.join(directory, name))
        for suffix in ("-wal", "-shm"):
            sidecar = os.path.join(directory, name + suffix)
            if os.path.exists(sidecar):
                os.unlink(sidecar)
        removed.append(name)
    return removed


def run_offhost_hook(snapshot):
    """Run the owner-approved off-host command, if one is configured.

    Returns True when a hook ran and succeeded, False when no hook is
    configured. Raises RuntimeError when a configured hook fails, so
    the caller exits nonzero instead of pretending the copy happened.
    """
    command = os.environ.get("DATAWATCH_BACKUP_OFFHOST_CMD", "").strip()
    if not command:
        log(
            "WARNING: DATAWATCH_BACKUP_OFFHOST_CMD is not set; this backup "
            "exists on this host only. Off-host copy needs the owner to "
            "approve a destination and command."
        )
        return False
    log("running off-host backup hook")
    completed = subprocess.run(
        f"{command} {shlex.quote(snapshot)}",
        shell=True,
        timeout=3600,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"off-host backup hook failed with exit {completed.returncode}; "
            f"local snapshot kept at {snapshot}"
        )
    log("off-host backup hook ok")
    return True


def take_backup(db_path, directory, keep):
    os.makedirs(directory, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    snapshot = os.path.join(directory, f"datawatch-{stamp}.db")
    if os.path.exists(snapshot):
        raise ValueError(f"snapshot already exists: {snapshot}")
    fd, temp_path = tempfile.mkstemp(
        dir=directory, prefix=".datawatch-backup-", suffix=".tmp"
    )
    os.close(fd)
    try:
        # The SQLite backup API produces a consistent copy even while
        # the scheduler thread is writing (WAL included).
        src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            dst = sqlite3.connect(temp_path)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        finalize_snapshot(temp_path)
        with open(temp_path, "rb") as handle:
            os.fsync(handle.fileno())
        os.replace(temp_path, snapshot)
    except BaseException:
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(temp_path + suffix):
                os.unlink(temp_path + suffix)
        raise
    removed = rotate(directory, keep)
    log(f"backup ok: {snapshot} ({os.path.getsize(snapshot)} bytes)")
    if removed:
        log(f"rotated out {len(removed)} old snapshot(s), keeping {keep}")
    return snapshot


def restore_drill(snapshot):
    """Prove a snapshot restores: copy it to scratch, verify it, run
    the app migrations against the copy, and count core rows. The
    snapshot itself is never modified."""
    verify_snapshot(snapshot)
    import store

    fd, scratch = tempfile.mkstemp(prefix="datawatch-restore-drill-", suffix=".db")
    os.close(fd)
    try:
        shutil.copyfile(snapshot, scratch)
        store.init_db(scratch)
        conn = sqlite3.connect(f"file:{scratch}?mode=ro", uri=True)
        try:
            counts = {}
            for table in ("users", "datasets", "runs"):
                counts[table] = conn.execute(
                    f"SELECT COUNT(*) FROM {table}"
                ).fetchone()[0]
            mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        finally:
            conn.close()
    finally:
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(scratch + suffix):
                os.unlink(scratch + suffix)
    log(
        "restore drill ok: "
        + ", ".join(f"{table}={count}" for table, count in counts.items())
        + f", journal_mode={mode}"
    )
    return counts


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    backup = subs.add_parser("backup")
    backup.add_argument("--db", required=True)
    backup.add_argument("--dir", required=True)
    backup.add_argument("--keep", type=int, default=14)
    backup.add_argument(
        "--skip-offhost",
        action="store_true",
        help="do not run the off-host hook after the local snapshot",
    )
    verify = subs.add_parser("verify")
    verify.add_argument("--snapshot", required=True)
    finalize = subs.add_parser("finalize")
    finalize.add_argument("--snapshot", required=True)
    drill = subs.add_parser("restore-drill")
    drill.add_argument("--snapshot", required=True)
    rotation = subs.add_parser("rotate")
    rotation.add_argument("--dir", required=True)
    rotation.add_argument("--keep", type=int, default=14)
    offhost = subs.add_parser("offhost")
    offhost.add_argument("--snapshot", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "backup":
            snapshot = take_backup(args.db, args.dir, args.keep)
            if not args.skip_offhost:
                run_offhost_hook(snapshot)
        elif args.command == "verify":
            verify_snapshot(args.snapshot)
            log(f"verify ok: {args.snapshot}")
        elif args.command == "finalize":
            finalize_snapshot(args.snapshot)
            log(f"finalize ok: {args.snapshot}")
        elif args.command == "restore-drill":
            restore_drill(args.snapshot)
        elif args.command == "rotate":
            removed = rotate(args.dir, args.keep)
            log(f"rotate ok: removed {len(removed)}, keeping {args.keep}")
        elif args.command == "offhost":
            run_offhost_hook(args.snapshot)
    except Exception as exc:
        log(f"ERROR: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

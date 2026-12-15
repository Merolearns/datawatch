"""Encrypted off-host backup copy with checksum manifest.

Usage:
  DATAWATCH_BACKUP_PASSPHRASE=... python scripts/offhost_backup.py \
      push --snapshot PATH --dest DIR [--dry-run]
  DATAWATCH_BACKUP_PASSPHRASE=... python scripts/offhost_backup.py \
      restore-drill --encrypted PATH.enc --manifest PATH.json

The snapshot is encrypted with openssl AES-256-CBC plus PBKDF2; the
passphrase comes from the environment and is passed to openssl by
environment reference, never on the command line and never logged.
A JSON manifest records the snapshot name, creation time, and
SHA-256 of the ciphertext and a keyed hash of the plaintext, so a
restore can prove it decrypted the exact bytes that were pushed.

Destination: --dest is a directory. Point it at a synced folder, a
mounted object-storage bucket, or a checkout of a private repository
that a separate approved command then pushes; or set
DATAWATCH_BACKUP_OFFHOST_CMD (see backup_db.py) to an upload command
such as an S3-compatible copy. Free options are documented in
docs/offhost-backup.md. No destination or credential lives in this
repo; the owner approves the destination and supplies the passphrase
through the environment.

Status: each successful local snapshot and off-host push updates a
small JSON status file (default: backup-status.json beside the
snapshot) recording last local and last off-host times. The ops page
reads it via DATAWATCH_BACKUP_STATUS_PATH and warns when either is
stale. The status file holds times and names only, never secrets.
"""

import argparse
import hashlib
import hmac
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import backup_db  # noqa: E402

PASSPHRASE_ENV = "DATAWATCH_BACKUP_PASSPHRASE"
STATUS_NAME = "backup-status.json"


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _passphrase():
    value = os.environ.get(PASSPHRASE_ENV, "")
    if not value:
        raise ValueError(
            PASSPHRASE_ENV + " is not set; refusing to push an "
            "unencrypted off-host copy. Set it in the backup "
            "environment (never in this repo).")
    return value


def _openssl(args, passphrase):
    env = dict(os.environ)
    env[PASSPHRASE_ENV] = passphrase
    completed = subprocess.run(
        ["openssl", "enc"] + args
        + ["-aes-256-cbc", "-pbkdf2", "-iter", "600000", "-salt",
           "-pass", "env:" + PASSPHRASE_ENV],
        env=env, capture_output=True, text=True, timeout=3600)
    if completed.returncode != 0:
        raise RuntimeError(
            "openssl failed with exit "
            + str(completed.returncode) + ": "
            + completed.stderr.strip()[:200])


def encrypt_snapshot(snapshot, encrypted_path):
    """Encrypt snapshot to encrypted_path; return the manifest."""
    backup_db.verify_snapshot(snapshot)
    passphrase = _passphrase()
    _openssl(["-in", snapshot, "-out", encrypted_path], passphrase)
    manifest = {
        "snapshot": os.path.basename(snapshot),
        "created_at": _now(),
        "plaintext_hmac": _keyed_hash(snapshot, passphrase),
        "ciphertext_sha256": _sha256(encrypted_path),
        "cipher": "openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -salt",
    }
    manifest["manifest_hmac"] = _manifest_hmac(manifest, passphrase)
    return manifest


def _keyed_hash(path, passphrase):
    key = hashlib.sha256(
        b"datawatch-backup-plaintext-v1\0"
        + passphrase.encode()).digest()
    digest = hmac.new(key, digestmod=hashlib.sha256)
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _manifest_hmac(manifest, passphrase):
    body = {key: value for key, value in manifest.items()
            if key != "manifest_hmac"}
    canonical = json.dumps(
        body, sort_keys=True, separators=(",", ":")).encode()
    key = hashlib.sha256(
        b"datawatch-backup-manifest-v1\0"
        + passphrase.encode()).digest()
    return hmac.new(key, canonical, hashlib.sha256).hexdigest()


def decrypt_snapshot(encrypted_path, manifest, out_path):
    """Decrypt and prove the plaintext matches the manifest."""
    expected = _manifest_hmac(manifest, _passphrase())
    if not hmac.compare_digest(
            expected, str(manifest.get("manifest_hmac", ""))):
        raise ValueError(
            "manifest authentication failed; the manifest was "
            "replaced or the passphrase is wrong. Refusing to "
            "restore from it.")
    if _sha256(encrypted_path) != manifest["ciphertext_sha256"]:
        raise ValueError(
            "ciphertext checksum mismatch; the off-host copy is "
            "corrupt or was replaced. Refusing to restore from it.")
    passphrase = _passphrase()
    _openssl(["-d", "-in", encrypted_path, "-out", out_path],
             passphrase)
    if not hmac.compare_digest(
            _keyed_hash(out_path, _passphrase()),
            str(manifest.get("plaintext_hmac", ""))):
        raise ValueError(
            "decrypted snapshot checksum mismatch; wrong passphrase "
            "or corrupt copy. Refusing to restore from it.")
    backup_db.verify_snapshot(out_path)


def read_status(status_path):
    try:
        with open(status_path, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_status(status_path, **fields):
    data = read_status(status_path)
    data.update(fields)
    directory = os.path.dirname(os.path.abspath(status_path))
    os.makedirs(directory, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(
        dir=directory, prefix=".backup-status-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, sort_keys=True)
            handle.write("\n")
        os.replace(temp_path, status_path)
    except BaseException:
        if os.path.exists(temp_path):
            os.unlink(temp_path)
        raise
    return data


def push_offhost(snapshot, dest, status_path=None, dry_run=False):
    """Encrypt snapshot into dest with its manifest; update status."""
    if not os.path.isfile(snapshot):
        raise ValueError(f"snapshot missing: {snapshot}")
    name = os.path.basename(snapshot)
    encrypted_name = name + ".enc"
    manifest_name = name + ".manifest.json"
    if dry_run:
        backup_db.log(
            f"dry run: would encrypt {name} and push "
            f"{encrypted_name} plus {manifest_name} to {dest}")
        return None
    _passphrase()
    os.makedirs(dest, exist_ok=True)
    fd, temp_enc = tempfile.mkstemp(
        dir=dest, prefix=".offhost-", suffix=".tmp")
    os.close(fd)
    try:
        manifest = encrypt_snapshot(snapshot, temp_enc)
        os.replace(temp_enc, os.path.join(dest, encrypted_name))
    except BaseException:
        if os.path.exists(temp_enc):
            os.unlink(temp_enc)
        raise
    with open(os.path.join(dest, manifest_name), "w",
              encoding="utf-8") as handle:
        json.dump(manifest, handle, sort_keys=True)
        handle.write("\n")
    if status_path is None:
        status_path = os.path.join(
            os.path.dirname(os.path.abspath(snapshot)), STATUS_NAME)
    write_status(
        status_path,
        last_local_at=manifest["created_at"],
        last_local_name=name,
        last_offhost_at=_now(),
        last_offhost_name=encrypted_name)
    backup_db.log(
        f"off-host push ok: {encrypted_name} plus manifest to {dest}")
    return manifest


def restore_drill_offhost(encrypted_path, manifest_path):
    """Decrypt an off-host copy to scratch and prove it restores."""
    with open(manifest_path, encoding="utf-8") as handle:
        manifest = json.load(handle)
    fd, scratch = tempfile.mkstemp(
        prefix="datawatch-offhost-drill-", suffix=".db")
    os.close(fd)
    try:
        decrypt_snapshot(encrypted_path, manifest, scratch)
        counts = backup_db.restore_drill(scratch)
    finally:
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(scratch + suffix):
                os.unlink(scratch + suffix)
    backup_db.log(
        "off-host restore drill ok: "
        + manifest.get("snapshot", "snapshot")
        + " decrypted, checksums matched, restore verified")
    return counts


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    push = subs.add_parser("push")
    push.add_argument("--snapshot", required=True)
    push.add_argument("--dest", required=True)
    push.add_argument("--status", default=None)
    push.add_argument("--dry-run", action="store_true")
    drill = subs.add_parser("restore-drill")
    drill.add_argument("--encrypted", required=True)
    drill.add_argument("--manifest", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "push":
            push_offhost(args.snapshot, args.dest,
                         status_path=args.status,
                         dry_run=args.dry_run)
        elif args.command == "restore-drill":
            restore_drill_offhost(args.encrypted, args.manifest)
    except Exception as exc:
        backup_db.log(f"ERROR: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

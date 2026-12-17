"""Dataset tags: owner labels for organizing datasets.

Extracted from webhook_email_tags.py (track HR);
webhook_email_tags re-exports every name here so existing
callers are unchanged. This module is canonical for patching
the constants below.
"""

import unicodedata

import acks as _acks_module
import dbconn
import timeutil

_utc_now = timeutil.utc_now_iso
_connect = dbconn.connect
_owned_dataset = _acks_module._owned_dataset
_is_sample_contract_json = _acks_module._is_sample_contract_json


# --- Dataset tags (track M) ---
#
# Short owner labels for organizing datasets (one per client file is
# the agency pattern). Tags are normalized to a URL-safe form so the
# dashboard filter can carry them in the query string: casefolded,
# spaces and underscores become hyphens, only [a-z0-9-] survives.
# Bounded: at most MAX_TAGS_PER_DATASET per dataset, each at most
# MAX_TAG_LENGTH characters. Tags are owner metadata only: they never
# appear on share pages, and they delete with the dataset (and so
# with the account). The fictional sample dataset cannot be tagged.

MAX_TAGS_PER_DATASET = 10
MAX_TAG_LENGTH = 32


def _init_tags(conn):
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS dataset_tags (
            dataset_id INTEGER NOT NULL,
            tag TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (dataset_id, tag)
        );
        CREATE INDEX IF NOT EXISTS idx_dataset_tags_tag
            ON dataset_tags (tag, dataset_id);
        """
    )


def normalize_tag(raw):
    """Canonical tag form, or None when the input cannot be a tag.

    " Acme Corp " -> "acme-corp"; "Q1_2026" -> "q1-2026". Anything
    outside [a-z0-9-] after normalization, an empty result, a leading
    hyphen, or over MAX_TAG_LENGTH characters is invalid.
    """
    if not isinstance(raw, str):
        return None
    tag = unicodedata.normalize("NFKC", raw).strip().casefold()
    tag = tag.replace("_", "-")
    tag = "-".join(tag.split())
    while "--" in tag:
        tag = tag.replace("--", "-")
    tag = tag.strip("-")
    if not tag or len(tag) > MAX_TAG_LENGTH:
        return None
    if not tag[0].isascii() or not tag[0].isalnum():
        return None
    if any(not (ch.isascii() and (ch.isalnum() or ch == "-")) for ch in tag):
        return None
    return tag


def list_dataset_tags(db_path, dataset_id):
    with _connect(db_path) as conn:
        return [
            row[0]
            for row in conn.execute(
                "SELECT tag FROM dataset_tags WHERE dataset_id = ?"
                " ORDER BY tag",
                (dataset_id,),
            )
        ]


def add_dataset_tags(db_path, dataset_id, user_id, raw_tags):
    """Add tags atomically. Returns (tags, error).

    raw_tags is a list of unnormalized strings. Every tag is validated
    before anything is written: one invalid tag or a result over
    MAX_TAGS_PER_DATASET adds nothing and returns a plain error.
    Adding a tag the dataset already has is a no-op. Returns
    (None, None) when the dataset is not the caller's.
    """
    with _connect(db_path) as conn:
        row = _owned_dataset(conn, dataset_id, user_id)
        if row is None:
            return None, None
        if _is_sample_contract_json(row["contract_json"]):
            return None, "The sample dataset cannot be tagged."
        normalized = []
        for raw in raw_tags:
            if isinstance(raw, str) and not raw.strip():
                continue
            tag = normalize_tag(raw)
            if tag is None:
                return None, (
                    "Tags use letters, numbers, and hyphens, up to "
                    f"{MAX_TAG_LENGTH} characters each. "
                    f"Check: {str(raw).strip()[:40]!r}"
                )
            if tag not in normalized:
                normalized.append(tag)
        if not normalized:
            return None, "Enter at least one tag."
        existing = {
            r[0]
            for r in conn.execute(
                "SELECT tag FROM dataset_tags WHERE dataset_id = ?",
                (dataset_id,),
            )
        }
        if len(existing | set(normalized)) > MAX_TAGS_PER_DATASET:
            return None, (
                f"A dataset can have at most {MAX_TAGS_PER_DATASET} tags."
            )
        now = _utc_now()
        for tag in normalized:
            conn.execute(
                "INSERT OR IGNORE INTO dataset_tags"
                " (dataset_id, tag, created_at) VALUES (?, ?, ?)",
                (dataset_id, tag, now),
            )
        return sorted(existing | set(normalized)), None


def remove_dataset_tag(db_path, dataset_id, user_id, raw_tag) -> bool:
    """Owner only. True when a tag row was removed."""
    tag = normalize_tag(raw_tag)
    if tag is None:
        return False
    with _connect(db_path) as conn:
        if _owned_dataset(conn, dataset_id, user_id) is None:
            return False
        cur = conn.execute(
            "DELETE FROM dataset_tags WHERE dataset_id = ? AND tag = ?",
            (dataset_id, tag),
        )
        return cur.rowcount > 0

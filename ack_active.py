"""Which warning acknowledgements are in force (track HO).

Extracted verbatim from ack_matcher.py: acknowledgement status
and the active set for a run. ack_matcher re-exports every name
here so existing callers are unchanged; patch them in this
module, the canonical home. Leaf module: imports ack_core and
timeutil only.
"""

import timeutil

import ack_core as _ack_core_module
_connect = _ack_core_module._connect
ack_review_paused = _ack_core_module.ack_review_paused


def _ack_status(row, current_version_id, now_iso):
    if row["revoked_at"]:
        return "revoked"
    if row["consumed_at"]:
        return "used"
    if row["contract_version_id"] != current_version_id:
        return "contract changed"
    if row["expires_at"] and row["expires_at"] <= now_iso:
        return "expired"
    return "active"

def _ack_is_active(row, current_version_id, now_iso):
    return _ack_status(row, current_version_id, now_iso) == "active"

def active_warning_acknowledgements(
    db_path, dataset_id, contract_version_id, now=None,
    source=None,
):
    """Acknowledgements in force for a run pinned to this contract
    version: not revoked, not consumed, not expired, and made under
    the same contract version (a contract change reactivates).

    A legacy acknowledgement past its forced-review deadline
    pauses: scheduled re-checks no longer apply it, so those
    warnings resurface. A real delivery (manual, API, or URL
    fetch) still applies it under the old unlimited terms and
    backfills the standard guards, which is one of the two
    ways out of the pause; setting explicit limits is the
    other. Provisional backfilled guards are flagged on the
    entry so excess wording can say the limits are
    provisional."""
    now_iso = (now or timeutil.utc_now()).isoformat()
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM warning_acknowledgements"
            " WHERE dataset_id = ? AND revoked_at IS NULL"
            " AND consumed_at IS NULL ORDER BY id",
            (dataset_id,),
        ).fetchall()
    result = []
    for row in rows:
        if not _ack_is_active(row, contract_version_id, now_iso):
            continue
        entry = dict(row)
        entry["provisional"] = bool(
            entry.get("backfill_provisional_until")
            and entry["backfill_provisional_until"] > now_iso
        )
        if ack_review_paused(entry, now_iso) and source not in (
            "manual", "api", "url",
        ):
            continue
        result.append(entry)
    return result

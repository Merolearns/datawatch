"""Pilot record upserts for private first-party measurement.

Extracted from events.py (track KH); events re-exports pilot_upsert.
Patch target for the moved name and its dependencies is this module.
"""

from events_record import record
from events_report import now
from events_schema import STAGES, amount_bucket


def pilot_upsert(conn, *, label, user_id=None, pilot_id=None, **values):
    if not isinstance(label, str) or not 1 <= len(label.strip()) <= 120:
        raise ValueError("Label must contain 1 to 120 characters")
    if "stated_price_cents" in values and "price_response" not in values:
        values["price_response"] = "stated"
    allowed = {
        "stage",
        "stated_price_cents",
        "price_response",
        "paid_amount_cents",
        "hand_fixes_remaining",
        "note",
    }
    if values.keys() - allowed:
        raise ValueError("Unknown pilot field")
    for k, v in values.items():
        if k.endswith("_cents") and (type(v) is not int or not 0 <= v <= 100_000_000):
            raise ValueError("Amounts must be integer cents from 0 to 100000000")
        if k in ("note", "hand_fixes_remaining") and (
            not isinstance(v, str) or len(v) > 2000
        ):
            raise ValueError("Pilot text must be at most 2000 characters")
    if values.get("stage", "recruited") not in STAGES or values.get(
        "price_response", "maybe"
    ) not in ("stated", "no", "maybe"):
        raise ValueError("Invalid pilot stage or price response")
    if (
        user_id is not None
        and not conn.execute("SELECT 1 FROM users WHERE id=?", (user_id,)).fetchone()
    ):
        raise ValueError("User not found")
    if pilot_id is not None:
        if type(pilot_id) is not int or pilot_id <= 0:
            raise ValueError("Pilot not found")
        old_row = conn.execute(
            "SELECT * FROM pilot_records WHERE id=?", (pilot_id,)
        ).fetchone()
        if old_row is None:
            raise ValueError("Pilot not found")
        if (
            user_id is not None
            and old_row["user_id"] is not None
            and old_row["user_id"] != user_id
        ):
            raise ValueError("Pilot record belongs to another account")
    else:
        old_row = (
            conn.execute(
                "SELECT * FROM pilot_records WHERE user_id=?", (user_id,)
            ).fetchone()
            if user_id is not None
            else None
        )
    if pilot_id is None and user_id is None:
        matches = conn.execute(
            "SELECT * FROM pilot_records WHERE user_id IS NULL AND label=?",
            (label.strip(),),
        ).fetchall()
        if len(matches) > 1:
            raise ValueError("Ambiguous pilot label; use a unique label")
        old_row = matches[0] if matches else None
    old = dict(old_row) if old_row else {}
    merged = dict(old, **values)
    if (
        merged.get("price_response") == "stated"
        and merged.get("stated_price_cents") is None
    ):
        raise ValueError("Stated price requires an amount")
    timestamp = now()
    effective_user_id = user_id if user_id is not None else old.get("user_id")
    if old:
        pid = old["id"]
        updates = dict(values, label=label.strip(), updated_at=timestamp)
        if user_id is not None and old.get("user_id") is None:
            updates["user_id"] = user_id
        conn.execute(
            "UPDATE pilot_records SET "
            + ",".join(f"{k}=?" for k in updates)
            + " WHERE id=?",
            (*updates.values(), pid),
        )
    else:
        updates = dict(
            user_id=user_id,
            label=label.strip(),
            stage="recruited",
            created_at=timestamp,
            updated_at=timestamp,
            **{k: v for k, v in values.items() if k != "stage"},
        )
        updates["stage"] = values.get("stage", "recruited")
        pid = conn.execute(
            "INSERT INTO pilot_records ("
            + ",".join(updates)
            + ") VALUES ("
            + ",".join("?" for _ in updates)
            + ")",
            tuple(updates.values()),
        ).lastrowid
    stage = values.get("stage", old.get("stage", "recruited"))
    if stage != old.get("stage"):
        record(
            conn,
            "pilot_stage_changed",
            {"stage": stage},
            user_id=effective_user_id,
            pilot_id=pid,
            source="pilot",
        )
    response = merged.get("price_response")
    if response and (
        response != old.get("price_response")
        or merged.get("stated_price_cents") != old.get("stated_price_cents")
    ):
        props = {"response": response}
        if response == "stated":
            props["amount_bucket"] = amount_bucket(merged["stated_price_cents"])
        record(
            conn,
            "price_stated",
            props,
            user_id=effective_user_id,
            pilot_id=pid,
            source="pilot",
        )
    if (
        values.get("paid_amount_cents", 0) > 0
        and not (old.get("paid_amount_cents") or 0) > 0
    ):
        conn.execute(
            "UPDATE pilot_records SET paid_started_at=COALESCE(paid_started_at,?) WHERE id=?",
            (timestamp, pid),
        )
        record(
            conn,
            "paid_pilot_started",
            {"amount_bucket": amount_bucket(values["paid_amount_cents"])},
            user_id=effective_user_id,
            pilot_id=pid,
            source="pilot",
        )
    return pid


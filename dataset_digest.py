"""Recent deliveries and weekly digest rows for datasets.

Moved verbatim from datasets.py (track ON) so the digest query
surface lives in its own focused module. datasets re-exports
both names, so existing callers are unchanged. This module is
canonical for patching recent_deliveries and digest_rows;
patching the re-exported names on datasets does not affect
calls made through this module. The datasets re-export is a
permanent compatibility shim: it also keeps pickles written
under the old module path resolving to these objects, so it
must not be removed.
"""

import json

import dbconn
import engine
from acks import _is_sample_contract_json

_connect = dbconn.connect


def recent_deliveries(db_path, dataset_id, limit=30):
    """Newest real deliveries (manual/API/URL runs with rows), for
    threshold suggestions. Scheduled re-checks never count."""
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT score, errors, created_at FROM runs
            WHERE dataset_id = ?
              AND source IN ('manual', 'api', 'url')
              AND total_rows > 0
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            (dataset_id, limit),
        ).fetchall()
        return [dict(row) for row in rows]


def digest_rows(db_path, user_id, since_iso):
    """Per-dataset weekly aggregates in one bounded query.

    Every fact is a correlated subquery on indexed dataset_id columns,
    like dataset_health. A delivery is a manual/API/URL run with rows
    created after since_iso. Share links opened counts distinct links
    whose most recent open falls in the window (open_count itself is
    cumulative, so individual opens in the window are not knowable).
    """
    delivery = """
        r.dataset_id = d.id
        AND r.source IN ('manual', 'api', 'url')
        AND r.total_rows > 0
        AND r.created_at > ?
    """
    with _connect(db_path) as conn:
        rows = conn.execute(
            f"""
            SELECT
                d.id,
                d.name,
                d.contract_json,
                (SELECT COUNT(*) FROM runs r WHERE {delivery})
                    AS deliveries,
                (SELECT AVG(r.score) FROM runs r WHERE {delivery})
                    AS avg_score,
                (SELECT r.score FROM runs r WHERE {delivery}
                 ORDER BY r.created_at ASC, r.id ASC LIMIT 1)
                    AS first_score,
                (SELECT r.score FROM runs r WHERE {delivery}
                 ORDER BY r.created_at DESC, r.id DESC LIMIT 1)
                    AS last_score,
                (SELECT MAX(r.created_at) FROM runs r WHERE {delivery})
                    AS last_delivery_at,
                (SELECT COALESCE(SUM(r.warnings), 0) FROM runs r
                 WHERE {delivery})
                    AS warnings_total,
                (SELECT COALESCE(SUM(r.acknowledged_warnings), 0)
                 FROM runs r WHERE {delivery})
                    AS acknowledged_warnings_total,
                (SELECT COALESCE(
                    SUM(r.acknowledgement_excess_warnings), 0)
                 FROM runs r WHERE {delivery})
                    AS acknowledgement_excess_total,
                (SELECT COALESCE(SUM(
                    r.acknowledgement_aggregate_excess_warnings), 0)
                 FROM runs r WHERE {delivery})
                    AS acknowledgement_aggregate_excess_total,
                (SELECT COALESCE(SUM(
                    r.acknowledgement_deviation_excess_warnings), 0)
                 FROM runs r WHERE {delivery})
                    AS acknowledgement_deviation_excess_total,
                (SELECT COALESCE(SUM(
                    r.acknowledgement_aggregate_deviation_excess_warnings), 0)
                 FROM runs r WHERE {delivery})
                    AS acknowledgement_aggregate_deviation_excess_total,
                (SELECT COUNT(*) FROM alerts a
                 WHERE a.dataset_id = d.id AND a.created_at > ?)
                    AS alerts_fired,
                (SELECT COUNT(*) FROM share_links sl
                 JOIN runs sr ON sr.id = sl.run_id
                 WHERE sr.dataset_id = d.id
                   AND sl.last_opened_at IS NOT NULL
                   AND sl.last_opened_at > ?)
                    AS share_links_opened
            FROM datasets d
            WHERE d.user_id = ?
            """,
            (since_iso,) * 13 + (user_id,),
        ).fetchall()
        result = []
        for row in rows:
            entry = dict(row)
            entry["is_sample"] = _is_sample_contract_json(
                entry.pop("contract_json")
            )
            entry["acknowledgement_excess_reasons"] = {}
            entry["acknowledgement_guard_reasons"] = {}
            entry["acknowledgement_guard_derived_runs"] = 0
            result.append(entry)
        # Guard totals across the window's deliveries, from
        # the stored excess detail (counts only). Only runs
        # with excess carry detail, so this stays small.
        by_id = {entry["id"]: entry for entry in result}
        detail_rows = conn.execute(
            """
            SELECT r.dataset_id, r.violation_metadata_json
            FROM runs r
            JOIN datasets d ON d.id = r.dataset_id
            WHERE d.user_id = ?
              AND r.source IN ('manual', 'api', 'url')
              AND r.total_rows > 0
              AND r.created_at > ?
              AND r.acknowledgement_excess_warnings > 0
              AND r.violation_metadata_json IS NOT NULL
            """,
            (user_id, since_iso),
        ).fetchall()
        for dataset_id, metadata_json in detail_rows:
            entry = by_id.get(dataset_id)
            if entry is None:
                continue
            try:
                detail = json.loads(metadata_json).get(
                    "acknowledgement_excess_detail", []
                )
            except (TypeError, ValueError):
                continue
            precedence, guards = engine.guard_reason_totals(
                detail
            )
            # Older runs stored excess detail before guard
            # reasons existed. Each such excess warning
            # demonstrably fired at least its precedence
            # guard, so the precedence counts are a floor for
            # the guard counts: derive that floor from the
            # stored detail (never recomputed from raw
            # files) and label the run derived, so the
            # digest can say these guard counts are a
            # minimum, not exact.
            derived = False
            for item in detail or []:
                reasons = item.get("reasons") or {}
                if reasons and "guard_reasons" not in item:
                    derived = True
                    for reason, count in reasons.items():
                        if count:
                            guards[reason] = (
                                guards.get(reason, 0) + count
                            )
            if derived:
                entry[
                    "acknowledgement_guard_derived_runs"
                ] += 1
            for target, totals in (
                (
                    entry["acknowledgement_excess_reasons"],
                    precedence,
                ),
                (
                    entry["acknowledgement_guard_reasons"],
                    guards,
                ),
            ):
                for reason, count in totals.items():
                    target[reason] = (
                        target.get(reason, 0) + count
                    )
        for entry in result:
            for key in (
                "acknowledgement_excess_reasons",
                "acknowledgement_guard_reasons",
            ):
                entry[key] = {
                    reason: entry[key][reason]
                    for reason in engine.GUARD_REASON_ORDER
                    if reason in entry[key]
                }
        return result

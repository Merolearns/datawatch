"""Track QG pins: the pilot section lives in events_report_pilots.

The block moved verbatim out of events_report.report. These pins
cover identity, leaf isolation, and seeded round trips: a delivery
is a distinct UTC day with a client-originated run (manual, api,
or fetch); scheduled re-checks never count.
"""

import json
import sqlite3
import subprocess
import sys
from datetime import date, datetime, timezone

import events_init_schema
import events_report
import events_report_pilots
from events_report_pilots import pilot_lines

HEADER = "Pilots (retained event history through week end): label/id | stage | deliveries on one contract | repeat contracts | forwarded opens | hand-fixes | price answer | criteria"
ACME = "Acme Books/1 | active | 3 | 1 | 2 | 2 | stated 2900 | deliveries=True, forwarded=True, price_or_paid=True"
NOTE = "Pilot check-in note: Likes it"
EMPTY = "Empty Co/2 | trialing | 0 | 0 | 0 | not recorded | not recorded  | deliveries=False, forwarded=False, price_or_paid=False"


def _load(row):
    e = dict(row)
    e["props"] = json.loads(e["properties_json"])
    e["day"] = (
        datetime.fromisoformat(e["occurred_at"]).astimezone(timezone.utc).date()
    )
    return e


def _conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, created_at TEXT)")
    conn.execute(
        "CREATE TABLE datasets (id INTEGER PRIMARY KEY, user_id INTEGER, created_at TEXT)"
    )
    events_init_schema.init_schema(conn)

    def ev(typ, day, pilot_id=None, dataset_id=None, props=None):
        conn.execute(
            "INSERT INTO measurement_events (event_type, occurred_at, source,"
            " user_id, anon_id_hash, dataset_id, pilot_id, properties_json)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (
                typ,
                f"{day}T10:00:00+00:00",
                "organic",
                None,
                None,
                dataset_id,
                pilot_id,
                json.dumps(props or {}),
            ),
        )

    conn.execute(
        "INSERT INTO pilot_records (id, user_id, label, stage,"
        " stated_price_cents, price_response, paid_amount_cents,"
        " hand_fixes_remaining, note, created_at, updated_at) VALUES"
        " (1, NULL, 'Acme Books', 'active', 2900, 'stated', NULL, '2',"
        " 'Likes it', '2026-12-01T00:00:00+00:00', '2026-12-01T00:00:00+00:00')"
    )
    conn.execute(
        "INSERT INTO pilot_records (id, user_id, label, stage,"
        " stated_price_cents, price_response, paid_amount_cents,"
        " hand_fixes_remaining, note, created_at, updated_at) VALUES"
        " (2, NULL, 'Empty Co', 'trialing', NULL, NULL, NULL, NULL, NULL,"
        " '2026-12-01T00:00:00+00:00', '2026-12-01T00:00:00+00:00')"
    )
    for day, run_source in (
        ("2026-12-08", "manual"),
        ("2026-12-09", "api"),
        ("2026-12-10", "fetch"),
    ):
        ev("contract_run", day, pilot_id=1, dataset_id=7,
           props={"run_source": run_source})
    # A scheduled re-check on a fourth day never counts as a delivery.
    ev("contract_run", "2026-12-11", pilot_id=1, dataset_id=7,
       props={"run_source": "scheduled"})
    ev("contract_run", "2026-12-11", pilot_id=1, dataset_id=None,
       props={"run_source": "manual"})
    ev("share_link_opened", "2026-12-09", pilot_id=1,
       props={"viewer_kind": "non_owner"})
    ev("share_link_opened", "2026-12-10", pilot_id=1,
       props={"viewer_kind": "non_owner"})
    ev("share_link_opened", "2026-12-10", pilot_id=1,
       props={"viewer_kind": "owner"})
    conn.commit()
    return conn


def _pilots(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM pilot_records ORDER BY id")]


def test_identity():
    assert events_report.pilot_lines is pilot_lines
    assert events_report_pilots.pilot_lines is pilot_lines
    assert pilot_lines.__module__ == "events_report_pilots"


def test_leaf_isolation():
    out = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import events_report_pilots;"
            " assert 'events_report' not in sys.modules;"
            " assert 'events' not in sys.modules;"
            " print('isolated')",
        ],
        capture_output=True,
        text=True,
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "isolated"


def test_round_trip():
    conn = _conn()
    lines = pilot_lines(conn, _pilots(conn), date(2026, 12, 14), _load)
    assert lines == [HEADER, ACME, NOTE, EMPTY]


def test_no_pilots_header_only():
    conn = _conn()
    assert pilot_lines(conn, [], date(2026, 12, 14), _load) == [HEADER]


def test_counter_fallback_future_week():
    # A pilot linked to a user, with the week end in the future, reads
    # the stored dataset counters through the leaf (its timeutil
    # binding, not the old module's).
    conn = _conn()
    conn.execute("INSERT INTO users (id, created_at) VALUES (5, '2026-12-01')")
    conn.execute(
        "INSERT INTO datasets (id, user_id, created_at,"
        " measurement_delivery_count, measurement_repeat_3)"
        " VALUES (7, 5, '2026-12-01', 5, 1)"
    )
    conn.execute("UPDATE pilot_records SET user_id = 5 WHERE id = 2")
    conn.commit()
    lines = pilot_lines(conn, _pilots(conn), date(2027, 1, 4), _load)
    assert lines == [
        HEADER,
        ACME,
        NOTE,
        "Empty Co/2 | trialing | 5 | 1 | 0 | not recorded | not recorded  | deliveries=True, forwarded=False, price_or_paid=False",
    ]


def test_report_round_trip():
    conn = _conn()
    text = events_report.report(conn, week="2026-12-07")
    section = [line for line in text.splitlines()
               if line in (HEADER, ACME, NOTE, EMPTY)]
    assert section == [HEADER, ACME, NOTE, EMPTY]

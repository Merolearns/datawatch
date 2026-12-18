"""Track IN store split pins: audit events extracted, re-exported."""

import subprocess
import sys

import audit
import audit_events
import dbconn
import store


def test_audit_event_names_reexported_identically():
    assert store.audit_security_event is audit_events.audit_security_event
    assert store.list_audit_log is audit_events.list_audit_log
    assert audit_events._audit is audit._audit
    assert audit_events._ensure_audit_table is audit._ensure_audit_table
    assert audit_events._connect is dbconn.connect
    assert audit_events._connect is store._connect


def test_leaf_imports_without_store():
    code = (
        "import sys; import audit_events; "
        "assert 'store' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_security_event_aggregates_repeats(tmp_path):
    db = str(tmp_path / "in.db")
    store.init_db(db)
    user_id = store.create_user(db, "in-user", "hash")
    store.audit_security_event(db, user_id, "refused_object_access", "dataset.page")
    store.audit_security_event(db, user_id, "refused_object_access", "dataset.page")
    store.audit_security_event(db, user_id, "refused_object_access", "other.surface")
    store.audit_security_event(db, None, "refused_object_access", "dataset.page")
    rows = store.list_audit_log(db, event_type="refused_object_access")
    assert len(rows) == 2
    by_surface = {row["metadata"]["surface"]: row for row in rows}
    assert by_surface["dataset.page"]["metadata"]["count"] == 2
    assert by_surface["other.surface"]["metadata"]["count"] == 1


def test_list_audit_log_filters(tmp_path):
    db = str(tmp_path / "in-list.db")
    store.init_db(db)
    user_id = store.create_user(db, "in-list-user", "hash")
    with store._connect(db) as conn:
        store._audit(conn, "in_probe", "probe", actor_user_id=user_id, count=1)
        store._audit(conn, "in_other", "other", actor_user_id=None)
        conn.commit()
    mine = store.list_audit_log(db, actor_user_id=user_id)
    assert [row["event_type"] for row in mine] == ["in_probe"]
    assert mine[0]["metadata"] == {"count": 1}
    assert store.list_audit_log(db, event_type="missing") == []

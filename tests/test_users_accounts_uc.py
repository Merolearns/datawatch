"""Track UC pins: the user account group lives in users_accounts.

users_settings re-exports the seven account functions and store binds
the same objects through users_settings (in a plain process; the test
harness wraps store.create_user with the beta acceptance gate, pinned
below). These pins hold the identity chain, the module homes, the
collaborator bindings and their patch governance, the database round
trips, and the patch asymmetry in both directions.
"""

import pickle
import subprocess
import sys

import audit
import datasets
import dbconn
import store
import timeutil
import users_accounts
import users_settings

NAMES = (
    "normalize_identity",
    "create_user",
    "get_user",
    "get_user_by_id",
    "update_password_hash",
    "change_password",
    "get_personal_workspace",
)


def _db(tmp_path):
    path = str(tmp_path / "uc.db")
    store.init_db(path)
    return path


def test_leaf_binds_the_names_users_settings_exposes():
    for name in NAMES:
        assert getattr(users_settings, name) is getattr(users_accounts, name)


def test_identity_chain_leaf_is_users_settings_is_store():
    for name in NAMES:
        assert getattr(users_settings, name) is getattr(users_accounts, name)
    # The test harness wraps store.create_user with the beta acceptance
    # gate, so the store hop for create_user is that wrapper rather than
    # the plain function; the other six names bind identically at store.
    for name in NAMES:
        if name == "create_user":
            continue
        assert getattr(store, name) is getattr(users_accounts, name)


def test_module_homes_are_the_leaf():
    for name in NAMES:
        assert getattr(users_accounts, name).__module__ == "users_accounts"


def test_collaborators_bound_from_canonical_homes():
    assert users_accounts._connect is dbconn.connect
    assert users_accounts._utc_now is timeutil.utc_now_iso
    assert users_accounts._audit is audit._audit
    assert users_accounts._personal_workspace_id is datasets._personal_workspace_id


def test_collaborators_are_the_users_settings_objects():
    assert users_accounts._connect is users_settings._connect
    assert users_accounts._utc_now is users_settings._utc_now
    assert users_accounts._audit is users_settings._audit
    assert users_accounts._personal_workspace_id is users_settings._personal_workspace_id


def test_leaf_import_loads_neither_users_settings_nor_store():
    code = (
        "import sys\n"
        "import users_accounts\n"
        "assert 'users_settings' not in sys.modules\n"
        "assert 'store' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_pickle_by_leaf_path_round_trips_to_same_objects():
    for name in NAMES:
        fn = getattr(users_accounts, name)
        assert pickle.loads(pickle.dumps(fn, protocol=2)) is fn


def test_old_path_pickle_resolves_through_reexport():
    code = (
        "import pickle, subprocess, sys\n"
        "import users_accounts\n"
        "fn = users_accounts.create_user\n"
        "fn.__module__ = 'users_settings'\n"
        "blob = pickle.dumps(fn, protocol=2)\n"
        "fn.__module__ = 'users_accounts'\n"
        "child = subprocess.run([sys.executable, '-c', (\n"
        "    'import pickle, sys, users_settings\\n'\n"
        "    'fn = pickle.loads(sys.stdin.buffer.read())\\n'\n"
        "    'assert fn is users_settings.create_user\\n'\n"
        ")], input=blob, capture_output=True)\n"
        "assert child.returncode == 0, child.stderr\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_normalize_identity_round_trips():
    assert users_accounts.normalize_identity("  Alice ") == "alice"
    assert users_accounts.normalize_identity("ＡＬＩＣＥ") == "alice"
    assert users_accounts.normalize_identity("") == ""
    assert users_accounts.normalize_identity(None) == ""
    value = users_accounts.normalize_identity("Bob")
    assert users_accounts.normalize_identity(value) == value


def test_create_and_get_round_trip(tmp_path):
    db = _db(tmp_path)
    uid = users_accounts.create_user(db, "Alice", "hash1", email="a@example.com")
    row = users_accounts.get_user(db, "ALICE")
    assert row["id"] == uid
    assert row["username"] == "alice"
    assert row["email"] == "a@example.com"
    assert users_accounts.get_user_by_id(db, uid)["username"] == "alice"
    assert users_accounts.get_user(db, "nobody") is None
    assert users_accounts.get_user_by_id(db, 99999) is None


def test_create_refusals_keep_exact_messages(tmp_path):
    db = _db(tmp_path)
    users_accounts.create_user(db, "alice", "hash1", email="a@example.com")
    try:
        users_accounts.create_user(db, "ＡＬＩＣＥ", "hash2")
    except ValueError as exc:
        assert str(exc) == "username taken"
    else:
        raise AssertionError("confusable username was accepted")
    try:
        users_accounts.create_user(db, "bob", "hash3", email="a@example.com")
    except ValueError as exc:
        assert str(exc) == "email already in use"
    else:
        raise AssertionError("duplicate email was accepted")


def test_personal_workspace_round_trip(tmp_path):
    db = _db(tmp_path)
    uid = users_accounts.create_user(db, "carol", "hash")
    workspace = users_accounts.get_personal_workspace(db, uid)
    assert workspace["name"] == "Personal"
    assert users_accounts.get_personal_workspace(db, 99999) is None


def test_password_update_and_change_round_trip(tmp_path):
    db = _db(tmp_path)
    uid = users_accounts.create_user(db, "dave", "hash1")
    users_accounts.update_password_hash(db, uid, "hash2")
    row = users_accounts.get_user_by_id(db, uid)
    assert row["password_hash"] == "hash2"
    assert row["session_version"] == 0
    version = users_accounts.change_password(db, uid, "hash3")
    assert version == 1
    row = users_accounts.get_user_by_id(db, uid)
    assert row["password_hash"] == "hash3"
    assert row["session_version"] == 1


def test_round_trip_through_store_namespace(tmp_path):
    db = _db(tmp_path)
    uid = store.create_user(db, "erin", "hash")
    assert store.get_user(db, "ERIN")["id"] == uid
    assert store.get_personal_workspace(db, uid)["name"] == "Personal"


def test_patch_on_leaf_governs_the_body(monkeypatch, tmp_path):
    db = _db(tmp_path)
    monkeypatch.setattr(users_accounts, "normalize_identity", lambda v: "pinned")
    uid = users_accounts.create_user(db, "whoever", "hash")
    assert users_accounts.get_user_by_id(db, uid)["username"] == "pinned"


def test_patch_on_users_settings_does_not_govern_the_body(monkeypatch, tmp_path):
    db = _db(tmp_path)
    monkeypatch.setattr(users_settings, "normalize_identity", lambda v: "pinned")
    uid = users_accounts.create_user(db, "Frank", "hash")
    assert users_accounts.get_user_by_id(db, uid)["username"] == "frank"


def test_patch_on_users_settings_replaces_only_that_binding(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(users_settings, "create_user", sentinel)
    assert users_settings.create_user is sentinel
    assert users_accounts.create_user is not sentinel
    assert store.create_user is not sentinel


def test_leaf_connect_binding_governs_the_bodies(monkeypatch, tmp_path):
    db = _db(tmp_path)
    uid = users_accounts.create_user(db, "gina", "hash")
    calls = []
    real_connect = users_accounts._connect

    def spy(path):
        calls.append(path)
        return real_connect(path)

    monkeypatch.setattr(users_accounts, "_connect", spy)
    assert users_accounts.get_user_by_id(db, uid)["username"] == "gina"
    assert calls == [db]


def test_leaf_clock_binding_governs_create_user(monkeypatch, tmp_path):
    db = _db(tmp_path)
    monkeypatch.setattr(users_accounts, "_utc_now", lambda: "2000-01-01T00:00:00+00:00")
    uid = users_accounts.create_user(db, "henry", "hash")
    assert users_accounts.get_user_by_id(db, uid)["created_at"] == "2000-01-01T00:00:00+00:00"


def test_leaf_audit_binding_governs_change_password(monkeypatch, tmp_path):
    db = _db(tmp_path)
    uid = users_accounts.create_user(db, "irene", "hash")
    seen = []
    monkeypatch.setattr(users_accounts, "_audit", lambda *args: seen.append(args))
    users_accounts.change_password(db, uid, "hash2")
    assert len(seen) == 1
    assert seen[0][1] == "account_password_changed"


def test_canonical_home_patch_does_not_rebind_the_leaf(monkeypatch, tmp_path):
    db = _db(tmp_path)
    uid = users_accounts.create_user(db, "jack", "hash")
    calls = []
    real_connect = dbconn.connect

    def spy(path):
        calls.append(path)
        return real_connect(path)

    monkeypatch.setattr(dbconn, "connect", spy)
    assert users_accounts.get_user_by_id(db, uid)["username"] == "jack"
    assert calls == []


def test_users_settings_connect_patch_no_longer_governs_account_bodies(
    monkeypatch, tmp_path
):
    db = _db(tmp_path)
    uid = users_accounts.create_user(db, "kate", "hash")
    calls = []
    real_connect = users_settings._connect

    def spy(path):
        calls.append(path)
        return real_connect(path)

    monkeypatch.setattr(users_settings, "_connect", spy)
    assert users_accounts.get_user_by_id(db, uid)["username"] == "kate"
    assert calls == []

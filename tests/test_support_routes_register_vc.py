"""Track VC pins: support route registration split.

The register() table, the lazy inbox/user name sets, and the
resolver behind the support_routes module __getattr__ moved to
support_routes_register.py. support_routes re-exports the moved
names and keeps thin PEP 562 __getattr__/__dir__ definitions
that delegate to the leaf. These pins hold the identity chain,
the lazy surface, the registration round trip, and the patch
asymmetry in both directions.
"""

import pickle
import subprocess
import sys

import support_inbox
import support_routes
import support_routes_register as leaf
import support_user_routes


def test_register_identity():
    assert support_routes.register is leaf.register


def test_name_set_identity():
    assert support_routes._INBOX_NAMES is leaf._INBOX_NAMES
    assert support_routes._USER_NAMES is leaf._USER_NAMES


def test_module_homes():
    assert leaf.register.__module__ == "support_routes_register"
    assert leaf.lazy_attr.__module__ == "support_routes_register"
    assert leaf.lazy_dir.__module__ == "support_routes_register"


def test_name_set_contents():
    assert leaf._USER_NAMES == frozenset(
        {"support", "support_follow_up"})
    assert "admin_support" in leaf._INBOX_NAMES
    assert "admin_support_note_corrects" in leaf._INBOX_NAMES
    assert "_thread_version" in leaf._INBOX_NAMES
    assert len(leaf._INBOX_NAMES) == 23


def test_leaf_isolation_subprocess():
    code = (
        "import sys\n"
        "import support_routes_register\n"
        "for name in ('support_routes', 'support_inbox',"
        " 'support_user_routes', 'app', 'pilot'):\n"
        "    assert name not in sys.modules, name\n"
        "print('ok')\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "ok"


def test_both_import_orders_subprocess():
    for first in ("support_routes_register", "support_routes"):
        code = (
            f"import {first}\n"
            "import support_routes, support_user_routes\n"
            "assert support_routes.support is"
            " support_user_routes.support\n"
            "print('ok')\n"
        )
        out = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True, text=True)
        assert out.returncode == 0, out.stderr
        assert out.stdout.strip() == "ok"


def test_pickle_by_leaf_path():
    blob = pickle.dumps(leaf.register, protocol=2)
    assert pickle.loads(blob) is leaf.register


def test_old_path_pickle_resolves_through_reexport():
    # Simulated old-path pickle: the dumps is produced by the
    # standard pickle API with the function module rebound to
    # the old home, not loaded from an archived pickle.
    code = (
        "import pickle, support_routes_register as leaf\n"
        "leaf.register.__module__ = 'support_routes'\n"
        "print(pickle.dumps(leaf.register, protocol=2).hex())\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    fn = pickle.loads(bytes.fromhex(out.stdout.strip()))
    assert fn is leaf.register
    assert fn is support_routes.register


def test_lazy_user_names_identity():
    assert support_routes.support is support_user_routes.support
    assert support_routes.support_follow_up is \
        support_user_routes.support_follow_up


def test_lazy_inbox_names_identity():
    for name in ("admin_support", "admin_support_reply",
                 "_thread_version", "_admin_back"):
        assert getattr(support_routes, name) is \
            getattr(support_inbox, name)


def test_lazy_attr_error_text():
    try:
        support_routes.no_such_name_vc
    except AttributeError as exc:
        assert str(exc) == (
            "module 'support_routes' has no attribute"
            " 'no_such_name_vc'")
    else:
        raise AssertionError("expected AttributeError")


def test_dir_includes_lazy_names():
    listing = dir(support_routes)
    for name in leaf._INBOX_NAMES | leaf._USER_NAMES:
        assert name in listing
    assert "register" in listing


def test_lazy_dir_direct():
    assert leaf.lazy_dir({"zzz": 1}) == sorted(
        {"zzz"} | leaf._INBOX_NAMES | leaf._USER_NAMES)


def test_lazy_attr_direct():
    assert leaf.lazy_attr("support", "support_routes") is \
        support_user_routes.support
    assert leaf.lazy_attr("admin_support", "support_routes") is \
        support_inbox.admin_support


class _FakeApp:
    def __init__(self):
        self.rules = []

    def add_url_rule(self, rule, endpoint, view, **kw):
        self.rules.append((rule, endpoint, view, kw))


def test_register_round_trip():
    app = _FakeApp()
    leaf.register(app)
    endpoints = [r[1] for r in app.rules]
    assert endpoints[:2] == ["pilot.support",
                             "pilot.support_follow_up"]
    assert app.rules[0][2] is support_user_routes.support
    assert app.rules[0][3] == {"methods": ["GET", "POST"]}
    assert app.rules[1][2] is support_user_routes.support_follow_up
    assert app.rules[1][3] == {"methods": ["POST"]}
    assert "pilot.admin_support" in endpoints
    assert len(app.rules) == 14


def test_leaf_lazy_attr_patch_governs_resident(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(leaf, "lazy_attr", lambda name, mod: sentinel)
    assert support_routes.__getattr__("support") is sentinel


def test_leaf_register_rebind_asymmetry(monkeypatch):
    original = leaf.register
    monkeypatch.setattr(leaf, "register", lambda app: None)
    assert support_routes.register is original
    assert leaf.register is not original

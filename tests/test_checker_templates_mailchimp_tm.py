"""Track TM pins: Mailchimp audience checks leaf split.

The Mailchimp check body moved from checker_templates_crm into
checker_templates_mailchimp; checker_templates_crm keeps a thin
wrapper under the original name because a pre-existing pin holds
the registry entry's checks module home on checker_templates_crm.
These pins are written fresh for the split and never read the
suites they complement.
"""

import pickle
import subprocess
import sys

import checker
import checker_templates
import checker_templates_crm as crm
import checker_templates_mailchimp as leaf


def test_leaf_body_distinct_from_wrapper():
    assert leaf._mailchimp_checks is not crm._mailchimp_checks


def test_module_homes():
    assert crm._mailchimp_checks.__module__ == "checker_templates_crm"
    assert leaf._mailchimp_checks.__module__ == "checker_templates_mailchimp"


def test_facade_identity():
    assert checker_templates._mailchimp_checks is crm._mailchimp_checks
    assert checker._mailchimp_checks is crm._mailchimp_checks


def test_registry_entry_binds_wrapper():
    entry = crm.CRM_TEMPLATES["mailchimp-audience"]
    assert entry["checks"] is crm._mailchimp_checks
    assert entry["checks"].__module__ == "checker_templates_crm"
    assert checker_templates.TEMPLATES["mailchimp-audience"] is entry


def test_full_registry_keys_unchanged():
    assert list(checker_templates.TEMPLATES) == [
        "shopify-products",
        "hubspot-contacts",
        "quickbooks-journal",
        "salesforce-contacts",
        "salesforce-leads",
        "mailchimp-audience",
        "woocommerce-products",
        "xero-manual-journals",
        "quickbooks-customers",
        "quickbooks-vendors",
        "netsuite-journal",
        "klaviyo-list",
        "square-items",
        "gusto-team-members",
    ]


def test_full_name_check_stays_resident():
    assert crm._full_name_check.__module__ == "checker_templates_crm"
    for slug in ("salesforce-contacts", "salesforce-leads"):
        checks = crm.CRM_TEMPLATES[slug]["checks"]
        assert checks.__module__ == "checker_templates_crm"


def test_leaf_import_loads_no_facade():
    code = (
        "import sys; import checker_templates_mailchimp; "
        "assert 'checker_templates' not in sys.modules; "
        "assert 'checker' not in sys.modules; "
        "print('ok')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_import_order_leaf_first():
    code = (
        "import checker_templates_mailchimp as leaf; "
        "import checker_templates_crm as crm; "
        "assert crm._mailchimp_checks.__module__ == 'checker_templates_crm'; "
        "out, n = crm._mailchimp_checks([{'Email Address': 'abuse@x.com'}]); "
        "assert len(out) == 1 and n == 3; print('ok')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_import_order_crm_first():
    code = (
        "import checker_templates_crm as crm; "
        "import checker_templates_mailchimp as leaf; "
        "assert leaf._mailchimp_checks.__module__ == "
        "'checker_templates_mailchimp'; "
        "out, n = leaf._mailchimp_checks([{'Email Address': 'ok@x.com'}]); "
        "assert out == [] and n == 3; print('ok')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_pickle_by_leaf_path():
    blob = pickle.dumps(leaf._mailchimp_checks, protocol=2)
    assert pickle.loads(blob) is leaf._mailchimp_checks


def test_pickle_by_wrapper_and_facade_paths():
    blob = pickle.dumps(crm._mailchimp_checks, protocol=2)
    assert pickle.loads(blob) is crm._mailchimp_checks
    blob = pickle.dumps(checker_templates._mailchimp_checks, protocol=2)
    assert pickle.loads(blob) is crm._mailchimp_checks


def test_round_trip_role_addresses():
    rows = [
        {"Email Address": "postmaster@x.com"},
        {"Email Address": "NoReply@x.com"},
        {"Email Address": "no-reply@x.com"},
        {"Email Address": "ABUSE@x.com"},
        {"Email Address": "real@x.com"},
    ]
    out, count = leaf._mailchimp_checks(rows)
    assert count == len(rows) * 3
    assert [v["rule"] for v in out] == ["mailchimp_role_address"] * 4
    assert [v["row"] for v in out] == [1, 2, 3, 4]


def test_round_trip_text_length_and_out_param():
    rows = [
        {
            "Email Address": "a@x.com",
            "First Name": "é" * 200,
            "Last Name": "y" * 256,
        },
        {"Email Address": "b@x.com", "First Name": "Al", "Last Name": "Bo"},
    ]
    existing = []
    out, count = leaf._mailchimp_checks(rows, existing)
    assert out is existing
    assert count == 6
    assert [v["rule"] for v in out] == ["mailchimp_text_length"] * 2
    assert [v["column"] for v in out] == ["First Name", "Last Name"]
    out2, count2 = leaf._mailchimp_checks([])
    assert out2 == [] and count2 == 0


def test_helper_patch_on_crm_governs_leaf(monkeypatch):
    sentinel = object()
    calls = []

    def fake_violation(*args):
        calls.append(args)
        return sentinel

    monkeypatch.setattr(crm, "_violation", fake_violation)
    out, _ = leaf._mailchimp_checks([{"Email Address": "abuse@x.com"}])
    assert out == [sentinel]
    out2, _ = crm._mailchimp_checks([{"Email Address": "abuse@x.com"}])
    assert out2 == [sentinel]
    assert len(calls) == 2


def test_leaf_patch_governs_wrapper(monkeypatch):
    def fake_checks(rows, out=None):
        return ["sentinel"], 99

    monkeypatch.setattr(leaf, "_mailchimp_checks", fake_checks)
    out, count = crm._mailchimp_checks([{"Email Address": "abuse@x.com"}])
    assert out == ["sentinel"] and count == 99


def test_wrapper_patch_does_not_rebind_leaf(monkeypatch):
    def fake_checks(rows, out=None):
        return ["sentinel"], 99

    monkeypatch.setattr(crm, "_mailchimp_checks", fake_checks)
    out, count = leaf._mailchimp_checks([{"Email Address": "abuse@x.com"}])
    assert count == 3
    assert [v["rule"] for v in out] == ["mailchimp_role_address"]


def test_wrapper_introspection_parity():
    import inspect

    assert crm._mailchimp_checks.__name__ == leaf._mailchimp_checks.__name__
    assert (
        crm._mailchimp_checks.__qualname__
        == leaf._mailchimp_checks.__qualname__
    )
    assert crm._mailchimp_checks.__doc__ == leaf._mailchimp_checks.__doc__
    assert (
        crm._mailchimp_checks.__annotations__
        == leaf._mailchimp_checks.__annotations__
    )
    assert inspect.signature(crm._mailchimp_checks) == inspect.signature(
        leaf._mailchimp_checks
    )


def test_leaf_body_has_no_closure():
    assert leaf._mailchimp_checks.__closure__ is None
    assert leaf._mailchimp_checks.__code__.co_freevars == ()


def test_registry_and_facade_under_wrapper_patch(monkeypatch):
    # Pre-existing semantics, verified identical on the pre-split tree:
    # the registry and the facades bind the function object at import,
    # so patching the resident name never governed their calls, before
    # or after the split. This pin holds that behavior unchanged.
    def fake_checks(rows, out=None):
        return ["sentinel"], 99

    monkeypatch.setattr(crm, "_mailchimp_checks", fake_checks)
    entry_checks = crm.CRM_TEMPLATES["mailchimp-audience"]["checks"]
    assert entry_checks is not fake_checks
    out, count = entry_checks([{"Email Address": "abuse@x.com"}])
    assert count == 3
    assert [v["rule"] for v in out] == ["mailchimp_role_address"]
    assert checker_templates._mailchimp_checks is not fake_checks
    out2, count2 = checker_templates._mailchimp_checks(
        [{"Email Address": "abuse@x.com"}]
    )
    assert count2 == 3
    assert [v["rule"] for v in out2] == ["mailchimp_role_address"]


def test_helper_name_on_leaf_has_no_effect(monkeypatch):
    # The leaf binds no helper names; setting one there is inert, and
    # the resident module stays the only helper patch home.
    def fake_violation(*args):
        return "sentinel"

    monkeypatch.setattr(leaf, "_violation", fake_violation, raising=False)
    out, count = leaf._mailchimp_checks([{"Email Address": "abuse@x.com"}])
    assert count == 3
    assert [v["rule"] for v in out] == ["mailchimp_role_address"]


def test_pickle_default_and_highest_protocols():
    for protocol in (pickle.DEFAULT_PROTOCOL, pickle.HIGHEST_PROTOCOL):
        blob = pickle.dumps(leaf._mailchimp_checks, protocol=protocol)
        assert pickle.loads(blob) is leaf._mailchimp_checks
        blob = pickle.dumps(crm._mailchimp_checks, protocol=protocol)
        assert pickle.loads(blob) is crm._mailchimp_checks
        blob = pickle.dumps(
            checker_templates._mailchimp_checks, protocol=protocol
        )
        assert pickle.loads(blob) is crm._mailchimp_checks


def test_leaf_import_loads_resident():
    code = (
        "import sys; import checker_templates_mailchimp; "
        "assert 'checker_templates_crm' in sys.modules; "
        "assert 'checker_templates_mailchimp' in sys.modules; "
        "print('ok')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"

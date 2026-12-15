"""Suite-wide test setup.

Password hashing runs at the production PBKDF2 cost (600,000
iterations) by default, and hundreds of tests register or log in
users, so hashing alone pushed the suite past the CI job timeout.
Tests do not need production hashing cost: lower the iteration
count for the whole session. The few tests that pin the real
production count restore it explicitly with monkeypatch (see
tests/test_gate_must_fixes.py). Production code and defaults are
unchanged; this only affects the test process.

Beta terms acceptance (track DP) gates dataset creation for new
accounts. Hundreds of tests register or seed a user only as a
fixture for unrelated behavior, so the test process defaults
those fixture users to accepted: register posts through the
Flask test client gain both acceptance fields, and users seeded
through store.create_user get an acceptance record. Tests that
exercise the gate itself opt out explicitly: register posts
carry the sentinel field below (stripped before sending), and
direct seeding sets store._test_skip_beta_accept around the
call. Production gate behavior is unchanged.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import auth  # noqa: E402
import pilot  # noqa: E402
import store  # noqa: E402
from flask import has_request_context  # noqa: E402
from flask.testing import FlaskClient  # noqa: E402

auth.ITERATIONS = 1_000

NO_BETA_ACCEPT = "_test_no_beta_accept"

_original_post = FlaskClient.post


def _post_with_beta_accept(self, *args, **kwargs):
    path = args[0] if args else kwargs.get("path", "")
    positional = len(args) > 1 and isinstance(args[1], dict)
    data = args[1] if positional else kwargs.get("data")
    if (isinstance(path, str)
            and path.split("?")[0] == "/register"
            and isinstance(data, dict)):
        # Copy first: never mutate a caller fixture dict.
        # Inject only when neither box is present, so an
        # explicit partial acceptance stays partial.
        data = dict(data)
        if data.pop(NO_BETA_ACCEPT, None):
            pass
        elif ("accept_beta" not in data
                and "accept_limits" not in data):
            data["accept_beta"] = "1"
            data["accept_limits"] = "1"
        else:
            data = None
        if data is not None:
            if positional:
                args = (args[0], data) + args[2:]
            else:
                kwargs["data"] = data
    return _original_post(self, *args, **kwargs)


if not getattr(FlaskClient.post, "_beta_accept_wrap", False):
    _post_with_beta_accept._beta_accept_wrap = True
    FlaskClient.post = _post_with_beta_accept

_original_create_user = store.create_user


def _create_user_accepted(db_path, username, *args, **kwargs):
    user_id = _original_create_user(
        db_path, username, *args, **kwargs)
    # App registration also calls create_user, inside a
    # request: that path must keep real gate behavior, so
    # only direct test seeding (no request) is accepted.
    if (not has_request_context()
            and not getattr(
                store, "_test_skip_beta_accept", False)):
        pilot.record_beta_acceptance(
            db_path, user_id, "test-fixture", username,
            method="test_fixture")
    return user_id


if not getattr(store.create_user, "_beta_accept_wrap", False):
    _create_user_accepted._beta_accept_wrap = True
    store.create_user = _create_user_accepted

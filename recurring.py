"""Recurring value: account and API keys, the ingest API, per-dataset
source/webhook/freshness settings, and public share links for runs.

API keys and share tokens are shown once and stored only as SHA-256 hashes.
Source and webhook URLs may carry secrets, so they are never logged and
never rendered back; pages show the host only.
"""

from urllib.parse import urlsplit  # noqa: F401  (retained namespace)

from flask import (
    Blueprint,
    g,  # noqa: F401  (retained namespace)
    redirect,
    request,  # noqa: F401  (retained namespace)
    session,  # noqa: F401  (retained namespace)
    url_for,
)


import ingest_account
import recurring_partials
import recurring_settings as _recurring_settings
import mailer  # noqa: F401  (retained namespace)
import monitor
import share_links
import store  # noqa: F401  (retained namespace)
import webhook_signing_routes as _webhook_signing_routes
from recurring_partials import (  # noqa: F401  (re-exported; patch recurring_partials)
    _host,
    _partials,
    _webhook_counts_view,
)
from ingest_account import (  # noqa: F401  (re-exported)
    API_VIOLATION_LIMIT,
    MAX_ACTIVE_KEYS,
    MAX_INGEST_BYTES,
    _account_page,
    _admit_ingest,
    _api_key_from_request,
    _api_too_large,
    _ingest_in_flight,
    _ingest_lock,
    _ingest_response,
    _ingest_slots,
    _json_error,
    _read_ingest,
    _safe_filename,
    _validate_ingest,
    account,
    account_ingest_limiter,
    create_api_key,
    ingest,
    ingest_limiter,
    render_account_page,
    revoke_api_key,
)
from recurring_settings import (  # noqa: F401  (re-exported; patch recurring_settings)
    _TIME_RE,
    _check_public_url,
    _dataset_page_with_error,
    _source_header,
    fetch_now,
    fetch_now_limiter,
    recurring_settings,
)
from recurring_helpers import (  # noqa: F401  (re-exported)
    KeyRateLimiter,
    _CSV_IGNORABLE,
    _csv_safe,
    _db,
    _invalid_attempt,
    _login_required,
    _no_store,
    _now,
    _owned_dataset,
    _owned_run,
)
from share_links import (  # noqa: F401  (re-exported)
    SHARE_EXPIRY_DAYS,
    SHARE_VIOLATION_LIMIT,
    _csv_download,
    _public,
    _share_origin,
    _shared_run,
    _unavailable,
    create_share,
    revoke_share,
    share_download,
    share_page,
    split_rows,
)
from webhook_signing_routes import (  # noqa: F401  (re-exported; patch webhook_signing_routes)
    SIGNING_STEP_UP_POOL,
    _signing_step_up,
    webhook_signing_end_overlap,
    webhook_signing_generate,
    webhook_signing_limiter,
    webhook_signing_revoke,
)

bp = Blueprint("recurring", __name__)
api_bp = Blueprint("recurring_api", __name__, url_prefix="/api")




# --- Templates helpers: the dataset and run pages include partials
# that read their data through the context functions in
# recurring_partials.py (track PO), registered here in their
# original position so app.py's views stay unchanged. ---

recurring_partials.register(bp)




ingest_account.register(bp, api_bp)
_recurring_settings.register(bp)





# Test sends are owner-triggered network calls: cap them per dataset.
webhook_test_limiter = KeyRateLimiter(limit=5, window=3600)


@bp.route("/datasets/<int:dataset_id>/webhook-test", methods=["POST"])
@_login_required
def webhook_test(dataset_id):
    dataset = _owned_dataset(dataset_id)
    if webhook_test_limiter.hit(dataset_id):
        return redirect(
            url_for("dataset_detail", dataset_id=dataset_id)
            + "?webhook_test=limited#recurring"
        )
    result = monitor.send_test_webhook(_db(), dataset)
    if result is None:
        outcome = "none"
    elif result["ok"]:
        outcome = "ok"
    else:
        outcome = "failed"
    return redirect(
        url_for("dataset_detail", dataset_id=dataset_id)
        + f"?webhook_test={outcome}#recurring"
    )


# --- Webhook signing routes (track II: views live in
# webhook_signing_routes.py, registered here in their
# original position) ---

_webhook_signing_routes.register(bp)


# --- Share links (track GG: views live in share_links.py,
# registered here in their original position) ---

share_links.register(bp)

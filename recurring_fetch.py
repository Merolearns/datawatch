"""Manual source fetch for a dataset (track PP).

Extracted from recurring_settings: the source auth header helper
and the fetch-now view body. The body is not a pure move. The
hourly limiter and the dataset error page stay in
recurring_settings, and existing tests patch them there (the
limiter is replaced wholesale), so recurring_settings keeps a
thin fetch_now wrapper that passes its current limiter and
error-page helper in at call time. This leaf never imports
recurring_settings. A direct call without the injected
collaborators fails closed with TypeError and fetches nothing.

Patch target for the moved names is this module, recurring_fetch;
recurring_settings re-exports _source_header identically, and its
fetch_now wrapper (not this body) is the registered view.
"""

import csv

from flask import redirect, url_for

import engine
import monitor
import netguard
import store
from recurring_helpers import _db, _owned_dataset


def _source_header(settings):
    """(name, value) auth header for source fetch, or None.

    Host-bound: a header saved for one source host is never sent to
    another (store.bound_source_header)."""
    return store.bound_source_header(settings)


def fetch_now(dataset_id, limiter, page_with_error):
    dataset = _owned_dataset(dataset_id)
    settings = store.get_dataset_settings(_db(), dataset_id)
    source_url = settings["source_url"]
    if not source_url:
        return page_with_error(dataset_id, "Set a source URL first.")
    if limiter.hit(f"{_db()}:{dataset['user_id']}"):
        return page_with_error(
            dataset_id,
            "Too many manual fetches this hour. "
            "Scheduled checks still run.",
            429,
        )
    with monitor.fetch_slot(dataset["user_id"]) as admitted:
        if not admitted:
            return page_with_error(
                dataset_id, "Too many fetches are in progress. Try again shortly.", 429
            )
        try:
            body, content_type = netguard.fetch_https_file(
                source_url, extra_header=_source_header(settings)
            )
            text, table_bytes, filename, kind, encoding = (
                monitor.fetched_file(body, content_type)
            )
            run_id, _result = monitor.execute_run(
                _db(), dataset, text, filename, source="url",
                xlsx_bytes=table_bytes if kind == "xlsx" else None,
                json_bytes=table_bytes if kind in ("json", "ndjson") else None,
                source_encoding=encoding,
            )
        except netguard.NetGuardError as exc:
            return page_with_error(dataset_id, f"Fetch failed: {exc}")
        except engine.ValidationBusy as exc:
            return page_with_error(dataset_id, str(exc), 429)
        except (ValueError, csv.Error) as exc:
            return page_with_error(
                dataset_id, f"Could not parse the fetched file: {exc}"
            )
        return redirect(url_for("run_detail", run_id=run_id))

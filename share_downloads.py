"""Public share CSV downloads (track PQ).

Extracted verbatim from share_links.py: the CSV response
builder, the clean/bad source-row splitter, and the public
download view for a shared run. Downloads resolve the token
through share_access, so an unknown, expired, or revoked token
gets the same unavailable response as the share page, and the
responses carry the same public headers. share_links
re-exports every name here, so callers and the recurring
re-export chain are unchanged. share_downloads is canonical
for patching these functions; rebinding a name on share_links
does not affect calls made from inside this module.
"""

import csv
import io

from flask import Response

import engine
import store
from recurring_helpers import _csv_safe, _db
from share_access import _public, _shared_run, _unavailable


def _csv_download(rows, filename):
    output = io.StringIO()
    writer = csv.writer(output, quoting=csv.QUOTE_ALL)
    for row in rows:
        writer.writerow([_csv_safe(cell) for cell in row])
    return _public(
        Response(
            output.getvalue(),
            mimetype="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    )


def split_rows(text, bad_row_numbers):
    """Split CSV text into (header, clean rows, bad rows).

    Row numbers are 1-based data rows, counted the way engine.parse_csv_text
    counts them (blank lines skipped), so they match violation rows. The
    shared parser caps bound legacy stored source text as well.
    """
    records = engine.csv_records(text)
    header = next(records, [])
    clean, bad = [], []
    for row_no, row in enumerate(records, 1):
        (bad if row_no in bad_row_numbers else clean).append(row)
    return header, clean, bad

def share_download(token, kind):
    if kind not in ("clean", "bad", "violations"):
        return _unavailable()
    link, run = _shared_run(token)
    if run is None:
        return _unavailable(invalid_token=True)
    if kind == "violations":
        rows = [[
            "row", "column", "rule", "severity", "value", "acknowledged",
        ]]
        rows += [
            [
                v["row"] if v["row"] is not None else "",
                v["column"] or "",
                v["rule"],
                v["severity"],
                v["value"] if v["value"] is not None else "",
                "yes" if v.get("acknowledged") else "",
            ]
            for v in run["violations"]
        ]
        if run["violations_truncated"]:
            rows.append([
                "", "", "truncated", "",
                engine.truncation_notice(run), "",
            ])
        return _csv_download(rows, f"run-{run['id']}-violations.csv")
    text = store.get_run_source_text(_db(), run["id"])
    if text is None:
        return _public(
            Response(
                "The source file for this run is no longer available. "
                "Clean and problem row files cannot be downloaded.",
                status=410,
                mimetype="text/plain",
            )
        )
    bad_numbers = set(run["bad_rows"])
    try:
        header, clean, bad = split_rows(text, bad_numbers)
    except (ValueError, csv.Error) as exc:
        return _public(Response(str(exc), status=413, mimetype="text/plain"))
    return _csv_download(
        [header, *(clean if kind == "clean" else bad)],
        f"run-{run['id']}-{kind}-rows.csv",
    )

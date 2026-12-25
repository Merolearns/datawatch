"""Account export route extracted from trust_account_routes.py (track SS).

register(app, db_path, login_required) adds the GET /account/export route
with its original endpoint, called by trust_account_routes.register at the
exact position the route was originally registered, so the route map is
unchanged. Patch trust_account_export_routes names for the moved view;
trust_account_routes re-exports register_account_export_routes identically.
"""

import json

from flask import Response, request, session

import store


def register(app, db_path, login_required):
    @app.route("/account/export")
    @login_required
    def account_export():
        # Optional date range (since/until, ISO date or datetime,
        # UTC, inclusive) and per-list page parameters such as
        # runs_page=2 or audit_log_page=3. Page 1 is the newest
        # page. Invalid values are a plain 400, never a silent
        # full export the owner did not ask for.
        import datetime as _dt

        def _bound(name, end_of_day):
            raw = (request.args.get(name) or "").strip()
            if not raw:
                return None, None
            try:
                if len(raw) == 10:
                    day = _dt.date.fromisoformat(raw)
                    moment = _dt.datetime(
                        day.year, day.month, day.day,
                        tzinfo=_dt.timezone.utc)
                    if end_of_day:
                        moment += _dt.timedelta(days=1)
                        moment -= _dt.timedelta(microseconds=1)
                else:
                    moment = _dt.datetime.fromisoformat(
                        raw.replace("Z", "+00:00"))
                    if moment.tzinfo is None:
                        moment = moment.replace(
                            tzinfo=_dt.timezone.utc)
            except ValueError:
                return None, (
                    f"The {name} date is not a valid date. "
                    "Use YYYY-MM-DD."
                )
            return moment.astimezone(
                _dt.timezone.utc).isoformat(), None

        since, error = _bound("since", False)
        if error:
            return Response(error, status=400,
                            mimetype="text/plain")
        until, error = _bound("until", True)
        if error:
            return Response(error, status=400,
                            mimetype="text/plain")
        if since and until and since > until:
            return Response(
                "The since date is after the until date.",
                status=400, mimetype="text/plain")
        allowed = {"since", "until", "dataset_id"} | {
            f"{name}_page" for name in store.EXPORT_PAGE_SIZES
        }
        unknown = sorted(set(request.args) - allowed)
        if unknown:
            return Response(
                "Unknown export parameter: " + unknown[0] + ".",
                status=400, mimetype="text/plain")
        dataset_id = None
        raw_dataset = (request.args.get("dataset_id") or "").strip()
        if raw_dataset:
            try:
                dataset_id = int(raw_dataset)
            except ValueError:
                dataset_id = 0
            owned = store.get_dataset(db_path, dataset_id) \
                if dataset_id > 0 else None
            if owned is None or \
                    owned["user_id"] != session["user_id"]:
                return Response(
                    "That dataset does not exist in your account.",
                    status=400, mimetype="text/plain")
        pages = {}
        for name in store.EXPORT_PAGE_SIZES:
            raw = request.args.get(f"{name}_page")
            if raw is None or raw.strip() == "":
                continue
            try:
                page = int(raw)
            except ValueError:
                page = 0
            if page < 1 or page > 100_000:
                return Response(
                    f"The {name}_page value must be a whole "
                    "number from 1.",
                    status=400, mimetype="text/plain")
            pages[name] = page
        data = store.export_account(
            db_path, session["user_id"],
            since=since, until=until, pages=pages,
            dataset_id=dataset_id)
        suffix = ""
        if since or until or pages or dataset_id:
            suffix = "-ranged"
        return Response(
            json.dumps(data, indent=2),
            mimetype="application/json",
            headers={
                "Content-Disposition": (
                    'attachment; filename="datawatch-export'
                    + suffix + '.json"'
                ),
                "Cache-Control": "no-store",
            },
        )

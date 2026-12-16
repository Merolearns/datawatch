"""Pilot rehearsal: the whole first-pilot journey, synthetic only.

Runs the closed-pilot path end to end against a throwaway local
database, in process, with no network and no real account: the
anonymous checker, sign-up with both acceptance boxes, the
acceptance receipt, contract creation, a clean delivery, a bad
delivery, the same bad delivery again (duplicate), a share link
opened signed out and then revoked, an in-app alert, a late
delivery freshness alert, and the account export.

Every step is timed and asserted. The report names each step,
pass or fail, with the detail that decided it, so a rehearsal
failure says where the pilot journey broke instead of only that
it broke. Exit code is 0 only when every step passes.

Local only by construction: the database is a fresh file in a
temporary directory (deleted afterwards unless --keep), the app
runs through its test client, the scheduler is off, and there is
no option to point this at a deployed instance. All data is
fictional. CSRF is disabled in the rehearsal app because this
proves journey logic, not form tokens; the rendered-proof
harness and smoke test cover the real forms.

Usage:
    python scripts/pilot_rehearsal.py [--json-out report.json]
        [--keep]
"""

import argparse
import datetime
import io
import json
import os
import re
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["DATAWATCH_NO_SCHEDULER"] = "1"
os.environ["DATAWATCH_WEBHOOK_SYNC"] = "1"
# Inherited production settings must not leak into the rehearsal:
# no public origin, no mail transport, no deployed database path.
for _name in ("DATAWATCH_PUBLIC_ORIGIN", "DATAWATCH_BASE_URL",
              "DATAWATCH_DB", "DATAWATCH_MAIL_TRANSPORT",
              "DATAWATCH_RESEND_API_KEY", "DATAWATCH_OPS_WEBHOOK_URL"):
    os.environ.pop(_name, None)

CONTRACT = {
    "name": "weekly orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True,
         "unique": True},
        {"name": "amount", "type": "number", "required": True, "min": 0},
        {"name": "email", "type": "email", "required": True},
        {"name": "status", "type": "string", "required": True,
         "allowed": ["paid", "pending", "refunded"]},
    ],
}

CLEAN = (
    "order_id,amount,email,status\n"
    "1,10.50,ana@example.com,paid\n"
    "2,20.00,ben@example.com,pending\n"
    "3,7.25,cid@example.com,paid\n"
)

# Planted breaks: a negative amount, a repeated order id, and a
# status outside the allowed list.
BAD = (
    "order_id,amount,email,status\n"
    "1,10.50,ana@example.com,paid\n"
    "2,-4.00,ben@example.com,pending\n"
    "2,20.00,cid@example.com,shipped\n"
)


class StepFailure(Exception):
    pass


def check(condition, detail):
    if not condition:
        raise StepFailure(detail)
    return detail


def freshness_evaluation_time(now):
    """Three days later, after that day's 09:00 UTC deadline.

    A plain now-plus-three-days keeps the current clock time, so
    a rehearsal run before 09:00 UTC evaluated freshness before
    the deadline and no alert was due yet. Pinning the clock to
    10:00 UTC makes the late-delivery step prove the same thing
    at every time of day.
    """
    utc_now = now.astimezone(datetime.timezone.utc)
    return (utc_now + datetime.timedelta(days=3)).replace(
        hour=10, minute=0, second=0, microsecond=0)


class Rehearsal:
    def __init__(self, db_path):
        import store
        from app import create_app

        self.db_path = db_path
        self.store = store
        app = create_app(db_path=db_path)
        app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        store.init_db(db_path)
        self.app = app
        self.client = app.test_client()
        self.dataset_id = None
        self.bad_run_id = None
        self.share_token = None
        self.share_link_id = None

    # -- steps -------------------------------------------------

    def step_checker(self):
        resp = self.client.post(
            "/check", data={"template": "infer", "paste_text": BAD})
        body = resp.get_data(as_text=True)
        check(resp.status_code == 200,
              f"checker returned {resp.status_code}")
        check("/100" in body, "checker result shows no score")
        return "anonymous checker scored the planted-break file"

    def step_register_accept(self):
        resp = self.client.post("/register", data={
            "username": "rehearsal-pilot",
            "password": "rehearsal-password-1",
            "accept_beta": "1",
            "accept_limits": "1",
        }, follow_redirects=True)
        body = resp.get_data(as_text=True)
        check(resp.status_code == 200 and "New dataset" in body,
              "sign-up did not land on the dashboard")
        check("/beta-accept" not in resp.request.path,
              "accepted sign-up was sent back to the gate")
        account = self.client.get("/account").get_data(as_text=True)
        check("beta terms" in account.lower()
              and "version" in account.lower(),
              "account page shows no acceptance receipt")
        return "signed up with both boxes; receipt on account page"

    def step_contract(self):
        resp = self.client.post(
            "/datasets/import-contract",
            data={"contract_json": json.dumps(CONTRACT)},
            follow_redirects=False)
        location = resp.headers.get("Location", "")
        match = re.search(r"/datasets/(\d+)", location)
        check(resp.status_code in (301, 302) and match,
              f"contract import returned {resp.status_code} "
              f"to {location or 'nowhere'}")
        self.dataset_id = int(match.group(1))
        page = self.client.get(
            f"/datasets/{self.dataset_id}").get_data(as_text=True)
        check("weekly orders" in page,
              "dataset page does not name the contract")
        return f"contract saved as dataset {self.dataset_id}"

    def _deliver(self, text, filename):
        resp = self.client.post(
            f"/datasets/{self.dataset_id}/run",
            data={"csv_file": (io.BytesIO(text.encode()), filename)},
            content_type="multipart/form-data",
            follow_redirects=False)
        location = resp.headers.get("Location", "")
        match = re.search(r"/runs/(\d+)", location)
        check(resp.status_code in (301, 302) and match,
              f"delivery returned {resp.status_code} "
              f"to {location or 'nowhere'}")
        return int(match.group(1))

    def _runs(self):
        resp = self.client.get(
            f"/api/datasets/{self.dataset_id}/runs")
        check(resp.status_code == 200,
              f"runs API returned {resp.status_code}")
        return resp.get_json()

    def step_clean_delivery(self):
        run_id = self._deliver(CLEAN, "orders-week-1.csv")
        runs = self._runs()
        check(runs and runs[0]["id"] == run_id
              and abs(runs[0]["score"] - 100.0) < 0.01,
              f"clean delivery did not score 100: {runs[:1]}")
        return "clean delivery scored 100"

    def step_alert_rules(self):
        resp = self.client.post(
            f"/datasets/{self.dataset_id}/alert-rules",
            data={"score_below": "95", "errors_above": "",
                  "warnings_above": ""},
            follow_redirects=True)
        check(resp.status_code == 200,
              f"alert rules returned {resp.status_code}")
        rules = self.store.get_alert_rules(
            self.db_path, self.dataset_id)
        check(rules.get("score_below") == 95,
              f"score threshold not saved: {rules}")
        return "score alert threshold set at 95"

    def step_bad_delivery(self):
        self.bad_run_id = self._deliver(BAD, "orders-week-2.csv")
        page = self.client.get(
            f"/runs/{self.bad_run_id}").get_data(as_text=True)
        check("Fail" in page, "bad delivery did not fail")
        runs = self._runs()
        check(runs[0]["score"] < 95,
              f"bad delivery scored {runs[0]['score']}")
        return f"bad delivery failed at {runs[0]['score']}"

    def step_duplicate_delivery(self):
        dup_id = self._deliver(BAD, "orders-week-2-again.csv")
        page = self.client.get(
            f"/runs/{dup_id}").get_data(as_text=True)
        check("same" in page.lower()
              and "previous delivery" in page.lower(),
              "duplicate delivery was not flagged on the run page")
        stored = self.store.get_run(self.db_path, dup_id)
        check(stored["duplicate_of_run_id"] == self.bad_run_id,
              "duplicate does not point at the previous delivery")
        return "identical re-delivery flagged as duplicate"

    def step_messy_delivery(self):
        # Real client files arrive ugly: byte order mark, CRLF
        # line endings, quoted fields, reordered columns, and a
        # trailing blank line must still check clean.
        messy = (
            "\ufeffemail,status,amount,order_id\r\n"
            '"ana@example.com","paid","10.50","1"\r\n'
            '"ben@example.com","pending","20.00","2"\r\n'
            "\r\n"
        )
        run_id = self._deliver(messy, "orders-messy.csv")
        runs = self._runs()
        check(runs[0]["id"] == run_id
              and abs(runs[0]["score"] - 100.0) < 0.01,
              f"messy delivery scored {runs[0]['score']}")
        return "messy file (BOM, CRLF, quoted, reordered) scored 100"

    def step_share_link(self):
        resp = self.client.post(
            f"/runs/{self.bad_run_id}/share",
            data={"expires_days": "7"})
        body = resp.get_data(as_text=True)
        match = re.search(r"/share/([A-Za-z0-9_\-]+)", body)
        check(resp.status_code == 200 and match,
              "share link was not created")
        self.share_token = match.group(1)
        anon = self.app.test_client()
        page = anon.get(f"/share/{self.share_token}")
        text = page.get_data(as_text=True)
        check(page.status_code == 200 and "Fail" in text,
              "signed-out share page did not show the fix list")
        links = self.store.list_share_links(
            self.db_path, self.bad_run_id) \
            if hasattr(self.store, "list_share_links") else None
        if links:
            self.share_link_id = links[0]["id"]
        return "share link opened signed out with the fix list"

    def step_share_revoke(self):
        if self.share_link_id is None:
            # Fall back to the newest link row for the run.
            import sqlite3
            conn = sqlite3.connect(self.db_path)
            try:
                row = conn.execute(
                    "SELECT id FROM share_links WHERE run_id = ?"
                    " ORDER BY id DESC LIMIT 1",
                    (self.bad_run_id,)).fetchone()
            finally:
                conn.close()
            check(row, "no share link row to revoke")
            self.share_link_id = row[0]
        resp = self.client.post(
            f"/runs/{self.bad_run_id}/share/"
            f"{self.share_link_id}/revoke",
            follow_redirects=False)
        check(resp.status_code in (301, 302),
              f"revoke returned {resp.status_code}")
        anon = self.app.test_client()
        page = anon.get(f"/share/{self.share_token}")
        check(page.status_code == 404,
              f"revoked link still opens ({page.status_code})")
        return "revoked share link no longer opens"

    def step_in_app_alert(self):
        page = self.client.get("/alerts").get_data(as_text=True)
        check("fell below" in page,
              "score alert is not on the alerts page")
        return "score alert visible in-app (email stays dark)"

    def step_late_delivery(self):
        import monitor
        resp = self.client.post(
            f"/datasets/{self.dataset_id}/recurring-settings",
            data={"freshness_time": "09:00",
                  "freshness_utc_offset_minutes": "0"},
            follow_redirects=True)
        check(resp.status_code == 200,
              f"freshness setting returned {resp.status_code}")
        later = freshness_evaluation_time(
            datetime.datetime.now(datetime.timezone.utc))
        created = monitor.evaluate_freshness(self.db_path, now=later)
        check(any(a["rule"] == "freshness_missed" for a in created),
              "no freshness alert three days after the last delivery")
        page = self.client.get("/alerts").get_data(as_text=True)
        check("No new data arrived" in page,
              "freshness alert is not on the alerts page")
        return ("late delivery raised a freshness alert "
                "(evaluated 10:00 UTC, three days on)")

    def step_export(self):
        user = self.store.get_user(self.db_path, "rehearsal-pilot")
        exported = self.store.export_account(
            self.db_path, user["id"]) \
            if hasattr(self.store, "export_account") else None
        if exported is None:
            page = self.client.get("/account").get_data(as_text=True)
            check("export" in page.lower(),
                  "no export route or account export wording")
            return "export offered on the account page"
        check(exported.get("beta_acceptances"),
              "export carries no acceptance record")
        check("ip_hash" not in json.dumps(exported),
              "export leaks a hashed client address")
        return "export carries the acceptance record, no hashes"

    STEPS = [
        ("checker", step_checker),
        ("register-accept", step_register_accept),
        ("contract", step_contract),
        ("clean-delivery", step_clean_delivery),
        ("alert-rules", step_alert_rules),
        ("bad-delivery", step_bad_delivery),
        ("duplicate-delivery", step_duplicate_delivery),
        ("messy-delivery", step_messy_delivery),
        ("share-link", step_share_link),
        ("share-revoke", step_share_revoke),
        ("in-app-alert", step_in_app_alert),
        ("late-delivery", step_late_delivery),
        ("export", step_export),
    ]

    def run(self):
        results = []
        for name, fn in self.STEPS:
            started = time.perf_counter()
            try:
                detail = fn(self)
                results.append({
                    "step": name, "passed": True, "detail": detail,
                    "seconds": round(time.perf_counter() - started, 3),
                })
            except Exception as exc:  # report, then stop: later
                # steps depend on this one.
                results.append({
                    "step": name, "passed": False,
                    "detail": f"{type(exc).__name__}: {exc}",
                    "seconds": round(time.perf_counter() - started, 3),
                })
                break
        return results


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Synthetic pilot journey rehearsal (local only).")
    parser.add_argument("--json-out", default=None,
                        help="also write the report as JSON here")
    parser.add_argument("--keep", action="store_true",
                        help="keep the throwaway database directory")
    args = parser.parse_args(argv)

    tmp = tempfile.mkdtemp(prefix="datawatch-rehearsal-")
    db_path = os.path.join(tmp, "rehearsal.db")
    assert os.path.dirname(os.path.abspath(db_path)) == \
        os.path.abspath(tmp)
    try:
        results = Rehearsal(db_path).run()
    finally:
        if not args.keep:
            for name in os.listdir(tmp):
                os.unlink(os.path.join(tmp, name))
            os.rmdir(tmp)
    passed = all(r["passed"] for r in results) \
        and len(results) == len(Rehearsal.STEPS)
    total = round(sum(r["seconds"] for r in results), 3)
    for r in results:
        mark = "PASS" if r["passed"] else "FAIL"
        print(f"{mark} {r['step']} ({r['seconds']}s): {r['detail']}")
    print(f"REHEARSAL {'OK' if passed else 'FAILED'}: "
          f"{sum(r['passed'] for r in results)}/"
          f"{len(Rehearsal.STEPS)} steps in {total}s"
          + (f"; database kept in {tmp}" if args.keep else ""))
    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as fh:
            json.dump({"passed": passed, "total_seconds": total,
                       "steps": results}, fh, indent=2)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())

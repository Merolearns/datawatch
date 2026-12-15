"""Local load and performance proof for DataWatch.

Boots a scratch instance (gunicorn, 1 worker, 4 threads, the production
shape) on loopback with a seeded database, drives a mixed workload at
increasing concurrency, and reports latency percentiles, error rates,
server memory, and the saturation point.

Local only by construction: the harness always starts its own server on
127.0.0.1 with a throwaway database. There is no option to point it at
a deployed instance, so it cannot load test production.

Usage:
    python scripts/load_test.py [--levels 1,2,4,8,16,32]
        [--duration 15] [--accounts 10] [--datasets-per-account 5]
        [--runs-per-dataset 10] [--json-out results.json]

The workload mixes landing and checker page views, anonymous checks
(small and checker-cap-size files), authenticated dashboard, dataset,
run, and digest pages, API ingests, share page opens, and the static
stylesheet. Saturation is the first concurrency level where the error
rate exceeds 1 percent or overall p95 latency exceeds 2 seconds.
"""

import argparse
import http.client
import json
import os
import random
import re
import secrets
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

CONTRACT = {
    "name": "orders",
    "columns": [
        {"name": "order_id", "type": "integer", "required": True, "unique": True},
        {"name": "amount", "type": "number", "required": True, "min": 0},
        {"name": "email", "type": "email", "required": True},
        {"name": "status", "type": "string", "required": True,
         "allowed": ["paid", "pending", "refunded"]},
    ],
}


def make_csv(rows, start=1, dirty_every=0):
    lines = ["order_id,amount,email,status"]
    for i in range(start, start + rows):
        amount = f"{(i % 500) + 1}.50"
        if dirty_every and i % dirty_every == 0:
            amount = "-3"
        lines.append(f"{i},{amount},user{i}@example.com,paid")
    return ("\n".join(lines) + "\n").encode()


SMALL_CSV = make_csv(200)
CAP_CSV = make_csv(2000, dirty_every=97)  # checker cap: 2,000 rows
INGEST_CSV = make_csv(500)


def seed(db_path, accounts, datasets_per, runs_per):
    """Seeded pilot-shaped data: accounts, datasets, run history, an API
    key per account, and one share link. Returns the manifest the load
    workers need."""
    import auth
    import monitor
    import pilot
    import store

    store.init_db(db_path)
    manifest = {"users": [], "share_token": None}
    for a in range(accounts):
        username = f"pilot{a}"
        password = "load-test-password"
        user_id = store.create_user(db_path, username, auth.hash_password(password))
        # Beta acceptance gate (track DP): seeded load
        # accounts accept so ingest is not refused.
        pilot.record_beta_acceptance(
            db_path, user_id, "load-seed", username,
            method="seed")
        raw_key = "dw_live_" + secrets.token_urlsafe(32)
        store.create_api_key(db_path, user_id, "load", raw_key)
        entry = {
            "username": username,
            "password": password,
            "api_key": raw_key,
            "dataset_ids": [],
            "run_ids": [],
        }
        for d in range(datasets_per):
            dataset_id = store.create_dataset(
                db_path, user_id, f"client-{a}-{d} orders", CONTRACT
            )
            dataset = store.get_dataset(db_path, dataset_id)
            for r in range(runs_per):
                run_id, _ = monitor.execute_run(
                    db_path, dataset,
                    make_csv(120, start=r * 1000 + 1, dirty_every=31).decode(),
                    "orders.csv", source="api",
                )
                entry["run_ids"].append(run_id)
            entry["dataset_ids"].append(dataset_id)
        manifest["users"].append(entry)
    token = secrets.token_urlsafe(32)
    store.create_share_link(
        db_path, manifest["users"][0]["run_ids"][-1], token,
        "2999-01-01T00:00:00+00:00",
    )
    manifest["share_token"] = token
    return manifest


class Client:
    """One keep-alive connection with manual cookie handling.

    Session cookies are Secure, so a standards cookie jar would refuse
    to replay them over plain HTTP loopback. The harness captures and
    replays them explicitly; that is safe here because the server is a
    local scratch instance.
    """

    def __init__(self, port):
        self.port = port
        self.conn = None
        self.cookies = {}
        self.csrf = None

    def _connect(self):
        self.conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)

    def request(self, method, path, body=None, headers=None):
        if self.conn is None:
            self._connect()
        hdrs = dict(headers or {})
        if self.cookies:
            hdrs["Cookie"] = "; ".join(
                f"{k}={v}" for k, v in self.cookies.items()
            )
        started = time.perf_counter()
        try:
            self.conn.request(method, path, body=body, headers=hdrs)
            resp = self.conn.getresponse()
            data = resp.read()
        except (OSError, http.client.HTTPException):
            # Stale keep-alive connection (server closed it while idle).
            # Retry once on a fresh connection; the request never
            # reached the server, so this is safe for every method.
            self._connect()
            self.conn.request(method, path, body=body, headers=hdrs)
            resp = self.conn.getresponse()
            data = resp.read()
        elapsed = time.perf_counter() - started
        for name, value in resp.getheaders():
            if name.lower() == "set-cookie":
                pair = value.split(";", 1)[0]
                if "=" in pair:
                    k, v = pair.split("=", 1)
                    self.cookies[k.strip()] = v.strip()
        match = re.search(rb'name="csrf_token" value="([^"]+)"', data)
        if match:
            self.csrf = match.group(1).decode()
        return resp.status, data, elapsed

    def login(self, username, password):
        self.request("GET", "/login")
        body = urllib.parse.urlencode({
            "username": username, "password": password,
            "csrf_token": self.csrf or "",
        }).encode()
        status, _, _ = self.request(
            "POST", "/login", body=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        return status


def multipart_file(field, filename, data, csrf):
    boundary = "----loadtest" + secrets.token_hex(8)
    parts = []
    if csrf:
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; "
            f'name="csrf_token"\r\n\r\n{csrf}\r\n'.encode()
        )
    parts.append(
        f"--{boundary}\r\nContent-Disposition: form-data; "
        f'name="{field}"; filename="{filename}"\r\n'
        "Content-Type: text/csv\r\n\r\n".encode() + data + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


# Weighted mixed workload. Weights approximate a pilot day: mostly page
# views and share opens, steady anonymous checks, regular ingests.
SCENARIOS = [
    ("landing", 14),
    ("checker_page", 8),
    ("anon_check_small", 10),
    ("anon_check_cap", 3),
    ("dashboard", 14),
    ("dataset_page", 10),
    ("run_page", 10),
    ("digest", 3),
    ("api_ingest", 12),
    ("share_page", 12),
    ("static_css", 4),
]


def run_scenario(name, client, user, manifest, rng, anon=None):
    if name == "landing":
        # Logged-out landing; the worker client is logged in, so use
        # the separate anonymous connection.
        return (anon or client).request("GET", "/")
    if name == "checker_page":
        return client.request("GET", "/check")
    if name in ("anon_check_small", "anon_check_cap"):
        if not client.csrf:
            client.request("GET", "/check")
        data = SMALL_CSV if name == "anon_check_small" else CAP_CSV
        body, ctype = multipart_file("file", "orders.csv", data, client.csrf)
        return client.request(
            "POST", "/check", body=body, headers={"Content-Type": ctype}
        )
    if name == "dashboard":
        return client.request("GET", "/")
    if name == "dataset_page":
        dataset_id = rng.choice(user["dataset_ids"])
        return client.request("GET", f"/datasets/{dataset_id}")
    if name == "run_page":
        run_id = rng.choice(user["run_ids"])
        return client.request("GET", f"/runs/{run_id}")
    if name == "digest":
        return client.request("GET", "/digest")
    if name == "api_ingest":
        dataset_id = rng.choice(user["dataset_ids"])
        return client.request(
            "POST", f"/api/datasets/{dataset_id}/ingest",
            body=INGEST_CSV,
            headers={
                "Authorization": f"Bearer {user['api_key']}",
                "Content-Type": "text/csv",
                "X-Filename": "orders.csv",
            },
        )
    if name == "share_page":
        return client.request("GET", f"/share/{manifest['share_token']}")
    if name == "static_css":
        return client.request("GET", "/static/style.css")
    raise ValueError(name)


def percentile(values, pct):
    if not values:
        return None
    ordered = sorted(values)
    rank = (len(ordered) - 1) * (pct / 100)
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    frac = rank - low
    return ordered[low] * (1 - frac) + ordered[high] * frac


def server_rss_mb(pid):
    """RSS of the gunicorn master plus its workers, in MiB."""
    total_kb = 0
    pids = [pid]
    try:
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            try:
                with open(f"/proc/{entry}/stat", "rb") as fh:
                    fields = fh.read().rsplit(b")", 1)[-1].split()
                if int(fields[1]) == pid:  # ppid
                    pids.append(int(entry))
            except (OSError, ValueError, IndexError):
                continue
    except OSError:
        return None
    for p in pids:
        try:
            with open(f"/proc/{p}/status") as fh:
                for line in fh:
                    if line.startswith("VmRSS:"):
                        total_kb += int(line.split()[1])
        except (OSError, ValueError, IndexError):
            continue
    return total_kb / 1024 if total_kb else None


def run_level(port, manifest, concurrency, duration, server_pid):
    results = {name: {"lat": [], "statuses": {}} for name, _ in SCENARIOS}
    errors = []
    lock = threading.Lock()
    stop_at = time.monotonic() + duration
    names = [n for n, _ in SCENARIOS]
    weights = [w for _, w in SCENARIOS]
    rss_samples = []

    def sampler():
        while time.monotonic() < stop_at:
            rss = server_rss_mb(server_pid)
            if rss:
                rss_samples.append(rss)
            time.sleep(0.5)

    def worker(index):
        rng = random.Random(1000 + index)
        user = manifest["users"][index % len(manifest["users"])]
        client = Client(port)
        anon = Client(port)
        try:
            client.login(user["username"], user["password"])
        except Exception as exc:  # noqa: BLE001 - recorded, not raised
            with lock:
                errors.append(f"login: {type(exc).__name__}")
            return
        while time.monotonic() < stop_at:
            name = rng.choices(names, weights=weights, k=1)[0]
            try:
                status, _data, elapsed = run_scenario(
                    name, client, user, manifest, rng, anon=anon
                )
            except Exception as exc:  # noqa: BLE001
                with lock:
                    errors.append(f"{name}: {type(exc).__name__}")
                client = Client(port)
                try:
                    client.login(user["username"], user["password"])
                except Exception:  # noqa: BLE001
                    pass
                continue
            with lock:
                bucket = results[name]
                bucket["lat"].append(elapsed * 1000)
                bucket["statuses"][status] = bucket["statuses"].get(status, 0) + 1

    sampler_thread = threading.Thread(target=sampler, daemon=True)
    sampler_thread.start()
    threads = [
        threading.Thread(target=worker, args=(i,)) for i in range(concurrency)
    ]
    started = time.monotonic()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wall = time.monotonic() - started

    all_lat = []
    total = 0
    throttled = 0
    bad = len(errors)
    per_scenario = {}
    for name, bucket in results.items():
        lat = bucket["lat"]
        all_lat.extend(lat)
        count = len(lat)
        total += count
        bad += sum(
            c for s, c in bucket["statuses"].items() if s >= 500
        )
        throttled += bucket["statuses"].get(429, 0)
        per_scenario[name] = {
            "count": count,
            "statuses": bucket["statuses"],
            "p50_ms": percentile(lat, 50),
            "p95_ms": percentile(lat, 95),
            "p99_ms": percentile(lat, 99),
            "max_ms": max(lat) if lat else None,
        }
    total_with_errors = total + len(errors)
    return {
        "concurrency": concurrency,
        "wall_s": round(wall, 2),
        "requests": total,
        "transport_errors": len(errors),
        "error_rate": (bad / total_with_errors) if total_with_errors else 0,
        "throttled_429": throttled,
        "rps": round(total / wall, 1) if wall else 0,
        "p50_ms": percentile(all_lat, 50),
        "p95_ms": percentile(all_lat, 95),
        "p99_ms": percentile(all_lat, 99),
        "max_ms": max(all_lat) if all_lat else None,
        "rss_mb_max": max(rss_samples) if rss_samples else None,
        "rss_mb_median": statistics.median(rss_samples) if rss_samples else None,
        "scenarios": per_scenario,
        "sample_errors": errors[:5],
    }


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--levels", default="1,2,4,8,16,32")
    parser.add_argument("--duration", type=float, default=15)
    parser.add_argument("--accounts", type=int, default=10)
    parser.add_argument("--datasets-per-account", type=int, default=5)
    parser.add_argument("--runs-per-dataset", type=int, default=10)
    parser.add_argument("--json-out")
    parser.add_argument("--keep-db", action="store_true")
    parser.add_argument("--threads", type=int, default=4)
    args = parser.parse_args(argv)

    levels = [int(x) for x in args.levels.split(",") if x.strip()]
    workdir = tempfile.mkdtemp(prefix="datawatch-load-")
    db_path = os.path.join(workdir, "load.db")
    print(f"Seeding {args.accounts} accounts x "
          f"{args.datasets_per_account} datasets x "
          f"{args.runs_per_dataset} runs ...")
    started = time.monotonic()
    manifest = seed(
        db_path, args.accounts, args.datasets_per_account,
        args.runs_per_dataset,
    )
    print(f"Seeded in {time.monotonic() - started:.1f}s; "
          f"db {os.path.getsize(db_path) / 1e6:.1f} MB")

    port = free_port()
    env = dict(os.environ)
    env.update({
        "DATAWATCH_DB": db_path,
        "DATAWATCH_SECRET": "load-test-secret",
        "PYTHONPATH": os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    })
    log_path = os.path.join(workdir, "server.log")
    log_fh = open(log_path, "wb")
    server = subprocess.Popen(
        [sys.executable, "-m", "gunicorn", "--bind", f"127.0.0.1:{port}",
         "--workers", "1", "--threads", str(args.threads),
         "--timeout", "120", "app:app"],
        env=env, stdout=log_fh, stderr=log_fh,
    )
    try:
        probe = Client(port)
        for _ in range(100):
            try:
                status, _, _ = probe.request("GET", "/healthz")
                if status == 200:
                    break
            except Exception:  # noqa: BLE001
                probe = Client(port)
            time.sleep(0.2)
        else:
            raise RuntimeError("scratch server did not become healthy")

        # Warm-up so first-level numbers exclude template/JIT warmup.
        run_level(port, manifest, 2, 3, server.pid)

        report = {
            "seed": {
                "accounts": args.accounts,
                "datasets_per_account": args.datasets_per_account,
                "runs_per_dataset": args.runs_per_dataset,
                "db_mb": round(os.path.getsize(db_path) / 1e6, 2),
            },
            "duration_s": args.duration,
            "threads": args.threads,
            "levels": [],
        }
        saturation = None
        for level in levels:
            result = run_level(port, manifest, level, args.duration, server.pid)
            report["levels"].append(result)
            print(
                f"conc={level:>3} rps={result['rps']:>7} "
                f"p50={result['p50_ms'] or 0:7.1f}ms "
                f"p95={result['p95_ms'] or 0:8.1f}ms "
                f"p99={result['p99_ms'] or 0:8.1f}ms "
                f"errors={result['error_rate'] * 100:.2f}% "
                f"429s={result['throttled_429']} "
                f"rss_max={result['rss_mb_max'] or 0:.0f}MB"
            )
            if saturation is None and (
                result["error_rate"] > 0.01
                or (result["p95_ms"] or 0) > 2000
            ):
                saturation = level
        report["saturation_concurrency"] = saturation
        print(f"Saturation (errors >1% or p95 >2s): "
              f"{saturation if saturation else 'not reached in tested levels'}")
        if args.json_out:
            with open(args.json_out, "w") as fh:
                json.dump(report, fh, indent=2, default=str)
            print(f"Wrote {args.json_out}")
        return report
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
        log_fh.close()
        try:
            with open(log_path, errors="replace") as fh:
                log_text = fh.read()
            tracebacks = log_text.count("Traceback (most recent call last)")
            print(f"Server log: {tracebacks} traceback(s)")
            if tracebacks:
                tail = log_text[log_text.rfind("Traceback"):]
                print("\n".join(tail.splitlines()[:25]))
        except OSError:
            pass
        if not args.keep_db:
            for name in os.listdir(workdir):
                os.unlink(os.path.join(workdir, name))
            os.rmdir(workdir)
        else:
            print(f"Kept scratch db at {db_path}")


if __name__ == "__main__":
    main()

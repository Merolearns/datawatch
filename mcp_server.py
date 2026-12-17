"""Zero-key MCP server for DataWatch (track EC).

Bring your own agent: any MCP client (Claude Code,
Codex, or another MCP host) can check files, list
datasets, read runs, create share links, and ingest
deliveries. No AI provider key is needed or accepted:
the only credential is the existing DataWatch API key
(DATAWATCH_API_KEY), scoped to one account, revocable
on the account page. The server speaks MCP over stdio
using only the standard library and talks to the local
DataWatch database (DATAWATCH_DB), so run it where the
database is reachable: a self-hosted install, or over
SSH on the DataWatch host. Data goes to DataWatch and
back to your agent; nothing is sent to an AI provider
by this server.

Tools enforce the same gates as the HTTP API: account
scope on every read/write, the beta acceptance gate
before feeding a dataset, and the 5 MB ingest cap.
"""

import csv
import datetime
import io
import json
import os
import secrets
import sys
import time

import checker
import monitor
import pilot
import store

MAX_INGEST_BYTES = 5 * 1024 * 1024
VIOLATION_LIMIT = 100
SHARE_EXPIRY_DAYS = (1, 7, 30, 90)

TOOLS = [
    {
        "name": "check_file",
        "description": (
            "Check CSV text against a vendor template "
            "slug (for example shopify-products) or an "
            "inferred contract when no slug is given. "
            "Nothing is stored."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "csv_text": {"type": "string"},
                "template_slug": {"type": "string"},
                "filename": {"type": "string"},
            },
            "required": ["csv_text"],
        },
    },
    {
        "name": "list_datasets",
        "description": "List datasets on this account.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_run",
        "description": (
            "Read one run on this account: score, "
            "summary, and violations."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "integer"},
            },
            "required": ["run_id"],
        },
    },
    {
        "name": "create_share_link",
        "description": (
            "Create a shareable fix-list link for a run "
            "on this account. Expiry 1, 7, 30, or 90 "
            "days. Anyone with the link can view it."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "integer"},
                "expires_days": {"type": "integer"},
            },
            "required": ["run_id"],
        },
    },
    {
        "name": "ingest_delivery",
        "description": (
            "Feed a CSV delivery to a dataset contract "
            "on this account and return the run result. "
            "Beta acceptance must be on record."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "dataset_id": {"type": "integer"},
                "csv_text": {"type": "string"},
                "filename": {"type": "string"},
            },
            "required": ["dataset_id", "csv_text"],
        },
    },
]


class ToolError(Exception):
    pass


WRITE_TOOLS = {"create_share_link", "ingest_delivery"}
MAX_CALLS_PER_MINUTE = 60


class DataWatchMCP:
    def __init__(self, db_path, api_key, readonly=False,
                 allow_writes=False):
        self.db_path = db_path
        self.api_key = api_key
        self.readonly = readonly
        self.allow_writes = allow_writes
        self._key = None
        self._call_times = []

    def _auth(self):
        if not self.api_key:
            raise ToolError(
                "DATAWATCH_API_KEY is not set. Create a "
                "key on the DataWatch account page; no "
                "AI provider key is needed.")
        if self._key is None:
            self._key = store.authenticate_api_key(
                self.db_path, self.api_key)
            if self._key is None:
                raise ToolError(
                    "Invalid or revoked DataWatch API key.")
        return self._key

    def _audit(self, event_type, dataset_id=None, **meta):
        # IDs and counts only, never file contents,
        # filenames, or the key itself.
        try:
            key = self._auth()
            with store._connect(self.db_path) as conn:
                store._audit(
                    conn, event_type,
                    "MCP tool action via agent key",
                    actor_user_id=key["user_id"],
                    dataset_id=dataset_id, **meta)
                conn.commit()
        except Exception:  # noqa: BLE001 - deliberate: tool boundary returns error result
            pass

    def _owned_dataset(self, dataset_id):
        key = self._auth()
        dataset = store.get_dataset(self.db_path, dataset_id)
        if dataset is None or dataset["user_id"] != key["user_id"]:
            raise ToolError("Dataset not found.")
        return dataset

    def _owned_run(self, run_id):
        key = self._auth()
        run = store.get_run(self.db_path, run_id)
        if run is None:
            raise ToolError("Run not found.")
        dataset = store.get_dataset(
            self.db_path, run["dataset_id"])
        if dataset is None or dataset["user_id"] != key["user_id"]:
            raise ToolError("Run not found.")
        return run, dataset

    def call(self, name, arguments):
        now = time.monotonic()
        self._call_times = [
            t for t in self._call_times if now - t < 60]
        if len(self._call_times) >= MAX_CALLS_PER_MINUTE:
            raise ToolError(
                "Rate limit reached (60 MCP calls per "
                "minute). Try again shortly.")
        self._call_times.append(now)
        if name in WRITE_TOOLS and not self.allow_writes:
            # Write tools need a separately scoped opt-in
            # so untrusted file content in a conversation
            # cannot induce a delivery or a share link
            # silently (adversarial review, track EC).
            raise ToolError(
                "Write tools are off by default. Set "
                "DATAWATCH_MCP_ALLOW_WRITES=1 in the MCP "
                "server environment to enable "
                + str(name) + ".")
        if self.readonly and name in WRITE_TOOLS:
            raise ToolError(
                "Read-only MCP mode: " + str(name)
                + " is disabled. Unset "
                "DATAWATCH_MCP_READONLY to allow writes.")
        arguments = arguments or {}
        handler = getattr(self, "tool_" + name, None)
        if handler is None:
            raise ToolError("Unknown tool: " + str(name))
        return handler(arguments)

    def tool_check_file(self, arguments):
        self._auth()
        text = arguments.get("csv_text") or ""
        if len(text.encode("utf-8")) > MAX_INGEST_BYTES:
            raise ToolError("Body is larger than the 5 MB limit.")
        try:
            rows = list(csv.reader(io.StringIO(text)))
        except csv.Error as exc:
            raise ToolError("Could not validate the CSV: " + str(exc))
        if not rows:
            raise ToolError("CSV has no header row.")
        header, data_rows = rows[0], rows[1:]
        if len(data_rows) > 20000 or \
                len(header) > 200:
            raise ToolError(
                "File is over the checker row/column "
                "cap (20000 rows, 200 columns).")
        slug = arguments.get("template_slug") or "infer"
        filename = arguments.get("filename") or "mcp-check.csv"
        _contract, result, info = checker.run_check(
            slug, filename, header, data_rows)
        return {
            "score": result["score"],
            "passed": result["summary"]["errors"] == 0,
            "errors": result["summary"]["errors"],
            "warnings": result["summary"]["warnings"],
            "total_rows": result["total_rows"],
            "violations_total": result["violations_total"],
            "violations": result["violations"][:VIOLATION_LIMIT],
            "info": info,
            "stored": False,
        }

    def tool_list_datasets(self, arguments):
        key = self._auth()
        datasets = store.list_datasets(
            self.db_path, key["user_id"])
        return {"datasets": [
            {"id": d["id"], "name": d["name"]}
            for d in datasets]}

    def tool_get_run(self, arguments):
        run, dataset = self._owned_run(
            int(arguments["run_id"]))
        return {
            "run_id": run["id"],
            "dataset_id": dataset["id"],
            "dataset_name": dataset["name"],
            "score": run.get("score"),
            "created_at": run.get("created_at"),
            "source": run.get("source"),
        }

    def tool_create_share_link(self, arguments):
        run, _dataset = self._owned_run(
            int(arguments["run_id"]))
        days = int(arguments.get("expires_days") or 7)
        if days not in SHARE_EXPIRY_DAYS:
            raise ToolError(
                "Pick an expiry of 1, 7, 30, or 90 days.")
        token = secrets.token_urlsafe(32)
        expires_at = (
            datetime.datetime.now(datetime.timezone.utc)
            + datetime.timedelta(days=days)).isoformat()
        store.create_share_link(
            self.db_path, run["id"], token, expires_at)
        self._audit("mcp_share_link_created",
                    dataset_id=_dataset["id"],
                    run_id=run["id"], expires_days=days)
        origin = monitor.public_origin() or ""
        return {
            "share_url": origin + "/share/" + token,
            "expires_at": expires_at,
            "note": (
                "Anyone with this link can view the "
                "fix list until it expires or is revoked "
                "on the run page."),
        }

    def tool_ingest_delivery(self, arguments):
        key = self._auth()
        dataset = self._owned_dataset(
            int(arguments["dataset_id"]))
        owner = store.get_user_by_id(
            self.db_path, key["user_id"]) or {}
        if pilot.beta_acceptance_state(
                self.db_path, key["user_id"],
                owner.get("username"),
                created_at=owner.get("created_at"))["blocked"]:
            raise ToolError(
                "Beta terms acceptance required before "
                "feeding a dataset. Sign in and accept "
                "at /beta-accept.")
        text = arguments.get("csv_text") or ""
        if len(text.encode("utf-8")) > MAX_INGEST_BYTES:
            raise ToolError("Body is larger than the 5 MB limit.")
        filename = arguments.get("filename") or "mcp-delivery.csv"
        captured = {}

        def on_save(conn, run_id, result):
            captured["run_id"] = run_id
            captured["result"] = result

        try:
            run_id, result = monitor.execute_run(
                self.db_path, dataset, text, filename,
                source="api", on_save=on_save)
        except (ValueError, csv.Error) as exc:
            raise ToolError(
                "Could not validate the CSV: " + str(exc))
        store.touch_api_key(self.db_path, key["id"])
        self._audit("mcp_delivery_ingested",
                    dataset_id=dataset["id"],
                    run_id=run_id)
        return {
            "run_id": run_id,
            "dataset_id": dataset["id"],
            "score": result["score"],
            "passed": result["summary"]["errors"] == 0,
            "errors": result["summary"]["errors"],
            "warnings": result["summary"]["warnings"],
            "total_rows": result["total_rows"],
            "violations_total": result["violations_total"],
            "violations": result["violations"][:VIOLATION_LIMIT],
            "duplicate": bool(result.get("duplicate_of_run_id")),
        }


def handle(server, message):
    """One JSON-RPC message in, one response dict or
    None (notifications) out."""
    method = message.get("method")
    msg_id = message.get("id")
    if method == "initialize":
        return {
            "jsonrpc": "2.0", "id": msg_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {
                    "name": "datawatch",
                    "version": "1.0.0",
                },
            },
        }
    if method in ("notifications/initialized", "ping"):
        if msg_id is None:
            return None
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    if method == "tools/list":
        return {
            "jsonrpc": "2.0", "id": msg_id,
            "result": {"tools": TOOLS},
        }
    if method == "tools/call":
        params = message.get("params") or {}
        try:
            result = server.call(
                params.get("name"),
                params.get("arguments"))
            return {
                "jsonrpc": "2.0", "id": msg_id,
                "result": {
                    "content": [{
                        "type": "text",
                        "text": json.dumps(result),
                    }],
                    "structuredContent": result,
                    "isError": False,
                },
            }
        except ToolError as exc:
            return {
                "jsonrpc": "2.0", "id": msg_id,
                "result": {
                    "content": [{
                        "type": "text", "text": str(exc)}],
                    "isError": True,
                },
            }
        except Exception as exc:  # noqa: BLE001 - deliberate: tool boundary returns error result
            return {
                "jsonrpc": "2.0", "id": msg_id,
                "result": {
                    "content": [{
                        "type": "text",
                        "text": "Tool failed: "
                        + type(exc).__name__}],
                    "isError": True,
                },
            }
    if msg_id is None:
        return None
    return {
        "jsonrpc": "2.0", "id": msg_id,
        "error": {"code": -32601,
                  "message": "Method not found: " + str(method)},
    }


def main():
    db_path = os.environ.get("DATAWATCH_DB", "datawatch.db")
    api_key = os.environ.get("DATAWATCH_API_KEY", "")
    server = DataWatchMCP(
        db_path, api_key,
        readonly=os.environ.get(
            "DATAWATCH_MCP_READONLY") == "1",
        allow_writes=os.environ.get(
            "DATAWATCH_MCP_ALLOW_WRITES") == "1")
    for line in sys.stdin:
        # Cap the raw message before decoding so a
        # hostile client cannot exhaust memory with one
        # giant JSON-RPC line.
        if len(line.encode("utf-8")) > 6 * 1024 * 1024:
            sys.stdout.write(json.dumps({
                "jsonrpc": "2.0", "id": None,
                "error": {"code": -32600,
                          "message": "Message too large."},
            }) + "\n")
            sys.stdout.flush()
            continue
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            continue
        response = handle(server, message)
        if response is not None:
            sys.stdout.write(json.dumps(response) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()

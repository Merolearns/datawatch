"""Read tools for the DataWatch MCP server (track QI).

Extracted verbatim from mcp_server: the three read-only
tool bodies (check_file, list_datasets, get_run) live
here as a mixin that DataWatchMCP inherits, so the
methods resolve on the server class exactly as before
and call() dispatch through getattr is unchanged.
mcp_server re-exports ReadToolsMixin identically.

The mixin relies on the host class for _auth and
_owned_run and never imports mcp_server. Patch
mcp_read_tools for the read tool bodies; patch
mcp_server for the write tools, the call gate, and the
stdio loop.
"""

import csv
import io

import checker
from mcp_rpc import ToolError
from mcp_tools import MAX_INGEST_BYTES, VIOLATION_LIMIT
import store


class ReadToolsMixin:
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

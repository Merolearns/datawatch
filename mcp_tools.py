"""MCP tool catalog and limits (track JW).

Extracted verbatim from mcp_server: the tool schemas
advertised to MCP clients plus the ingest, violation,
share-expiry, write-tool, and rate limits the server
enforces. Patch target for these names is mcp_tools;
mcp_server re-exports them identically.
"""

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


WRITE_TOOLS = {"create_share_link", "ingest_delivery"}
MAX_CALLS_PER_MINUTE = 60

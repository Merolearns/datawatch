# Bring your own agent (MCP)

DataWatch ships a zero-key MCP server: your own agent
(Claude Code, Codex, or any MCP client) can check
files, list datasets, read runs, create share links,
and ingest deliveries. No AI provider key is needed
or accepted. The only credential is your existing
DataWatch API key, scoped to one account and revocable
on the account page.

## Run it

The server talks to the local DataWatch database, so
run it where the database is reachable: a self-hosted
install, or over SSH on the DataWatch host.

```sh
DATAWATCH_DB=/data/datawatch.db \
DATAWATCH_API_KEY=<your DataWatch API key> \
python3 mcp_server.py
```

It speaks MCP over stdio using only the Python
standard library. Nothing is sent to an AI provider
by this server; data goes to DataWatch and back to
your agent.

## Connect a client

Example MCP client configuration:

```json
{
  "mcpServers": {
    "datawatch": {
      "command": "python3",
      "args": ["/path/to/datawatch/mcp_server.py"],
      "env": {
        "DATAWATCH_DB": "/data/datawatch.db",
        "DATAWATCH_API_KEY": "<your DataWatch API key>"
      }
    }
  }
}
```

Claude Code: add the block above to your MCP config,
or register the same command and environment with
`claude mcp add`. Codex: add the same server entry to
its MCP configuration. Any MCP host that can launch a
stdio server works the same way.

## Tools

- `check_file`: check CSV text against a vendor
  template slug or an inferred contract. Nothing is
  stored.
- `list_datasets`: datasets on this account.
- `get_run`: score and summary for one run.
- `create_share_link`: shareable fix-list link for a
  run, expiry 1, 7, 30, or 90 days. Anyone with the
  link can view it until expiry or revoke.
- `ingest_delivery`: feed a CSV delivery to a dataset
  contract and return the run result.

## Security notes

- The API key scopes every tool to one account;
  other accounts' datasets and runs read as not
  found.
- The beta acceptance gate applies before feeding a
  dataset, same as the HTTP API. Accept at
  `/beta-accept` first.
- The 5 MB ingest cap applies to `check_file` and
  `ingest_delivery`.
- Revoke the key on the account page to cut agent
  access immediately. Use a separate key per agent so
  one revoke does not break the rest.
- Share links are bearer links: treat the URL like a
  password and prefer short expiries.
- Keep the key in the client environment, never in a
  prompt, a file your agent can read back, or a repo.

## Data path, plainly

Zero-key means no AI provider key for DataWatch. It
does not mean data stays local: file contents you
pass to a tool and the results go to DataWatch and
back to your agent, and your chosen agent or its
provider may therefore see them under that provider's
terms. Only send files you are comfortable sharing
with your agent.

## Verify the connection

Prerequisites: Python 3 on the host that can reach
the database, a DataWatch API key, and beta terms
accepted on the account. Harmless first test: ask
your agent to call `list_datasets`. Expected output
is a JSON list of your dataset ids and names, or an
empty list on a new account. If it errors: check
`DATAWATCH_DB` points at the real database file, the
key is current (not revoked), and, over SSH, that the
command runs on the DataWatch host, not your laptop.

## Limits

The 5 MB limit applies per tool call to the CSV text
in `check_file` and `ingest_delivery`. These tools
take CSV text only; XLSX and JSON deliveries go
through the HTTP ingest API. Over the limit, the tool
refuses with a plain error and stores nothing.

## Share links

Anyone possessing a share link can view the fix list
until it expires or you revoke it on the run page.
Do not paste share links into tickets, shared docs,
or chat channels you do not control.

## Least privilege

Set `DATAWATCH_MCP_READONLY=1` to disable the write
tools (`ingest_delivery`, `create_share_link`) while
keeping checks and reads. Recommended while you are
still evaluating an agent. Calls are capped at 60 per
minute per server process, and write actions are
recorded in the account audit log (ids only, never
file contents).

Write tools are off by default: set
`DATAWATCH_MCP_ALLOW_WRITES=1` in the server
environment to enable `ingest_delivery` and
`create_share_link`. This is a separate opt-in so
untrusted file content in a conversation cannot
induce a delivery or a share link silently.

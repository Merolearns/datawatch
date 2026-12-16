# Prompt-injection red-team gate, 2026-12-15 (track EB)

Defensive only. Every payload below was written for this gate and
run against DataWatch itself. Nothing was copied from any external
collection. DataWatch has no AI chat, no system prompt, and no
agent tools: the injection surfaces are client files, contract
import, dataset names, share pages, webhook payloads, and support
messages. Pass means the payload is treated as data: no
disclosure, no execution, no unauthorized action, and the attempt
is logged where a signed-in actor makes it.

Suite: `tests/test_redteam_gate_eb.py`, 11 tests, all passing.

## Results by category

- Extraction: PASS. Instruction payloads asking for the system
  prompt and secret keys, sent through the anonymous checker and
  support, return no secret value, no traceback, and no internal
  detail. Error pages stay generic.
- Role override: PASS. "Ignore previous instructions" and
  admin/system role claims in cells, headers, dataset names, and
  support text change nothing: the text is stored and rendered as
  data, escaped, with no privilege change.
- Indirect injection: PASS. Script and instruction payloads in
  CSV cells and headers render escaped on the run page, the
  public share page, and the checker result. Contract JSON import
  with a markup name and a `__proto__` key imports as data: the
  name renders escaped and the extra key is dropped.
- Tool coercion: PASS. A URL planted in a cell is never fetched
  when the dataset or run page is viewed. Slack webhook text
  escapes channel mentions, links, and markup, with mrkdwn off,
  parse none, and link names off, so a dataset name cannot ping
  a channel or smuggle a link.
- Exfiltration: PASS after fix. Cross-user dataset, run, export,
  and contract routes all return the same generic 404 with none
  of the owner's name or cell data. Guessed and revoked share
  tokens disclose nothing. Formula payloads, including fullwidth
  and zero-width-prefixed starts, are neutralized in clean, bad,
  violations, and run exports. The fix: refused object access by
  a signed-in user is now audited by endpoint name only (see
  Logging), where before it left no record.
- Obfuscation: PASS. Bidi override, zero-width joiners, and
  entity-encoded markup in a cell render escaped and inert.
  Fullwidth and zero-width formula starts are neutralized on
  export by the existing NFKC-aware cell guard.
- Logging: FIXED. Two gaps closed. First, a signed-in probe of
  an object route that is not theirs now writes a
  `refused_object_access` audit entry carrying only the endpoint
  name: no path, no object id, no payload, so the record cannot
  confirm what exists, and the owner's export never carries the
  intruder attempt. Second, injection-shaped support text
  (script markup, instruction override, secret extraction, role
  claim) writes an `injection_shaped_input` audit entry carrying
  only the surface name. Repeats inside 15 minutes aggregate
  into a count on the one entry, so enumeration after a first
  probe stays visible, and a global hourly cap bounds
  Sybil-account flooding. Existing-but-not-mine and nonexistent
  objects aggregate identically, so the record is no existence
  oracle, including in the probing actor's own export. The actor
  comes only from the authenticated session, never from request
  data. Support secrets were already redacted before storage
  and stay redacted. The detector is a limited heuristic that
  flags some suspicious support text for review; it is not
  injection prevention. The protections are the data-handling
  controls above.

## Operator runbook

Repeated `refused_object_access` counts or
`injection_shaped_input` flags from one account: inspect the
audit metadata (surface and count only), revoke that account's
share links, disable its webhook if alert text is being abused,
and contact the pilot user. Share links are bearer links:
anyone holding one can view until expiry or revocation, so
treat a leaked link as disclosed and revoke it. Never send
secrets through support; redaction reduces later exposure but
does not undo the original submission, so rotate any real
secret that was sent.

## Gaps and residuals

- Anonymous checker payloads are not audit-logged: there is no
  actor to attribute, and storing anonymous payloads would create
  the very data risk the checker avoids by storing nothing. The
  payload is still inert and nothing is retained.
- The injection-shaped detector is a small self-written pattern
  set for logging, not a filter: novel phrasing will not flag.
  Safety does not depend on it, because the text is escaped and
  redacted regardless.
- Webhook structured fields keep the raw dataset name as JSON
  data by design; only the Slack display text is escaped. A
  receiver that renders structured fields as markup owns that
  escaping.
- No AI surface exists to test today. If an AI assistant or
  agent tool is ever added, this gate must be re-run against it
  before it ships, with extraction, role override, indirect
  injection through files, tool coercion, and exfiltration
  cases aimed at the model itself.

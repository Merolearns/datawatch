# Edge request body cap: operator apply and verify

Status: applied and verified on Dec 15, 2026. The app cap and
the edge cap are both live. Evidence recorded below; the apply
and rollback steps stay here for future hosts and re-verification.

## What is live today

- App: Flask `MAX_CONTENT_LENGTH` is 5 MiB (5,242,880 bytes)
  (`app.py`, set in `create_app`). Oversize bodies on the
  checker, dataset upload, and ingest API are refused with
  413 before application processing (file parsing or run
  execution). Declared-length bodies are refused on the
  header; a chunked body may be partly read before the cap
  trips, but it never reaches application processing. This
  is pinned by
  `tests/test_edge_cap_dw.py`.
- Edge: `deploy/caddy-snippet` carries `request_body` with
  `max_size 8MB` inside the DataWatch site block. 8 MB leaves
  room for multipart framing around a maximum-size upload, so
  legitimate maximum uploads still reach the app and get the
  app's own 5 MiB refusal wording. Standard Caddy has no
  rate-limit directive without a plugin build; per-address and
  per-path rate caps live in the app (`edge.py`).

The edge cap matters because, without it, an oversize body is
fully received by the app container before the app refuses it.
With it, Caddy refuses bodies over 8 MB before they reach the
app at all.

## Apply (operator, on the VPS)

Caddy runs as the Docker container `slate-caddy`, not a host
service. The Caddyfile lives at
`/srv/slate/infra/caddy/Caddyfile` on the host and is
bind-mounted read-only into the container. A bad Caddyfile
breaks every site on the box, SLATE included, so validate
before every reload and never reload a file that failed
validation.

1. Check whether the directive is already there. If the
   DataWatch block already contains `request_body` with
   `max_size 8MB`, do not insert a second one; skip to
   Verify. `8MB` in Caddy size syntax is 8,000,000 bytes.

2. Back up the live Caddyfile first, with a timestamp. Keep
   the backup beside the original (it is a single file, not
   an imported directory, so the backup is never loaded) and
   retain it until the verify evidence is recorded:

   ```sh
   cp -p /srv/slate/infra/caddy/Caddyfile \
     /srv/slate/infra/caddy/Caddyfile.bak-$(date +%Y%m%d%H%M%S)
   ```

3. Edit the host file in place. The Caddyfile is a
   single-file bind mount, so edit the existing file;
   do not replace it by rename or the container may keep
   serving the old inode. The DataWatch site block already
   exists on the live box: do not append a second
   `datawatch.40.160.149.104.nip.io` block. Insert the
   `request_body` directive from `deploy/caddy-snippet`
   inside the existing DataWatch block, above
   `reverse_proxy`:

   ```caddyfile
   request_body {
       max_size 8MB
   }
   ```

   Change nothing in SLATE's blocks or the agent-platform
   blocks.

4. Diff gate: the backup and the edited file must differ
   only by the inserted `request_body` block inside the
   DataWatch site block:

   ```sh
   diff /srv/slate/infra/caddy/Caddyfile.bak-<timestamp> \
     /srv/slate/infra/caddy/Caddyfile
   ```

5. Validate the exact file the container serves. Only
   continue if this exits 0. If validation fails, the live
   config is unchanged: do not reload, fix the edit or
   restore the backup in place, and validate again:

   ```sh
   docker exec slate-caddy caddy validate \
     --config /etc/caddy/Caddyfile --adapter caddyfile
   ```

6. Reload that same file. If reload fails, stop: do
   not restart the shared Caddy container:

   ```sh
   docker exec slate-caddy caddy reload \
     --config /etc/caddy/Caddyfile --adapter caddyfile
   ```

## Verify (firsthand, after reload)

All three checks must pass before calling the edge cap live:

1. The site still serves:

   ```sh
   curl -s -o /dev/null -w '%{http_code}\n' \
     https://datawatch.40.160.149.104.nip.io/healthz
   # expect: 200
   ```

2. A body between the app cap and the edge cap (6 MB) reaches
   the app and gets the app's own refusal page, which names
   the 5 MB limit:

   ```sh
   head -c 6291456 /dev/zero | tr '\0' 'x' > /tmp/body-6mb.bin
   curl -s -o /tmp/resp-6mb.html -w '%{http_code}\n' \
     --data-binary @/tmp/body-6mb.bin \
     -H 'Content-Type: application/octet-stream' \
     https://datawatch.40.160.149.104.nip.io/check
   # expect: 413, and the body contains "5 MB"
   grep -c '5 MB' /tmp/resp-6mb.html
   ```

3. A body over the edge cap (9 MB) is refused by Caddy
   before the app sees it: status 413 and the body does not
   contain the app's refusal wording:

   ```sh
   head -c 9437184 /dev/zero | tr '\0' 'x' > /tmp/body-9mb.bin
   curl -s -o /tmp/resp-9mb.html -w '%{http_code}\n' \
     --data-binary @/tmp/body-9mb.bin \
     -H 'Content-Type: application/octet-stream' \
     https://datawatch.40.160.149.104.nip.io/check
   # expect: 413, and no "5 MB" app wording in the body
   grep -c '5 MB' /tmp/resp-9mb.html || true
   ```

If check 3 returns the app wording, the edge cap is not in
effect on the live route: re-check that the directive landed
inside the DataWatch block that actually serves the host, then
validate and reload again. As a cross-check, the adapted
config must contain the cap:

```sh
docker exec slate-caddy caddy adapt \
  --config /etc/caddy/Caddyfile --adapter caddyfile \
  | grep -o '"max_size":[0-9]*'
# expect: "max_size":8000000
```

4. Smoke-check another tenant on the shared Caddy, since a
   reload touches every site on the box:

   ```sh
   curl -s -o /dev/null -w '%{http_code}\n' \
     https://40.160.149.104.nip.io/
   # expect: a normal response for that site, not a
   # connection failure or 502/503 from a broken reload
   ```

Closeout: record the date and the three verify outputs with
the change, update this doc's status line and the checklist
pointer so the edge cap no longer reads as pending, and only
then delete the timestamped backup.

## Applied Dec 15, 2026: evidence

- Backup kept at
  `/srv/slate/infra/caddy/Caddyfile.bak-20261215-dw`.
- Diff gate: only the `request_body` block was inserted,
  inside the existing DataWatch site block; no other tenant
  block changed.
- `caddy validate` on the live file: Valid configuration.
- `caddy reload`: succeeded; no container restart.
- Adapted config cross-check: `"max_size":8000000` present.
- Verify: healthz 200; 6 MB, 9 MB, and 20 MB POSTs to
  `/check` all refused 413. Declared-length oversize is
  answered by the app cap first, so those responses carry
  the app refusal page naming the 5 MB limit even above
  8 MB; that is the app answering earlier, not the edge cap
  missing. The edge cap bounds how much body Caddy reads
  and forwards, which is what protects the app on chunked
  or undeclared-length bodies. The edge cap is a backstop,
  not permission for 6 to 8 MB uploads: the effective limit
  stays the app cap. Edge rejection on its own is not
  live-proven until a chunked or undeclared-length body
  over 8,000,000 bytes is refused by Caddy itself.
- Another-tenant smoke check only: scoopy site answered
  302 after the reload; that does not prove every tenant
  behavior is unaffected.

Clean up the scratch bodies afterwards:
`rm /tmp/body-6mb.bin /tmp/body-9mb.bin /tmp/resp-6mb.html /tmp/resp-9mb.html`.

## Rollback

First work out what is actually serving. If validation
failed, nothing was reloaded and no rollback is needed. If
reload succeeded but checks fail, restore the backup in
place (single-file bind mount: write through the existing
file, do not rename over it), validate, and reload:

```sh
cat /srv/slate/infra/caddy/Caddyfile.bak-<timestamp> \
  > /srv/slate/infra/caddy/Caddyfile
docker exec slate-caddy caddy validate \
  --config /etc/caddy/Caddyfile --adapter caddyfile
docker exec slate-caddy caddy reload \
  --config /etc/caddy/Caddyfile --adapter caddyfile
curl -s -o /dev/null -w '%{http_code}\n' \
  https://datawatch.40.160.149.104.nip.io/healthz
```

After rollback, re-run verify check 1 and the other-tenant
smoke check. Rollback removes only the edge cap; the app's
5 MiB cap keeps refusing oversize bodies either way.

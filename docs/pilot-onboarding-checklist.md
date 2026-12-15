# Pilot onboarding checklist

For the first closed-pilot sessions. Nothing here is sent to
anyone automatically; outreach copy and sending wait on the
owner's word. The offer: one recurring client file, first
contract set up together on a 20-minute call, free during beta,
run the next four deliveries through it.

## Before the call

- Run the rehearsal first: `python scripts/pilot_rehearsal.py`
  walks the whole journey on synthetic data (checker, sign-up
  with acceptance, contract, clean and bad deliveries, duplicate,
  share link and revoke, in-app alert, late-delivery alert,
  export) and must print REHEARSAL OK before a real pilot is
  invited. A failed step names where the journey broke; fix that
  before the call, not during it. A failed step means no invite
  until it rehearses clean. Passing proves operator readiness
  on synthetic data only; it is not legal or security approval,
  and it does not rehearse the deployed HTTPS path, webhook
  delivery to their receiver, or the scheduler firing alone.
- Confirm the pilot fits: solo or small firm, 5 or more recurring
  clients, same client file weekly or monthly, cleanup by hand
  today.
- Ask for one synthetic or anonymized recurring file and the
  rules it should follow. Synthetic or anonymized only until
  attorney review: no names, account or routing numbers, tax
  IDs, addresses, payroll figures, or combinations that identify
  a person or client. The pilot data terms page
  (/pilot-data-terms) says this in plain words; send that link
  with the beta terms.
- Send the beta terms draft link (/beta-terms) and say plainly:
  free during beta, name may change with account and data
  carrying over, export and delete any time, no promised
  response time, support through the in-product Support page.
- State the alert promise exactly as the product does: alerts
  are in-app and by webhook; email alerts are not enabled yet.
  Do not promise an email the product cannot send.

## On the 20-minute call

- Create the account together. Sign-up has two acceptance
  boxes, beta terms and pilot data terms with the alert promise;
  the pilot ticks both, and dataset creation stays blocked until
  they do. Show the acceptance receipt on the account page
  (version, date, reference code) so the record is visible, not
  buried. Then set the account source to pilot
  (`python3 events.py set-source --db <db> --username <name>
  --source pilot`) and record the pilot
  (`python3 events.py pilot-upsert --db <db> --label <firm>
  --user-id <id> --stage activated`).
- Say what is recorded to judge the pilot: delivery counts,
  whether a fix-list report was forwarded, support themes,
  hand-fixes still needed, and the stated price response. No
  public use of their name or their clients' names without
  permission.
- Agree what "working" means across the next four deliveries:
  same contract catching real breaks, fix list forwarded at
  least once, hand-fixes shrinking. Agree when to stop and
  what happens to their data then (export, then delete).
- Build the first contract from their real file: start from a
  template or inferred contract, review every rule with them,
  save only what they agree the file should follow.
- Run the current delivery; walk the fix list together. Create a
  share link and show expiry and revoke before they forward
  anything. Say it out loud: anyone with the link sees the
  violation values, so forward deliberately, shortest expiry
  that works.
- Demo export and account deletion so the exit is real, not a
  promise. Never paste secrets or client rows into support.
- If the call is recorded, get consent first. Confirm the
  pilot has the right to use the file they brought.
- Agree the next four delivery dates and how the file will
  arrive (upload, API key, or scheduled URL fetch). Name who
  sends it, who has logins, and the per-client manual burden;
  arrival mode is where pilots quietly die. Agree who checks
  alerts and how often, since email alerts are not enabled: an
  in-app alert nobody opens is no alert. Say what the contract
  proves: conformance to the agreed format rules, not that the
  numbers are true or complete beyond those rules.
- Ask the price question once, plainly: what would this be worth
  monthly if it catches these breaks every delivery? Record the
  stated price or the no; both count as data.

## After the call

- Update the pilot record (stage, stated price, hand-fixes)
  with `pilot-upsert` so the pilot dashboard at /admin/pilots
  counts it; answer support from /admin/support.
- Watch for delivery two and three on the same contract; that
  repeat bar, one forwarded report, and one stated price are the
  success criteria. Signups alone do not count.
- Answer support messages from the admin support view; mark
  handled when done.
- Log every hand-fix you do for them; hand-fixes remaining is a
  tracked pilot field, and each one is a product gap to close.

## Exit, either side

- Pilot can export and delete everything at any time.
- If paid plans start, the pilot hears their price before any
  charge, with time to export and leave instead. Nothing
  converts without explicit agreement.

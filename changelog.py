"""Public changelog entries, newest first.

Plain user language, shipped work only. No user counts, revenue, or
ratings: the product is in beta and entries say what changed, not how
it is doing. Add new entries at the top with an ISO date; a test
keeps the list dated and in descending order.
"""

ENTRIES = [
    {
        "date": "2026-12-17",
        "title": "Tidier under the hood",
        "items": [
            "Internal maintenance: the admin "
            "support fallback reset history "
            "page steps (listing every counter "
            "reset newest first by audit id, "
            "with only the time, the operator "
            "name, and the count each reset "
            "cleared; and clamping paging "
            "links that are not valid, point "
            "past either end, or name two "
            "directions at once to the "
            "nearest real page with a plain "
            "notice) moved into their "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the webhook "
            "circuit breaker failure steps "
            "(refusing a failure that arrives "
            "while the pause is already running "
            "or from an older probe round, "
            "reopening for a full pause when a "
            "half-open probe fails, and counting "
            "recent failures toward the pause "
            "threshold, with older failures "
            "forgotten) moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the measurement "
            "property cleaning steps (accepting "
            "only the product-defined template "
            "and example slugs, and filtering "
            "each recorded event's values down "
            "to the keys its definition allows, "
            "keeping a value only when it "
            "matches the rule for its key) "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the measurement "
            "bucket steps (grouping counts of "
            "rows, violations, scores, deliveries, "
            "columns, amounts, and days into "
            "their fixed label ranges) moved "
            "into their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the admin "
            "support list page loading steps "
            "(pinning the snapshot that holds "
            "the page boundaries steady, "
            "counting the threads in total, "
            "the unhandled ones, and the "
            "newer activity, walking the "
            "pinned ordering by cursor, and "
            "loading each listed thread with "
            "its replies, notes, events, and "
            "versions, plus the operator "
            "drafts, the discarded drafts, "
            "and the source fallback stats) "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the weekly "
            "report decision reading steps "
            "(looking up the decision "
            "recorded for the report week "
            "and adding its line, or the "
            "plain note that no decision "
            "was recorded) moved into their "
            "own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the admin "
            "support list row assembly steps "
            "(annotating the internal notes, "
            "grouping the operator drafts by "
            "conversation, attaching replies, "
            "notes, events, and thread versions "
            "to each listed thread, and working "
            "out the next page position) moved "
            "into their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the support "
            "route registration steps (adding "
            "the user support routes, handing "
            "off to the admin inbox routes, "
            "and resolving the shared support "
            "names on first use) moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the weekly "
            "report funnel, template "
            "leaderboard, and checker failure "
            "steps (counting each funnel "
            "step's actors by source with "
            "their conversion rates, listing "
            "each template's page views, "
            "runs, downloads, and signups, "
            "and tallying checker failures "
            "by kind and source) moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the warning "
            "acknowledgement recording steps "
            "(saving the finished "
            "acknowledgement row with its "
            "measured counts, limits, and "
            "drift bounds in their stored "
            "text forms, and writing the "
            "audit entry that records it) "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the weekly "
            "report window loading steps "
            "(reading the stored events for "
            "the two weeks around the report "
            "week, decoding each row, and "
            "splitting them into the current "
            "and previous weeks by their UTC "
            "day) moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the weekly "
            "report actor stitching steps "
            "(matching anonymous activity to "
            "the account it later signed up "
            "as, where the first stored link "
            "for an anonymous visitor wins, "
            "and naming each event's actor "
            "as its account, its anonymous "
            "id, or its pilot) moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the warning "
            "acknowledgement measuring steps "
            "(counting the warnings on the "
            "latest delivery, working out the "
            "allowed drift from the matched "
            "values, and refusing a request "
            "that an active acknowledgement "
            "already covers) moved into their "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the dataset "
            "creation steps (the shared insert "
            "that saves the dataset, its first "
            "contract version, the audit entry, "
            "and the sample marking; the plain "
            "create entry; and the create-once "
            "entry with its token claim and its "
            "created, replay, mismatch, and "
            "gone outcomes) moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the weekly "
            "report eligibility steps (deciding "
            "which events count toward a step, "
            "where a saved contract counts only "
            "when it is the first one and a "
            "price answer counts only when a "
            "price was stated) moved into their "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the weekly "
            "report snapshot saving steps "
            "(replacing the saved weekly "
            "totals for one week with the "
            "freshly counted ones) moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the dataset "
            "schedule, alert rules, and allowed "
            "warning value form steps (saving "
            "the check interval, the score and "
            "count thresholds, and the extra "
            "accepted value for a warning) "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the contract "
            "versions list steps (reading the "
            "stored contract versions for one "
            "dataset in the account export, "
            "oldest first, with the page cap "
            "and the running total) moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the warning "
            "acknowledgement excess tally "
            "delegate steps (building the "
            "helper that tallies each refused "
            "warning under the guard that "
            "fired, for the guard decision "
            "and the credit steps) moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the warning "
            "acknowledgement matcher finalize "
            "setup steps (building the "
            "per-delivery state the finalize "
            "pass reads, and the finalize "
            "hookup that runs that pass) moved "
            "into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the dataset "
            "tag adding and removing steps "
            "(saving the tags typed on the "
            "dataset page and taking one tag "
            "off again) moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the dataset "
            "creation refusal steps (telling "
            "the submitter when a repeated form "
            "already created a dataset, when "
            "that dataset was deleted since, "
            "or when the form is too old to "
            "reuse, with nothing created or "
            "changed) moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the warning "
            "acknowledgement legacy backfill "
            "steps (recording the largest "
            "deviation each older "
            "acknowledgement matched, per "
            "group, so its limits can be "
            "filled in for the next delivery) "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the warning "
            "acknowledgement ceiling and "
            "deviation guard steps (checking "
            "each admitted candidate against "
            "its ceiling and its deviation "
            "bound, tallying the refusal with "
            "every guard that fired, and "
            "reporting whether the shared cap "
            "is full) moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the free "
            "checker run steps (checking an "
            "uploaded file against a template "
            "or a contract built from the file "
            "itself, and scoring the result) "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the email "
            "token creating, peeking, "
            "consuming, and clearing steps, "
            "with the token lifetime and the "
            "hourly token cap, moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the warning "
            "acknowledgement entry grouping steps "
            "(sorting the acknowledgements into "
            "the plain entries by column and "
            "rule, the per-group entries, and "
            "the acknowledgement info map the "
            "matcher reads) moved into their "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the contract "
            "version writing steps (numbering "
            "the new version, storing it, and "
            "pointing the dataset at it) for "
            "accepted group renames moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the warning "
            "acknowledgement matcher starting "
            "state steps (the finalize hookup, "
            "the excess tallies, both caps, the "
            "acknowledged total, and the "
            "acknowledgement info map attached "
            "to each new matcher) moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the support "
            "note correction link steps "
            "(changing which earlier note a "
            "correction points to, with the "
            "cycle check and the audit entry) "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the "
            "acknowledgement candidate "
            "admission steps (the rule "
            "fingerprint check, the value "
            "check, and the matched count) "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the user "
            "account steps (username "
            "normalization, account creation, "
            "account lookup by name and by id, "
            "password hash update, password "
            "change, and personal workspace "
            "lookup) moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the "
            "warning acknowledgement schema "
            "setup binding moved into its "
            "own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the "
            "create token signing, issuing, "
            "and checking steps (the signed "
            "one-time tokens that guard new "
            "dataset creation) moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the "
            "acknowledgement constants and "
            "pure helper bindings (the scope, "
            "growth, deviation, cadence, "
            "materiality, and history limits, "
            "the sample-contract and "
            "owned-dataset helpers, and the "
            "legacy and review-pause checks) "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the "
            "provisional acknowledgement "
            "adjust steps (replacing the "
            "recorded limits with explicit "
            "values and confirming them in "
            "the same action) moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the "
            "cross-rule attributed columns "
            "helper, warning group "
            "acknowledgeable check, "
            "acknowledgement creation, "
            "acknowledgement list, and "
            "acknowledgement revoke bindings "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the character "
            "class and quantifier reading steps "
            "(the bracketed character sets and "
            "the repetition counts in pattern "
            "safety checks) moved into their "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the "
            "acknowledgement snapshot history "
            "recorder, provisional reader, "
            "legacy backfill, backfill confirm, "
            "backfill adjust, backfill rollback, "
            "expiring provisional backfills "
            "list, expired provisional backfill "
            "confirm, review deadline setter, "
            "review alert marker, review "
            "deadline snooze, review deadline "
            "clear, dataset archive setter, "
            "review queue, near-ceiling list, "
            "upcoming expiries list, and latest "
            "warning groups bindings moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the "
            "acknowledgement status, active "
            "check, active list, and matcher "
            "bindings moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the warning "
            "acknowledgement deviation refill "
            "steps (filling freed warning credit "
            "from the warnings still waiting, "
            "in queue order, after warnings over "
            "the deviation limit are set aside) "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the signing "
            "purge ownership claim steps (the "
            "run record claim that refuses "
            "while another purge run is still "
            "fresh) moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the "
            "acknowledgement aggregate cap, "
            "aggregate deviation cap, refill "
            "slot times, refill queue ordering, "
            "orphan refill slot expiry, and "
            "matched count bindings moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the warning "
            "acknowledgement creation moved "
            "into its own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the "
            "acknowledgement alert, guard "
            "notice, and materiality bindings "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the "
            "acknowledgement ceiling raise, "
            "deviation bound raise, "
            "next-delivery claim and consume, "
            "and renewal bindings moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the "
            "acknowledgement snapshot history "
            "opening steps (the first history "
            "row written for older "
            "acknowledgements whose snapshot "
            "came first) moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the contract "
            "shape limits (the column counts, "
            "name lengths, and severity choices "
            "a contract may use), the lookup "
            "that finds the severity for each "
            "column rule, and the helper that "
            "shortens long values shown in "
            "messages moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the Mailchimp "
            "audience row check steps (the role "
            "address check and the long name "
            "check) moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the latest "
            "warning group steps (grouping the "
            "newest run's warnings for the "
            "acknowledge forms and marking the "
            "ones an active acknowledgement "
            "already covers) moved into their "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the mail "
            "circuit breaker reset steps (the "
            "operator reset that clears a "
            "tripped mail pause and writes "
            "its audit note) moved into their "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the scheduled "
            "check starting steps (starting the "
            "background loop, running the checks "
            "that are due, and the overdue "
            "signing secret alert) moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the Gusto "
            "team member row check steps (the "
            "start date formats and the "
            "duplicate email check) moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the contract "
            "export download steps (building the "
            "shared contract file and its "
            "download name) moved into their "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the per-group "
            "row count steps (checking how many "
            "rows each group carries against "
            "the expected minimum and maximum) "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the JSON "
            "reading steps (taking one object "
            "at a time from a JSON list or a "
            "line-by-line JSON file) moved "
            "into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the job "
            "queue claiming steps (picking the "
            "next due job fairly and picking "
            "one job by its number) moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the alerts "
            "inbox steps (creating an alert, "
            "listing alerts, the unread count, "
            "and marking one as seen) moved "
            "into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the password "
            "reset steps (asking for a reset "
            "link and setting a new password "
            "from it) moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the signing "
            "purge record reading steps (the "
            "last run time and count, the "
            "in-progress run counters, and the "
            "last interrupted run) moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the support "
            "draft restore steps (picking an "
            "older draft version and making it "
            "the newest) moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the group "
            "rename accept steps (accepting, "
            "accepting both names for a time, "
            "or dismissing a suggested rename) "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the support "
            "table setup steps (the message, "
            "reply, note, event, and draft "
            "tables) moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the last "
            "file storage steps (keeping the "
            "most recent uploaded file on a "
            "dataset and reading it back) "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the previous "
            "secret override steps (the override "
            "status wording and the long-running "
            "escalation line) moved into their "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the new "
            "dataset starting point steps (the "
            "template, example, inferred, or "
            "blank choice and its field "
            "cleanup) moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the provisional "
            "acknowledgement alert steps (the "
            "auto-confirm alerts after the review "
            "window and the reminders before it "
            "closes) moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the support "
            "draft carry rescue steps (parking "
            "unsaved form text before a restore "
            "or undo, the distinct-paste extra "
            "fields, and the source fallback "
            "count) moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the account "
            "export download steps (choosing "
            "the date range and the pages of "
            "the account data download) moved "
            "into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the previous "
            "secret verification window steps "
            "(the rotation date parsing, the "
            "age count, the override check, and "
            "the live cutoff) moved into their "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the expired "
            "support draft cleanup steps (the "
            "daily removal of old draft "
            "versions past their keep window) "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the contract "
            "form parsing steps (turning the "
            "builder form into a contract, "
            "including the min and max limit "
            "parsing) moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the contract "
            "run delivery counting steps (the "
            "delivery day count, the first and "
            "last delivery days, and the third "
            "delivery mark) moved into their "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the ingest "
            "request reading steps (reading the "
            "uploaded file, checking its size "
            "and format, and matching repeat "
            "deliveries) moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the webhook "
            "signing overlap purge lines (the "
            "last purge run, a run in progress, "
            "and the purge warnings) and the "
            "age wording moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the pattern "
            "safety first-set analysis steps "
            "(the character sets a pattern "
            "branch can start with, used to "
            "spot ambiguous repeats) moved "
            "into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the webhook "
            "queue worker steps (taking queued "
            "alerts off the delivery queue and "
            "sending them, with failures kept "
            "from stopping the rest) moved "
            "into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the previous "
            "secret overdue alert message "
            "steps (the wording, the deadline "
            "dates, and the delivery payload) "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the group "
            "rename suggestion lookup steps "
            "(the ownership and freshness "
            "checks and the match against the "
            "latest run) moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the "
            "acknowledgement refill slot "
            "table setup steps (the persisted "
            "queue table and its seed from "
            "refill stamps) moved into their "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the builder "
            "page renderer steps (the template "
            "and example draft summaries and "
            "the error field links) moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the group "
            "rename transition completion "
            "steps (dropping the old name "
            "when a rename span ends) moved "
            "into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the legacy "
            "acknowledgement backfill recording "
            "steps (the guard update, the "
            "snapshot history entries, and the "
            "audit entry) moved into their "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the "
            "acknowledgement credit steps "
            "(counting an accepted warning "
            "against the delivery cap and "
            "remembering it for the fair "
            "sharing pass) moved into their "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the "
            "accounting template row check "
            "steps (the Xero journal head, "
            "balance, and tracking pair "
            "checks, and the QuickBooks name "
            "checks) moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the "
            "recurring schedule field steps "
            "(the delivery deadline, the UTC "
            "offset, the expected interval, "
            "and the row count change fields) "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the "
            "acknowledgement credit "
            "reallocation steps (moving "
            "accepted warning credit between "
            "acknowledgements when the "
            "aggregate cap is settled) moved "
            "into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the admin "
            "support list draft grouping steps "
            "(the current and older parked "
            "drafts, the discarded draft "
            "groups, the one-time restore "
            "focus pop, and the drafts whose "
            "conversation is off the shown "
            "page) moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the previous "
            "secret sighting grace steps (the "
            "first-observed date and the grace "
            "clock shown when no rotation date "
            "is recorded) moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the weekly "
            "report headline steps (the week "
            "over week counts led by repeat "
            "deliveries and stated prices) "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the alert "
            "email claim steps (the one send "
            "attempt per alert and the verified "
            "address lookup) moved into their "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the "
            "acknowledgement aggregate "
            "deviation cap steps (the largest "
            "accepted deviations resurfacing "
            "first, and the refill of freed "
            "credit) moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the QR "
            "code function pattern and data "
            "placement steps moved into their "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the mail "
            "reserve steps (keeping the daily "
            "send limits saved across restarts) "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the webhook "
            "circuit breaker outcome recording "
            "steps (failure counting, the pause "
            "after repeated failures, and the "
            "recovery check) moved into their "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the beta "
            "acceptance table setup steps "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the support "
            "inbox carry-clear salt step moved "
            "into its own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the webhook "
            "hourly backfill steps (admissions "
            "granted during a database outage, "
            "written into the saved hourly "
            "counts on recovery) moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the CSV "
            "and delimited text record "
            "parsing steps moved into their "
            "own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the support "
            "final reply and event recording "
            "steps moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the support "
            "thread version stamp and the "
            "stale-thread warning steps moved "
            "into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the "
            "acknowledgement excess tally "
            "steps (the per-guard tallies "
            "kept when a warning passes its "
            "acknowledgement limits) moved "
            "into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the runs "
            "list of the account export (one "
            "dataset's past checks, with their "
            "totals) moved into its own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the per-kind "
            "rule building steps of the contract "
            "builder form parser moved into their "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the builder "
            "dry run steps (previewing an "
            "edited contract against the "
            "latest delivery) moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the QR "
            "code mask patterns and format "
            "information steps moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the alert "
            "evaluation steps (freshness, run "
            "alerts, and acknowledgement "
            "alerts) moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the error "
            "pages (the shared error renderer "
            "and the bad request, not found, "
            "too large, and server error "
            "handlers) moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the dataset "
            "acknowledgement aggregate cap steps "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the "
            "acknowledgement growth guard steps "
            "(warning ceilings and the shared "
            "total cap) moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the per-kind "
            "cross-field rule checks moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the expected "
            "group list checks moved into their "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the support "
            "inbox paging tokens (list cursor "
            "and snapshot) moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the webhook "
            "signing overlap count step moved "
            "into its own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the account "
            "export result assembly moved into "
            "its own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the mail "
            "send counters moved into their "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the "
            "acknowledgement matched count "
            "recording step moved into its own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the group "
            "rename apply step moved into its "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the dataset "
            "contract edit step moved into its "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the support "
            "page access guards (sign-in and "
            "admin checks) moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the sum "
            "total check step moved into its "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the JSON "
            "file kind detection step moved "
            "into its own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the run "
            "summary totals step moved into its "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the webhook "
            "signing transition steps (ending an "
            "overlap early and revoking a secret) "
            "moved into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the public "
            "file check step moved into its own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the support "
            "draft restore focus step moved into "
            "its own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the pilot "
            "stage section of the weekly "
            "measurement report moved into its "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the agent "
            "connector read steps (file check, "
            "dataset list, run lookup) moved "
            "into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the webhook "
            "test send step moved into its own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the warning "
            "acknowledgement matching step moved "
            "into its own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the pilot "
            "section of the weekly measurement "
            "report moved into its own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the group rename "
            "transition span checks moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the provisional "
            "limit review lookup and confirmation "
            "step moved into its own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the dataset "
            "settings storage steps moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the job queue "
            "status reporting and old job cleanup "
            "steps moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the support "
            "draft discard and undo steps moved "
            "into their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the measurement "
            "table setup moved into its own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the dataset "
            "page display step moved into its "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the webhook "
            "circuit breaker backup tracking "
            "moved into its own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the admin "
            "password confirmation refusal and "
            "lockout pages moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the freshness "
            "alert check moved into its own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the file "
            "reading and table shaping steps "
            "for uploaded files moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the guarded "
            "file download step moved into its "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the template "
            "suggestion step for uploaded files "
            "moved into its own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the manual "
            "source fetch step moved into its "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the shared "
            "file download steps moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the dataset "
            "and run page panel data moved into "
            "its own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the email "
            "sending step moved into its own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the dataset "
            "delete and retention settings moved "
            "into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the beta "
            "terms acceptance recording and "
            "status checks moved into their "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the public "
            "example gallery pages moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the step-up "
            "password check reservation steps "
            "moved into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the signup "
            "and account creation steps moved "
            "into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the 30-day "
            "warning acknowledgement renewal "
            "moved into its own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the row-by-row "
            "cross-field rule judging moved into "
            "its own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the webhook "
            "delivery admission checks moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the contract "
            "comparison behind the no-change "
            "save check moved into its own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the printed "
            "report QR code drawing moved into "
            "its own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the account "
            "export acknowledgement lists moved "
            "into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the stored "
            "run summary rebuild moved into "
            "its own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the email "
            "alert sending moved into its own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the new "
            "dataset page opening steps moved "
            "into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the cross-rule "
            "and expected-list checking for the "
            "free checker moved into its own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the support "
            "draft version bookkeeping moved "
            "into its own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the public "
            "share page access helpers moved "
            "into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the create "
            "token claim storage moved into "
            "its own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the outgoing "
            "mail queue and its delivery workers "
            "moved into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the flat "
            "value conversion for JSON and "
            "NDJSON deliveries moved into "
            "its own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the run "
            "saving code moved into its own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the previous "
            "secret alert snooze handling moved "
            "into its own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the weekly "
            "digest delivery summary moved into "
            "its own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the webhook "
            "signing secret setup, rotation, and "
            "revocation moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the per-address "
            "request cap at the edge moved into "
            "its own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the archived "
            "week view of the weekly measurement "
            "report moved into its own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the checks for "
            "overall and per-group row-count "
            "limits moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the core "
            "database table setup moved into "
            "its own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the previous "
            "secret section of the operator note "
            "moved into its own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the pattern "
            "safety checker's escape handling "
            "moved into its own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the dataset "
            "run and re-check views moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the warning "
            "acknowledgement deviation bound "
            "computation moved into its own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the contract "
            "import parsing moved into its own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the cross-field "
            "rule form field readers and rule "
            "options moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the support "
            "draft secret redaction moved into "
            "its own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the warning "
            "acknowledgement review deadline "
            "handling moved into its own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the support "
            "draft preview and restore label text "
            "moved into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the step-up "
            "re-auth table setup moved into its "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the group "
            "unique check of the aggregate rules "
            "moved into its own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the mail "
            "section of the operator note moved "
            "into its own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the builder "
            "prefill row builder moved into its "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the per-dataset "
            "section of the account export moved "
            "into its own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the QuickBooks "
            "Online journal template definition "
            "moved into its own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the Shopify "
            "product template definition moved "
            "into its own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the "
            "measurement request context "
            "preparation moved into its own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the "
            "measurement page view and run "
            "recording handler moved into its "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the NetSuite "
            "journal template definition moved "
            "into its own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: two "
            "date-sensitive draft tests now seed "
            "their dates relative to today so "
            "they keep passing as the calendar "
            "moves, with behavior unchanged.",
            "Internal maintenance: the Klaviyo "
            "list template definition moved into "
            "its own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the admin "
            "support thread list page moved into "
            "its own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the WooCommerce "
            "product template definition moved "
            "into its own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the checker "
            "result measurement watcher moved "
            "into its own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the Square and "
            "Gusto template definitions and the "
            "shared template helpers moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: previous secret "
            "startup checks moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the warning "
            "acknowledgement fair cap reassignment "
            "moved into its own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the "
            "measurement download beacon and "
            "the admin measurement report page "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the Shopify, "
            "HubSpot, QuickBooks Online journal, "
            "and WooCommerce template definitions "
            "moved into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the account "
            "export truncation summary moved into "
            "its own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the Salesforce "
            "contacts and leads and Mailchimp "
            "audience template definitions moved "
            "into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the signing "
            "overlap section of the operator note "
            "moved into its own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the Xero "
            "manual journal and QuickBooks "
            "Online template definitions moved "
            "into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: limit coercion "
            "and single column value checks (type, "
            "range, and pattern) "
            "moved into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the NetSuite, "
            "Klaviyo, Square, and Gusto template "
            "definitions moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the webhook "
            "backfill section of the operator note "
            "moved into its own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the first-party "
            "measurement hooks moved into their own "
            "focused module, with behavior unchanged.",
            "Internal maintenance: the audit log, "
            "support, and beta acceptance sections "
            "of the account export moved into their "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the warning "
            "acknowledgement finalize pass moved "
            "into its own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: violation "
            "counting and run metadata moved "
            "into their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the backup "
            "status section of the operator note "
            "moved into its own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: pattern error "
            "types and character sets for the "
            "pattern safety checker moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: file text "
            "decoding and delimiter detection moved "
            "into their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: cross-field rule "
            "form parsing moved into its own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: scheduled "
            "due-check running moved into its own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: group rename "
            "transition alerts moved into their own "
            "focused module, with behavior unchanged.",
            "Internal maintenance: the previous "
            "secret startup guard and key settings "
            "check moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: pending contract "
            "holding for the free checker moved into "
            "its own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: warning "
            "acknowledgement action routes (revoke, "
            "growth ceiling, renew, deviation bound, "
            "and materiality) moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the webhook "
            "delivery log and daily counters moved "
            "into their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the step-up "
            "password check in-flight counts and "
            "cap checks moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: warning allowed "
            "value suggestions and one-click adds "
            "moved into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the login rate "
            "limiter moved into its own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: next-delivery "
            "warning claiming moved into its own "
            "focused module, with behavior unchanged.",
            "Internal maintenance: the pinned secure "
            "connection machinery moved into its own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: sample dataset "
            "creation moved into its own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: mail daily cap "
            "settings and usage counts moved into "
            "their own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the admin support "
            "fallback counter reset and history moved "
            "into their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: mail probe "
            "idempotency keys moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the free checker "
            "admission gate and rate limit moved into "
            "their own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: legacy warning "
            "acknowledgement backfill moved into its "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: template and "
            "example contract building moved into its "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: cross-field rule "
            "evaluation moved into its own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the admin ops "
            "password retry form moved into its own "
            "focused module, with behavior unchanged.",
            "Internal maintenance: group rename "
            "dismissals moved into their own "
            "focused module, with behavior unchanged.",
            "Internal maintenance: queued webhook "
            "job running moved into its own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: pattern guard "
            "flag checks moved into their own "
            "focused module, with behavior unchanged.",
            "Internal maintenance: acknowledgement "
            "refill queue and matched counts moved "
            "into their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: username "
            "cleanup during startup moved into its "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: sales, payroll, "
            "and inventory example contracts moved "
            "into their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: job outcome "
            "recording moved into its own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: ingest delivery "
            "admission and response building moved "
            "into their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: decimal comma "
            "number checks moved into their own "
            "focused module, with behavior unchanged.",
            "Internal maintenance: acknowledgement "
            "deviation bound checks moved into their "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: owner timezone "
            "helpers moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: group failure "
            "reporting and expected-group checks moved "
            "into their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: webhook signing "
            "password confirmation moved into its own "
            "focused module, with behavior unchanged.",
            "Internal maintenance: dataset archive "
            "checks moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: webhook hourly "
            "guard storage and backfill reads moved into "
            "their own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: weekly report "
            "window helpers moved into their own "
            "focused module, with behavior unchanged.",
            "Internal maintenance: legacy "
            "acknowledgement review-deadline checks moved "
            "into their own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: agent "
            "connection message handling moved into "
            "its own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: webhook circuit "
            "breaker outcome checks moved into their "
            "own focused module, with behavior unchanged.",
            "Internal maintenance: mail delivery "
            "outcome checks moved into their own "
            "focused module, with behavior unchanged.",
            "Internal maintenance: contract import "
            "and export pages moved into their own "
            "focused module, with behavior unchanged.",
            "Internal maintenance: create-token "
            "payload fingerprints moved into their own "
            "focused module, with behavior unchanged.",
            "Internal maintenance: previous-secret "
            "rotation-date corrections moved into their "
            "own focused module, with behavior unchanged.",
            "Internal maintenance: JSON "
            "key-count safety checks moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: expected-list "
            "builder form checks moved into their "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: QR code "
            "encoding for printed reports moved "
            "into its own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: mail "
            "configuration and address checks moved "
            "into their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the new-dataset "
            "builder page moved into its own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: pilot record "
            "updates moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: signing secret "
            "reads moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: trusted-proxy "
            "and client address checks moved into "
            "their own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: signing overlap "
            "status reads moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: provisional "
            "acknowledgement expiry checks moved into "
            "their own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: beta terms "
            "pages and archive moved into their own "
            "focused module, with behavior unchanged.",
            "Internal maintenance: the account "
            "page and API key views moved into their "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: account email "
            "and password reset pages moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: cross-rule "
            "validation helpers moved into their own "
            "focused module, with behavior unchanged.",
            "Internal maintenance: acknowledgement "
            "storage setup moved into its own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: acknowledgement "
            "request checks moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the admin "
            "password confirmation gate moved into "
            "its own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the agent "
            "tool catalog moved into its own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the dataset "
            "clone page moved into its own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: dataset clone "
            "and deletion moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: save-as-contract "
            "checker routes moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: webhook "
            "delivery core moved into its own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: acknowledgement "
            "alert dispatch moved into its own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: create-token "
            "key handling moved into its own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: outbound "
            "address checks moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the support "
            "schema moved into its own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: dataset "
            "read queries moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: shared grouped-"
            "check helpers moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: changelog "
            "items that had merged together "
            "are separate again, and a check "
            "now catches that merging before "
            "it can come back.",
            "Internal maintenance: admin ops note "
            "sections moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: cross-rule "
            "builder row helpers moved into their "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: account export "
            "sections moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the admin pilot "
            "dashboard code moved into its own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the trust "
            "migration moved into its own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: warning "
            "acknowledgement matcher sections "
            "moved into their own focused module, "
            "with behavior unchanged.",
            "Easier to read: pale table headings in shared "
            "reports are fixed, and our main pages are now "
            "checked for cut-off or hard-to-read text.",
            "Internal maintenance: the keyboard check "
            "for run reports now allows for the sideways-"
            "scrolling tables a keyboard user tabs to "
            "on a phone, with behavior unchanged.",
            "Internal maintenance: support "
            "draft parking storage moved into "
            "its own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: admin "
            "support internal note actions "
            "moved into their own focused "
            "module, with behavior "
            "unchanged.",
            "Internal maintenance: acknowledgement "
            "cadence windows moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: warning "
            "acknowledgement creation sections "
            "moved into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: webhook "
            "circuit breaker probe admission "
            "moved into its own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the previous-"
            "secret overdue alert moved into its "
            "own focused module, and the hourly "
            "scheduler check now reaches it "
            "instead of failing before it runs.",
            "Internal maintenance: XLSX "
            "workbook parsing moved into its own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the pattern "
            "safety parser moved into its own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the dashboard "
            "home pages and sample dataset "
            "actions moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: mail circuit "
            "probe admission moved into its own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: warning "
            "attribution helpers moved into their "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: warning "
            "acknowledgement queues moved into "
            "their own focused module, and the "
            "review queue no longer fails when a "
            "legacy acknowledgement has a review "
            "deadline.",
            "Internal maintenance: group rename "
            "accept and dismiss actions moved "
            "into their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the public "
            "info pages and canonical-origin "
            "helpers moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: security "
            "audit events and audit log reads "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: backfill "
            "review and archive actions moved "
            "into their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: account "
            "email and verification tokens moved "
            "into their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the previous-"
            "secret sighting and age checks moved "
            "into their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: shared support "
            "thread helpers moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the mail "
            "guard state and circuit connection "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the signing "
            "overlap cleanup record moved into "
            "its own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: webhook "
            "signing secret changes moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the dataset "
            "inference page moved into its own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: contract "
            "sanitizing for the free checker "
            "moved into its own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: webhook "
            "payloads and signature headers moved "
            "into their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: measurement "
            "event recording and contract hooks "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the scheduled "
            "housekeeping cleanups moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the step-up "
            "password check limits moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: confirming, "
            "adjusting, or rolling back provisional "
            "acknowledgement limits moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: expected "
            "group lists and rename suggestions "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: reading run "
            "history moved into its own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the recurring "
            "delivery tables and source header "
            "setup moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: measurement "
            "export, anonymizing, and retention "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the support "
            "thread pages moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the digest, "
            "alerts, and run pages moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: listing and "
            "revoking warning acknowledgements "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: dataset tags "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: mail send "
            "limits and counters moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: group rename "
            "suggestions moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the step-up "
            "password check audit notes moved "
            "into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: acknowledgement "
            "lifecycle alerts moved into their own "
            "focused module, with behavior unchanged.",
            "Internal maintenance: which "
            "warning acknowledgements are in "
            "force moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: contract "
            "inference and stricter-check "
            "suggestions moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the account "
            "export limits and page details "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the webhook "
            "circuit breaker moved into its own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: grouped "
            "cross-rule evaluation moved "
            "into its own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: the admin "
            "support thread list and reply "
            "moved into their own focused "
            "module, with behavior "
            "unchanged.",
            "Internal maintenance: support "
            "draft display and listing "
            "helpers moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: plain word "
            "cross-rule descriptions moved "
            "into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: recurring "
            "settings and manual fetch moved "
            "into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: cross-rule "
            "builder form helpers moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: account "
            "and legal pages moved into their "
            "own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: group "
            "rename pairing moved into its "
            "own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: JSON "
            "delivery parsing and the shared "
            "parser limits moved into their "
            "own focused modules, with "
            "behavior unchanged.",
            "Internal maintenance: the admin "
            "ops note page moved into its own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: group "
            "rename transition lifecycle "
            "moved into its own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: webhook "
            "signing overlap cleanup moved "
            "into its own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: account "
            "and dataset deletion moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: guard "
            "disclosure and truncation wording "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: session "
            "checks and account email senders "
            "moved into their own focused "
            "module, with behavior "
            "unchanged.",
            "Internal maintenance: webhook "
            "hourly caps and backfill "
            "bookkeeping moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: support "
            "inbox draft actions moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the weekly "
            "measurement report moved into its "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: free "
            "checker file parsing moved into "
            "its own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: webhook "
            "signing secret encryption moved "
            "into its own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: warning "
            "acknowledgement review deadlines, "
            "dataset archive, and review queues "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: row "
            "validation and run comparison "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the fair "
            "webhook queue moved into its own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: measurement "
            "event definitions moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the account "
            "page, API keys, and ingest API "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: operator "
            "actions moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the mail "
            "circuit breaker moved into its "
            "own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: contract "
            "validation moved into its own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: public "
            "checker pages moved into their "
            "own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: public share "
            "links moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: vendor "
            "template definitions moved "
            "into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: previous-secret "
            "sighting and alert records moved "
            "into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: run "
            "execution and fetched-file "
            "handling moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: dataset "
            "detail and action pages moved "
            "into their own focused module, "
            "with behavior unchanged.",
        ],
    },
    {
        "date": "2026-12-16",
        "title": "One clock for the whole system",
        "items": [
            "Internal maintenance: cross-rule "
            "validation and descriptions moved "
            "into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: schedules, "
            "alert rules, and alerts moved "
            "into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: create-token "
            "machinery moved into its own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: webhook "
            "delivery moved into its own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: dataset and "
            "run storage moved into its own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: support "
            "inbox helpers moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: aggregate "
            "rule evaluation moved into its "
            "own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: cross-field "
            "rule constants and core helpers "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: warning "
            "acknowledgement alerts, guard "
            "notice, and materiality moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: warning "
            "acknowledgement ceiling, deviation, "
            "and claim rules moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: run "
            "summaries and retention pruning "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: database "
            "initialization and migrations moved "
            "into their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: warning "
            "acknowledgement creation moved "
            "into its own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: warning "
            "acknowledgement lifecycle and "
            "backfill rules moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: user, "
            "dataset settings, and ingest "
            "replay storage moved into their "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: api key "
            "and share link storage moved "
            "into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: warning "
            "acknowledgement matching moved "
            "into its own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: webhook "
            "delivery log, email, timezone, "
            "and dataset tag storage moved "
            "into their own focused module, "
            "with behavior unchanged.",
            "Internal maintenance: warning "
            "acknowledgement allocation and "
            "refill rules moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: warning "
            "acknowledgement limits and helper "
            "rules moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: contract "
            "version, clone, and dataset "
            "deletion storage moved into its "
            "own focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the admin "
            "support inbox moved into its own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: dataset, "
            "run, schedule, and alert storage "
            "moved into its own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: the dashboard, "
            "contract import, digest, alerts, and "
            "run pages moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: account "
            "export and deletion moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: secret "
            "rotation and form-token helpers "
            "moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance: sign-in, "
            "registration, and sign-out pages moved "
            "into their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: shared "
            "form and measurement helpers moved "
            "into their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: dataset "
            "builder form helpers moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: the "
            "scheduled checking loop moved into "
            "its own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: dataset "
            "builder and detail pages moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: dataset "
            "acknowledgement pages moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: shared "
            "validation helpers moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: alert "
            "evaluation moved into its own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: cross-field "
            "and aggregate rules moved into "
            "their own focused module, with "
            "behavior unchanged.",
            "Internal maintenance: webhook "
            "delivery guards moved into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: the file "
            "parsers moved into their own focused "
            "module, with behavior unchanged.",
            "Internal maintenance only. No "
            "change to your file checks, and "
            "no action needed.",
            "Internal maintenance only. No "
            "change to your file checks, and "
            "no action needed.",
            "Reliability: webhook signing secrets "
            "and the audit writer moved out of the "
            "largest module into their own focused "
            "modules, with behavior unchanged.",
            "Reliability: every part of the app "
            "now reads the current time and "
            "formats stored timestamps through "
            "one shared helper, so times stay "
            "consistent, with stored times "
            "keeping the same format as before.",
            "Internal maintenance: reorganized "
            "some admin pages. No change to your "
            "file checks, and no action needed.",
            "Reliability: warning "
            "acknowledgements moved out of the "
            "largest module into their own "
            "focused module, with behavior "
            "unchanged.",
            "Reliability: the admin step-up "
            "password checks moved out of the "
            "largest module into their own "
            "focused module, with behavior "
            "unchanged.",
            "Internal maintenance: reorganized "
            "the support pages. No change to your "
            "file checks, and no action needed.",
            "Internal maintenance: cleaned up "
            "duplicated database and clock "
            "helpers. No change to your file "
            "checks, and no action needed.",
            "Reliability: expected group lists "
            "and rename review moved out of the "
            "largest module into their own "
            "focused module, with behavior "
            "unchanged.",
        ],
    },
    {
        "date": "2026-12-15",
        "title": "Breaker decay and persisted hourly caps",
        "items": [
            "Reliability: database fallback paths now catch "
            "only database errors, so real bugs surface "
            "instead of being silently swallowed.",
            "Reliability: the pilot rehearsal "
            "late-delivery step now proves the "
            "freshness alert at every time of day, "
            "not only after the morning deadline.",
            "Reliability: every part of the app "
            "now opens the database through one "
            "shared connection setup, so support "
            "and alert writes wait out brief locks "
            "and respect data links like the rest "
            "of the system instead of failing "
            "instantly under load.",
            "Safety: a prompt-injection red-team "
            "gate now proves hostile text in client "
            "files, contract imports, dataset names, "
            "and support messages is treated as data "
            "only: escaped on every page, neutralized "
            "in exports, never fetched, and refused "
            "cross-account access is now recorded in "
            "the audit log without the payload.",
            "Polish: loading now hands off to a "
            "skeleton placeholder, submit buttons "
            "show progress in place, dataset "
            "actions open in a menu from their "
            "button, deleting asks for a press "
            "and hold (with a tick-box alternative "
            "that always works), and dataset "
            "section links share a gliding pill. "
            "Reduced-motion settings make every "
            "change instant.",
            "Agents: a zero-key MCP server lets your "
            "own agent check files, list datasets, "
            "read runs, create share links, and "
            "ingest deliveries with only your "
            "DataWatch API key. No AI provider key "
            "is needed.",
            "Reliability: webhook deliveries and "
            "scheduled fetches now persist in a "
            "durable in-house job queue, so queued "
            "work survives restarts, retries with "
            "backoff, and dead-letter jobs show on "
            "the ops page.",
            "Pilot: a rehearsal script now walks the "
            "whole first-pilot journey on synthetic "
            "data (checker, sign-up acceptance, "
            "contract, deliveries, share link, "
            "alerts, export) and reports each step, "
            "so the path is proven before a real "
            "pilot is invited.",
            "Reliability: the nightly backup job "
            "now records each run and its result, "
            "the ops page warns when the last run "
            "failed, and a failure alert webhook "
            "hook is ready to wire once a backup "
            "destination is approved.",
            "Safety: the 8 MB edge body cap is now "
            "applied on the live server and verified, "
            "behind the app cap that refuses oversize "
            "uploads before processing.",
            "Pilot: existing accounts now get "
            "escalating reminders two weeks, one "
            "week, and one day before the "
            "2027-01-15 beta terms acceptance "
            "deadline, dismissible for the current "
            "sign-in session only.",
            "Safety: oversize uploads are now "
            "proven refused before application "
            "processing on the "
            "checker, dataset upload, and ingest "
            "paths, and the ops page states plainly "
            "that the 8 MB edge body cap is an "
            "operator step until applied and "
            "verified on the live server.",
            "Pilot: past beta terms versions are now "
            "kept as archived pages with their version, "
            "date, and wording fingerprint, and your "
            "acceptance receipt links to the exact "
            "archived version you accepted.",
            "Pilot: your account page now shows a "
            "beta terms acceptance receipt (version, "
            "date, and terms fingerprint), the receipt "
            "is included in your account export, and "
            "if the terms change you are told plainly "
            "that they changed since you accepted "
            "before being asked to accept again.",
            "Safety: backups can now be copied off this "
            "host encrypted, with a checksum manifest "
            "and a restore drill that proves the "
            "off-host copy decrypts and restores; the "
            "ops page warns when no off-host copy is "
            "recorded or the last one is stale.",
            "Accessibility: the beta acceptance gate "
            "is now walked keyboard-only in the "
            "rendered proof, including the partial-"
            "acceptance error state, and the pilot "
            "data terms page joins the audited pages.",
            "Pilot: new accounts now accept the beta "
            "terms and pilot data terms before creating "
            "their first dataset, with the acceptance "
            "recorded. Pilot files should be synthetic or "
            "anonymized until attorney review is done, and "
            "alerts arrive in the app and by webhook: "
            "email alerts are not enabled yet.",
            "Accessibility: the restored-draft "
            "announcement now waits until keyboard focus "
            "has settled in the restored box, so screen "
            "readers hear the focus move and the restored "
            "version as two clear steps.",
            "Visibility: if the daily signing-overlap "
            "purge is interrupted partway, the ops page "
            "now shows when it started and how much it "
            "removed before stopping, and the purge "
            "retries within the hour instead of waiting "
            "for the next day.",
            "Visibility: the ops page now shows when "
            "the daily signing-overlap purge last ran "
            "and how many expired secrets it removed, "
            "how long the oldest expired secret has "
            "been waiting, and a warning when expired "
            "secrets wait over 36 hours without a "
            "purge, so a stuck scheduler is visible.",
            "Accessibility: the restored-draft status "
            "is now announced through a live region "
            "filled after the page loads, so screen "
            "readers reliably hear which version was "
            "restored.",
            "Accessibility: restoring a parked support "
            "draft now returns keyboard focus to the "
            "restored box, with a status naming the "
            "version restored, instead of leaving focus "
            "at the top of the page.",
            "Safety: an expired webhook signing "
            "overlap secret is now removed by a "
            "daily purge instead of waiting for the "
            "dataset's next delivery, and the ops "
            "page counts active overlaps beside any "
            "expired ones awaiting that purge.",
            "Accessibility: restore buttons for parked "
            "support drafts are now named with the "
            "version number, the parked time to the "
            "second, and a short preview of the text, "
            "so versions parked in the same minute can "
            "be told apart by name alone.",
            "Safety: webhook deliveries can now be "
            "signed. Generate a per-dataset signing "
            "secret and each delivery carries a "
            "timestamp and HMAC signature your "
            "receiver can verify. Rotating asks for "
            "your password and can keep the old "
            "secret signing beside the new one for "
            "an overlap window you choose, so your "
            "receiver can switch without a gap; "
            "revoking also asks for your password "
            "and takes effect at once.",
            "Visibility: the ops page now shows the "
            "lifetime total of hourly-cap backfills "
            "beside the last ten events, so pruning "
            "the list never loses the count.",
            "Visibility: recovery test deliveries now "
            "carry a header marking them as the test "
            "that proves an endpoint after a pause, "
            "without changing the alert body, and the "
            "ops page lists the last ten hourly-cap "
            "backfills after a database outage.",
            "Visibility: the recovery test delivery "
            "sent first after a webhook pause is now "
            "labeled in the delivery log and counted "
            "separately, and email sending proves the "
            "provider with one test send after a pause "
            "instead of resuming all mail at once.",
            "Safety: when a webhook pause after "
            "repeated delivery failures ends, one "
            "test delivery proves the endpoint first; "
            "other alerts wait, and a failed test "
            "pauses sending again instead of letting "
            "every alert retry a dead endpoint.",
            "Safety: a delivery or provider failure "
            "older than one hour no longer counts "
            "toward the pause that stops repeated "
            "failures, so five failures spread over "
            "days cannot pause a healthy endpoint. "
            "An operator can reset the mail pause "
            "from the ops page once the provider "
            "problem is fixed, and the hourly "
            "webhook caps now survive a restart.",
        ],
    },
    {
        "date": "2026-12-14",
        "title": "Expired sessions, stale forms, and lockouts",
        "items": [
            "Visibility: dropped webhook alert counts "
            "on the dataset page are now exact daily "
            "totals kept for 90 days, with alerts that "
            "were sent but failed counted beside them, "
            "and a pause resume time also shows in "
            "your timezone when you set one.",
            "Visibility: dropped webhook alerts are "
            "now counted by reason on the dataset page, "
            "and a pause after repeated delivery "
            "failures names the time sending resumes.",
            "Safety: one noisy dataset can no longer "
            "fill the shared alert webhook queue or hold "
            "both delivery workers while another "
            "dataset waits, and the pauses that stop "
            "repeated provider failures now survive a "
            "restart. The daily email cap is kept in "
            "the app database by default.",
            "Safety: outbound work now stops at hard "
            "caps instead of running up volume. Email "
            "stops at a daily cap, alert webhooks cap "
            "per dataset and across the app, manual "
            "fetches cap per account, and repeated "
            "provider failures pause sending for "
            "fifteen minutes. The score trend chart "
            "now links to its data table.",
            "Operator safety: password checks still "
            "running or hung now cap separately from "
            "failed checks, so a hung check makes the "
            "next one wait half a minute instead of "
            "locking anyone out, checks interrupted by "
            "a restart settle free, and the ops page "
            "shows how many checks are in flight.",
            "Operator safety: repeatedly reserving an "
            "admin password check and letting it expire "
            "now counts toward the lockout after a few "
            "free expiries, a slow check keeps its slot "
            "while it runs, and expired limit records "
            "are cleaned up hourly.",
            "Operator safety: expired admin password "
            "check limit records are now cleaned up on "
            "schedule, an interrupted check stops "
            "counting within a minute, and a successful "
            "check no longer erases the shared spray "
            "history for the window.",
            "Operator safety: failed admin password "
            "checks on the ops page now also cap per "
            "network address and across all admin "
            "accounts, so spraying many accounts locks "
            "the check without affecting signing in, "
            "and failure records go with a deleted "
            "account.",
            "Operator safety: failed admin password "
            "checks on the ops page are now counted in "
            "the database, so restarting the app cannot "
            "reset the limit, a failed check hands the "
            "form back with its entries kept, and an "
            "override expiring during an alert snooze "
            "lets the daily alert resume.",
            "Operator safety: startup now judges a "
            "recorded rotation-date correction instead "
            "of refusing on the old environment date, "
            "snoozing or correcting from the admin ops "
            "page asks for the admin password again, "
            "and a snooze cannot cover the final two "
            "days before the fourteen-day cutoff.",
            "Operator safety: the daily previous-secret "
            "overdue alert can be snoozed from the admin "
            "ops page, an erroneously old rotation date "
            "can be corrected there within the first-"
            "sighting bound, and alternating previous "
            "secrets share one combined daily alert.",
            "Operator safety: a previous secret left "
            "configured past its rotation window can now "
            "send one plain alert a day to an operator "
            "webhook, old first-sighting records are "
            "purged after ninety days, and an override "
            "with no expiry escalates on the admin ops "
            "page after thirty days.",
            "Operator safety: a previous secret left "
            "configured past fourteen days now stops "
            "verifying form tokens in the running app, "
            "not only at restart. If the rotation date "
            "was never recorded, the first sighting "
            "starts the same clock, and an override can "
            "carry an expiry date after which the limit "
            "applies again.",
            "Operator safety: a previous secret left "
            "configured past its rotation window now "
            "warns at startup and then refuses, and a "
            "rotation that reuses the same secret value "
            "refuses outright. The admin ops page shows "
            "the key labels in use and the previous "
            "secret age, never secret values.",
            "When a contract import from a file cannot "
            "finish, the page now names the file you chose "
            "and asks you to choose it again, since "
            "uploads are not kept on the page.",
            "If an import retry conflicts with the "
            "dataset an earlier submit created, the "
            "contract JSON you pasted is now handed back "
            "in the form, so creating a separate dataset "
            "never means pasting it again. The builder "
            "already kept your entries the same way, and "
            "that is now covered by a check too.",
            "The one-time form tokens behind dataset "
            "creation, contract import, and clone are "
            "hardened: the stored fingerprint of what was "
            "submitted is now a keyed hash, repeated "
            "invalid tokens are logged and then refused "
            "plainly for 15 minutes, and changing your "
            "password invalidates form tokens issued "
            "before the change while a replay of an "
            "already-created dataset still lands on it. "
            "When a changed retry conflicts with the "
            "dataset an earlier submit created, the "
            "conflict page now links straight to that "
            "dataset with a button.",
            "Keyboard checks now prove the hard session "
            "paths too: changing your password in another "
            "session signs this browser out on the server "
            "side and the builder draft is offered back "
            "after you sign in again; a different person "
            "signing in on the same browser is never "
            "offered your draft; drafts are offered for "
            "48 hours and then delete themselves. A form "
            "submitted after it expired now lands on a "
            "plain expired-form page that takes keyboard "
            "focus and explains that nothing was saved and "
            "how to recover, instead of a bare error. "
            "Five wrong passwords lock sign-in for "
            "15 minutes with a focused message that says "
            "so and a reachable password reset link, while "
            "other accounts still sign in. A rejected "
            "builder submit no longer deletes your draft; "
            "it is cleared only after a save succeeds. "
            "Backwards Shift+Tab traversal is checked "
            "on the login and dataset pages as well.",
            "Support conversations can now be closed with "
            "one final reply from the beta operator, even "
            "after a conversation reaches its reply limit. "
            "The final reply is labeled, and a closed "
            "conversation asks you to start a new message "
            "instead of adding follow-ups.",
            "If a support conversation was closed by "
            "mistake, the beta operator can reopen it: "
            "you can add follow-ups again, the reopening "
            "is labeled on your support page, and the "
            "close stays in the operator history.",
            "Your support page now shows the full close "
            "and reopen history of each conversation with "
            "dates, including the reason when one was "
            "given for reopening.",
            "Your support messages now page newest first "
            "with counts, so older conversations stay "
            "reachable. A conversation holds at most 50 "
            "replies; after that the page asks you to "
            "start a new message instead of silently "
            "growing one thread forever.",
            "Submitting the dataset builder twice, or "
            "retrying after the success page was lost, no "
            "longer creates a second copy: the form "
            "carries a one-time token and a replay lands "
            "on the original dataset with a note saying "
            "so. The expired-form, lockout, and "
            "draft-banner screens now get the same "
            "forward and backwards keyboard traversal "
            "checks as regular pages.",
            "Contract import and dataset clone now carry "
            "the same one-time token as the builder: "
            "submitting either twice, or retrying after "
            "the success page was lost, lands on the "
            "dataset the first submit created instead of "
            "making a second copy. A retry with changed "
            "values explains itself and creates nothing "
            "until you submit again on purpose, and the "
            "already-saved note takes keyboard focus so "
            "it is announced, not buried mid-page.",
        ],
    },
    {
        "date": "2026-12-13",
        "title": "Cadence-aware review windows and archiving",
        "items": [
            "Support messages are now threads: replies "
            "from the person running the beta appear on "
            "your support page, and adding a follow-up "
            "reopens a handled message. A public account "
            "help page at /account-help covers password "
            "reset and sign-in throttling for anyone "
            "locked out.",
            "Signed-in users can now reach support from "
            "the Support page; messages stay in the "
            "product, with no promised response time "
            "during the beta. Draft beta terms at "
            "/beta-terms describe data handling, what "
            "happens if the name changes, and post-beta "
            "pricing and exit, pending owner and "
            "attorney review.",
            "Keyboard failure recovery is now proven in the "
            "automated browser checks too: a wrong password "
            "and a builder validation error land focus on an "
            "error summary whose link jumps to the field that "
            "needs fixing (your username is kept), a failed "
            "check can be acknowledged by keyboard, and a "
            "session expiring mid-builder returns you to the "
            "builder after sign-in with the draft offered "
            "back. Shift+Tab backwards traversal and per-page "
            "tab-stop limits are checked as well. Fixes from "
            "the first run: an acknowledged warning no longer "
            "offers a second Acknowledge button, and restoring "
            "or discarding a draft returns focus to the form.",
            "Login throttling now layers per-address limits "
            "on top of the per-account lock, so an attacker "
            "cannot lock you out of your own account from "
            "another address, and one address spraying many "
            "usernames is stopped too. The contract builder "
            "warns before you leave with unsaved work and keeps "
            "a draft in your browser across navigation and "
            "session expiry, offered back for restore when you "
            "return. A new accessibility page states what is "
            "supported and what is not yet tested.",
            "The main tasks can be completed using only a "
            "keyboard, and automated checks now prove it in "
            "an emulated browser: sign in, "
            "create a dataset from a vendor template, add a "
            "contract column, save, upload a file, read the "
            "run result, and create and revoke a share link, "
            "with focus checked after every step. Primary "
            "controls on the main pages must also announce a "
            "unique name to assistive technology. Fixes from "
            "the first run: Add column now adds a column row "
            "(it could clone the wrong row), moves focus into "
            "the new row and announces it, builder fields are "
            "numbered so repeated fields announce distinctly, "
            "share-link revoke buttons name their link, and "
            "the landing page no longer has two links both "
            "named Log in. Tested in an automated browser, "
            "not yet with NVDA, JAWS, or VoiceOver; if a step "
            "is hard to reach or hear, please tell us which "
            "one.",
            "Automated accessibility and print checks now "
            "press real arrow keys on the dataset-retention "
            "choices (focus and selection cycle together and "
            "wrap), fail if a page gains elements the checks "
            "cannot inspect without a stated reason, and "
            "verify the dataset name, verification code, and "
            "share link begin within the page boundaries in "
            "both browser-print and generated-PDF versions. "
            "The checks run in an emulated browser, not a "
            "real phone or screen reader, and do not yet "
            "cover rows added while building a contract.",
            "Account exports can now be downloaded by date "
            "range or one older page of a long list at a time, "
            "so nothing capped is out of reach, and each file "
            "starts with a summary naming every list it does "
            "not fully contain. The dataset page now shows "
            "the refill queue order and which acknowledgements "
            "share one position.",
            "Printed share reports are now proof-checked end "
            "to end: the QR code is decoded from a screenshot "
            "of the printed page and must match the printed "
            "link, keyboard traversal must reach every control "
            "including collapsed sections, and Chromium "
            "print-to-PDF text is checked for the identity "
            "block and verification code. Printouts also "
            "carry the print date inside the identity block, "
            "since some browsers drop the margin date.",
            "Keyboard focus is easier to see on share pages and "
            "scrollable tables, and an expired share link now "
            "opens with the same skip link and landmark as a "
            "live report.",
            "Acknowledgement review windows now scale with "
            "how often a dataset delivers: provisional "
            "recorded limits and scheduled-only review "
            "deadlines span twice the median delivery "
            "interval plus three days (14 and 30 day "
            "minimums, 120 and 180 day caps), so a monthly "
            "file gets a second delivery before silence "
            "confirms limits learned from one file. State an "
            "expected interval under Recurring delivery when "
            "history is too thin to measure one.",
            "Review deadlines can be snoozed once with a "
            "reason recorded, clear by themselves when a "
            "dataset stops being scheduled-only, and "
            "archiving a dataset stops scheduling and "
            "alerts and freezes review clocks while "
            "keeping all data, with "
            "one-click unarchive.",
            "When deviation demotion frees aggregate-cap "
            "credit, the next held-back warnings take it, "
            "and run pages now disclose every guard that "
            "fired on excess warnings, not only the one "
            "that counted them.",
            "That guard disclosure now rides everywhere: "
            "alert messages, webhook payloads, email "
            "alerts, the weekly digest, share pages, and "
            "the API carry every guard that fired beside "
            "the counts that were already shown, with a "
            "plain note where the guard counts do not add "
            "up. Alerts and share pages show counts only, "
            "never acknowledged values or group names.",
            "Refill credit rotates: when freed credit is "
            "handed to held-back warnings, priority goes "
            "to the acknowledgement least recently given "
            "that credit, so the oldest acknowledgement "
            "does not win every delivery.",
            "Provisional and review-deadline dates now "
            "remember why they are what they are: the "
            "dataset page shows the cadence basis behind "
            "each date (delivery history, your stated "
            "interval, or thin history, with the window "
            "and any cap or floor), and the date does not "
            "move if cadence later changes.",
            "Printed run and share reports now carry an identity "
            "block: dataset, run number and date, contract "
            "version, score, and a short verification code you "
            "can match against the run page. The print date in "
            "the page footer is rendered by the server with its "
            "timezone, so it appears even with JavaScript off.",
            "Printed share pages also show the share link with "
            "its expiry beside it and a QR code that opens the "
            "link when scanned, generated on the server with no "
            "external service.",
            "Phone and keyboard polish from a rendered check of "
            "every main page at desktop and phone widths: the "
            "score trend chart no longer stretches the dataset "
            "page sideways on a phone, tap targets for the brand "
            "link, footer links, disclosure toggles, and checkbox "
            "labels now meet the same size floor as buttons, and "
            "the log out button keeps its border in forced-colors "
            "mode.",
            "Review dates keep their history: every cadence "
            "window stamped or cleared is kept in a collapsed "
            "history on the dataset page and in your account "
            "export, even after the date itself clears, so "
            "why a review date was set stays answerable.",
            "Refill credit now rotates by rule: "
            "acknowledgements sharing a column and rule kind "
            "share one queue slot, so splitting one "
            "acknowledgement cannot multiply its turns.",
            "Digest guard totals for older deliveries now "
            "include a derived minimum from the stored "
            "detail, labeled derived, instead of silently "
            "counting those deliveries as zero.",
            "Account exports now say when a list was capped: "
            "acknowledgements, snapshot history, webhook "
            "deliveries, the audit log, and each run's "
            "violations carry included and total counts "
            "with a truncation flag, so a capped export "
            "never looks complete.",
            "The refill queue clock now persists per rule, "
            "so removing or reactivating acknowledgements "
            "cannot restore an older queue position, and "
            "an old never-credited acknowledgement cannot "
            "jump ahead of the current rotation.",
        ],
    },
    {
        "date": "2026-12-12",
        "title": "Organizing, visibility, and polish",
        "items": [
            "Smoother controls: primary buttons and cards lift "
            "with a soft aqua glow on hover, press in when "
            "clicked or tapped, text fields ring in aqua on "
            "focus, checkboxes and radios take the brand color, "
            "and submit and download buttons show busy and "
            "downloaded feedback. All motion respects "
            "reduced-motion settings.",
            "Printed reports now carry their identity on every "
            "sheet: the report title and DataWatch at the top, "
            "the print date and page numbers at the bottom. "
            "Share pages also gained a skip link for keyboard "
            "users, and an automated inventory now checks that "
            "every colored component and control keeps working "
            "in forced-colors mode, on paper, and by keyboard.",
            "Forced-colors and print support: in Windows High "
            "Contrast and similar modes the interface follows your "
            "system colors with visible borders and focus outlines, "
            "and status always reads as words, never color alone. "
            "Run, share, digest, and dataset pages now print as "
            "clean summaries on white with no navigation or "
            "buttons, whole tables, and share link addresses "
            "shown.",
            "Provisional recorded limits and review deadlines: "
            "limits recorded from a delivery for a legacy "
            "acknowledgement now stay provisional for 14 days, "
            "with confirm, adjust, and roll-back-to-unlimited "
            "actions on the dataset page, excess warnings "
            "saying the limits are provisional, and silence "
            "auto-confirming with an alert. Total acknowledged "
            "deviation per delivery is capped per dataset, "
            "largest deviations counting again first. A legacy "
            "acknowledgement on a scheduled-only dataset gets "
            "a 30-day review deadline, a warning 7 days "
            "before, and then pauses on scheduled re-checks "
            "until explicit limits are set or a real delivery "
            "records them.",
            "Acknowledgement guards completed: acknowledgements "
            "made before the growth and deviation guards now "
            "record them from the next delivery, judged under "
            "the old unlimited terms, with an alert naming the "
            "recorded limits. A whole-rule group-sum "
            "acknowledgement bounds each observed group by its "
            "own deviation, and a materiality percentage of "
            "the expected total can widen a deviation bound "
            "when it is larger.",
            "New aqua look: the interface now uses a Tropical "
            "Aqua primary accent with Glacier info highlights. "
            "Warning amber and failure red mean exactly what "
            "they meant before, and every text color pair is "
            "checked against accessibility contrast standards.",
            "Builder dry run and rename lifecycle: the contract "
            "editor can dry run an edited contract against the "
            "latest delivery and show the would-be score, "
            "errors, and warnings beside the actual result, "
            "without saving anything. Typed expected groups can "
            "be promoted to a shared named list, and a named "
            "list can be filled from the last delivery. Rename "
            "suggestions can be dismissed until the contract "
            "changes, or accepted as a both-names transition "
            "for a chosen number of deliveries or days, after "
            "which the old name drops automatically with an "
            "alert.",
            "Acknowledgement limits: total acknowledged warnings "
            "per delivery are now capped per dataset, so many "
            "group ceilings cannot add up to unbounded cover. The "
            "cap can be set on the dataset page; unset, it "
            "derives from the volume already reviewed. "
            "Acknowledging a sum, balance, or total-band warning "
            "also bounds the deviation accepted, so a total that "
            "later sits much farther from expected counts again "
            "instead of hiding under a small accepted difference. "
            "The dataset page shows matched volume for the last "
            "five deliveries per acknowledgement.",
            "Per-group acknowledgement: a grouped rule's warnings "
            "can now be acknowledged for one named group only, so "
            "accepting one location's warnings never covers "
            "another location under the same rule. The dataset "
            "page and digest also flag acknowledgements whose "
            "latest matched volume is near their growth ceiling, "
            "with the numbers shown, and cosmetic contract saves "
            "such as reordering an allowed list no longer create "
            "a version or reactivate acknowledgements.",
            "Shared expected lists: grouped rules that expect the "
            "same groups can now share one named list on the "
            "contract instead of repeating the values, so the "
            "lists cannot drift apart. Editing a list saves a new "
            "contract version and the version diff shows the "
            "change by value. The contract builder can fill "
            "expected groups from the last delivery for review, "
            "and when an expected group is missing but a "
            "look-alike arrived, the result pairs them as a "
            "likely rename and the dataset page offers one-click "
            "accept; nothing changes until you accept.",
            "Expected groups: grouped rules can now list the "
            "groups that must arrive in every delivery, so a "
            "missing location or account is flagged by name "
            "instead of passing silently, and strict mode flags "
            "groups that arrive without being listed. Grouped "
            "rules can also count only matching rows through the "
            "same filter as whole-file rules, and builder value "
            "lists go one per line so values containing commas "
            "work.",
            "Acknowledgement growth guard: acknowledging a warning "
            "now covers a volume, up to the greater of twice the "
            "count you acknowledged or that count plus ten per "
            "delivery. Warnings past that ceiling count again for "
            "that run and are called out on the run page, share "
            "page, and digest, and you can raise the ceiling from "
            "the dataset page. Acknowledgements also alert once "
            "before they expire, when they expire, and when a "
            "contract change reactivates them, and saving an "
            "unchanged contract no longer creates a version or "
            "reactivates anything.",
            "Grouped and filtered aggregates: whole-file rules can "
            "now judge each group on its own, so lines must sum to "
            "each account's subtotal and every location must carry "
            "a sane number of rows. Sum, balance, and total band "
            "rules can also count only matching rows, such as paid "
            "invoices only, with rows that did not match reported "
            "separately from skipped cells.",
            "Aggregate rules: a contract can now judge the whole "
            "file, not just rows. Line items must sum to the invoice "
            "total (a typed total, or a total column that repeats "
            "one value on every row), debits must balance credits, "
            "a total or the row count must stay in an expected band "
            "so truncated or doubled deliveries flag, and a value "
            "can be unique within each group, such as one row per "
            "SKU per location. Whole-file problems fail the delivery "
            "without blaming any single row, and sums say how many "
            "blank or invalid cells they skipped.",
            "Per-rule severity and warning acknowledge: one rule on a "
            "column can be warning while the rest stay error (or the "
            "reverse), cross-field rules have their own severity, and "
            "a known warning can be acknowledged from the dataset "
            "page for the next delivery, 30 days, or until the "
            "contract changes. Acknowledged warnings stay listed and "
            "marked, weigh zero in the score, and stay out of warning "
            "counts, badges, digest totals, and alerts, with the "
            "excluded count always shown.",
            "Warning severity: set a contract column to warning and "
            "its rule breaks are reported and counted separately "
            "without failing the delivery or paging you. The verdict "
            "reads Pass with warnings, warning rows stay in the "
            "clean-rows file, and each warning weighs a quarter of "
            "an error in the score. A new value that breaks a "
            "warning allowed list can be accepted from the dataset "
            "page in one click.",
            "Cross-field rules: a contract can now check columns "
            "against each other on the same row, such as due date on "
            "or after issue date, clicks not over impressions, "
            "quantity x price equals the line total, or a column "
            "required when another holds a value. Rules are edited "
            "in the contract builder and ride in contract export, "
            "import, version diffs, and clones. The invoice register "
            "and ad spend examples carry one each.",
            "Real-world client files just work: UTF-16 and "
            "Windows-1252 encodings, semicolon, tab, and pipe "
            "delimiters, and European decimal commas in semicolon "
            "files are detected, disclosed on the result, and stored "
            "normalized. Date columns accept MM/DD/YYYY or "
            "DD/MM/YYYY when the contract declares the order or the "
            "order is provable; ambiguous slash dates are flagged, "
            "never guessed.",
            "Example contract gallery at /examples: six example "
            "contracts for recurring files with no vendor standard "
            "(monthly sales export, payroll hours, inventory count, "
            "ad spend, bank transactions, invoice register), each with "
            "a fictional sample file with planted errors, a free check "
            "against the example, and save-as-recurring or "
            "start-in-builder paths. The samples are invented data, "
            "labeled as such.",
            "The free checker now accepts pasted CSV, TSV, JSON, or "
            "NDJSON text as well as a file upload, with the same caps "
            "and nothing stored.",
            "Checker results from an inferred contract now say so "
            "plainly and suggest stricter checks the file hints at "
            "(required columns with blanks, minimums where values go "
            "negative, uniqueness for id-like columns), applied only "
            "if you choose to re-run with them.",
            "Security hardening: oversize JSON objects are refused "
            "before they are read into memory, a saved source auth "
            "header is bound to its source host and cleared if the "
            "host changes, and password hashing moved to 600,000 "
            "PBKDF2 iterations with existing hashes upgraded on "
            "login.",
            "Duplicate delivery detection: a delivery with exactly "
            "the same content as the previous one is flagged on the "
            "run, share page, and dashboard, without changing the "
            "score.",
            "Header aliases: a contract column can accept alternate "
            "header names, for clients who rename a column, and the "
            "report says which name arrived.",
            "Dataset tags: label datasets (for example one tag per "
            "client) and filter the dashboard by tag, combined with "
            "search and status.",
            "Webhook delivery log with a test button, so a failed "
            "alert post is visible instead of silent.",
            "Contract version diffs: see exactly which columns and "
            "rules changed between versions.",
            "Required-columns-only template saves, so a first run is "
            "not flooded with missing-column errors for optional "
            "vendor fields.",
            "Dashboard health overview: every dataset shows Late, "
            "Failing, No data yet, or Healthy, problems first, with "
            "name search and status filtering.",
            "Contract export and import as JSON, to reuse one "
            "contract across clients.",
            "All 14 vendor templates can start a dataset contract "
            "in the app, and the free checker suggests a template "
            "when a file's headers strongly match one.",
            "Guided start for new accounts: a fictional sample "
            "dataset showing the run, alert, and share loop, plus "
            "contract drafting from a good file that you review "
            "before saving.",
            "Public API documentation at /api-docs, and scheduled "
            "source fetch can send an Authorization or X-API-Key "
            "header for systems that need a key.",
            "Email verification, password reset, and email alerts "
            "are built; sending is not enabled yet, and the app "
            "says so where it matters.",
            "XLSX works on every delivery path (upload, API ingest, "
            "scheduled fetch), and every run shows a diff against "
            "the previous delivery.",
            "Reliability work: database tuning, per-account quotas "
            "that block growth without deleting, verified rotating "
            "backups, and automatic uptime alerting.",
            "Launch hardening: bounded validation on every path, "
            "HTTPS redirect with security headers, signup abuse "
            "limits, and landing copy that claims only what ships.",
        ],
    },
    {
        "date": "2026-12-11",
        "title": "Free checker and recurring deliveries",
        "items": [
            "Free checker with no signup: upload a CSV or XLSX, get "
            "row-level violations and clean, problem, and violations "
            "downloads. Nothing is stored server-side.",
            "Template checker pages for common imports (Shopify, "
            "HubSpot, QuickBooks, and more), built from each "
            "vendor's official format documentation.",
            "Recurring value: API keys and ingest with idempotency, "
            "scheduled URL fetch, freshness and row-count alerts, "
            "webhook and Slack alerts, and shareable fix-list links "
            "a client can open with no account.",
            "Trust and control: immutable contract versions with "
            "run pinning, guarded unblock after a blocked file, "
            "dataset delete, retention rules, account export and "
            "delete, and draft privacy and terms pages.",
            "First-party measurement only, with a weekly report "
            "headlined by repeat deliveries instead of signups.",
        ],
    },
    {
        "date": "2026-11-15",
        "title": "Security hardening",
        "items": [
            "Pattern safety guard so a hostile contract pattern "
            "cannot stall validation, with scheduler quarantine for "
            "blocked datasets.",
            "Username normalization and a 20-item security gate "
            "re-run against the live app.",
        ],
    },
]

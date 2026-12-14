# CI hardening: dependency audit and SHA-pinned Actions

Track AY, Dec 13, 2026. Two of the gate must-fixes live partly in
workflow files, and workflow files cannot be pushed with the
current PAT (no Workflows permission; see the header of
`.github/workflows/ci.yml`). So the enforcement that can run inside
the test suite does, and the workflow edits below are ready to
paste through the GitHub web UI.

## Already enforced by the test suite

`tests/test_gate_mustfixes_ay.py` runs in the existing `ci`
workflow on every push:

- Dependency audit: on GitHub-hosted runners (`CI=true`) the gate
  installs the pinned `pip-audit` and audits `requirements.txt`;
  a known vulnerability in a pinned dependency fails the build.
  Locally it is opt-in (`DATAWATCH_DEP_AUDIT=1`) because it needs
  network access to the vulnerability database.
- Link checker: every internal link on the public pages is
  followed through the test client and must resolve; external
  links must be https. No network, so it cannot flake.
- Page-weight budget (Lighthouse-style, deterministic): each
  public page's HTML plus the shared CSS and JS must stay under
  the byte budgets in the test, and no public page may load
  external resources. This catches the regressions Lighthouse
  would flag (bloat, third-party requests) without a browser
  score that varies run to run.

## Web-UI edit 1: SHA-pin the Actions

Replace the tag pins in `.github/workflows/ci.yml` and
`.github/workflows/deploy.yml` with commit SHAs (resolved
Dec 13, 2026 from the tags the workflows use today, so behavior
does not change):

```yaml
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4
        uses: actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065 # v5
```

The optional rendered-proof job in `docs/rendered-proof-ci.md`
uses the same two actions plus:

```yaml
        uses: actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02 # v4
```

Keep the version comment so future bumps stay reviewable, and
re-resolve the SHA whenever a version comment changes. A test in
`tests/test_gate_mustfixes_ay.py` fails if this document loses a
pin or if a workflow gains an action this document does not list,
so the paste-ready list cannot silently drift from the workflows.

## Web-UI edit 2 (optional): dedicated audit job

The pytest gate already fails the build on a vulnerable pin. A
dedicated job only adds parallelism and a clearer failure name:

```yaml
  audit:
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4
      - uses: actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065 # v5
        with:
          python-version: "3.12"
      - name: Audit pinned dependencies
        run: |
          python -m pip install pip-audit==2.9.0
          pip-audit -r requirements.txt
```

# Rendered proof in CI

The rendered accessibility proof (`scripts/rendered_proof.py`) runs
inside the test suite through `tests/test_rendered_ci_aq.py`. On
GitHub-hosted runners the environment sets `CI=true` and ships
Chrome and Node, so the existing `ci` workflow already fails the
build when the harness finds a rendered defect: horizontal
overflow, small or covered tap targets, invisible or low-contrast
focus indicators, forced-colors and reduced-motion gaps, and print
regressions, across desktop, phone, small (320px), landscape, and
200% zoom viewports, plus 404, expired-share, and empty-dashboard
states. Locally the gate is opt-in (`DATAWATCH_RENDERED_CI=1`) so
the suite stays fast; `DATAWATCH_SKIP_RENDERED=1` always skips.

## Dedicated job with failure artifacts (web-UI add)

Workflow files cannot be pushed with the current PAT (no Workflows
permission; see the header of `.github/workflows/ci.yml`), so the
dedicated job below must be added through the GitHub web UI
("Add file" or edit `ci.yml` in the browser). It is optional: the
pytest gate already fails the build. The job adds screenshots,
the report, and the JSON summary as downloadable artifacts on
failure, and runs the proof in parallel with the test job.

Add as a second job in `.github/workflows/ci.yml`:

```yaml
  rendered:
    runs-on: ubuntu-latest
    timeout-minutes: 15
    steps:
      - uses: actions/checkout@v4

      - name: Set up Python 3.12
        uses: actions/setup-python@v5
        with:
          python-version: "3.12"

      - name: Install dependencies
        run: |
          python -m pip install --upgrade pip
          pip install -r requirements.txt

      # Chrome and Node are preinstalled on GitHub-hosted runners;
      # the harness finds google-chrome on PATH.
      - name: Rendered accessibility proof
        env:
          DATAWATCH_NO_SCHEDULER: "1"
        run: |
          mkdir -p rendered-out
          python scripts/rendered_proof.py \
            --out-dir rendered-out \
            --report rendered-out/report.md \
            --json-out rendered-out/summary.json \
            --skip-weasy

      - name: Upload rendered proof artifacts on failure
        if: failure()
        uses: actions/upload-artifact@v4
        with:
          name: rendered-proof
          path: rendered-out/
          retention-days: 14
```

Notes:

- `--skip-weasy` because the WeasyPrint venv is a local tool; the
  print-to-PDF text proof stays a local run. Chromium print media
  emulation and print-to-PDF still run in CI.
- Runtime is bounded by design: full Tab traversal runs on the
  desktop and phone viewports only, other viewports cap Tab stops.
- If the dedicated job is added, the pytest gate still runs in the
  test job; set `DATAWATCH_SKIP_RENDERED=1` and
  `DATAWATCH_RENDERED_ELSEWHERE=1` there to avoid paying for the
  proof twice. A bare skip in CI is ignored, so the gate cannot
  silently go green without running.

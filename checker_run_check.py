"""The free checker run itself, extracted from checker.py (track UJ).

run_check takes an uploaded file's header and rows plus either a
template slug or an explicit contract, builds the effective contract
(a template narrowed to the columns actually present, with its
cross-field rules kept only when every column they reference is being
checked, or a contract inferred from the file when neither is given),
runs the engine validation, folds in any template-specific extra
checks, and returns (contract, result, info) with the score, error
count, and per-column violation counts settled. The anonymous checker
stores nothing server-side; this function is pure computation over its
arguments, exactly as it was inline in checker.py.

Every collaborator is resolved through the checker module object at
call time, so the patch seams are unchanged: patching checker._entry,
checker.infer_contract, or checker.engine governs this body exactly as
it did when the body lived in checker.py. Patch asymmetry: patching
checker.run_check replaces the facade binding and governs every
caller that resolves run_check through the checker module (the check
routes through their module proxy, the MCP read tools directly);
rebinding the run_check name on this leaf module does not rebind
checker.run_check, which captured the function object at import time.
The function pickles under the checker_run_check path, which did not
exist before; old-path pickles naming checker.run_check still resolve
through the re-export on checker, while new-path pickles would not
unpickle on a pre-UJ rollback build. No application module uses
pickle at runtime.
"""

import os


def run_check(template_slug, filename, header, rows, contract=None):
    info = []
    if _checker._entry(template_slug) is not None:
        tpl = _checker._entry(template_slug)
        by_fold = {c["name"].casefold(): c["name"] for c in tpl["columns"]}
        mapping = {
            i: by_fold[h.casefold()]
            for i, h in enumerate(header)
            if h.casefold() in by_fold
        }
        present = set(mapping.values())
        contract = {
            "name": tpl["name"],
            "columns": [
                dict(c)
                for c in tpl["columns"]
                if c["name"] in present or c["name"] in tpl["must_have"]
            ],
        }
        # Cross-field rules ride along only when every column they
        # reference is being checked; a rule about an absent optional
        # column cannot be judged and the absent column is already
        # disclosed above.
        checked = {c["name"] for c in contract["columns"]}
        rules = [
            dict(rule)
            for rule in tpl.get("cross_rules") or []
            if all(
                name in checked
                for name in _checker.engine.cross_rule_columns(rule)
            )
        ]
        if rules:
            contract["cross_rules"] = rules
        keyed = [{mapping[i]: v for i, v in enumerate(r) if i in mapping} for r in rows]
        absent = [c["name"] for c in tpl["columns"] if c["name"] not in present]
        extra = [h for i, h in enumerate(header) if i not in mapping]
        if absent:
            info.append("Contract columns not in this file, so not checked: " + ", ".join(absent))
        if extra:
            info.append("File columns the template does not check: " + ", ".join(extra))
        limit, note = tpl.get("row_note", (None, None))
        if limit and len(rows) > limit:
            info.append(note)
    else:
        if contract is None:
            stem = os.path.splitext(os.path.basename(filename or ""))[0][:100]
            contract = _checker.infer_contract(stem or "Inferred contract", header, rows)
        keyed = [dict(zip(header, r)) for r in rows]

    counts = _checker.engine.ViolationCounts()
    result = _checker.engine.validate(keyed, contract, counts=counts)
    checks = (_checker._entry(template_slug) or {}).get("checks")
    if checks and keyed and keyed[0]:
        _, extra_checks = checks(keyed, counts)
        result.update(counts.result())
        result["violations"].sort(key=lambda v: v["row"] or 0)
        result["checks_run"] += extra_checks
        errors = counts.total
        result["summary"]["errors"] = errors
        result["passed"] = errors == 0
        result["score"] = max(
            0.0, round(100 * (1 - errors / max(1, result["checks_run"])), 1)
        )
        for column, stats in result["column_stats"].items():
            stats["violations"] = counts.columns[column]
    return contract, result, info


# The collaborators (_entry, infer_contract, engine) live on the
# checker facade, which imports this module while checker itself is
# still initializing. Resolve them through the checker module object
# at call time; do not move this import above the function definition.
import checker as _checker  # noqa: E402

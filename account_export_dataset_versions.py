"""Account export per-dataset contract versions list (track UP).

Leaf module: imports json and export_caps only and never
imports account_export_dataset, account_export_sections,
account_export, or store. account_export_dataset re-exports
_export_versions so existing callers are unchanged; patch the
versions list here, not through account_export_dataset. Caps
are read through export_caps, which stays canonical for
patching. The resident section builder calls the leaf
through the _export_versions global in its own namespace,
which is the identical object, so patching that name on
account_export_dataset governs the resident call exactly as
it governed the inline block; patching the name on this leaf
does not rebind the resident.
"""

import json

import export_caps


def _export_versions(conn, dataset_id, ranged, offset_of,
                     versions_budget):
    """Contract versions for one dataset, oldest first;
    returns the rows, the ranged total, and the remaining
    versions budget."""
    v_clause, v_params = ranged("created_at")
    versions_total = conn.execute(
        "SELECT COUNT(*) FROM contract_versions"
        " WHERE dataset_id = ?" + v_clause,
        (dataset_id, *v_params),
    ).fetchone()[0]
    versions = [
        {
            "version_no": v["version_no"],
            "created_at": v["created_at"],
            "change_summary": v["change_summary"],
            "contract": json.loads(v["contract_json"]),
        }
        for v in conn.execute(
            "SELECT version_no, created_at, change_summary, contract_json"
            " FROM contract_versions WHERE dataset_id = ?"
            + v_clause
            + " ORDER BY version_no DESC, id DESC"
            " LIMIT ? OFFSET ?",
            (
                dataset_id, *v_params,
                min(export_caps.EXPORT_MAX_VERSIONS_PER_DATASET,
                    versions_budget),
                offset_of("contract_versions"),
            ),
        )
    ][::-1]
    versions_budget -= len(versions)
    return versions, versions_total, versions_budget

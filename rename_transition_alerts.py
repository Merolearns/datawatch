"""Group-rename transition completion alerts.

Track MG monitor split: the rename-transition alert pair moved out
of monitor into this leaf module. Both functions take monitor's
current dispatchers as arguments, so patching monitor.dispatch_webhook,
monitor.dispatch_email_alert, or monitor.dispatch_transition_completions
still reaches this code exactly as before the split. Patch target for
the moved bodies is this module; patch the dispatchers on monitor,
not here, since the leaf only receives them as arguments.
"""

import store


def dispatch_transition_completions(db_path, completed,
                                    dispatch_webhook,
                                    dispatch_email_alert):
    """Alert once per finished rename transition. Messages carry
    no group values, matching the audit log."""
    created = []
    for done in completed or []:
        if done["blocked"]:
            message = (
                "A group rename transition finished, but the old "
                "expected group name could not drop automatically "
                "because the contract would no longer validate. "
                "Edit the expected list on the dataset page."
            )
        elif done["dropped"]:
            message = (
                "A group rename transition finished: the old "
                "expected group name was dropped, so deliveries "
                "must use the new name from now on."
            )
        else:
            continue
        alert_id = store.create_alert(
            db_path,
            done["dataset_id"],
            None,
            "group_rename_transition_completed",
            message,
            dedupe_key=f"group-rename-transition:{done['id']}",
        )
        if alert_id is None:
            continue
        alert = {
            "id": alert_id,
            "dataset_id": done["dataset_id"],
            "run_id": None,
            "rule": "group_rename_transition_completed",
            "message": message,
            "acknowledged": 0,
        }
        created.append(alert)
        dataset = {
            "id": done["dataset_id"],
            "name": done["dataset_name"],
        }
        dispatch_webhook(db_path, dataset, alert)
        dispatch_email_alert(db_path, dataset, alert)
    return created


def evaluate_group_rename_transitions(db_path, now=None, *,
                                      dispatch_completions):
    """Finish day-based rename transitions whose span ended."""
    completed = store.expire_group_rename_transitions(db_path, now=now)
    return dispatch_completions(db_path, completed)

"""Webhook payloads, origin, and signature headers.

Track IE webhook delivery split: payload construction, Slack text
escaping, public origin validation, and signature headers live here.
webhook_delivery re-exports every name identically, so callers are
unchanged. Patch target for payload internals is this module.
"""

import hashlib
import hmac
import ipaddress
import os
import re
import time
import uuid
from urllib.parse import urlsplit

import engine
import netguard
import store


def public_origin():
    origin = os.environ.get("DATAWATCH_PUBLIC_ORIGIN")
    if not origin:
        return ""
    try:
        parts = urlsplit(origin)
        host = parts.hostname
        if (
            not origin.startswith("https://") or not host
            or parts.username is not None or parts.password is not None
            or any(ch in origin[8:] for ch in "/?#\\")
            or any(ch.isspace() or ord(ch) <= 32 or ord(ch) >= 127 for ch in origin)
            or parts.port == 0 or origin.endswith(":")
        ):
            raise ValueError
        if parts.netloc.startswith("["):
            ipaddress.IPv6Address(host)
            if not re.fullmatch(r"\[[0-9a-fA-F:.]+\](?::[0-9]+)?", parts.netloc):
                raise ValueError
        elif not all(netguard._LABEL.fullmatch(label) for label in host.split(".")):
            raise ValueError
    except ValueError:
        raise ValueError("DATAWATCH_PUBLIC_ORIGIN must be an HTTPS origin without a path, query or fragment.") from None
    return origin



def _slack_text(value):
    # Preserve raw data in structured fields. Slack gets plain display text
    # with its reserved entities escaped and formatting markers neutralized.
    return (value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .translate(str.maketrans("*_`~@", "＊＿｀～＠")))



def webhook_payload(dataset, alert, run=None):
    payload = {
        "text": f"DataWatch alert for {_slack_text(dataset['name'])}: {_slack_text(alert['message'])}",
        "mrkdwn": False,
        "parse": "none",
        "link_names": 0,
        "unfurl_links": False,
        "unfurl_media": False,
        "event": "alert.created",
        "dataset": {"id": dataset["id"], "name": dataset["name"]},
        "alert": {
            "id": alert["id"],
            "rule": alert["rule"],
            "message": alert["message"],
        },
        "run": None,
        "created_at": store._utc_now(),
    }
    if run:
        payload["run"] = {
            "id": run["id"],
            "score": run["score"],
            "errors": run["errors"],
            "total_rows": run["total_rows"],
            "report_path": f"/runs/{run['id']}",
        }
        # Guard totals, counts only (no acknowledged values
        # or group names): precedence counts each excess
        # warning once, guard counts every guard that fired
        # and does not add up to the excess total.
        detail = run.get("acknowledgement_excess_detail")
        precedence = run.get(
            "acknowledgement_excess_reasons"
        )
        guards = run.get("acknowledgement_guard_reasons")
        if precedence is None or guards is None:
            precedence, guards = engine.guard_reason_totals(
                detail
            )
        if guards:
            payload["run"][
                "acknowledgement_excess_reasons"
            ] = precedence
            payload["run"][
                "acknowledgement_guard_reasons"
            ] = guards
        origin = public_origin()
        if origin:
            payload["run"]["report_url"] = origin + payload["run"]["report_path"]
    return payload



def webhook_signature_headers(secret, body, timestamp=None,
                              delivery_id=None,
                              is_probe=False):
    """Signature headers for one delivery (track DA).

    The signature is HMAC-SHA256 keyed with the full
    secret string over the ASCII timestamp, delivery
    id, and recovery-test flag, dot-separated, then
    the exact body bytes. Signing the flag means a
    captured alert cannot be replayed as a recovery
    test or the reverse. The delivery id is stable
    across the two attempts so receivers can dedupe.
    Receivers verify with a constant-time compare and
    reject timestamps more than five minutes from
    their clock in either direction.

    During a rotation overlap (track DC) secret is a
    list, current first, and the header carries one
    comma-separated v1 signature per secret over the
    same material, so a receiver holding either
    secret verifies. Order carries no meaning.
    """
    stamp = str(int(time.time()) if timestamp is None
                else int(timestamp))
    delivery_id = delivery_id or uuid.uuid4().hex
    material = (
        stamp + "." + delivery_id + "."
        + ("1" if is_probe else "0") + "."
    ).encode("ascii") + body
    secrets = ([secret] if isinstance(secret, str)
               else list(secret))
    signatures = [
        "v1=" + hmac.new(
            item.encode("utf-8"), material,
            hashlib.sha256).hexdigest()
        for item in secrets]
    return {
        "X-DataWatch-Timestamp": stamp,
        "X-DataWatch-Delivery-Id": delivery_id,
        "X-DataWatch-Signature": ", ".join(signatures),
    }



def webhook_test_payload(dataset):
    """Clearly labeled test payload, same shape family as alert posts."""
    return {
        "text": (
            f"DataWatch test alert for {_slack_text(dataset['name'])}: "
            "webhook delivery is working. This is a test, not a real alert."
        ),
        "mrkdwn": False,
        "parse": "none",
        "link_names": 0,
        "unfurl_links": False,
        "unfurl_media": False,
        "event": "webhook.test",
        "dataset": {"id": dataset["id"], "name": dataset["name"]},
        "alert": None,
        "run": None,
        "created_at": store._utc_now(),
    }

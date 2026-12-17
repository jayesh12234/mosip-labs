"""An exception counts only as the person approved it.

`bound_sha256` is the hash of the fields that grant the exception, taken when the record is written.
A later edit of those fields does not apply. A record from before 1.3.0 has no hash and still applies.
On 1.3.0 or newer, a missing hash does not apply: deleting it does not revive the exception.
"""
from __future__ import annotations

import hashlib
import json

BODY = ("action", "gate", "reason", "scope", "follow_up", "no_follow_up", "budget_limit", "budget_spent",
        "deferred_to", "targets", "test_ids", "bug", "kind", "gates", "paths",
        "approver", "approver_type", "timestamp")


def strict_task(doc: dict | None) -> bool:
    """True when this task is held to the 1.3.0 exception hash."""
    if not isinstance(doc, dict):
        return False
    parts = []
    for piece in str(doc.get("adlc_version") or "0").split(".")[:3]:
        try:
            parts.append(int(piece))
        except ValueError:
            parts.append(0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts) >= (1, 3, 0)


def body(rec: dict) -> str:
    kept = {key: rec.get(key) for key in BODY if rec.get(key) not in (None, "", [], {})}
    return json.dumps(kept, sort_keys=True, ensure_ascii=False)


def bind(rec: dict) -> None:
    rec["bound_sha256"] = hashlib.sha256(body(rec).encode("utf-8")).hexdigest()


def live(rec: dict, doc: dict | None = None) -> bool:
    """True when this exception still says what was approved."""
    if not isinstance(rec, dict) or rec.get("removed_at"):
        return False
    bound = rec.get("bound_sha256")
    if not bound:
        return not strict_task(doc)
    return bound == hashlib.sha256(body(rec).encode("utf-8")).hexdigest()

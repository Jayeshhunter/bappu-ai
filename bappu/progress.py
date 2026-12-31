"""Bounded semantic progress tracking, without persisting screenshots or field values."""
import hashlib
import json


def semantic_signature(snapshot, state):
    controls = [] if snapshot is None else [
        (c.id, c.name, c.role, c.bounds, c.enabled, c.toggle, c.focused)
        for c in snapshot.controls
    ]
    pending = state.get("pending") or {}
    payload = [snapshot.scope if snapshot else None, snapshot.issue if snapshot else None,
               sorted(controls, key=lambda c: str(c)), state.get("plan_id"),
               [(s["id"], "evidence" in s) for s in state["steps"]],
               [(e["receipt"], e["action"]["action"]) for e in pending.get("entries", [])]]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()


def track(state, snapshot):
    signature = semantic_signature(snapshot, state)
    previous = state.get("semantic_progress", {})
    same = previous.get("signature") == signature
    state["semantic_progress"] = {"signature": signature,
                                  "unchanged_rounds": previous.get("unchanged_rounds", 0)+1 if same else 0}
    return state["semantic_progress"]["unchanged_rounds"]

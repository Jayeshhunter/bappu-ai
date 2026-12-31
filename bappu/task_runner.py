"""Durable task orchestration for the live Windows desktop executor."""

from __future__ import annotations

import json
import hashlib
import sqlite3
import sys
import time
from contextlib import closing, contextmanager
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .config import TASK_DB
from .control_verifier import CLICK_ACTIONS, observe, parse_goal, validate_click
from .guarded_task import control_context, controlled_turn
from .imaging import describe_frame_change

MAX_GOAL_LENGTH = 4000
MAX_PLAN_STEPS = 8
MAX_FRAMES = 3
FRAME_INTERVAL = 0.6


def _now():
    return datetime.now(timezone.utc).isoformat()


def _encode(value):
    return json.dumps(value, ensure_ascii=False)


def _short(value, limit=160):
    return value.strip()[:limit] if isinstance(value, str) else ""


@contextmanager
def desktop_lock(database):
    # Windows releases the byte-range lock if the process is interrupted.
    import msvcrt

    database.parent.mkdir(parents=True, exist_ok=True)
    with database.with_name("desktop.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuntimeError("Another persistent task is using the desktop.") from exc
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


class TaskJournal:
    def __init__(self, connection):
        self.db = connection
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY, checkpoint TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
                at TEXT NOT NULL, kind TEXT NOT NULL, detail TEXT NOT NULL
            );
        """)

    def save(self, state, kind, detail=None):
        with self.db:
            self.db.execute(
                """INSERT INTO tasks VALUES (?, ?)
                   ON CONFLICT(id) DO UPDATE SET checkpoint=excluded.checkpoint""",
                (state["id"], _encode(state)),
            )
            self.db.execute(
                "INSERT INTO events(task_id, at, kind, detail) VALUES (?, ?, ?, ?)",
                (state["id"], _now(), kind, _encode(detail)),
            )

    def load(self, task_id):
        return _load_status(self.db, task_id)


def _current(state):
    return next((step for step in state["steps"] if "evidence" not in step), None)


def _context(state):
    pending = state["pending"]
    feedback = None
    if pending:
        feedback = {
            "batch_id": pending["id"],
            "actions": [
                {
                    "action": entry["action"]["action"],
                    "target": _short(entry["action"]["target"], 64),
                    "text": _short(entry["action"]["text"], 80),
                    "point": entry["action"]["screen_coordinates"],
                    "end_point": entry["action"].get("screen_end_coordinates"),
                    "keys": entry["action"].get("keys", []),
                    "direction": entry["action"]["direction"],
                    "amount": entry["action"]["amount"],
                    "receipt": entry["receipt"],
                }
                for entry in pending["entries"]
            ],
            "error": pending.get("error"),
        }
    step = _current(state)
    if pending:
        phase = "verify"
    elif state.get("replan_request"):
        phase = "replan"
    elif not state["plan_id"]:
        phase = "plan"
    else:
        phase = "act" if step else "goal"
    return {
        "phase": phase,
        "repair_error": state.get("repair_error"),
        "model_routing": state.get("model_routing", {}),
        "split_routing": bool(state.get("model_routing", {}).get("planner")),
        "replan_request": state.get("replan_request"),
        "plan_constraints": state.get("plan_constraints", []),
        "task_id": state["id"],
        "plan_id": state["plan_id"],
        "current_step": step,
        "upcoming": [
            {"id": step["id"], "objective": step["objective"]}
            for step in state["steps"] if "evidence" not in step
        ][:4],
        "recent_verified": [
            {"id": step["id"], "evidence": step["evidence"]["detail"]}
            for step in state["steps"] if "evidence" in step
        ][-3:],
        "pending_batch": feedback,
        "last_observation": state["last_observation"],
        "screenshot_check": state["check"],
    }


def _evidence(report, observation):
    if not isinstance(report,dict):return None
    frame=report.get('frame');detail=_short(report.get('evidence'))
    frames=observation.get('frames',[])
    if type(frame) is int and 1<=frame<=len(frames) and detail:
        return {'observation_id':observation['id'],'frame':frame,'frame_id':frames[frame-1]['id'],'detail':detail}
    return None


def _frame_refs(response):
    """Allowlist metadata; never persist raw screenshots, input/debug paths or bytes."""
    fields={'id','sha256','byte_count','submitted_width','submitted_height','capture_width','capture_height','offset_x','offset_y','mime_type','monitor','source'}
    frames=getattr(response,'model_input_frames',None)
    if isinstance(frames,list) and frames:
        return [{k:v for k,v in frame.items() if k in fields} for frame in frames if isinstance(frame,dict) and isinstance(frame.get('id'),str)]
    # Existing test doubles and older adapters expose a path count only. Preserve
    # evidence indexing with non-path IDs, never the raw path values.
    paths=getattr(response,'model_input_paths',None)
    if not isinstance(paths,list):paths=[]
    if not paths and isinstance(getattr(response,'model_input_path',None),str) and response.model_input_path:paths=[None]
    return [{'id':uuid4().hex,'source':'legacy_reference'} for _ in paths]

def _install_plan(state, proposal):
    plan = proposal.get("plan")
    verified = [step for step in state["steps"] if "evidence" in step]
    if not isinstance(plan, list) or not 1 <= len(plan) <= MAX_PLAN_STEPS - len(verified):
        return None
    if state["plan_id"] and not _short(proposal.get("replan_reason")):
        return None
    steps = []
    for item in plan:
        if not isinstance(item, dict):
            return None
        objective, check = _short(item.get("objective")), _short(item.get("check"))
        if not objective or not check:
            return None
        prerequisites = item.get("prerequisites", [])
        steps.append({
            "id": uuid4().hex[:12], "objective": objective, "check": check,
            "prerequisites": [_short(value) for value in prerequisites[:8]] if isinstance(prerequisites, list) else [],
        })
    constraints = proposal.get("constraints")
    if isinstance(constraints, list):
        existing = state.get("plan_constraints", [])
        state["plan_constraints"] = list(dict.fromkeys([
            *existing, *(_short(value) for value in constraints[:8] if _short(value)),
        ]))[:8]
    previous = state["plan_id"]
    state["plan_id"] = uuid4().hex
    state["steps"] = verified + steps
    return {
        "plan_id": state["plan_id"],
        "previous_plan_id": previous,
        "reason": _short(proposal.get("replan_reason")),
        "steps": state["steps"],
        "constraints": state.get("plan_constraints", []),
    }


def _dispatch(journal, state, actions, execute_batch, observation, *, preflight=None, guarded=False):
    pending = {
        "id": uuid4().hex,
        "plan_id": state["plan_id"],
        "step_id": _current(state)["id"],
        "observation_id": observation["id"],
        "entries": [{"action": asdict(action), "receipt": "queued"} for action in actions],
    }
    state["pending"] = pending
    journal.save(state, "batch_prepared", pending)

    def checkpoint(index, receipt):
        entry = pending["entries"][index]
        if receipt == "in_flight":
            if preflight:
                preflight(index)
            state["attempted_actions"] += 1
            if guarded:
                state["control_contract"]["guarded_attempts"] += 1
        entry["receipt"] = receipt
        journal.save(state, "action_" + receipt, {"batch_id": pending["id"], "index": index})

    try:
        execute_batch(actions, checkpoint=checkpoint)
    except Exception as exc:
        pending["error"] = _short(str(exc))
        if all(entry["receipt"] == "queued" for entry in pending["entries"]):
            state["pending"] = None
        journal.save(state, "executor_error", pending)


def _capture_round(state, capture, show_progress):
    """Capture the requested frames in order, allowing time for input or terminal repaint."""
    check = state["check"]
    frames = []
    timestamps = []
    for index in range(check["frames"] if check else 1):
        # A terminal can repaint asynchronously after a flushed progress line.
        if show_progress or index or state["pending"]:
            time.sleep(FRAME_INTERVAL)
        frames.append(capture())
        timestamps.append(_now())
    return frames, timestamps


def _record_observation(journal, state, response, proposal, context, timestamps):
    """Checkpoint the model reply and its frame references before handling any proposal."""
    observation = {
        "id": uuid4().hex,
        "frames": _frame_refs(response),
        "captured_at": timestamps,
        "answer": response.answer,
        "reason": response.reason,
        "proposal": proposal,
        "phase": context["phase"],
        "model": getattr(response, "model", None),
        "protocol_metrics": getattr(response, "protocol_metrics", {}) if isinstance(getattr(response,"protocol_metrics",None),dict) else {},
        "proposed_completion": response.task_complete,
        "proposed_actions": [asdict(action) for action in response.actions],
    }
    state["last_observation"] = {
        "answer": _short(response.answer), "reason": _short(response.reason),
    }
    state["check"] = None
    journal.save(state, "observation", observation)
    return observation


def _reconcile_screenshot_step(journal, state, observation, proposal, actions, provider):
    """Apply the verdict for this step, or return the reason the runner must stop."""
    step = _current(state)
    pending = state["pending"]
    verdict = proposal.get("step")
    if provider is not None and pending and any(
        entry["receipt"] == "in_flight" for entry in pending["entries"]
    ):
        state["status"] = "unverified"
        state["verification"] = {"status": "unavailable", "source": "screenshot_only"}
        return "An interrupted action has no independent predicate to resolve its effects. No replay was sent."
    evidence = _evidence(verdict, observation)
    if (actions or "plan" in proposal or not step or not evidence
            or verdict.get("id") != step["id"]):
        return "Step verification needs fresh, attributable evidence for the active step."
    result = verdict.get("result")
    if result == "satisfied":
        step["evidence"] = evidence
    elif result != "not_satisfied" or not pending or verdict.get("retry_safe") is not True:
        # Strict mode may observe an unresolved effect twice, but never replay input.
        if (state.get('model_routing',{}).get('strict_contract') and pending
                and result in ('not_satisfied','uncertain')
                and all(e['receipt']=='dispatched' for e in pending['entries'])
                and pending.get('strict_observation_rechecks',0)<2):
            pending['strict_observation_rechecks']=pending.get('strict_observation_rechecks',0)+1
            state['check']={'frames':1,'reason':'Outcome not established; observe again without replaying the dispatched batch.'}
            journal.save(state,'strict_pending_observe',{'batch_id':pending['id'],'count':pending['strict_observation_rechecks'],'evidence':evidence})
            return None
        return "The model could not establish the step outcome or safely reconcile the batch."
    state["pending"] = None
    if pending and result == "not_satisfied":
        state["last_observation"]["reconciliation"] = evidence["detail"]
    journal.save(state, "step_verified" if result == "satisfied" else "batch_reconciled", {
        "step_id": step["id"], "batch_id": pending["id"] if pending else None,
        "evidence": evidence,
    })
    return None


def _dispatch_model_batch(
    journal, state, actions, observation, model_frame, capture, provider, observed_controls, execute_batch,
):
    """Reject stale frames, then bind click preflight to the in-flight checkpoint."""
    fresh = capture()
    if fresh != model_frame:
        reason = "Desktop changed while the model was deciding; no action dispatched."
        state["last_observation"]["executor_feedback"] = reason
        journal.save(state, "stale_action_frame", {
            "observation_id": observation["id"], "reason": reason,
            "frame_change": describe_frame_change(model_frame, fresh),
        })
        if state.get('model_routing',{}).get('strict_contract'):
            state['strict_stale_observations']=state.get('strict_stale_observations',0)+1
            journal.save(state,'strict_stale_retry',state['strict_stale_observations'])
            if state['strict_stale_observations']>=2:
                return 'Two stale observations in a row; paused before dispatch. Stabilize the target window and resume.'
        return None

    state.pop('strict_stale_observations',None)
    def preflight(index):
        action = actions[index]
        if action.action not in CLICK_ACTIONS:
            return
        latest = observe(provider)
        if latest.scope != observed_controls.scope:
            raise ValueError("The active control scope changed before dispatch.")
        failure = validate_click(provider, latest, action)
        if failure:
            raise ValueError(failure)

    _dispatch(
        journal, state, actions, execute_batch, observation,
        preflight=preflight if provider is not None else None,
    )
    if state["pending"] is None:
        state["last_observation"]["executor_feedback"] = (
            "The executor rejected the batch. Check the exact visible control name and coordinates."
        )
        journal.save(state, "action_feedback", state["last_observation"])
        if provider is None:
            return "The executor rejected the batch before dispatch."
    return None


def _run(
    journal, state, analyze, capture, execute_batch, max_rounds, max_actions, report, provider,
    action_factory, show_progress,
):
    for turn in range(max_rounds):
        context = _context(state)
        phase = context["phase"]
        journal.save(state, "round_started", {"round": turn + 1, "phase": phase})
        # Write before the first capture, including on multi-frame rounds.
        if show_progress:
            print(f"Round {turn + 1}/{max_rounds} starting ({phase}).", file=sys.stderr, flush=True)
        frames, timestamps = _capture_round(state, capture, show_progress)

        before = observe(provider) if provider is not None else None
        if before is not None:
            context["control_evidence"] = control_context(state, before)
        response = analyze(state["goal"], frames, context)
        strict=bool(state.get('model_routing',{}).get('strict_contract'))
        if strict and provider is not None and len(response.actions)>1:
            return 'Strict live mode requires a fresh observation after each action; no batch dispatched.'
        if strict and response.actions:
            # Fingerprint exact model frame and proposed effect. Never replay the same
            # effect on unchanged visual evidence after a dispatched/ambiguous batch.
            signature=hashlib.sha256(frames[-1][0]+_encode([{k:v for k,v in asdict(a).items() if k not in ('target','found')} for a in response.actions]).encode()).hexdigest()
            if signature in state.get('strict_dispatched',[]):
                return 'Repeated action on unchanged evidence; stopped rather than risk duplicate dispatch.'
        else:signature=None
        proposal = response.task_state
        observation = _record_observation(journal, state, response, proposal, context, timestamps)
        if report is not None:
            report(response, state)

        if strict and 'blocked' in proposal and not response.actions:
            return 'Model blocked: '+_short(proposal['blocked'])
        if context["split_routing"] and phase in ("plan", "replan") and (response.actions or response.task_complete):
            return "A planning turn cannot dispatch actions or declare completion."

        if context["split_routing"] and phase in ("act", "goal"):
            if "plan" in proposal:
                return "The executor must request a replan instead of replacing the plan."
            if "request_replan" in proposal:
                reason = _short(proposal["request_replan"])
                if not reason or set(proposal) != {"request_replan"} or response.actions or response.task_complete:
                    return "A replan request must be separate from actions and verification."
                if state.get("replan_requests", 0) >= 2:
                    return "The task reached its replan limit."
                state["replan_requests"] = state.get("replan_requests", 0) + 1
                state["replan_request"] = reason
                journal.save(state, "replan_requested", reason)
                continue

        if phase == "replan":
            if "plan" not in proposal:
                return "The planner did not provide a replacement plan."
            if provider is not None and state["control_contract"]["requirements"]:
                state.pop("replan_request", None)
                journal.save(state, "guarded_replan_reviewed", {
                    "proposal": proposal, "observation_id": observation["id"],
                    "decision": "Retained steps bound to the original independent requirements.",
                })
                continue

        if provider is not None and state["control_contract"]["requirements"]:
            request = proposal.get("screenshot_check")
            contract = state["control_contract"]
            if (isinstance(request, dict) and set(proposal) == {"screenshot_check"}
                    and not response.actions and not response.task_complete
                    and contract.get("requested_checks", 0) < 1 and turn + 1 < max_rounds):
                count = request.get("frames", 1)
                count = max(1, min(MAX_FRAMES, count)) if type(count) is int else 1
                state["check"] = {"frames": count, "reason": _short(request.get("reason"))}
                contract["requested_checks"] = contract.get("requested_checks", 0) + 1
                journal.save(state, "screenshot_requested", state["check"])
                continue

            def dispatch(actions, preflight):
                _dispatch(
                    journal, state, actions, execute_batch, observation,
                    preflight=lambda _: preflight(), guarded=True,
                )

            reason = controlled_turn(
                journal, state, observation, response, before, capture, frames[-1], provider,
                dispatch, action_factory, turn + 1 < max_rounds and state["attempted_actions"] < max_actions,
            )
            if reason or state["status"] == "completed":
                return reason
            continue

        request = proposal.get("screenshot_check")
        if isinstance(request, dict) or (
            (response.needs_screenshot or response.loopback_required)
            and not (response.actions or response.task_complete or "step" in proposal or "plan" in proposal)
        ):
            if response.actions or response.task_complete or "step" in proposal or "plan" in proposal:
                return "A screenshot request must be separate from actions, planning and verification."
            count = request.get("frames", 1) if isinstance(request, dict) else 1
            count = max(1, min(MAX_FRAMES, count)) if type(count) is int else 1
            reason = _short(request.get("reason")) if isinstance(request, dict) else _short(response.reason)
            state["check"] = {"frames": count, "reason": reason}
            journal.save(state, "screenshot_requested", state["check"])
            continue

        has_step_result = bool(state["pending"]) or proposal.get("step") is not None
        if has_step_result:
            reason = _reconcile_screenshot_step(journal, state, observation, proposal, response.actions, provider)
            if reason:
                return reason

        if response.task_complete:
            goal_evidence = _evidence(proposal.get("goal"), observation)
            if not response.actions and state["steps"] and not _current(state) and goal_evidence:
                state["status"] = "unverified"
                state["verification"] = {
                    "status": "unavailable", "source": "screenshot_only",
                    "model_claimed_complete": True, "model_evidence": goal_evidence,
                }
                journal.save(state, "screenshot_completion_unverified", state["verification"])
                return "Screenshot evidence alone cannot verify this desktop goal independently."
            return "The completion claim lacked goal evidence or the plan has unfinished steps."

        if "plan" in proposal and not response.actions:
            plan = _install_plan(state, proposal)
            if not plan:
                return "The model did not supply a valid plan or replan."
            state.pop("replan_request", None)
            journal.save(state, "plan_created", plan)
            continue

        if has_step_result:
            continue

        if response.actions:
            step = _current(state)
            if (not step or set(proposal) != {"action_step_id"}
                    or proposal.get("action_step_id") != step["id"]):
                return "An action batch requires an existing active plan step."
            if state["attempted_actions"] + len(response.actions) > max_actions:
                return "The whole-task action limit was reached."
            if turn + 1 == max_rounds:
                return "The observation limit was reached before dispatch; resume to continue."
            previous_attempts=state["attempted_actions"]
            reason = _dispatch_model_batch(
                journal, state, response.actions, observation, frames[-1], capture, provider, before, execute_batch,
            )
            if signature and state['attempted_actions']>previous_attempts:
                state['strict_dispatched']=(state.get('strict_dispatched',[])+[signature])[-50:]
                journal.save(state,'strict_effect_fingerprint',signature)
            if reason:
                return reason
            continue

        return "The model did not propose a plan, action, screenshot check, or valid verification."
    return "The observation limit was reached; resume to continue."


def run_task(
    *, goal, resume_id, analyze, capture, execute_batch, max_rounds, max_actions,
    report=None, database=TASK_DB, provider=None, action_factory=None, model_routing=None, show_progress=False,
):
    with desktop_lock(database), closing(sqlite3.connect(database)) as connection:
        journal = TaskJournal(connection)
        if resume_id:
            state = journal.load(resume_id)
            if state["status"] == "completed":
                if state.get("verification", {}).get("status") == "verified":
                    return state
                state["status"] = "unverified"
                state["pause_reason"] = "This older checkpoint used screenshot-only verification."
                state["verification"] = {"status": "unavailable", "source": "screenshot_only"}
                journal.save(state, "legacy_completion_unverified")
                return state
        else:
            if not goal or not goal.strip() or len(goal) > MAX_GOAL_LENGTH:
                raise ValueError(f"Enter a goal of 1-{MAX_GOAL_LENGTH} characters.")
            state = {
                "id": uuid4().hex, "goal": goal, "status": "ready", "plan_id": None,
                "steps": [], "pending": None, "attempted_actions": 0,
                "last_observation": None, "check": None,
            }
            journal.save(state, "task_created")
        if model_routing:
            state["model_routing"] = state.get("model_routing", {}) | model_routing
        if provider is not None and "control_contract" not in state:
            state["control_contract"] = {
                "requirements": parse_goal(state["goal"]), "scope": None, "guarded_attempts": 0,
            }
        print(f"Task ID {state['id']}", file=sys.stderr, flush=True)
        state["status"] = "running"
        state.pop("pause_reason", None)
        journal.save(state, "task_started")
        try:
            reason = _run(
                journal, state, analyze, capture, execute_batch, max_rounds, max_actions, report,
                provider, action_factory, show_progress,
            )
        except (Exception, KeyboardInterrupt) as exc:
            state["status"] = "paused"
            state["pause_reason"] = _short(str(exc)) or type(exc).__name__
            journal.save(state, "task_interrupted", state["pause_reason"])
            raise
        if reason:
            if state["status"] != "unverified":
                state["status"] = "paused"
            state["pause_reason"] = reason
            journal.save(state, "task_paused", reason)
        return state


def task_status(task_id, database=TASK_DB):
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as connection:
        state = _load_status(connection, task_id)
    if state["status"] == "completed" and state.get("verification", {}).get("status") != "verified":
        state["status"] = "unverified"
        state["verification"] = {"status": "unavailable", "source": "screenshot_only"}
        state["pause_reason"] = "This older checkpoint used screenshot-only verification."
    return state


def _load_status(connection, task_id):
    row = connection.execute("SELECT checkpoint FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if row is None:
        raise ValueError(f"Unknown task ID: {task_id}")
    return json.loads(row[0])

"""Durable task orchestration for the live Windows desktop executor."""

from __future__ import annotations

import json
import os
import hashlib
from dataclasses import replace
import sqlite3
import sys
import time
from contextlib import closing, contextmanager
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .config import TASK_DB
from .control_verifier import CLICK_ACTIONS, CLICK_ROLES, observe, parse_goal, validate_click
from .guarded_task import control_context, controlled_turn
from .imaging import describe_frame_change
from .target_registry import TargetRegistry, stable_click,verified_point
from .progress import track
from .verification import parse_independent_goal, evaluate,parse_workspace_goal,workspace_status,workspace_step_predicate,workspace_stage,workspace_rename_state,workspace_editor_evidence,stable_workspace_editor,workspace_reopen_progress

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
    # Keep the real Windows byte-range lock; enable offline fixture runs on POSIX.
    database.parent.mkdir(parents=True, exist_ok=True)
    with database.with_name("desktop.lock").open("a+b") as lock:
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            acquire = lambda: msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            release = lambda: msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            acquire = lambda: fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            release = lambda: fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        try:
            acquire()
        except OSError as exc:
            raise RuntimeError("Another persistent task is using the desktop.") from exc
        try:
            yield
        finally:
            lock.seek(0)
            release()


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
    elif (state.get("model_routing", {}).get("hybrid") or result != "not_satisfied"
          or not pending or verdict.get("retry_safe") is not True):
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
    hybrid = state.get("model_routing", {}).get("hybrid", False)
    fresh_controls = observe(provider) if hybrid else None
    nav_action=replace(actions[0],action="click") if len(actions)==1 and actions[0].action=="double_click" and state.get("workspace_navigation_target")==actions[0].target else actions[0]
    def verified_editor_input(action,controls,frame):
        # Never generalize this exception to arbitrary editors or nontrivial changes.
        if action.action!='type' and not (action.action=='press' and action.keys==['enter']):return False
        contract=parse_workspace_goal(state['goal'],state.get('model_routing',{}).get('workspace_root'))
        if not contract:return False
        previous=state.get('workspace_editor_evidence')
        current=workspace_editor_evidence(contract,provider,controls,state.get('workspace_editor_origin'))
        return stable_workspace_editor(previous,current,model_frame,frame)
    if fresh != model_frame and not (hybrid and len(actions)==1 and verified_editor_input(actions[0],fresh_controls,fresh)) and not (hybrid and len(actions) == 1 and stable_click(
            provider, observed_controls, fresh_controls, nav_action, model_frame, fresh)):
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
        if action.action not in CLICK_ACTIONS and not hybrid:
            return
        latest = observe(provider)
        if latest.issue or not latest.scope or latest.scope != observed_controls.scope:
            raise ValueError("The active control scope changed before dispatch.")
        if action.action not in CLICK_ACTIONS:
            if hybrid:
                final_frame=capture()
                if final_frame != model_frame and not verified_editor_input(action,latest,final_frame):
                    raise ValueError("Non-click input requires an unchanged frame.")
                if action.action == "type":
                    old_focused = [c.id for c in observed_controls.controls if c.focused]
                    new_focused = [c.id for c in latest.controls if c.focused]
                    if len(old_focused) != 1 or new_focused != old_focused:
                        raise ValueError("Typing requires a stable, independently focused control.")
            return
        if hybrid:
            final_frame = capture()
            stable = (stable_click(provider, observed_controls, latest, nav_action, model_frame, final_frame)
                      if action.action == "click" or (action.action=="double_click" and state.get("workspace_navigation_target")==action.target) else
                      final_frame == model_frame and latest == observed_controls)
            if not stable:
                raise ValueError("Target identity, bounds or visual state changed before dispatch.")
        failure = validate_click(provider, latest, action)
        if failure:
            raise ValueError(failure)

    _dispatch(
        journal, state, actions, execute_batch, observation,
        preflight=preflight if provider is not None else None,
    )
    if (state.get('workspace_stage') in ('edit_file','reopen_verify') and len(actions)==1
            and actions[0].action=='double_click' and actions[0].target==state.get('workspace_navigation_target')
            and state.get('pending') and all(e['receipt']=='dispatched' for e in state['pending']['entries'])):
        state['workspace_editor_origin']=observed_controls.scope
        if state.get('workspace_stage')=='reopen_verify' and state.get('workspace_returned_after_save'):
            state['workspace_reopen_pending']=True
        journal.save(state,'workspace_editor_open_dispatched',{'origin_scope':observed_controls.scope})
    if state["pending"] is None:
        state["last_observation"]["executor_feedback"] = (
            "The executor rejected the batch. Check the exact visible control name and coordinates."
        )
        journal.save(state, "action_feedback", state["last_observation"])
        if hybrid:
            # A rejected proposal made no effect. Never try it again indefinitely.
            key=_encode([(a.action,a.target,a.screen_coordinates,a.text,a.keys) for a in actions])
            previous=state.get('rejected_effect',{})
            count=previous.get('count',0)+1 if previous.get('key')==key else 1
            state['rejected_effect']={'key':key,'count':count}
            if count>=2:
                state['last_observation']['executor_feedback']='Repeated rejected effect; choose a different supported action or replan. No input dispatched.'
                if state.get('replan_requests',0)>=2:return 'Repeated rejected effect after bounded replanning; stopped safely.'
                state['replan_requests']=state.get('replan_requests',0)+1
                state['replan_request']='Previous action was rejected twice by independent target/freshness validation. Use a distinct safe route, not the same click.'
                journal.save(state,'rejected_effect_replan',state['replan_request'])
            return None
        if provider is None:
            return "The executor rejected the batch before dispatch."
    return None


class _RoundEngine:
    """Single shared stage machine; graph and legacy drivers use the same guards.

    Transient screenshot bytes, provider objects, and proposals live here only.
    The existing SQLite task journal is authoritative for durable side effects.
    """
    def __init__(self,journal,state,analyze,capture,execute_batch,max_rounds,max_actions,report,provider,action_factory,show_progress):
        self.journal,self.state,self.analyze,self.capture,self.execute_batch=journal,state,analyze,capture,execute_batch
        self.max_rounds,self.max_actions,self.report,self.provider,self.action_factory,self.show_progress=max_rounds,max_actions,report,provider,action_factory,show_progress
        self.hybrid=state.get("model_routing",{}).get("hybrid",False)
        self.independent=parse_independent_goal(state["goal"]) if self.hybrid else None
        self.workspace_contract=parse_workspace_goal(state["goal"],state.get("model_routing",{}).get("workspace_root")) if self.hybrid else None
        if self.independent and self.independent["kind"]=="field_value" and hasattr(provider,"value_target"):
            provider.value_target=self.independent["name"]
        self.turn=-1
        self.phase=None
        self.reason=None

    def stop(self,reason):
        self.reason=reason
        return "finish"

    def observe(self):
        self.turn += 1
        if self.turn>=self.max_rounds:return self.stop("The observation limit was reached; resume to continue.")
        journal,state,analyze,capture,execute_batch,max_rounds,max_actions,report,provider,action_factory,show_progress=(self.journal,self.state,self.analyze,self.capture,self.execute_batch,self.max_rounds,self.max_actions,self.report,self.provider,self.action_factory,self.show_progress)
        hybrid,independent,workspace_contract=self.hybrid,self.independent,self.workspace_contract
        turn=self.turn
        rename=None
        context = _context(state)
        phase = context["phase"]
        if workspace_contract:
            context["artifact_progress"]={"workspace":workspace_contract["root"],"folder":workspace_contract["folder"],"file":workspace_contract["file"],**workspace_status(workspace_contract)}
        journal.save(state, "round_started", {"round": turn + 1, "phase": phase})
        # Write before the first capture, including on multi-frame rounds.
        if show_progress:
            print(f"Round {turn + 1}/{max_rounds} starting ({phase}).", file=sys.stderr, flush=True)
        graph_scope=None
        if state.get("model_routing",{}).get("langgraph"):
            # Before any screenshot/model call, require the pinned foreground
            # scope, except independently verified workspace open/return.
            first=observe(provider)
            if not first or first.issue or not first.scope:
                return self.stop("LangGraph foreground UI Automation scope unavailable.")
            old=state.get("graph_scope")
            if old and first.scope!=old:
                pending=state.get("pending") or {}
                entries=pending.get("entries",[])
                confirmed=bool(entries and all(e["receipt"]=="dispatched" for e in entries))
                last=entries[-1]["action"] if confirmed else {}
                allowed=False
                if workspace_contract and confirmed:
                    opened=workspace_editor_evidence(workspace_contract,provider,first,state.get("workspace_editor_origin"))
                    directory=provider.foreground_directory() if callable(getattr(provider,"foreground_directory",None)) else None
                    target=Path(workspace_contract["root"])/workspace_contract["folder"]
                    allowed=bool(opened and last.get("action")=="double_click" and last.get("target")==state.get("workspace_navigation_target"))
                    allowed=allowed or bool(state.get("workspace_saved_observed") and directory and Path(directory)==target and (last.get("keys")==["ctrl","w"] or (last.get("target") or "").casefold()=="close"))
                if not allowed:return self.stop("LangGraph foreground changed outside the independently authorized workspace transition; restore the task window before resuming.")
                journal.save(state,"graph_scope_transition",{"from":old,"to":first.scope})
            state["graph_scope"]=graph_scope=first.scope
        frames, timestamps = _capture_round(state, capture, show_progress)

        before = observe(provider) if provider is not None else None
        if graph_scope and (not before or before.issue or before.scope!=graph_scope):
            return self.stop("LangGraph foreground changed during capture; no model request or dispatch.")
        if before is not None:
            context["control_evidence"] = control_context(state, before)
            if callable(getattr(provider,"foreground_hints",None)):
                hint=provider.foreground_hints()
                if isinstance(hint,str):context["application_hints"]=hint
        editor=None
        if workspace_contract:
            editor=workspace_editor_evidence(workspace_contract,provider,before,state.get('workspace_editor_origin'))
            if editor:
                context['artifact_progress']['editor_content']={'present_required':editor['present_required'],'all_content_present':editor['all_content_present']}
            directory=provider.foreground_directory() if callable(getattr(provider,'foreground_directory',None)) else None
            if not isinstance(directory,str):directory=None
            stage=workspace_stage(workspace_contract,workspace_status(workspace_contract),directory)
            context['artifact_progress'].update(stage)
            rename=workspace_rename_state(workspace_contract,directory,before) if stage['stage']=='create_file' else None
            if rename:
                context['artifact_progress']['inline_rename']=rename
                context['artifact_progress']['next_required']='The file is still in an inline RENAME edit, not saved to disk under the requested name. Use the exact expected_input; then press Enter to commit. Do not click or open the file before the disk confirms its name.'
            state['workspace_stage']=stage['stage']
            state['workspace_editor_evidence']=editor
            if editor and not editor['all_content_present']:
                context['artifact_progress']['next_required']='Continue entering missing required content. The editor evidence lists strings already typed; do not repeat them. Use Enter to separate lines. Save only after all required content is present.'
            elif editor and editor['all_content_present'] and not context['artifact_progress']['required_content_present']:
                context['artifact_progress']['next_required']='All required editor text is present but not saved. Use Ctrl+S and verify on disk; do not retype.'
            reopened=workspace_reopen_progress(state,workspace_status(workspace_contract),editor,stage['inside_target_folder'])
            context['artifact_progress']['reopened_after_saved']=reopened
            if editor and context['artifact_progress']['required_content_present'] and not reopened:
                context['artifact_progress']['next_required']='Required content is saved. Close only the exact document, then reopen it from the authorized folder and verify content.'
            if reopened and workspace_contract.get('reopen_required') and workspace_contract['required']:
                state['status']='completed';state['pending']=None
                file_path=str(Path(workspace_contract['root'])/workspace_contract['folder']/workspace_contract['file'])
                state['verification']={'source':'workspace_filesystem_and_editor','status':'verified','reopened':True}
                state['goal_evidence']=state['verification'];state['answer']='Saved and independently verified after reopening: '+file_path
                journal.save(state,'workspace_goal_independently_verified',state['verification']);return self.stop(None)
            step=_current(state)
            if step and not state.get('pending') and workspace_step_predicate(workspace_contract,step['objective'],workspace_status(workspace_contract),editor) is True:
                step['evidence']={'detail':'Independent named workspace artifact already established.','source':'workspace_filesystem'}
                journal.save(state,'workspace_existing_milestone_verified',{'step_id':step['id'],'artifact_progress':context['artifact_progress']})
                return "observe"
        registry = None
        if hybrid:
            if before is None or before.issue or not before.scope:
                return self.stop("Hybrid execution requires an available foreground UI Automation scope.")
            if independent:
                if independent["kind"] == "field_value":
                    state.setdefault("independent_scope", before.scope)
                    if before.scope != state["independent_scope"]:
                        return self.stop("Independent field goal lost its original window scope.")
                result = evaluate(independent, before, state.get("independent_scope"))
                context["independent_verification"] = result
                state["verification"] = result
                if result["status"] == "verified":
                    state["status"] = "completed"
                    state["pending"] = None
                    state["goal_evidence"] = result
                    state["answer"] = "The requested outcome was independently verified."
                    journal.save(state, "independent_goal_verified", result)
                    return self.stop(None)
            repeated = track(state, before)
            context["progress_feedback"] = {"unchanged_rounds": repeated,
                                             "note": "Do not repeat dispatched effects; inspect or replan."}
            if repeated >= 3 and state["check"] and not state["pending"]:
                return self.stop("Repeated observation without semantic progress; stopped for inspection.")
            if phase == "act":
                objective = (context["current_step"] or {}).get("objective", "")
                registry = TargetRegistry(before, frames[-1][1], state["goal"] + " " + objective)
                context["target_registry"] = registry.context()
        self.context,self.phase,self.frames,self.timestamps,self.before,self.editor,self.rename,self.registry=(context,phase,frames,timestamps,before,editor,rename,registry)
        return {"plan":"plan","replan":"recovery_plan","act":"ground","verify":"verify","goal":"verify"}[phase]

    def infer(self):
        self.response=self.analyze(self.state["goal"],self.frames,self.context)
        return "validate"

    def validate(self):
        journal,state,analyze,capture,execute_batch,max_rounds,max_actions,report,provider,action_factory,show_progress=(self.journal,self.state,self.analyze,self.capture,self.execute_batch,self.max_rounds,self.max_actions,self.report,self.provider,self.action_factory,self.show_progress)
        hybrid,independent,workspace_contract=self.hybrid,self.independent,self.workspace_contract
        turn=self.turn
        context,phase,frames,timestamps,before,editor,rename,registry=(self.context,self.phase,self.frames,self.timestamps,self.before,self.editor,self.rename,self.registry)
        response=self.response
        if hybrid and any(a.element_id for a in response.actions):
            try:
                if registry is None:
                    raise ValueError("Target IDs are only valid in the current action observation.")
                response.actions = [registry.resolve(a,provider,before) for a in response.actions]
            except ValueError as exc:
                return self.stop(str(exc))
        if workspace_contract and response.actions and len(response.actions)==1:
            a=response.actions[0];stage=state.get('workspace_stage');folder=workspace_contract['folder'].casefold();target=(a.target or '').casefold()
            rejection=None
            if editor and a.action=='type' and a.text in editor['present_required']:
                rejection='That exact requested text is already present in the verified editor. Do not type it again.'
            if stage=='enter_folder':
                if a.action in ('click','double_click') and target==folder:
                    # A model-selected exact existing folder in a user-authorized navigation
                    # stage is an open intent, not another New-folder operation.
                    matches=before.named(a.target,CLICK_ROLES) if before else []
                    point=verified_point(provider,before,matches[0]) if len(matches)==1 else None
                    if point is None:
                        return self.stop('No independently verified hit point in the exact existing workspace folder.')
                    info=frames[-1][1]
                    response.actions=[replace(a,action='double_click',screen_coordinates=point,coordinates={'x':point['x']-info.offset_x,'y':point['y']-info.offset_y})]
                    state['workspace_navigation_target']=a.target
                    journal.save(state,'workspace_navigation_adapted',{'target':a.target,'from':'click','to':'double_click'})
                elif (a.action in CLICK_ACTIONS and target not in (folder,)) or a.action=='type' or a.action=='hotkey' and a.keys==['ctrl','shift','n']:
                    rejection='Existing target folder must be opened before any file creation; do not click New or create another folder.'
            elif stage in ('edit_file','reopen_verify') and stage and context['artifact_progress']['inside_target_folder'] and a.action in ('click','double_click') and target in (workspace_contract['file'].casefold(),Path(workspace_contract['file']).stem.casefold()):
                # The exact file already exists in the authorized Explorer directory;
                # the display label may omit its extension. Require a unique UIA row.
                labels={workspace_contract['file'].casefold(),Path(workspace_contract['file']).stem.casefold()}
                matches=[c for c in before.controls if c.role=='ListItem' and c.name.casefold() in labels] if before else []
                point=verified_point(provider,before,matches[0]) if len(matches)==1 else None
                if point is None:return self.stop('No independently verified hit point for exact existing workspace file.')
                info=frames[-1][1]
                response.actions=[replace(a,action='double_click',target=matches[0].name,screen_coordinates=point,coordinates={'x':point['x']-info.offset_x,'y':point['y']-info.offset_y})]
                state['workspace_navigation_target']=matches[0].name
                journal.save(state,'workspace_navigation_adapted',{'target':matches[0].name,'from':a.action,'to':'double_click','artifact':'file'})
            elif stage=='create_file' and rename and a.action=='type' and (a.text or '').casefold()==workspace_contract['file'].casefold() and rename['extension_hidden']:
                response.actions=[replace(a,text=rename['expected_input'])]
                journal.save(state,'workspace_rename_extension_adapted',{'reason':'Visible extension is hidden; existing suffix is preserved.'})
            elif stage=='create_file' and rename and rename['ready_to_confirm'] and a.action in ('click','double_click') and target in (rename['expected_input'].casefold(),workspace_contract['file'].casefold()):
                response.actions=[replace(a,action='press',target=None,coordinates=None,screen_coordinates=None,element_id=None,keys=['enter'])]
                journal.save(state,'workspace_rename_commit_adapted',{'reason':'Exact requested filename in focused inline rename; commit before opening.'})
            elif stage=='create_file' and ((a.action in CLICK_ACTIONS and target=='folder') or (a.action=='type' and (a.text or '').casefold()==folder) or (a.action=='hotkey' and a.keys==['ctrl','shift','n'])):
                rejection='Named folder already exists. Use New > Text Document, not Folder or repeated folder creation.'
            if rejection:
                state['last_observation']={'executor_feedback':rejection};state['workspace_stage_rejections']=state.get('workspace_stage_rejections',0)+1
                journal.save(state,'workspace_stage_rejected',{'reason':rejection,'action':asdict(a)})
                if state['workspace_stage_rejections']>=3:return self.stop('Repeated action conflicts with independently established workspace stage.')
                return "observe"
            state['workspace_stage_rejections']=0
        strict=bool(state.get('model_routing',{}).get('strict_contract'))
        if strict and provider is not None and len(response.actions)>1:
            return self.stop('Strict live mode requires a fresh observation after each action; no batch dispatched.')
        if strict and response.actions:
            # Fingerprint exact model frame and proposed effect. Never replay the same
            # effect on unchanged visual evidence after a dispatched/ambiguous batch.
            signature=hashlib.sha256(frames[-1][0]+_encode([{k:v for k,v in asdict(a).items() if k not in ('target','found','element_id')} for a in response.actions]).encode()).hexdigest()
            if signature in state.get('strict_dispatched',[]):
                return self.stop('Repeated action on unchanged evidence; stopped rather than risk duplicate dispatch.')
        else:signature=None
        proposal = response.task_state
        observation = _record_observation(journal, state, response, proposal, context, timestamps)
        if report is not None:
            report(response, state)

        if strict and 'blocked' in proposal and not response.actions:
            return self.stop('Model blocked: '+_short(proposal['blocked']))
        if context["split_routing"] and phase in ("plan", "replan") and (response.actions or response.task_complete):
            return self.stop("A planning turn cannot dispatch actions or declare completion.")

        if context["split_routing"] and phase in ("act", "goal"):
            if "plan" in proposal:
                return self.stop("The executor must request a replan instead of replacing the plan.")
            if "request_replan" in proposal:
                reason = _short(proposal["request_replan"])
                if not reason or set(proposal) != {"request_replan"} or response.actions or response.task_complete:
                    return self.stop("A replan request must be separate from actions and verification.")
                if state.get("model_routing",{}).get("langgraph") and state.get("semantic_progress",{}).get("unchanged_rounds",0)<2 and state.get("rejected_effect",{}).get("count",0)<2:
                    state["check"]={"frames":1,"reason":"Collect fresh evidence before requesting recovery."}
                    journal.save(state,"graph_replan_deferred",{"reason":"No independent repeated failure yet."})
                    return "observe"
                if state.get("replan_requests", 0) >= 2:
                    return self.stop("The task reached its replan limit.")
                state["replan_requests"] = state.get("replan_requests", 0) + 1
                state["replan_request"] = reason
                journal.save(state, "replan_requested", reason)
                return "observe"

        if phase == "replan":
            if "plan" not in proposal:
                return self.stop("The planner did not provide a replacement plan.")
            if provider is not None and state["control_contract"]["requirements"]:
                state.pop("replan_request", None)
                journal.save(state, "guarded_replan_reviewed", {
                    "proposal": proposal, "observation_id": observation["id"],
                    "decision": "Retained steps bound to the original independent requirements.",
                })
                return "observe"

        self.response,self.proposal,self.observation,self.signature=response,proposal,observation,signature
        return "guarded_dispatch" if provider is not None and state["control_contract"]["requirements"] else "transition"

    def guarded_dispatch(self):
        journal,state,analyze,capture,execute_batch,max_rounds,max_actions,report,provider,action_factory,show_progress=(self.journal,self.state,self.analyze,self.capture,self.execute_batch,self.max_rounds,self.max_actions,self.report,self.provider,self.action_factory,self.show_progress)
        hybrid,independent,workspace_contract=self.hybrid,self.independent,self.workspace_contract
        turn=self.turn
        context,phase,frames,timestamps,before,editor,rename,registry=(self.context,self.phase,self.frames,self.timestamps,self.before,self.editor,self.rename,self.registry)
        response=self.response
        proposal,observation,signature=self.proposal,self.observation,self.signature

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
                return "observe"

            def dispatch(actions, preflight, executor=execute_batch):
                _dispatch(
                    journal, state, actions, executor, observation,
                    preflight=lambda _: preflight(), guarded=True,
                )

            reason = controlled_turn(
                journal, state, observation, response, before, capture, frames[-1], provider,
                dispatch, action_factory, turn + 1 < max_rounds and state["attempted_actions"] < max_actions,
            )
            if reason or state["status"] == "completed":
                return self.stop(reason)
            return "observe"

        return self.stop("Guarded dispatch did not establish a route.")

    def transition(self):
        journal,state,analyze,capture,execute_batch,max_rounds,max_actions,report,provider,action_factory,show_progress=(self.journal,self.state,self.analyze,self.capture,self.execute_batch,self.max_rounds,self.max_actions,self.report,self.provider,self.action_factory,self.show_progress)
        hybrid,independent,workspace_contract=self.hybrid,self.independent,self.workspace_contract
        turn=self.turn
        context,phase,frames,timestamps,before,editor,rename,registry=(self.context,self.phase,self.frames,self.timestamps,self.before,self.editor,self.rename,self.registry)
        response=self.response
        proposal,observation,signature=self.proposal,self.observation,self.signature
        request = proposal.get("screenshot_check")
        if isinstance(request, dict) or (
            (response.needs_screenshot or response.loopback_required)
            and not (response.actions or response.task_complete or "step" in proposal or "plan" in proposal)
        ):
            if response.actions or response.task_complete or "step" in proposal or "plan" in proposal:
                return self.stop("A screenshot request must be separate from actions, planning and verification.")
            count = request.get("frames", 1) if isinstance(request, dict) else 1
            count = max(1, min(MAX_FRAMES, count)) if type(count) is int else 1
            reason = _short(request.get("reason")) if isinstance(request, dict) else _short(response.reason)
            state["check"] = {"frames": count, "reason": reason}
            journal.save(state, "screenshot_requested", state["check"])
            return "observe"

        has_step_result = bool(state["pending"]) or proposal.get("step") is not None
        if has_step_result and workspace_contract and proposal.get('step') and not response.actions:
            step=_current(state);pending=state.get('pending')
            outcome=workspace_step_predicate(workspace_contract,step['objective'],workspace_status(workspace_contract),editor) if step else None
            if outcome is not None and pending and all(e['receipt']=='dispatched' for e in pending['entries']):
                if not outcome:
                    # The named artifact is independently missing/incomplete. A prior action
                    # did dispatch, so preserve its receipts/fingerprint and allow a distinct
                    # continuation on fresh evidence, not replay of the same action.
                    state['pending']=None
                    state['last_observation']['executor_feedback']='Independent artifact or editor predicate not satisfied. Continue with a distinct action on the current UI; do not claim completion or repeat the dispatched action.'
                    journal.save(state,'workspace_artifact_incomplete',{'batch_id':pending['id'],'status':workspace_status(workspace_contract),'step_id':step['id']})
                    return "observe"
                proposal['step']['result']='satisfied';proposal['step']['evidence']='Independent artifact or editor predicate verified for named artifact.'
        if has_step_result:
            reason = _reconcile_screenshot_step(journal, state, observation, proposal, response.actions, provider)
            if reason:
                return self.stop(reason)

        if response.task_complete:
            if independent:
                state["status"] = "unverified"
                return self.stop("Model claimed completion but the independent outcome is not established.")
            goal_evidence = _evidence(proposal.get("goal"), observation)
            if not response.actions and state["steps"] and not _current(state) and goal_evidence:
                state["status"] = "unverified"
                state["verification"] = {
                    "status": "unavailable", "source": "screenshot_only",
                    "model_claimed_complete": True, "model_evidence": goal_evidence,
                }
                journal.save(state, "screenshot_completion_unverified", state["verification"])
                return self.stop("Screenshot evidence alone cannot verify this desktop goal independently.")
            return self.stop("The completion claim lacked goal evidence or the plan has unfinished steps.")

        if "plan" in proposal and not response.actions:
            plan = _install_plan(state, proposal)
            if not plan:
                return self.stop("The model did not supply a valid plan or replan.")
            state.pop("replan_request", None)
            journal.save(state, "plan_created", plan)
            return "observe"

        if has_step_result:
            return "observe"

        return "dispatch" if response.actions else self.stop("The model did not propose a plan, action, screenshot check, or valid verification.")

    def dispatch(self):
        journal,state,analyze,capture,execute_batch,max_rounds,max_actions,report,provider,action_factory,show_progress=(self.journal,self.state,self.analyze,self.capture,self.execute_batch,self.max_rounds,self.max_actions,self.report,self.provider,self.action_factory,self.show_progress)
        hybrid,independent,workspace_contract=self.hybrid,self.independent,self.workspace_contract
        turn=self.turn
        context,phase,frames,timestamps,before,editor,rename,registry=(self.context,self.phase,self.frames,self.timestamps,self.before,self.editor,self.rename,self.registry)
        response=self.response
        proposal,observation,signature=self.proposal,self.observation,self.signature
        if response.actions:
            step = _current(state)
            if (not step or set(proposal) != {"action_step_id"}
                    or proposal.get("action_step_id") != step["id"]):
                return self.stop("An action batch requires an existing active plan step.")
            if state["attempted_actions"] + len(response.actions) > max_actions:
                return self.stop("The whole-task action limit was reached.")
            if turn + 1 == max_rounds:
                return self.stop("The observation limit was reached before dispatch; resume to continue.")
            previous_attempts=state["attempted_actions"]
            reason = _dispatch_model_batch(
                journal, state, response.actions, observation, frames[-1], capture, provider, before, execute_batch,
            )
            if signature and state['attempted_actions']>previous_attempts:
                state['strict_dispatched']=(state.get('strict_dispatched',[])+[signature])[-50:]
                journal.save(state,'strict_effect_fingerprint',signature)
            if reason:
                return self.stop(reason)
            return "observe"

        return self.stop("The model did not propose a valid action.")

    def step(self,stage):
        if self.state.get("model_routing",{}).get("langgraph") and stage in ("guarded_dispatch","dispatch"):
            current=observe(self.provider)
            if not current or current.issue or current.scope!=self.state.get("graph_scope"):
                return self.stop("LangGraph foreground changed before guarded capture or dispatch; restore the task window.")
        if stage in ("plan","recovery_plan","ground","verify"):
            return self.infer()
        return getattr(self,stage)()


def _run(
    journal, state, analyze, capture, execute_batch, max_rounds, max_actions, report, provider,
    action_factory, show_progress,
):
    engine=_RoundEngine(journal,state,analyze,capture,execute_batch,max_rounds,max_actions,report,provider,action_factory,show_progress)
    if state.get("model_routing",{}).get("langgraph"):
        from .graph_orchestrator import run_graph
        return run_graph(engine)
    stage="observe"
    while stage!="finish":
        stage=engine.step(stage)
    return engine.reason


def run_task(
    *, goal, resume_id, analyze, capture, execute_batch, max_rounds, max_actions,
    report=None, database=TASK_DB, provider=None, action_factory=None, model_routing=None, show_progress=False,
):
    with desktop_lock(database), closing(sqlite3.connect(database,check_same_thread=False)) as connection:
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
            old_hybrid = state.get("model_routing", {}).get("hybrid", False)
            old_graph=state.get("model_routing",{}).get("langgraph",False)
            if resume_id and model_routing.get("langgraph",old_graph)!=old_graph:
                raise ValueError("Start a new task to change LangGraph orchestration mode.")
            if resume_id and model_routing.get("hybrid", old_hybrid) != old_hybrid:
                raise ValueError("Start a new task to change hybrid execution mode.")
            state["model_routing"] = state.get("model_routing", {}) | model_routing
        if state.get("model_routing",{}).get("langgraph"):
            routing=state["model_routing"]
            if not routing.get("planner") or not routing.get("executor") or routing["planner"]==routing["executor"]:
                raise ValueError("LangGraph needs distinct explicit local planner and grounding model routes.")
            routing["hybrid"]=True
            if provider is None:raise ValueError("LangGraph requires a guarded foreground UI Automation provider.")
        if state.get("model_routing", {}).get("native_patterns") and not state.get("model_routing", {}).get("hybrid"):
            raise ValueError("Native guarded patterns require hybrid mode.")
        if state.get("model_routing", {}).get("hybrid"):
            state["model_routing"].update(strict_contract=True, live_single_action=True)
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

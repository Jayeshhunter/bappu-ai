"""Orchestrate goal checks backed by a foreground control provider."""

from dataclasses import replace

from .control_verifier import assess, clickable_for, confirm_point, observe
from .target_registry import stable_click


def contract_plan(state):
    from uuid import uuid4

    contract = state["control_contract"]
    state["plan_id"] = uuid4().hex
    state["steps"] = [
        {
            "id": uuid4().hex[:12],
            "requirement_id": requirement["id"],
            "objective": (
                f"Open {requirement['name']}" if requirement["kind"] == "visible"
                else f"Turn {'on' if requirement['expected'] else 'off'} {requirement['name']}"
            ),
            "check": (
                f"Visible container named {requirement['name']}" if requirement["kind"] == "visible"
                else f"UI Automation reports {requirement['name']} is {'on' if requirement['expected'] else 'off'}"
            ),
        }
        for requirement in contract["requirements"] if requirement["kind"] != "protected"
    ]


def contract_checks(state, snapshot):
    contract = state["control_contract"]
    guarded = state["attempted_actions"] == contract["guarded_attempts"]
    return [assess(item, snapshot, guarded) for item in contract["requirements"]]


def control_context(state, snapshot):
    results = contract_checks(state, snapshot)
    if not results:
        return {"status": "unavailable" if snapshot.issue else "available",
                "detail": snapshot.issue or "No exact independent predicate for this goal."}
    controls = []
    for req in state["control_contract"]["requirements"]:
        item = clickable_for(req, snapshot) if req["kind"] != "protected" else None
        if item:
            controls.append({"name": item.name, "role": item.role, "desktop_bounds": item.bounds})
    return {
        "status": "unavailable" if snapshot.issue else "available",
        "predicates": [
            {key: result[key] for key in ("name", "predicate", "expected", "status", "detail")}
            for result in results
        ],
        "actionable_controls": controls,
        "note": "Use the observation's coordinate units for model actions.",
    }


def _feedback(journal, state, observation, reason, kind, **detail):
    state["last_observation"]["executor_feedback"] = reason
    journal.save(state, kind, {"observation_id": observation["id"], "reason": reason, **detail})


def _unverified(state, reason):
    state["status"] = "unverified"
    return reason


def controlled_turn(
    journal, state, observation, response, before, capture, frame, provider, dispatch,
    action_factory, can_dispatch,
):
    """Execute one independently guarded turn. No knowledge of fixture or app names."""
    contract = state["control_contract"]
    fresh_frame = capture()
    after = observe(provider)
    hybrid = state.get("model_routing", {}).get("hybrid", False)
    stable = (hybrid and len(response.actions) == 1
              and stable_click(provider, before, after, response.actions[0], frame, fresh_frame))
    if ((fresh_frame != frame and not stable) or before.scope != after.scope
            or contract_checks(state, before) != contract_checks(state, after)):
        _feedback(journal, state, observation, "Screen or control state changed during inference. Observe again.",
                  "stale_control_observation")
        return None

    results = contract_checks(state, after)
    state["verification"] = {
        "source": "control_provider", "status": "pending", "observation_id": observation["id"],
        "conditions": results, "model_claimed_complete": response.task_complete,
    }
    if after.issue or after.scope is None:
        state["verification"]["status"] = "unavailable"
        return _unverified(state, after.issue or "No active UI Automation window.")
    if contract["scope"] is None:
        contract["scope"] = after.scope
    if after.scope != contract["scope"]:
        state["verification"]["status"] = "stale_scope"
        return _unverified(state, "The foreground window no longer matches the guarded task window.")

    by_id = {result["requirement_id"]: result for result in results}
    protected = [result for result in results if result["predicate"] == "protected"]
    if any(result["status"] != "verified" for result in protected):
        state["verification"]["status"] = "unavailable"
        return _unverified(state, "The protected control or its guarded input history could not be established.")

    if response.task_complete and any(result["status"] != "verified" for result in results):
        _feedback(journal, state, observation, "Completion claim disagrees with the independent goal check.",
                  "model_completion_rejected", conditions=results)

    if not state["plan_id"] or any("requirement_id" not in step for step in state["steps"]):
        if state["pending"]:
            return _unverified(state, "An older pending batch has no independently bound step. Inspect it before continuing.")
        contract_plan(state)
        journal.save(state, "control_plan", {
            "observation_id": observation["id"], "plan_id": state["plan_id"],
            "requirements": contract["requirements"], "model_plan": response.task_state.get("plan"),
        })
        return None

    step = next((item for item in state["steps"] if "evidence" not in item), None)
    if step is not None and by_id[step["requirement_id"]]["status"] == "verified":
        result = by_id[step["requirement_id"]]
        verdict = response.task_state.get("step")
        if isinstance(verdict, dict) and verdict.get("result") in ("not_satisfied", "uncertain"):
            _feedback(journal, state, observation, "The control provider established the step independently.",
                      "model_step_disagreed", condition=result, model_result=verdict["result"])
        step["evidence"] = {
            "source": "control_provider", "detail": result["detail"],
            "observation_id": observation["id"], "condition": result,
        }
        state["pending"] = None
        journal.save(state, "control_step_verified", step["evidence"])
        if any("evidence" not in item for item in state["steps"]):
            return None
        step = None

    if step is None:
        if any(result["status"] != "verified" for result in results):
            state["verification"]["status"] = "mismatch"
            return _unverified(state, "A previously established independent goal condition no longer holds.")
        state["status"] = "completed"
        state["verification"]["status"] = "verified"
        state["goal_evidence"] = state["verification"]
        state["answer"] = "The requested conditions were independently verified."
        journal.save(state, "goal_verified", state["verification"])
        return None

    requirement = next(item for item in contract["requirements"] if item["id"] == step["requirement_id"])
    result = by_id[requirement["id"]]
    pending = state["pending"]
    if pending:
        if all(item["receipt"] == "queued" for item in pending["entries"]):
            state["pending"] = None
            journal.save(state, "unused_batch_discarded", pending["id"])
            return None
        # Delayed or ambiguous effects are checked again without replay.
        waits = pending.get("control_waits", 0) + 1
        pending["control_waits"] = waits
        _feedback(journal, state, observation, f"Pending batch outcome: {result['detail']} No replay.",
                  "pending_control_unconfirmed", condition=result)
        if waits < 2:
            return None
        state["verification"]["status"] = result["status"]
        return _unverified(state, "The pending action did not produce independently provable state. No replay was sent.")

    control = clickable_for(requirement, after) if result["status"] == "mismatch" else None
    if not control:
        state["verification"]["status"] = result["status"]
        return _unverified(state, f"{requirement['name']}: {result['detail']}")

    if not can_dispatch:
        return "The action or observation limit was reached before guarded dispatch."

    proposal = response.actions
    action = None
    source = "independent_recovery"
    reason = "The model did not supply one click for the active independent step."
    if (len(proposal) == 1 and proposal[0].action == "click" and proposal[0].found
            and proposal[0].screen_coordinates and not response.task_complete
            and response.task_state == {"action_step_id": step["id"]}):
        candidate = proposal[0]
        matches_label = not candidate.target or candidate.target.strip().casefold() == control.name.strip().casefold()
        if not matches_label:
            reason = "The proposed label differs from the active independent control."
        else:
            point_accepted, error = confirm_point(provider, after, control, candidate.screen_coordinates)
            if point_accepted:
                action = replace(candidate, target=control.name)
                source, reason = "model_point", "Model point resolved to the intended control."
            else:
                reason = error

    if action is None:
        center = control.center()
        _, image_info = frame
        # A fallback target must be on the submitted monitor.
        if not (image_info.offset_x <= center["x"] < image_info.offset_x + image_info.width
                and image_info.offset_y <= center["y"] < image_info.offset_y + image_info.height):
            return _unverified(state, "The intended control center is outside the captured monitor.")
        accepted, error = confirm_point(provider, after, control, center)
        if not accepted:
            _feedback(journal, state, observation, error, "control_target_rejected", control=control.id)
            return _unverified(state, error)
        action = action_factory(control.name, center, image_info)

    def preflight():
        latest = observe(provider)
        candidates = clickable_for(requirement, latest)
        if (latest.issue or latest.scope != after.scope or candidates != control
                or contract_checks(state, latest) != results):
            raise ValueError("Control state, identity, scope or bounds changed before dispatch.")
        if any(
            item.contains(action.screen_coordinates)
            for item in latest.controls if item.id in {entry["control_id"] for entry in protected}
        ):
            raise ValueError("The point overlaps a protected control.")
        if hybrid and not stable_click(provider, after, latest, action, fresh_frame, capture()):
            raise ValueError("Guarded target visual state changed before dispatch.")
        confirmed, failure = confirm_point(provider, latest, control, action.screen_coordinates)
        if not confirmed:
            raise ValueError(failure)

    _feedback(
        journal, state, observation, reason, "control_action_selected",
        source=source, condition=result, selected_point=action.screen_coordinates,
        control={"id": control.id, "name": control.name, "bounds": control.bounds},
    )
    native = state.get("model_routing", {}).get("native_patterns", False)
    if native and callable(getattr(provider, "perform", None)):
        # This is only for exact goal-bound toggles/invokers, never generic model input.
        operation = "toggle" if requirement["kind"] == "toggle" else "invoke"
        journal.save(state, "native_pattern_selected", {"operation": operation, "control_id": control.id})
        def execute_native(actions, *, checkpoint):
            checkpoint(0, "in_flight")
            provider.perform(actions[0], control, after.scope, operation)
            checkpoint(0, "dispatched")
        dispatch([action], preflight, execute_native)
    else:
        dispatch([action], preflight)
    return None

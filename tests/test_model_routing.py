"""Check routing and durable replans without model calls or desktop input."""

import tempfile
import unittest
from pathlib import Path

from bappu.desktop_protocol import task_response_schema
from tests.desktop_fixture import Desktop, SimulatedCrash, click, reply, OPEN
from bappu.agent import ScreenAgent
from bappu.task_runner import run_task, task_status


class ModelRoutingTests(unittest.TestCase):
    def test_all_phases_and_saved_configuration(self):
        configured = {"planner": "saved-planner", "executor": "saved-executor"}
        for transport in ("http", "websocket"):
            with ScreenAgent(model="base", planner_model="new-planner", transport=transport) as agent:
                for phase in ("plan", "replan", "act", "verify", "goal"):
                    context = {"phase": phase, "model_routing": configured}
                    self.assertEqual(agent.model_for_context(context), configured[
                        "planner" if phase in ("plan", "replan") else "executor"
                    ])
                self.assertEqual(agent.model_for_context(None), "base")
        with ScreenAgent(model="single") as agent:
            self.assertEqual(agent.model_for_context({"phase": "replan"}), "single")

    def test_schema_separates_replan_request_from_plan_response(self):
        context = {"phase": "act", "current_step": {"id": "step"}, "upcoming": [{}], "split_routing": True}
        for phase, field in (("act", "request_replan"), ("goal", "request_replan"), ("replan", "plan")):
            context["phase"] = phase
            variants = task_response_schema(context, 1000, 1000, 1)["anyOf"]
            schemas = [variant["properties"] for variant in variants]
            requested = [schema for schema in schemas if field in schema["task_state"]["properties"]]
            self.assertTrue(requested)
            self.assertTrue(all(schema["actions"]["maxItems"] == 0 for schema in requested))
            if phase != "replan":
                self.assertFalse(any("plan" in schema["task_state"]["properties"] for schema in schemas))

    def test_replan_persists_across_resume_and_execution_uses_other_model(self):
        settings = {"planner": "plan-model", "executor": "action-model", "planner_input": "text"}
        desktop = Desktop()
        seen = []
        task_id = None
        original = "Inspect the panel without editing anything"

        def analyze(goal, frames, context):
            nonlocal task_id
            task_id = context["task_id"]
            self.assertEqual(goal, original)
            phase = context["phase"]
            with ScreenAgent(model="fallback") as agent:
                seen.append((phase, agent.model_for_context(context)))
            if phase == "plan":
                return reply(plan=[{"objective": "Inspect panel", "check": "Panel open"}],
                             constraints=["Do not edit anything"])
            if phase == "replan" and len(seen) == 3:
                raise SimulatedCrash()
            if phase == "replan":
                self.assertEqual(context["replan_request"], "Need a more specific target")
                return reply(plan=[{"objective": "Open Accessibility", "check": "Panel open"}],
                             constraints=["Do not edit anything"], replan_reason="More specific")
            if phase == "act" and len(seen) == 2:
                return reply(request_replan="Need a more specific target")
            if phase == "act":
                return reply(actions=[click(OPEN)], action_step_id=context["current_step"]["id"])
            self.assertEqual(phase, "verify")
            return reply(
                step={"id": context["current_step"]["id"], "result": "satisfied", "frame": 1,
                      "evidence": "Accessibility pane open"},
                complete=True, goal={"frame": 1, "evidence": "Panel open"},
            )

        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "tasks.sqlite3"
            args = dict(analyze=analyze, capture=desktop.capture, execute_batch=desktop.execute,
                        max_rounds=8, max_actions=8, report=desktop.record, database=db)
            with self.assertRaises(SimulatedCrash):
                run_task(goal=original, resume_id=None, model_routing=settings, **args)
            self.assertEqual(task_status(task_id, db)["model_routing"], settings)
            result = run_task(goal=None, resume_id=task_id, **args)
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(len(desktop.executed), 1)
        self.assertEqual(seen, [
            ("plan", "plan-model"), ("act", "action-model"), ("replan", "plan-model"),
            ("replan", "plan-model"), ("act", "action-model"), ("verify", "action-model"),
        ])


if __name__ == "__main__":
    unittest.main()

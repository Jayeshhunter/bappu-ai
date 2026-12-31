"""Offline real LangGraph execution, journal receipts and guarded fixture tests."""
from dataclasses import replace
from contextlib import closing
from importlib.util import find_spec
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

from bappu.actions import guarded_click
from bappu.agent import ScreenAgent
from bappu.cli import build_parser, _desktop_routing, main
from bappu.task_runner import run_task, task_status
from tests.desktop_fixture import Desktop, OPEN, PLAN, SimulatedCrash, click, reply

ROUTE={"langgraph":True,"hybrid":True,"planner":"plan-local","executor":"ground-local","planner_input":"vision","transport":"websocket"}

@unittest.skipUnless(find_spec("langgraph"),"Install optional requirements-langgraph.txt")
class GraphTests(unittest.TestCase):
    def fixture(self,d,db,analyze,**overrides):
        kwargs=dict(goal="Open Accessibility settings",resume_id=None,analyze=analyze,capture=d.capture,
                    execute_batch=d.execute,max_rounds=12,max_actions=4,database=db,
                    provider=d,action_factory=guarded_click,model_routing=ROUTE)
        kwargs.update(overrides)
        return run_task(**kwargs)

    def events(self,db):
        with closing(sqlite3.connect(db)) as c:
            return [(k,json.loads(v)) for k,v in c.execute("select kind,detail from events order by id")]

    def test_graph_nodes_use_guarded_executor_and_independent_outcome(self):
        d=Desktop();seen=[];threads=[];temp=TemporaryDirectory();self.addCleanup(temp.cleanup);db=Path(temp.name)/"task.db"
        def analyze(goal,frames,ctx):
            phase=ctx["phase"];threads.append(threading.get_ident())
            with ScreenAgent(model="unused") as agent:seen.append((phase,agent.model_for_context(ctx)))
            if phase=="plan":return reply(plan=PLAN[:1])
            if d.open:return reply(complete=True,goal={"frame":1,"evidence":"panel open"})
            return reply(actions=[click(OPEN)],action_step_id=ctx["current_step"]["id"])
        state=self.fixture(d,db,analyze)
        self.assertEqual(state["status"],"completed");self.assertTrue(d.open);self.assertEqual(len(d.executed),1)
        self.assertEqual(seen[0],("plan","plan-local"));self.assertTrue(all(m=="ground-local" for p,m in seen if p!="plan"))
        self.assertEqual(len(set(threads)),1)
        events=self.events(db);nodes=[x["stage"] for k,x in events if k=="graph_transition"]
        for node in ("observe","plan","validate","guarded_dispatch","ground","verify"):self.assertIn(node,nodes)
        self.assertTrue(any(k=="action_dispatched" for k,_ in events));self.assertTrue(any(k=="graph_transition" for k,_ in events))
        self.assertFalse(any("screenshot" in x or "frames" in x for k,x in events if k=="graph_transition"))

    def test_scope_change_does_not_dispatch(self):
        d=Desktop();original=d.snapshot;temp=TemporaryDirectory();self.addCleanup(temp.cleanup);db=Path(temp.name)/"task.db"
        def analyze(goal,frames,ctx):
            if ctx["phase"]=="plan":return reply(plan=PLAN[:1])
            d.snapshot=lambda:replace(original(),scope="other-window")
            return reply(actions=[click(OPEN)],action_step_id=ctx["current_step"]["id"])
        state=self.fixture(d,db,analyze,max_rounds=4)
        self.assertNotEqual(state["status"],"completed");self.assertEqual(d.executed,[])

    def test_new_foreground_is_rejected_before_next_capture_or_model(self):
        d=Desktop();original=d.snapshot;calls=[];captures=[];temp=TemporaryDirectory();self.addCleanup(temp.cleanup);db=Path(temp.name)/"task.db"
        def capture():captures.append(1);return d.capture()
        def analyze(goal,frames,ctx):
            calls.append(ctx["phase"])
            if ctx["phase"]=="plan":
                d.snapshot=lambda:replace(original(),scope="foreign")
                return reply(plan=PLAN[:1])
            self.fail("Unexpected scope must not reach the model.")
        state=self.fixture(d,db,analyze,capture=capture)
        self.assertEqual(calls,["plan"]);self.assertEqual(len(captures),1)
        self.assertEqual(d.executed,[]);self.assertIn("foreground changed",state["pause_reason"])

    def test_recovery_only_after_independent_no_progress(self):
        d=Desktop();phases=[];temp=TemporaryDirectory();self.addCleanup(temp.cleanup);db=Path(temp.name)/"task.db"
        def analyze(goal,frames,ctx):
            phases.append(ctx["phase"])
            if ctx["phase"]=="plan":return reply(plan=[{"objective":"Inspect panel","check":"Panel visible"}])
            if ctx["phase"]=="replan":return reply(plan=[{"objective":"Inspect alternate visible panel","check":"Panel visible"}],replan_reason="No progress")
            return reply(screenshot_check={"frames":1,"reason":"Inspect current state"})
        state=self.fixture(d,db,analyze,goal="Inspect a panel",max_rounds=10)
        events=self.events(db);recovery=[x for k,x in events if k=="graph_recovery_requested"]
        self.assertGreaterEqual(len(recovery),1);self.assertLessEqual(len(recovery),2)
        self.assertIn("replan",phases);self.assertEqual(d.executed,[])
        self.assertEqual(state["status"],"paused")

    def test_early_model_replan_is_deferred_and_false_completion_not_success(self):
        d=Desktop();temp=TemporaryDirectory();self.addCleanup(temp.cleanup);db=Path(temp.name)/"task.db"
        def analyze(goal,frames,ctx):
            if ctx["phase"]=="plan":return reply(plan=PLAN[:1])
            return reply(request_replan="Model wants alternate route")
        state=self.fixture(d,db,analyze,max_rounds=5)
        self.assertTrue(any(k=="graph_replan_deferred" for k,_ in self.events(db)))
        self.assertEqual(d.executed,[]);self.assertNotEqual(state["status"],"completed")
        d2=Desktop();db2=Path(temp.name)/"other.db"
        def false_complete(goal,frames,ctx):
            if ctx["phase"]=="plan":return reply(plan=PLAN[:1])
            return reply(complete=True,goal={"frame":1,"evidence":"panel open"})
        result=self.fixture(d2,db2,false_complete,max_rounds=4)
        self.assertTrue(any(k=="model_completion_rejected" for k,_ in self.events(db2)))
        # Shared guarded controller may independently establish the exact goal
        # despite a bad model verdict. Completion is valid only after that real fixture effect.
        if result["status"]=="completed":
            self.assertTrue(d2.open);self.assertEqual(len(d2.executed),1)
            self.assertEqual(result["verification"]["status"],"verified")
        else:self.assertFalse(d2.open)

    def test_crash_resume_reconciles_existing_receipt_never_replays(self):
        d=Desktop();task_ids=[];temp=TemporaryDirectory();self.addCleanup(temp.cleanup);db=Path(temp.name)/"task.db"
        def analyze(goal,frames,ctx):
            task_ids.append(ctx["task_id"])
            if ctx["phase"]=="plan":return reply(plan=PLAN[:1])
            if d.open:return reply(complete=True,goal={"frame":1,"evidence":"panel open"})
            return reply(actions=[click(OPEN)],action_step_id=ctx["current_step"]["id"])
        d.crash=True
        with self.assertRaises(SimulatedCrash):self.fixture(d,db,analyze)
        self.assertEqual(len(d.executed),1);saved=task_status(task_ids[0],db)
        self.assertTrue(saved["pending"]);self.assertEqual(saved["model_routing"]["langgraph"],True)
        state=self.fixture(d,db,analyze,goal=None,resume_id=task_ids[0],model_routing=None)
        self.assertEqual(len(d.executed),1);self.assertEqual(state["status"],"completed")

    def test_cli_selects_graph_defaults_and_real_entrypoint_route(self):
        args=build_parser().parse_args(["--execute","--langgraph","Inspect panel"])
        route=_desktop_routing(args)
        self.assertEqual(route["planner"],"tencent_ui-mate-9b");self.assertEqual(route["executor"],"qwen/qwen3-vl-4b")
        self.assertTrue(route["hybrid"]);self.assertTrue(route["langgraph"])
        with patch("bappu.cli.ScreenAgent") as agent, patch("bappu.cli.run_task") as runner:
            instance=agent.return_value.__enter__.return_value;instance.available_models.return_value=[route["planner"],route["executor"]]
            runner.return_value={"status":"completed"}
            self.assertEqual(main(["--execute","--langgraph","--compact","Inspect panel"]),0)
            self.assertTrue(runner.call_args.kwargs["model_routing"]["langgraph"])
            self.assertEqual(agent.call_args.kwargs["planner_model"],route["planner"])
        with self.assertRaises(ValueError):_desktop_routing(build_parser().parse_args(["--execute","--langgraph","--single-model","Inspect"]))

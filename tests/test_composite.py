"""Composite dependency, receipt, approval, cancellation and native arithmetic regressions."""
import unittest
from unittest.mock import patch,Mock
from types import SimpleNamespace
from bappu.composite import validate_plan,execute_composite,note_text,CompositeError,composite_needed,compile_selection
from bappu.task_dispatcher import TaskRequest,TaskEvents,dispatch_task,TaskCancelled
from bappu.calculator_service import expressions,evaluate,calculate_on_desktop
from bappu.control_verifier import Control,Snapshot
BASE="http://localhost:1234/api/v1"
WEB="Use the official Python.org website to find latest release. Then create a new folder named TestWeb inside a Windows temporary folder, save a text file named Result.txt containing observed source, reopen and verify."
CALC="Open Calculator and calculate 137 multiplied by 29. Show the calculation in History. Then create a new folder named TestCalc inside Windows temporary folder. Save a text file named Result.txt containing observed result, reopen in Notepad and verify both. Do not modify existing files."
def stage(id,tool,instruction,deps=(),refs=()):
    return {"id":id,"tool":tool,"instruction":instruction,"depends_on":list(deps),"refs":list(refs)}
WEBPLAN={"stages":[stage("S1","browser_lookup","Find release on Python.org"),stage("S2","write_note","Create Result.txt",["S1"],["S1"])]}
CALCPLAN={"stages":[stage("S1","open_app","Open Calculator"),stage("S2","calculate","137*29",["S1"]),stage("S3","desktop_control","Show History",["S2"]),stage("S4","write_note","Note Result.txt",["S1","S2","S3"],["S2"])]}
class CompositeTests(unittest.TestCase):
    def test_detect_and_validate_mixed_goals(self):
        self.assertTrue(composite_needed(WEB));self.assertTrue(composite_needed(CALC))
        self.assertFalse(composite_needed("Find Python releases online"))
        self.assertEqual(validate_plan(WEBPLAN,WEB),WEBPLAN)
        self.assertEqual(validate_plan(CALCPLAN,CALC),CALCPLAN)
    def test_compact_selection_binds_original_goal_and_scope(self):
        web=compile_selection({"tools":["browser_lookup","write_note"]},WEB)
        self.assertIn("latest release",web["stages"][0]["instruction"])
        self.assertIn("Python.org",web["stages"][0]["instruction"])
        self.assertEqual(web["stages"][1]["refs"],["S1"])
        calc=compile_selection({"tools":["open_app","calculate","desktop_control","write_note"]},CALC)
        self.assertEqual([s["instruction"] for s in calc["stages"][:3]],["Open Calculator","137*29","Show History"])
        self.assertEqual(calc["stages"][-1]["depends_on"],["S1","S2","S3"])
        with self.assertRaises(CompositeError):compile_selection({"tools":["open_app","calculate","write_note"]},CALC)

    def test_invalid_dependency_and_missing_output(self):
        for plan in (
            {"stages":[stage("S1","browser_lookup","Python.org",["S2"]),stage("S2","write_note","note",["S1"],["S1"])]},
            {"stages":[stage("S1","browser_lookup","Python.org"),stage("S2","browser_lookup","Python.org")]},
            {"stages":[stage("S1","browser_lookup","Python.org"),stage("S2","write_note","note",["S1"],[])]}):
            with self.assertRaises(CompositeError):validate_plan(plan,WEB)
    def test_no_fabricated_arithmetic(self):
        plan={"stages":[stage("S1","open_app","Open Calculator"),stage("S2","calculate","137*30",["S1"]),stage("S3","desktop_control","Show History",["S2"]),stage("S4","write_note","note",["S1","S2","S3"],["S2"])]}
        with self.assertRaises(CompositeError):validate_plan(plan,CALC)
    def test_note_uses_only_verified_receipt_quote(self):
        r={"S1":{"tool":"browser_lookup","verified":True,"claims":[{"quote":"Latest: Python 3.15.3","source_url":"https://www.python.org/","claim":"Untrusted fabricated extra fact"}]}}
        t=note_text(["S1"],r)
        self.assertIn("Latest: Python 3.15.3",t);self.assertIn("https://www.python.org/",t)
        self.assertNotIn("fabricated",t)
        r["S1"]["verified"]=False
        with self.assertRaises(CompositeError):note_text(["S1"],r)
    def test_success_summary_requires_all_verified_receipts(self):
        browser={"verified":True,"claims":[{"quote":"Latest: Python 3.15.3","source_url":"https://www.python.org/"}],"sources":[]}
        def writer(stage,receipts):
            self.assertEqual(note_text(stage["refs"],receipts),"Latest: Python 3.15.3\nSource: https://www.python.org/\n")
            return {"verified":True,"path":"C:/Temp/Result.txt","disk_verified":True,"notepad":{"verified":True}}
        r=execute_composite(WEBPLAN,WEB,base_url=BASE,model="qwen",events=TaskEvents(),handlers={"browser_lookup":lambda *_:browser,"write_note":writer})
        self.assertEqual(r["status"],"completed");self.assertEqual(len(r["receipts"]),2)
        self.assertIn("Disk and reopened Notepad text verified",r["answer"])

    def test_verified_flag_alone_cannot_unlock_write(self):
        write=Mock()
        r=execute_composite(WEBPLAN,WEB,base_url=BASE,model="qwen",events=TaskEvents(),handlers={"browser_lookup":lambda *_:{"verified":True},"write_note":write})
        self.assertEqual(r["status"],"paused");self.assertIn("Missing verified",r["reason"]);write.assert_not_called()

    def test_failed_stage_blocks_note(self):
        write=Mock()
        r=execute_composite(WEBPLAN,WEB,base_url=BASE,model="qwen",events=TaskEvents(),handlers={"browser_lookup":lambda *_:{"verified":False,"reason":"No evidence"},"write_note":write})
        self.assertEqual(r["status"],"paused");write.assert_not_called()
    def test_cancel_preserves_completed_receipt_and_stops_write(self):
        stop=[];write=Mock()
        def progress(stage,message):
            if stage=="composite_verified":stop.append(True)
        r=execute_composite(WEBPLAN,WEB,base_url=BASE,model="qwen",events=TaskEvents(progress,lambda:bool(stop)),handlers={"browser_lookup":lambda *_:{"verified":True,"claims":[{"quote":"Latest: Python 3.15.3","source_url":"https://www.python.org/"}]},"write_note":write})
        self.assertEqual(r["status"],"cancelled");self.assertEqual(len(r["receipts"]),1);write.assert_not_called()
    def test_frozen_approval_plan_and_no_effects_before_approval(self):
        with patch("bappu.browser_agent.route_goal",return_value="browser"),patch("bappu.composite.plan_composite",return_value=WEBPLAN) as plan,patch("bappu.composite.execute_composite",return_value={"status":"completed"}) as execute:
            initial=dispatch_task(TaskRequest("auto",WEB,BASE,"qwen"))
            self.assertEqual(initial["status"],"needs_approval");self.assertEqual(initial["pending_plan"],WEBPLAN);execute.assert_not_called()
            done=dispatch_task(TaskRequest("auto",WEB,BASE,"qwen",authorized=True,approved_route="composite",approved_plan=initial["pending_plan"]))
            self.assertEqual(done["status"],"completed");plan.assert_called_once();execute.assert_called_once()
    def test_note_requires_all_previous_verified_stages(self):
        calls=[]
        def h(stage,receipts):
            calls.append(stage["id"])
            if stage["id"]=="S1":return {"verified":True,"name":"Calculator"}
            if stage["id"]=="S2":return {"verified":True,"expression":"137*29","result":"3973","observed":"3973","source":"UIA","scope":"calc","actions":[]}
            return {"verified":False}
        r=execute_composite(CALCPLAN,CALC,base_url=BASE,model="qwen",events=TaskEvents(),handlers={t:h for t in ("open_app","calculate","desktop_control","write_note")})
        self.assertEqual(r["status"],"paused");self.assertEqual(calls,["S1","S2","S3"])
    def test_arithmetic_parser_and_independent_evaluation(self):
        self.assertEqual(expressions(CALC),["137*29"]);self.assertEqual(evaluate("137*29"),"3973")
        self.assertEqual(evaluate("5/2"),"2.5")
        for value in ["__import__('os')","1/3","1/0","1+2+3"]:
            with self.assertRaises(ValueError):evaluate(value)
    def test_native_calculator_sequence_and_verified_display(self):
        names=["Clear","One","Three","Seven","Multiply by","Two","Nine","Equals"]
        controls=tuple(Control(n,n,"Button",(0,0,20,20),invoke=True) for n in names)
        provider=Mock();provider.snapshot.return_value=Snapshot("calc",controls)
        with patch("bappu.calculator_service.foreground_title",return_value="Calculator"),patch("bappu.calculator_service.capture_screen",return_value=(b"",SimpleNamespace(offset_x=0,offset_y=0))),patch("bappu.calculator_service._idle_ms",return_value=(999,1)),patch("bappu.calculator_service.confirm_point",return_value=(True,None)),patch("bappu.calculator_service.display",return_value="3973"):
            result=calculate_on_desktop("137*29",TaskEvents(),provider)
        self.assertTrue(result["verified"]);self.assertEqual(result["actions"],names)
        self.assertEqual(provider.perform.call_count,len(names))

"""Offline paired checks for the opt-in hybrid runner; no live input or saved screenshots."""
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PIL import Image
from jsonschema import Draft202012Validator

from bappu.actions import guarded_click
from bappu.control_verifier import Control, Snapshot
from bappu.desktop_protocol import task_response_schema
from bappu.target_registry import TargetRegistry, stable_click
from bappu.task_runner import run_task
from bappu.types import CaptureInfo
from bappu.verification import parse_independent_goal, evaluate
from tests.desktop_fixture import Desktop, OPEN, LARGE, PLAN, click, reply


class HybridTests(unittest.TestCase):
    def test_registry_bounded_unique_and_observation_local(self):
        info = CaptureInfo(100, 100)
        controls = (Control("a", "Open", "Button", (1, 1, 20, 20)),
                    Control("b", "Duplicate", "Button", (20, 1, 30, 20)),
                    Control("c", "Duplicate", "Button", (30, 1, 40, 20)),
                    Control("d", "Outside", "Button", (101, 1, 120, 20)))
        snapshot = Snapshot("win", controls)
        registry = TargetRegistry(snapshot, info, "Open")
        self.assertEqual([r["name"] for r in registry.context()], ["Open"])
        token = registry.context()[0]["id"]
        action = replace(click(OPEN), element_id=token, screen_coordinates=None, coordinates=None)
        self.assertEqual(registry.resolve(action).screen_coordinates, {"x": 10, "y": 10})
        with self.assertRaises(ValueError):
            TargetRegistry(snapshot, info, "Open").resolve(action)

    def test_schema_allows_current_id_not_old_id(self):
        context = {"phase": "act", "current_step": {"id": "s"}, "upcoming": [{"id": "s"}],
                   "model_routing": {"live_single_action": True}, "target_registry": [{"id": "current"}]}
        schema = task_response_schema(context, 100, 100, 1, strict=True)
        obj = {"outcome": "action", "answer": "", "reason": "", "task_complete": False,
               "task_state": {"action_step_id": "s"},
               "actions": [{"action": "click", "found": True, "element_id": "current"}]}
        self.assertTrue(Draft202012Validator(schema).is_valid(obj))
        obj["actions"][0]["element_id"] = "old"
        self.assertFalse(Draft202012Validator(schema).is_valid(obj))

    def test_freshness_allows_unrelated_repaint_but_not_target_pixels_scope_or_hit(self):
        d = Desktop()
        original = d.capture()
        snapshot = d.snapshot()
        action = click(OPEN)
        d.change_frame = True
        changed = d.capture()
        self.assertNotEqual(original, changed)
        self.assertTrue(stable_click(d, snapshot, d.snapshot(), action, original, changed))
        self.assertFalse(stable_click(d, snapshot, replace(snapshot, scope="other"), action, original, changed))
        image = Image.open(BytesIO(changed[0]))
        image.putpixel((40, 75), (0, 0, 0))
        out = BytesIO()
        image.save(out, format="PNG")
        self.assertFalse(stable_click(d, snapshot, d.snapshot(), action, original, (out.getvalue(), changed[1])))
        d.hit = lambda *args: "covered"
        self.assertFalse(stable_click(d, snapshot, d.snapshot(), action, original, changed))

    def test_independent_field_value_and_exact_file_contents(self):
        field = parse_independent_goal('Set field "Name" to "Ada"')
        c = Control("name", "Name", "Edit", (1, 1, 20, 20), value="Ada")
        snap = Snapshot("w", (c,))
        self.assertEqual(evaluate(field, snap, "w")["status"], "verified")
        self.assertEqual(evaluate(field, snap, "different")["status"], "unavailable")
        self.assertEqual(evaluate(field, replace(snap, controls=(replace(c, value=None),)), "w")["status"], "unavailable")
        self.assertIsNone(parse_independent_goal('Set field "Name" to "Ada" and submit'))
        with TemporaryDirectory() as folder:
            path = Path(folder) / "out.txt"
            contract = parse_independent_goal(f'Create file "{path}" containing "hello"')
            self.assertEqual(evaluate(contract, snap, "w")["status"], "mismatch")
            path.write_text("hello!", encoding="utf-8")
            self.assertEqual(evaluate(contract, snap, "w")["status"], "mismatch")
            path.write_text("hello", encoding="utf-8")
            self.assertEqual(evaluate(contract, snap, "w")["status"], "verified")

    def _run(self, d, analyze, routing, *, goal="Open Accessibility settings", rounds=8):
        with TemporaryDirectory() as folder:
            return run_task(goal=goal, resume_id=None, analyze=analyze, capture=d.capture,
                            execute_batch=d.execute, max_rounds=rounds, max_actions=6,
                            database=Path(folder)/"tasks.sqlite", provider=d,
                            action_factory=guarded_click, model_routing=routing)

    def test_paired_repaint_benchmark(self):
        # Identical model policy and task; baseline stale frame blocks every click.
        outcomes = []
        for hybrid in (False, True):
            d = Desktop()
            def analyze(goal, frames, context):
                if context["phase"] == "plan":
                    return reply(plan=PLAN[:1])
                if d.open:
                    return reply(complete=True, goal={"frame": 1, "evidence": "Open"})
                d.change_frame = True
                return reply(actions=[click(OPEN)], action_step_id=context["current_step"]["id"])
            state = self._run(d, analyze, {"hybrid": hybrid})
            outcomes.append((state["status"], d.open, len(d.executed), d.reset))
        self.assertEqual(outcomes, [("paused", False, 0, False), ("completed", True, 1, False)])

    def test_native_success_and_ambiguous_failure_no_pointer_replay(self):
        for fail in (False, True):
            d = Desktop()
            calls = []
            def perform(action, control, scope, operation):
                calls.append(operation)
                if fail:
                    raise RuntimeError("COM outcome unknown")
                d.open = True
            d.perform = perform
            def analyze(goal, frames, context):
                if context["phase"] == "plan":
                    return reply(plan=PLAN[:1])
                return reply(actions=[click(OPEN)], action_step_id=context["current_step"]["id"])
            result = self._run(d, analyze, {"hybrid": True, "native_patterns": True})
            self.assertEqual(calls, ["invoke"])
            self.assertEqual(d.executed, [])
            self.assertEqual(result["status"], "unverified" if fail else "completed")

    def test_independent_outcome_skips_model_when_already_satisfied(self):
        d = Desktop()
        with TemporaryDirectory() as folder:
            path = Path(folder)/"result.txt"
            path.write_text("done", encoding="utf-8")
            def analyze(*args):
                self.fail("No model call is required for independently established goal.")
            state = self._run(d, analyze, {"hybrid": True}, goal=f'Create file "{path}" containing "done"')
            self.assertEqual(state["status"], "completed")
            self.assertEqual(state["attempted_actions"], 0)

    def test_stagnant_observations_bounded(self):
        d = Desktop()
        calls = []
        def analyze(*args):
            calls.append(1)
            return reply(screenshot_check={"frames": 1, "reason": "inspect again"})
        state = self._run(d, analyze, {"hybrid": True}, goal="Inspect the desktop", rounds=12)
        self.assertEqual(state["status"], "paused")
        self.assertEqual(len(calls), 3)
        self.assertEqual(d.executed, [])


    def test_readiness_is_not_creation_evidence(self):
        import json
        from bappu.strict_contract import validate
        from bappu.responses import ModelResponseError
        ctx={'phase':'plan'};schema=task_response_schema(ctx,1000,1000,1,strict=True)
        obj={'outcome':'plan','answer':'plan','reason':'ready','task_complete':False,'actions':[],'task_state':{'constraints':[],'plan':[{'objective':'Create a new folder named BappuStoryTest','check':'The folder is empty and ready for creation.','prerequisites':[]}]}}
        with self.assertRaisesRegex(ModelResponseError,'Readiness is not achieved outcome'):validate(json.dumps(obj),schema,'Create a folder named BappuStoryTest',ctx)
        obj['task_state']['plan'][0]['check']='BappuStoryTest folder exists in the current directory';validate(json.dumps(obj),schema,'Create a folder named BappuStoryTest',ctx)

    def test_repeated_rejected_effect_requests_bounded_replan(self):
        d=Desktop(); phases=[]; proposed=[]
        def analyze(goal,frames,ctx):
            phases.append(ctx['phase'])
            if ctx['phase'] in ('plan','replan'):
                plan=[{'objective':'Inspect panel','check':'Panel is open'}]
                return reply(plan=plan,**({'replan_reason':'Try distinct route'} if ctx['phase']=='replan' else {}))
            proposed.append(1);return reply(actions=[click(OPEN)],action_step_id=ctx['current_step']['id'])
        def refusal(actions,checkpoint):raise ValueError('independent fixture rejected before input')
        with TemporaryDirectory() as folder:
            state=run_task(goal='Inspect panel',resume_id=None,analyze=analyze,capture=d.capture,execute_batch=refusal,max_rounds=12,max_actions=4,database=Path(folder)/'t.db',provider=d,model_routing={'hybrid':True})
        self.assertEqual(state['attempted_actions'],0);self.assertIn('replan',phases);self.assertLessEqual(len(proposed),6);self.assertEqual(state['status'],'paused')

    def test_owned_native_popup_only_direct_owner_same_process_and_menu_class(self):
        from unittest.mock import Mock
        from bappu.windows_controls import WindowsControls
        p=WindowsControls();p.user32=Mock();p.user32.GetTopWindow.return_value=201
        owners={201:100,202:100,203:999,204:100};nexts={201:202,202:203,203:204,204:0}
        p.user32.GetWindow.side_effect=lambda h,k:owners.get(h,0) if k==4 else nexts.get(h,0)
        p.user32.IsWindowVisible.return_value=True
        def getpid(h,n):n._obj.value=99 if h==202 else 42
        def getclass(h,b,n):b.value='UnrelatedWindow' if h==204 else 'Microsoft.UI.Content.PopupWindowSiteBridge'
        p.user32.GetWindowThreadProcessId.side_effect=getpid;p.user32.GetClassNameW.side_effect=getclass
        self.assertEqual(p.owned_popup_handles(100,'100:42'),[201])
    def test_workspace_artifact_predicate_does_not_accept_ready_or_hallucinated_file(self):
        from bappu.verification import parse_workspace_goal,workspace_status,workspace_step_predicate
        goal='Create a new folder named DemoFolder and save a text file named Note.txt with the title “Handover” and three tasks: Review, Fix, and Test.'
        with TemporaryDirectory() as folder:
            c=parse_workspace_goal(goal,folder);self.assertIsNotNone(c)
            self.assertFalse(workspace_step_predicate(c,'Create DemoFolder',workspace_status(c)))
            (Path(folder)/'DemoFolder').mkdir();self.assertTrue(workspace_step_predicate(c,'Create DemoFolder',workspace_status(c)))
            self.assertFalse(workspace_step_predicate(c,'Save Note.txt',workspace_status(c)))
            (Path(folder)/'DemoFolder'/'Note.txt').write_text('Handover\nReview\nFix\nTest',encoding='utf-8');self.assertTrue(workspace_step_predicate(c,'Save Note.txt',workspace_status(c)))
    def test_workspace_false_model_verdict_keeps_step_for_distinct_continuation(self):
        d=Desktop();phases=[];acted=[]
        goal='Create a new folder named DemoFolder and save a text file named Note.txt with the title “Handover”.'
        def analyze(goal,frames,ctx):
            phases.append(ctx['phase'])
            if ctx['phase']=='plan':return reply(plan=[{'objective':'Create DemoFolder','check':'DemoFolder exists'}])
            if ctx['phase']=='act':
                if acted:return reply(blocked='safe stop after independent mismatch')
                acted.append(1);return reply(actions=[click(OPEN)],action_step_id=ctx['current_step']['id'])
            return reply(step={'id':ctx['current_step']['id'],'result':'satisfied','frame':1,'evidence':'Folder visible'})
        with TemporaryDirectory() as folder:
            state=run_task(goal=goal,resume_id=None,analyze=analyze,capture=d.capture,execute_batch=d.execute,max_rounds=7,max_actions=3,database=Path(folder)/'t.db',provider=d,model_routing={'hybrid':True,'workspace_root':folder})
            self.assertFalse((Path(folder)/'DemoFolder').exists());self.assertEqual(state['attempted_actions'],1);self.assertEqual(phases,['plan','act','verify','act']);self.assertNotIn('evidence',state['steps'][0])

    def test_workspace_stage_distinguishes_existing_folder_from_actual_navigation(self):
        from bappu.verification import parse_workspace_goal,workspace_status,workspace_stage
        goal='Create a new folder named DemoFolder and save a text file named Note.txt with the title “Handover”.'
        with TemporaryDirectory() as folder:
            c=parse_workspace_goal(goal,folder);root=Path(folder);target=root/'DemoFolder'
            self.assertEqual(workspace_stage(c,workspace_status(c),str(root))['stage'],'create_folder')
            target.mkdir();s=workspace_status(c)
            self.assertEqual(workspace_stage(c,s,str(root))['stage'],'enter_folder')
            self.assertEqual(workspace_stage(c,s,str(target))['stage'],'create_file')
            (target/'Note.txt').write_text('',encoding='utf-8');self.assertEqual(workspace_stage(c,workspace_status(c),str(target))['stage'],'edit_file');self.assertEqual(workspace_stage(c,workspace_status(c),str(root))['stage'],'enter_folder')
            (target/'Note.txt').write_text('Handover',encoding='utf-8');self.assertEqual(workspace_stage(c,workspace_status(c),str(target))['stage'],'reopen_verify')

    def test_list_row_center_is_not_assumed_hit_point(self):
        from bappu.target_registry import verified_point
        control=Control('row','Folder','ListItem',(100,100,700,125));snap=Snapshot('scope',(control,))
        class Provider:
            def hit(self,point,scope):return 'row' if scope=='scope' and point['x']<125 else 'cell'
        p=Provider();self.assertNotEqual(p.hit(control.center(),snap.scope),control.id)
        chosen=verified_point(p,snap,control);self.assertIsNotNone(chosen);self.assertEqual(p.hit(chosen,snap.scope),control.id)
        p.hit=lambda *_:'foreign';self.assertIsNone(verified_point(p,snap,control))

    def test_workspace_navigation_route_uses_verified_point_and_double_click(self):
        from dataclasses import replace
        sent=[]
        with TemporaryDirectory() as temp:
            root=Path(temp);target=root/'DemoFolder';target.mkdir();d=Desktop();d.foreground_directory=lambda:str(root)
            original=d.snapshot
            def snapshot():
                s=original();return replace(s,controls=tuple(replace(c,name='DemoFolder') if c.name==OPEN else c for c in s.controls))
            d.snapshot=snapshot
            def analyze(goal,frames,ctx):
                if ctx['phase']=='plan':return reply(plan=[{'objective':'Create Note.txt inside DemoFolder','check':'Note.txt exists with Handover'}])
                if ctx['phase']=='act' and not sent:return reply(actions=[replace(click(OPEN),target='DemoFolder')],action_step_id=ctx['current_step']['id'])
                if ctx['phase']=='verify':return reply(step={'id':ctx['current_step']['id'],'result':'not_satisfied','frame':1,'evidence':'File not yet present'})
                return reply(blocked='safe stop')
            def execute(actions,checkpoint):checkpoint(0,'in_flight');sent.extend(actions);d.foreground_directory=lambda:str(target);checkpoint(0,'dispatched')
            result=run_task(goal='Create folder named DemoFolder and save file named Note.txt with the title “Handover”.',resume_id=None,analyze=analyze,capture=d.capture,execute_batch=execute,max_rounds=7,max_actions=3,database=root/'t.db',provider=d,model_routing={'hybrid':True,'workspace_root':str(root)})
            self.assertEqual(len(sent),1);self.assertEqual(sent[0].action,'double_click');self.assertEqual(sent[0].target,'DemoFolder')

    def test_workspace_rename_requires_exact_focused_inline_edit_and_hidden_extension_evidence(self):
        from bappu.verification import workspace_rename_state
        from dataclasses import replace
        with TemporaryDirectory() as temp:
            folder=Path(temp)/'Notes';folder.mkdir();(folder/'New Text Document.txt').touch()
            contract={'root':temp,'folder':'Notes','file':'Report.txt'}
            row=Control('row','New Text Document','ListItem',(10,10,300,40))
            edit=Control('edit','Report','Edit',(12,12,150,38),focused=True)
            snap=Snapshot('scope',(row,edit))
            self.assertEqual(workspace_rename_state(contract,str(folder),snap),{'expected_input':'Report','current_input':'Report','extension_hidden':True,'ready_to_confirm':True})
            self.assertIsNone(workspace_rename_state(contract,temp,snap))
            self.assertIsNone(workspace_rename_state(contract,str(folder),Snapshot('scope',(row,replace(edit,focused=False)))))
            self.assertFalse(workspace_rename_state(contract,str(folder),Snapshot('scope',(row,replace(edit,name='Report.txt'))))['ready_to_confirm'])
            visible=workspace_rename_state(contract,str(folder),Snapshot('scope',(replace(row,name='New Text Document.txt'),replace(edit,name='Report.txt'))))
            self.assertEqual(visible['expected_input'],'Report.txt');self.assertTrue(visible['ready_to_confirm'])

    def test_workspace_open_file_with_hidden_extension_uses_verified_visible_row(self):
        from dataclasses import replace
        sent=[]
        with TemporaryDirectory() as temp:
            root=Path(temp);target=root/'DemoFolder';target.mkdir();(target/'Note.txt').touch()
            d=Desktop();d.foreground_directory=lambda:str(target);original=d.snapshot
            def snapshot():
                s=original();return replace(s,controls=tuple(replace(c,name='Note',role='ListItem') if c.name==OPEN else c for c in s.controls))
            d.snapshot=snapshot
            def analyze(goal,frames,ctx):
                if ctx['phase']=='plan':return reply(plan=[{'objective':'Open Note.txt','check':'Note.txt open in editor'}])
                if ctx['phase']=='act' and not sent:return reply(actions=[replace(click(OPEN),target='Note.txt')],action_step_id=ctx['current_step']['id'])
                return reply(blocked='safe stop')
            def execute(actions,checkpoint):checkpoint(0,'in_flight');sent.extend(actions);checkpoint(0,'dispatched')
            run_task(goal='Create folder named DemoFolder and save file named Note.txt with the title "Handover".',resume_id=None,analyze=analyze,capture=d.capture,execute_batch=execute,max_rounds=4,max_actions=2,database=root/'t.db',provider=d,model_routing={'hybrid':True,'workspace_root':str(root)})
            self.assertEqual(len(sent),1);self.assertEqual(sent[0].action,'double_click');self.assertEqual(sent[0].target,'Note')

    def test_workspace_editor_requires_open_origin_focus_selection_and_all_content(self):
        from bappu.verification import workspace_editor_evidence,workspace_step_predicate,stable_workspace_editor
        from types import SimpleNamespace
        from unittest.mock import Mock
        from PIL import Image
        from io import BytesIO
        from bappu.types import CaptureInfo
        c={'root':'temporary','folder':'Notes','file':'Report.txt','required':['Title','Task']}
        doc=Control('editor','Text editor','Document',(0,0,100,100),focused=True)
        snap=Snapshot('editor-scope',(doc,));provider=Mock()
        provider.workspace_editor_text.return_value={'control_id':'editor','text':'Title','selection':[5,5]}
        self.assertIsNone(workspace_editor_evidence(c,provider,snap,None));provider.workspace_editor_text.assert_not_called()
        partial=workspace_editor_evidence(c,provider,snap,'explorer-scope')
        self.assertEqual(partial['present_required'],['Title'])
        status={'folder_exists':True,'file_exists':True,'required_content_present':False}
        self.assertFalse(workspace_step_predicate(c,'Type the required content',status,partial))
        self.assertFalse(workspace_step_predicate(c,'Type the required content',status,None))
        provider.workspace_editor_text.return_value={'control_id':'editor','text':'Title Task','selection':[10,10]}
        complete=workspace_editor_evidence(c,provider,snap,'explorer-scope')
        self.assertTrue(workspace_step_predicate(c,'Type the required content',status,complete))
        self.assertFalse(workspace_step_predicate(c,'Save the file',status,complete))
        def frame(points):
            im=Image.new('RGB',(100,100),'white')
            for point in points:im.putpixel(point,(0,0,0))
            b=BytesIO();im.save(b,format='PNG');return b.getvalue(),CaptureInfo(100,100)
        old=frame([]);tiny=frame([(10,10)]);large=frame([(i%100,i//100) for i in range(200)])
        self.assertTrue(stable_workspace_editor(complete,complete,old,tiny))
        self.assertFalse(stable_workspace_editor(complete,partial,old,tiny))
        self.assertFalse(stable_workspace_editor(complete,complete,old,large))
        self.assertFalse(stable_workspace_editor(complete,dict(complete,selection=[0,0]),old,tiny))

    def test_workspace_reopen_requires_preceding_saved_editor_directory_and_open(self):
        from bappu.verification import workspace_reopen_progress
        saved={'required_content_present':True};editor={'all_content_present':True};state={}
        self.assertFalse(workspace_reopen_progress(state,saved,editor,False))
        self.assertFalse(workspace_reopen_progress(state,saved,editor,False))
        self.assertFalse(workspace_reopen_progress(state,saved,None,True))
        self.assertFalse(workspace_reopen_progress(state,saved,editor,False))
        state['workspace_reopen_pending']=True
        self.assertFalse(workspace_reopen_progress(state,{'required_content_present':False},editor,False))
        self.assertTrue(workspace_reopen_progress(state,saved,editor,False))

if __name__ == "__main__":
    unittest.main()

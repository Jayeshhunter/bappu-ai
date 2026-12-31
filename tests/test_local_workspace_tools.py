"""Offline checks for the create-only local note capability, no UI actions."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest
from unittest.mock import patch
from bappu.local_workspace_tools import WorkspaceTools,WorkspaceToolError,parse_note_contract,validate_plan,execute_note,_parts

GOAL='Create a folder named Notes and save a text file named Handover.txt with the title "Handover" and three tasks: Review, Fix, and Test. Reopen and verify all tasks.'
TEXT='Handover\n- Review\n- Fix\n- Test\n'
def plan(text=TEXT,path='Notes/Handover.txt'):
    return json.dumps({'mkdir':{'path':'Notes'},
        'write_text':{'path':path,'text':text},
        'verify_text':{'path':path},
        'open_notepad':{'path':path},
        'report':{'path':path}})


class LocalToolsTests(unittest.TestCase):
    def test_relative_path_rejects_traversal_devices_and_alternates(self):
        for path in ('../a.txt','Notes/../file','C:/file.txt','/file.txt','Notes\\file.txt','Notes/file.txt:stream','Notes/CON.txt','Notes/NUL','Notes/file.','Notes//file.txt'):
            with self.subTest(path=path),self.assertRaises(WorkspaceToolError):_parts(path)
        self.assertEqual(_parts('Notes/Handover.txt'),('Notes','Handover.txt'))

    def test_plan_requires_exact_paths_content_and_order(self):
        with TemporaryDirectory() as root:
            c=parse_note_contract(GOAL,root)
            self.assertEqual(validate_plan(plan(),c)[1]['text'],TEXT)
            for raw in (plan('Handover\nReview'),plan(path='Notes/Other.txt'),plan(TEXT+'Extra'),json.dumps({'operations':[]})):
                with self.assertRaises(WorkspaceToolError):validate_plan(raw,c)

    def test_create_only_disk_and_reopen_proof(self):
        with TemporaryDirectory() as root:
            seen=[]
            def opener(path,text):
                seen.append(path);self.assertTrue(path.is_file());self.assertEqual(path.read_bytes().decode(),text)
                return {'verified':True,'source':'test fixture'}
            state=execute_note(GOAL,root,base_url='http://localhost:1234/api/v1',planner=lambda *_:(plan(),[]),opener=opener)
            self.assertEqual(state['status'],'completed');self.assertEqual(len(seen),1)
            self.assertEqual(Path(state['path']).read_bytes(),TEXT.encode())
            self.assertEqual([x['op'] for x in state['receipts']],['mkdir','write_text','verify_text','open_notepad','report'])
            with self.assertRaises(WorkspaceToolError):WorkspaceTools(root)

    def test_invalid_plan_no_side_effect_and_unverified_open_keeps_partial(self):
        with TemporaryDirectory() as root:
            state=execute_note(GOAL,root,base_url='http://localhost:1234/api/v1',planner=lambda *_:(plan(path='Other.txt'),[]),opener=lambda *_:self.fail('must not open'))
            self.assertEqual(state['status'],'paused');self.assertEqual(list(Path(root).iterdir()),[])
        with TemporaryDirectory() as root:
            state=execute_note(GOAL,root,base_url='http://localhost:1234/api/v1',planner=lambda *_:(plan(),[]),opener=lambda *_:{'verified':False,'reason':'not established'})
            self.assertEqual(state['status'],'paused')
            self.assertTrue(state['verification']['disk_verified']);self.assertNotIn('answer',state)
            self.assertEqual((Path(root)/'Notes'/'Handover.txt').read_bytes(),TEXT.encode())

    def test_contradictory_or_extra_goals_rejected(self):
        with TemporaryDirectory() as root:
            with self.assertRaises(WorkspaceToolError):parse_note_contract(GOAL+" Do not save.",root)
            with self.assertRaises(WorkspaceToolError):parse_note_contract(GOAL+" Upload it.",root)
            with self.assertRaises(WorkspaceToolError):parse_note_contract(GOAL+" Upload it and do not overwrite.",root)
            self.assertIn("Send invoice",parse_note_contract(GOAL.replace("Review","Send invoice"),root)["required"])

    def test_existing_symlink_not_followed(self):
        with TemporaryDirectory() as root, TemporaryDirectory() as other:
            tools=WorkspaceTools(root);target=Path(other)/"existing.txt";target.write_text("untouched",encoding="utf-8")
            try:(Path(root)/"Alias").symlink_to(Path(other),target_is_directory=True)
            except OSError:self.skipTest("Windows symlink creation unavailable in this test environment")
            with self.assertRaises(WorkspaceToolError):tools.write_text("Alias/existing.txt",TEXT)
            self.assertEqual(target.read_text(encoding="utf-8"),"untouched")

    def test_exclusive_create_no_overwrite(self):
        with TemporaryDirectory() as root:
            tools=WorkspaceTools(root);tools.mkdir('Notes');tools.write_text('Notes/Handover.txt',TEXT)
            with self.assertRaises(FileExistsError):tools.write_text('Notes/Handover.txt','replacement')
            self.assertEqual(tools.read_text('Notes/Handover.txt'),TEXT)

    def test_cancel_at_safe_checkpoint_preserves_receipts(self):
        from bappu.task_dispatcher import TaskEvents
        with TemporaryDirectory() as root:
            stage=[]
            def progress(name,_):
                stage.append(name)
            state=execute_note(GOAL,root,base_url="http://localhost:1234/api/v1",planner=lambda *_:(plan(),[]),opener=lambda *_:self.fail("must not reopen after cancellation"),events=TaskEvents(progress,lambda:"write_text" in stage))
            self.assertEqual(state["status"],"cancelled")
            self.assertEqual([x["op"] for x in state["receipts"]],["mkdir","write_text"])
            self.assertEqual((Path(root)/"Notes"/"Handover.txt").read_bytes(),TEXT.encode())

    def test_cli_real_route_without_visual_agent(self):
        from bappu.cli import main
        with TemporaryDirectory() as root, patch('bappu.local_workspace_tools.execute_note',return_value={'status':'completed'}) as run:
            self.assertEqual(main(['--execute','--local-tools','--workspace-root',root,GOAL]),0)
            self.assertEqual(run.call_args.args[0],GOAL)
            self.assertEqual(run.call_args.args[1],Path(root))

if __name__=='__main__':unittest.main()

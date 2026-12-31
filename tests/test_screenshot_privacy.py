"""No image persistence unless explicitly opted in; offline transports and fixture screenshots."""
import hashlib,json,sqlite3,tempfile,unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch,Mock
from tests.desktop_fixture import Desktop,reply
from bappu.agent import ScreenAgent
from bappu.ui_mate import NativeAgent
from bappu.task_runner import _frame_refs,_evidence,run_task
from bappu import cli,clicky

class ScreenshotPrivacyTests(unittest.TestCase):
    def test_default_http_and_ws_keep_bytes_in_memory_and_frame_identity(self):
        image,capture=Desktop().capture();ctx={'task_id':'privacy','phase':'plan','upcoming':[]}
        payload={'answer':'plan','reason':'ready','task_complete':False,'actions':[],'task_state':{'plan':[{'objective':'Open panel','check':'Panel visible','prerequisites':[]}],'constraints':[]}}
        with tempfile.TemporaryDirectory() as d:
            target=Path(d)/'no-files'
            with patch('bappu.agent.MODEL_INPUT_SCREENSHOT_DIR',target):
                for transport in ('http','websocket'):
                    with ScreenAgent(transport=transport) as a:
                        with patch('bappu.agent._http_json',return_value={'output':[{'type':'message','content':json.dumps(payload)}]}) as http,patch.object(a,'_connect_sdk',return_value=(Mock(),Mock())):
                            if transport=='websocket':
                                with patch.object(a._socket,'predict',return_value=json.dumps(payload)) as predict:r=a.analyze('Open panel',image,capture,task_context=ctx)
                                self.assertEqual(predict.call_args.args[5],[image])
                                self.assertIn('anyOf',predict.call_args.args[-1])
                            else:
                                r=a.analyze('Open panel',image,capture,task_context=ctx)
                                self.assertFalse(http.call_args.kwargs['payload']['store'])
                            self.assertEqual(r.model_input_paths,[]);self.assertEqual(r.model_input_path,'');self.assertFalse(target.exists())
                            meta=r.model_input_frames[0];self.assertEqual(meta['sha256'],hashlib.sha256(image).hexdigest());self.assertEqual(meta['submitted_width'],capture.width)
                            self.assertNotIn('path',meta);self.assertEqual(_evidence({'frame':1,'evidence':'Panel visible'},{'id':'obs','frames':_frame_refs(r)})['frame_id'],meta['id'])
    def test_explicit_debug_writes_but_journal_reference_has_no_path(self):
        image,capture=Desktop().capture();raw={'output':[{'type':'message','content':'{"answer":"hello"}'}]}
        with tempfile.TemporaryDirectory() as d,patch('bappu.agent.MODEL_INPUT_SCREENSHOT_DIR',Path(d)),patch('bappu.agent._http_json',return_value=raw):
            with ScreenAgent(transport='http',persist_screenshots=True) as a:r=a.analyze('inspect',image,capture)
            self.assertEqual(Path(r.model_input_path).read_bytes(),image);self.assertNotIn(str(Path(d)),json.dumps(_frame_refs(r)))
    def test_native_default_no_files_and_history_remains_memory(self):
        image,capture=Desktop().capture();reply_text='<action>Click Open</action><tool_call><function=computer_use><parameter=action>left_click</parameter><parameter=coordinate>[125,250]</parameter></function></tool_call>'
        with tempfile.TemporaryDirectory() as d,patch('bappu.ui_mate._http_json',return_value={'choices':[{'message':{'content':reply_text}}]}) as req:
            target=Path(d)/'no-native-files';a=NativeAgent('http://localhost:1234/api/v1',output_dir=target)
            r=a.propose('Open',image,capture);self.assertIsNone(r['path']);self.assertFalse(target.exists());self.assertEqual(r['frame']['sha256'],hashlib.sha256(r['image']).hexdigest());a.commit(r);a.propose('Open',image,capture)
            self.assertEqual(len(a.history),1);self.assertFalse(target.exists());self.assertFalse(req.call_args.args[1]['store'])
    def test_journal_uses_frame_ids_even_old_mock_paths(self):
        desk=Desktop()
        def analyze(goal,frames,ctx):
            r=reply(plan=[{'objective':'Inspect panel','check':'Panel visible'}]) if ctx['phase']=='plan' else reply(step={'id':ctx['current_step']['id'],'frame':1,'evidence':'Panel visible','result':'satisfied'},complete=True,goal={'frame':1,'evidence':'Panel visible'})
            r.model_input_paths=['X:/private/screenshot.png'];r.model_input_frames=[{'id':'frame-id','sha256':'abc','path':'X:/private/screenshot.png','raw':'sensitive image'}];return r
        with tempfile.TemporaryDirectory() as d:
            db=Path(d)/'journal.db';status=run_task(goal='Inspect panel',resume_id=None,analyze=analyze,capture=desk.capture,execute_batch=lambda *_:self.fail(),max_rounds=4,max_actions=1,database=db)
            with closing(sqlite3.connect(db)) as con:events=' '.join(x[0] for x in con.execute('select detail from events'))
            self.assertNotIn('private/screenshot.png',events);self.assertNotIn('sensitive image',events);self.assertIn('frame-id',events);self.assertEqual(status['verification']['model_evidence']['frame_id'],'frame-id')
    def test_clicky_passes_in_memory_capture_to_entrypoint(self):
        frame=Desktop().capture()
        with patch.object(clicky,'capture_screenshots',return_value=[frame]),patch.object(clicky,'screen_agent_main',return_value=0) as run:
            self.assertEqual(clicky.run_instruction('inspect'),0);run.assert_called_once_with(['--','inspect'],captured_frame=frame)
        with patch.object(cli.ScreenAgent,'analyze',return_value=Mock(answer='answer',to_dict=Mock(return_value={'answer':'answer'}))) as analyze,patch.object(cli,'capture_screen',side_effect=AssertionError('second capture')):
            self.assertEqual(cli.main(['--compact','inspect'],captured_frame=frame),0);self.assertEqual(analyze.call_args.args[1],frame[0])
if __name__=='__main__':unittest.main()

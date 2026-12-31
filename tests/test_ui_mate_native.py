import tempfile,unittest
from pathlib import Path
from io import BytesIO
from PIL import Image
from bappu.ui_mate import NativeRejected,parse_message,translate,image_data
from bappu.types import CaptureInfo
from bappu.native_task import run_native

class TestNative(unittest.TestCase):
    def test_xml_coordinate_bounds(self):
        raw='<action>Click Save</action><tool_call><function=computer_use><parameter=action>left_click</parameter><parameter=coordinate>[999,0]</parameter></function></tool_call>'
        calls,desc=parse_message({'content':raw}); actions,_=translate(calls,CaptureInfo(880,520,10,20),desc)
        self.assertEqual(actions[0].screen_coordinates,{'x':889,'y':20});self.assertEqual(actions[0].target,'Click Save')
    def test_unsafe(self):
        for calls in ([{'action':'exec','text':'evil'}],[{'action':'left_click','coordinate':[1000,0]}],[{'action':'left_click','coordinate':[True,0]}],[{'action':'type','text':'abc\n'}],[{'action':'finished','status':'success'},{'action':'click','coordinate':[0,1]}]):
            with self.assertRaises(NativeRejected):translate(calls,CaptureInfo(10,10))
        with self.assertRaises(NativeRejected):parse_message({'content':'<tool_call><function=evil></function></tool_call>'})
        with self.assertRaises(NativeRejected):parse_message({'content':'<tool_call><function=computer_use><parameter=action>type</parameter><parameter=action>click</parameter></function></tool_call>'})
    def test_resize(self):
        b=BytesIO();Image.new('RGB',(880,520)).save(b,format='PNG');im=Image.open(BytesIO(image_data(b.getvalue())));self.assertEqual(im.size,(896,512))
    def test_guard_and_fallback(self):
        class Stub:
            model='native'; history=[]
            def propose(self,*a):raise NativeRejected('bad XML')
        with tempfile.TemporaryDirectory() as d:
            state=run_native(goal='test',agent=Stub(),capture=lambda:(b'x',CaptureInfo(10,10)),execute_batch=lambda *_:self.fail('dispatch'),approve=lambda *_:self.fail('approval'),database=Path(d)/'task.db',allow_fallback=True)
            self.assertTrue(state['native_fallback_eligible']);self.assertEqual(state['attempted_actions'],0)
    def test_receipts_history_and_unverified_completion(self):
        class Stub:
            model='native'
            def __init__(self):self.history=[]
            def propose(self,*a):
                act=not self.history; actions,terminal=translate([{'action':'click','coordinate':[123,456]}] if act else [{'action':'finished','status':'success'}],CaptureInfo(10,10),'Click button' if act else 'Done')
                return {'actions':actions,'terminal':terminal,'raw':{},'calls':[],'path':'frame.png','description':'done'}
            def commit(self,p):self.history.append(p)
        agent=Stub()
        def execute(actions,checkpoint):checkpoint(0,'in_flight');checkpoint(0,'dispatched')
        with tempfile.TemporaryDirectory() as d:
            state=run_native(goal='test',agent=agent,capture=lambda:(b'x',CaptureInfo(10,10)),execute_batch=execute,approve=lambda *_:True,database=Path(d)/'task.db');self.assertEqual(state['status'],'unverified');self.assertEqual(state['attempted_actions'],1);self.assertEqual(len(agent.history),1);self.assertFalse(state['native_fallback_eligible'])
    def test_declined_no_dispatch(self):
        class Stub:
            model='native'
            def propose(self,*a):return {'actions':translate([{'action':'click','coordinate':[123,456]}],CaptureInfo(10,10))[0],'terminal':None,'raw':{},'calls':[],'path':'frame.png'}
        with tempfile.TemporaryDirectory() as d:
            state=run_native(goal='test',agent=Stub(),capture=lambda:(b'x',CaptureInfo(10,10)),execute_batch=lambda *_:self.fail('dispatch'),approve=lambda *_:False,database=Path(d)/'task.db',allow_fallback=True);self.assertEqual(state['attempted_actions'],0);self.assertFalse(state['native_fallback_eligible'])
if __name__=='__main__':unittest.main()

import unittest,json,tempfile
from pathlib import Path
from unittest.mock import patch
from bappu.coordinates import _parse_point,_parse_action_point,_parse_bbox,_scale_point,_apply_offset_point
from bappu.desktop_protocol import task_response_schema
from bappu.strict_contract import validate
from bappu.agent import ScreenAgent
from bappu.responses import ModelResponseError
from tests.desktop_fixture import Desktop

class StrictTests(unittest.TestCase):
    def test_coordinate_space(self):
        for point in ({'x':1,'y':1},{'x':1000,'y':1000},{'x':0,'y':0}):
            self.assertEqual(_parse_point(point,880,520,'normalized'),_parse_action_point(point,880,520,'normalized'))
        self.assertEqual(_parse_point({'x':1,'y':1},880,520,'normalized'),{'x':1,'y':1})
        self.assertEqual(_parse_point({'x':1000,'y':1000},880,520,'normalized'),{'x':879,'y':519})
        for x in (-1,1001,True,float('inf'),float('nan'),.5,'1'):
            self.assertIsNone(_parse_point({'x':x,'y':0},880,520,'normalized'))
        self.assertIsNone(_parse_bbox([0,0,1001,5],880,520,'normalized'))
        self.assertEqual(_apply_offset_point(_scale_point({'x':100,'y':50},440,260,880,520),-900,20),{'x':-700,'y':120})
    def test_plan_guard_and_schema(self):
        ctx={'phase':'plan'};schema=task_response_schema(ctx,1000,1000,1,strict=True)
        reply={'outcome':'plan','answer':'plan','reason':'ready','task_complete':False,'actions':[],'task_state':{'plan':[{'objective':'Open editor','check':'Editor open','prerequisites':[]}],'constraints':[]}}
        with self.assertRaises(ModelResponseError):validate(json.dumps(reply),schema,'Open editor, do not submit.',ctx)
        reply['task_state']['constraints']=['Do not submit']
        validate(json.dumps(reply),schema,'Open editor, do not submit.',ctx)
        reply['task_state']={}
        with self.assertRaises(ModelResponseError):validate(json.dumps(reply),schema,'Open editor',ctx)
    def test_action_validation(self):
        ctx={'phase':'act','current_step':{'id':'X'},'upcoming':[{}],'model_routing':{'live_single_action':True}};schema=task_response_schema(ctx,1000,1000,1,strict=True)
        good={'outcome':'action','answer':'click','reason':'visible','task_complete':False,'task_state':{'action_step_id':'X'},'actions':[{'action':'click','found':True,'target':'Editor','coordinates':{'x':123,'y':234}}]}
        validate(json.dumps(good),schema,'Open editor',ctx)
        for mutation in ('bad_point','wrong_step','extra','multi'):
            obj=json.loads(json.dumps(good))
            if mutation=='bad_point':obj['actions'][0]['coordinates']['x']=1001
            if mutation=='wrong_step':obj['task_state']['action_step_id']='Y'
            if mutation=='extra':obj['actions'][0]['arbitrary']='ignored?'
            if mutation=='multi':obj['actions']*=2
            with self.assertRaises(ModelResponseError):validate(json.dumps(obj),schema,'Open editor',ctx)
    def test_bounded_repair_http_same_auth_and_schema(self):
        ctx={'task_id':'test','phase':'plan','upcoming':[],'model_routing':{}}
        good={'outcome':'plan','answer':'plan','reason':'ready','task_complete':False,'actions':[],'task_state':{'plan':[{'objective':'Open editor','check':'Editor open','prerequisites':[]}],'constraints':[]}}
        envelope=lambda r:{'choices':[{'message':{'content':json.dumps(r)}}],'usage':{'prompt_tokens':23}}
        with tempfile.TemporaryDirectory() as d,patch('bappu.agent.MODEL_INPUT_SCREENSHOT_DIR',Path(d)),patch('bappu.agent._http_json',side_effect=[envelope({}),envelope(good)]) as call,ScreenAgent(transport='http',api_key='token',contract_v2=True) as agent:
            r=agent.analyze('Open editor',*Desktop().capture(),task_context=ctx)
            self.assertEqual(call.call_count,2);self.assertEqual(call.call_args.kwargs['api_key'],'token');self.assertEqual(call.call_args.args[0],'http://localhost:1234/v1/chat/completions');self.assertIn('response_format',call.call_args.kwargs['payload']);self.assertEqual(len(r.protocol_metrics['repair_errors']),1)
        with tempfile.TemporaryDirectory() as d,patch('bappu.agent.MODEL_INPUT_SCREENSHOT_DIR',Path(d)),patch('bappu.agent._http_json',return_value=envelope({})) as call,ScreenAgent(transport='http',contract_v2=True) as agent:
            with self.assertRaises(ModelResponseError):agent.analyze('Open editor',*Desktop().capture(),task_context=ctx)
            self.assertEqual(call.call_count,2)
    def test_repeated_effect_on_same_frame_stops(self):
        from bappu.task_runner import run_task
        from tests.desktop_fixture import reply,click,OPEN
        desk=Desktop(); sent=[]
        def analyze(goal,frames,ctx):
            if ctx['phase']=='plan':return reply(plan=[{'objective':'Open panel','check':'Panel open'}])
            if ctx['phase']=='verify':return reply(step={'id':ctx['current_step']['id'],'frame':1,'evidence':'Panel still closed','result':'not_satisfied','retry_safe':True})
            return reply(actions=[click(OPEN)],action_step_id=ctx['current_step']['id'])
        def execute(actions,checkpoint):
            checkpoint(0,'in_flight');sent.append(actions);checkpoint(0,'dispatched')
        with tempfile.TemporaryDirectory() as d:
            result=run_task(goal='Open panel',resume_id=None,analyze=analyze,capture=desk.capture,execute_batch=execute,max_rounds=8,max_actions=8,database=Path(d)/'tasks.db',model_routing={'strict_contract':True})
        self.assertEqual(len(sent),1);self.assertIn('Repeated action',result['pause_reason'])
    def test_live_multi_action_rejected_without_dispatch(self):
        from bappu.task_runner import run_task
        from tests.desktop_fixture import reply,click,OPEN
        desk=Desktop()
        def analyze(goal,frames,ctx):
            if ctx['phase']=='plan':return reply(plan=[{'objective':'Inspect panel','check':'Panel open'}])
            return reply(actions=[click(OPEN),click(OPEN)],action_step_id=ctx['current_step']['id'])
        with tempfile.TemporaryDirectory() as d:
            result=run_task(goal='Inspect panel',resume_id=None,analyze=analyze,capture=desk.capture,execute_batch=lambda *a,**k:self.fail('unsafe dispatch'),max_rounds=8,max_actions=8,database=Path(d)/'tasks.db',provider=desk,model_routing={'strict_contract':True})
        self.assertIn('fresh observation',result['pause_reason']);self.assertEqual(result['attempted_actions'],0)

    def test_entrypoint_selects_strict_hybrid_and_single_action(self):
        from bappu import cli
        with patch.object(cli,'_run_command',return_value=0) as run:
            rc=cli.main(['--execute','--strict-contract','--planner-model','tencent_ui-mate-9b','--executor-model','qwen/qwen3-vl-4b','--transport','websocket','Open panel'])
        self.assertEqual(rc,0);client,args=run.call_args.args
        self.assertTrue(client.contract_v2);self.assertTrue(args.task_routing['strict_contract']);self.assertTrue(args.task_routing['live_single_action'])
    def test_two_stale_screens_stop_without_dispatch(self):
        from bappu.task_runner import run_task
        from tests.desktop_fixture import reply,click,OPEN
        desk=Desktop()
        def analyze(goal,frames,ctx):
            if ctx['phase']=='plan':return reply(plan=[{'objective':'Open panel','check':'Panel open'}])
            desk.change_frame=True
            return reply(actions=[click(OPEN)],action_step_id=ctx['current_step']['id'])
        with tempfile.TemporaryDirectory() as d:
            result=run_task(goal='Open panel',resume_id=None,analyze=analyze,capture=desk.capture,execute_batch=lambda *_a,**_k:self.fail('stale dispatch'),max_rounds=8,max_actions=8,database=Path(d)/'tasks.db',model_routing={'strict_contract':True})
        self.assertEqual(result['attempted_actions'],0);self.assertIn('Two stale observations',result['pause_reason'])

    def test_guard_only_step_rejected(self):
        ctx={'phase':'plan'};schema=task_response_schema(ctx,1000,1000,1,strict=True)
        reply={'outcome':'plan','answer':'plan','reason':'ready','task_complete':False,'actions':[],'task_state':{'plan':[{'objective':'Open editor','check':'Editor open','prerequisites':[]},{'objective':'Avoid clicking any submit button','check':'No submission','prerequisites':[]}],'constraints':['do not submit']}}
        with self.assertRaisesRegex(ModelResponseError,'Guard-only objective'):validate(json.dumps(reply),schema,'Open editor, do not submit.',ctx)
        reply['task_state']['plan'].pop();reply['task_state']['plan'][0]['check']='Click Open editor'
        with self.assertRaisesRegex(ModelResponseError,'observable result'):validate(json.dumps(reply),schema,'Open editor, do not submit.',ctx)
        reply['task_state']['plan'][0]['check']='Editor open';validate(json.dumps(reply),schema,'Open editor, do not submit.',ctx)
        reply['task_state']['plan'][0]['check']='Click the Message input field'
        with self.assertRaisesRegex(ModelResponseError,'observable result'):validate(json.dumps(reply),schema,'Open editor, do not submit.',ctx)
        reply['task_state']['plan'][0]['check']="Click search text field and verify it's focused"
        validate(json.dumps(reply),schema,'Open editor, do not submit.',ctx)

    def test_unresolved_dispatched_batch_reobserves_without_replay(self):
        from bappu.task_runner import run_task
        from tests.desktop_fixture import reply,click,OPEN
        desk=Desktop();sent=[];verifies=[]
        def analyze(goal,frames,ctx):
            if ctx['phase']=='plan':return reply(plan=[{'objective':'Open panel','check':'Panel open'}])
            if ctx['phase']=='act':return reply(actions=[click(OPEN)],action_step_id=ctx['current_step']['id'])
            verifies.append(ctx['pending_batch']['batch_id']); current=ctx['current_step']['id']
            return reply(step={'id':current,'frame':1,'evidence':'Loading' if len(verifies)==1 else 'Panel open','result':'not_satisfied' if len(verifies)==1 else 'satisfied'},complete=len(verifies)>1,**({'goal':{'frame':1,'evidence':'Panel open'}} if len(verifies)>1 else {}))
        def execute(actions,checkpoint):checkpoint(0,'in_flight');sent.append(actions);checkpoint(0,'dispatched')
        with tempfile.TemporaryDirectory() as d:
            result=run_task(goal='Open panel',resume_id=None,analyze=analyze,capture=desk.capture,execute_batch=execute,max_rounds=8,max_actions=8,database=Path(d)/'tasks.db',model_routing={'strict_contract':True})
        self.assertEqual(len(sent),1);self.assertEqual(len(verifies),2);self.assertEqual(verifies[0],verifies[1]);self.assertTrue(result['verification']['model_claimed_complete'])

if __name__=='__main__':unittest.main()

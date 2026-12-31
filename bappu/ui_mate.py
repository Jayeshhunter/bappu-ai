"""Opt-in UI-Mate reactive adapter. Native XML is data, never code.
Reference protocol: Tencent/UI-Mate agents/ui_mate_agent.py, commit
5eadd5fe95eb9d78bb221fefee25dc2deec58d9a (Apache-2.0)."""
from __future__ import annotations
import base64,json,re,time,math
from io import BytesIO
from pathlib import Path
from datetime import datetime
from PIL import Image
from .lmstudio_http import _http_json,normalize_base_url
from .types import ActionStep,CaptureInfo
from .config import SCREENSHOT_ROOT
from .imaging import frame_metadata
from .desktop_protocol import MAX_ACTION_STEPS

MODEL='tencent_ui-mate-9b'
SYSTEM = '''You are a helpful GUI agent. Use the mouse and keyboard to interact with a desktop GUI. You have no terminal. Screen coordinates are relative integers from 0 to 999 in both axes. Consult the screenshot for each click, aim at the center of the target. If an action fails, inspect the next screenshot and adapt. To complete a task, verify the visible result before reporting success. Do not use scripting or macros.
# Tools
<tools>
{"type":"function","function":{"name":"computer_use","description":"Interact with a computer using mouse, keyboard, and screenshots.","parameters":{"type":"object","properties":{"action":{"type":"string","enum":["left_click","right_click","middle_click","double_click","triple_click","drag","mouse_move","type","hotkey","press","key_down","key_up","scroll","wait","call_user","finished"]},"coordinate":{"type":"array","description":"[x,y] in relative coordinates 0-999; required for clicks, move and drag"},"text":{"type":"string","description":"Text to type or request from user"},"keys":{"type":"array","description":"Key names, for example [\"ctrl\",\"v\"]"},"pixels":{"type":"number"},"direction":{"type":"string","enum":["vertical","horizontal"]},"time":{"type":"number","description":"Seconds to wait"},"status":{"type":"string","enum":["success","failure"]}},"required":["action"]}}}
</tools>
Give reasoning in <think>...</think>, then a short imperative in <action>...</action>, then one or more calls in the native XML format:
<tool_call>
<function=computer_use>
<parameter=action>left_click</parameter>
<parameter=coordinate>[500, 500]</parameter>
</function>
</tool_call>
When the goal is visibly complete, use a computer_use call with action=finished and status=success. Do not put other text after the tool calls.'''



class NativeRejected(ValueError): pass


def image_data(raw):
    with Image.open(BytesIO(raw)) as im:
        w,h=im.size; scale=min(1,8192/max(w,h),math.sqrt((16*16*4*12800)/(w*h)))
        im=im.resize((max(32,round(w*scale/32)*32),max(32,round(h*scale/32)*32)))
        b=BytesIO(); im.convert('RGB').save(b,format='PNG'); return b.getvalue()


def parse_message(message):
    raw=message.get('content') or ''
    if not isinstance(raw,str): raise NativeRejected('Native response content is not text')
    calls=[]
    for body in re.findall(r'<tool_call>(.*?)</tool_call>',raw,re.S):
        if not re.fullmatch(r'\s*<function=computer_use>.*?</function>\s*',body,re.S): raise NativeRejected('Unknown tool')
        params={}
        for k,v in re.findall(r'<parameter=([^>]+)>\s*(.*?)\s*</parameter>',body,re.S):
            if k in params: raise NativeRejected('Duplicate parameter')
            if k in ('coordinate','keys'):
                try:v=json.loads(v)
                except ValueError as exc: raise NativeRejected('Invalid coordinate/key array') from exc
            params[k]=v
        calls.append(params)
    if message.get('tool_calls'):
        if calls: raise NativeRejected('Ambiguous duplicate API/XML calls')
        for item in message['tool_calls']:
            f=item.get('function',{})
            if f.get('name')!='computer_use': raise NativeRejected('Unknown API tool')
            p=f.get('arguments',{})
            if isinstance(p,str):
                try:p=json.loads(p)
                except ValueError as exc:raise NativeRejected('Invalid tool arguments') from exc
            if not isinstance(p,dict):raise NativeRejected('Invalid arguments')
            calls.append(p)
    if not calls or len(calls)>MAX_ACTION_STEPS: raise NativeRejected('Missing or excessive native actions')
    # Never ask the executor to interpret model text, paths or code.
    desc=re.search(r'<action>\s*(.*?)\s*</action>',raw,re.S)
    return calls, desc.group(1).strip()[:240] if desc else ''


def translate(calls,capture,description=''):
    actions=[]; terminal=None
    for c in calls:
        act=c.get('action')
        fields={'left_click':{'coordinate'},'click':{'coordinate'},'double_click':{'coordinate'},'right_click':{'coordinate'},'mouse_move':{'coordinate'},'type':{'text'},'wait':{'time'},'finished':{'status'},'call_user':{'text'}}
        if act not in fields or set(c)-({'action'}|fields[act]):raise NativeRejected('Unknown or unsafe action/parameter: '+str(act))
        if act in ('wait','finished','call_user'):
            if len(calls)!=1:raise NativeRejected('Control call must be alone')
            if act=='finished' and c.get('status') not in ('success','failure'):raise NativeRejected('Invalid completion status')
            if act=='wait':
                try:delay=float(c.get('time'))
                except (TypeError,ValueError):raise NativeRejected('Invalid wait')
                if not math.isfinite(delay) or not 0<=delay<=5:raise NativeRejected('Wait exceeds five seconds')
                terminal={'kind':'wait','seconds':delay}
            elif act=='finished':terminal={'kind':'finished','status':c['status']}
            else:terminal={'kind':'call_user','text':str(c.get('text',''))[:500]}
            continue
        point=screen=None;text=None
        if act=='type':
            text=c.get('text')
            if not isinstance(text,str) or not 0<len(text)<=1000 or any(ord(x)<32 for x in text):raise NativeRejected('Invalid or control-character text')
        else:
            xy=c.get('coordinate')
            if not isinstance(xy,list) or len(xy)!=2 or not all(type(x) in (int,float) and math.isfinite(x) and 0<=x<=999 for x in xy):raise NativeRejected('Coordinates outside native 0..999')
            x=min(capture.width-1,int(xy[0]*capture.width/999)); y=min(capture.height-1,int(xy[1]*capture.height/999))
            point={'x':x,'y':y};screen={'x':x+capture.offset_x,'y':y+capture.offset_y}
        actions.append(ActionStep({'left_click':'click','mouse_move':'move'}.get(act,act),True,description or None,point,screen,None,None,text,[],None,None,None))
    return actions,terminal


def _txt(t):return {'type':'text','text':t}
def _img(b):return {'type':'image_url','image_url':{'url':'data:image/png;base64,'+base64.b64encode(b).decode()}}


class NativeAgent:
    def __init__(self,base_url,api_key=None,model=MODEL,timeout=90,max_tokens=4096,temperature=0,output_dir=None,persist_screenshots=False):
        base=normalize_base_url(base_url); self.url=(base[:-7] if base.endswith('/api/v1') else base[:-3])+'/v1/chat/completions'
        self.api_key=api_key;self.model=model;self.timeout=timeout;self.max_tokens=max_tokens;self.temperature=temperature
        self.history=[];self.output_dir=Path(output_dir or SCREENSHOT_ROOT/'native_inputs');self.persist_screenshots=persist_screenshots
    def propose(self,goal,raw,capture):
        encoded=image_data(raw);path=None
        with Image.open(BytesIO(encoded)) as image:width,height=image.size
        metadata=frame_metadata(encoded,capture,width,height,'image/png')
        if self.persist_screenshots:
            self.output_dir.mkdir(parents=True,exist_ok=True)
            path=self.output_dir/(datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'.png');path.write_bytes(encoded)
        history=self.history[-4:]
        previous='\n'.join(x[2] for x in self.history[:-4]) or 'None'
        instruction='\nPlease generate the next move according to the UI screenshot, instruction and previous actions.\n\nInstruction: '+goal+'\n\nPrevious actions:\n'+previous
        messages=[{'role':'system','content':[_txt(SYSTEM)]}]
        for i,(img,reply,_) in enumerate(history):
            content=[_img(img),_txt(instruction)] if i==0 else [_txt('<tool_response>\n'),_img(img),_txt('\n</tool_response>')]
            messages.extend([{'role':'user','content':content},{'role':'assistant','content':[_txt(reply)]}])
        messages.append({'role':'user','content':[_txt('<tool_response>\n'),_img(encoded),_txt('\n</tool_response>')] if history else [_img(encoded),_txt(instruction)]})
        data=_http_json(self.url,{'model':self.model,'messages':messages,'temperature':self.temperature,'top_p':0.95,'max_tokens':self.max_tokens,'stream':False,'store':False},api_key=self.api_key,timeout=self.timeout)
        choice=data['choices'][0];m=choice['message'];calls,desc=parse_message(m);actions,terminal=translate(calls,capture,desc)
        return {'actions':actions,'terminal':terminal,'description':desc,'raw':m,'calls':calls,'path':str(path) if path else None,'frame':metadata,'image':encoded}
    def commit(self,proposal):
        # Only record a model turn after independently admitted dispatch/observation.
        raw=proposal['raw'].get('content') or ''
        if not raw:
            raw=''.join('<tool_call><function=computer_use>'+''.join(f'<parameter={k}>{json.dumps(v) if isinstance(v,(list,dict)) else v}</parameter>' for k,v in c.items())+'</function></tool_call>' for c in proposal['calls'])
        self.history.append((proposal['image'],raw,proposal['description']))
        self.history=self.history[-50:]

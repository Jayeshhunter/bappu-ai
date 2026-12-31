"""Opt-in guarded desktop task service for the general agent."""
from __future__ import annotations
import re
import ctypes
import json
import os
import subprocess
import time
from pathlib import Path
from .config import MAX_FOLLOW_UP_SCREENSHOTS,MAX_TOTAL_ACTIONS
from .agent import ScreenAgent
from .task_runner import run_task
from .imaging import capture_screen
from .actions import execute_actions,guarded_click
from .windows_controls import WindowsControls
from .graph_orchestrator import DEFAULT_PLANNER,DEFAULT_GROUNDING
from .task_dispatcher import TaskCancelled
from .notepad_verifier import _idle_ms
from .control_verifier import parse_goal,assess,clickable_for,confirm_point

# Generic safety categories, never infer consent to consequences from tool text.
CONSEQUENTIAL=re.compile(r"\b(?:purchase|buy now|checkout|pay(?:ment)?|place order|delete|remove permanently|format disk|send|submit|publish|install|uninstall|sign in|log in|password|credential|transfer|withdraw|trade|confirm|accept terms|subscribe|cancel subscription)\b",re.I)

def check_proposal(response):
    for action in response.actions:
        target=str(action.target or "")
        if CONSEQUENTIAL.search(target) or CONSEQUENTIAL.search(str(action.text or "")):
            raise ValueError("Consequential or credential-related action requires separate specific approval; no dispatch.")
        if action.action in {"click","double_click","right_click","drag"} and not target.strip():
            raise ValueError("Unidentified desktop action target; no dispatch.")
        if action.action in {"hotkey","press"} and any(str(k).lower() in {"delete","del","f4"} for k in action.keys):
            raise ValueError("Potentially destructive key action requires review; no dispatch.")

def installed_apps():
    """Read registered Start-menu inventory; never execute model-built shell text."""
    if os.name!="nt":return []
    powershell=Path(os.environ.get("WINDIR",r"C:\Windows"))/"System32"/"WindowsPowerShell"/"v1.0"/"powershell.exe"
    command="Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress"
    result=subprocess.run([str(powershell),"-NoProfile","-NonInteractive","-Command",command],
        capture_output=True,text=True,encoding="utf-8",errors="replace",timeout=12,check=True,
        creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    rows=json.loads(result.stdout or "[]")
    return rows if isinstance(rows,list) else [rows]

def explicit_launch(goal,apps):
    """Bind only a direct open/start/launch request to exactly one observed app."""
    match=re.fullmatch(r"\s*(?:please\s+)?(?:open|launch|start)\s+(.+?)(?:\s+and\s+(?:then\s+)?(.+)|\s+then\s+(.+))?\s*[.!]?",goal,re.I)
    if not match:return None
    name=match[1].strip().strip('"').strip("'")
    rows=[a for a in apps if str(a.get("Name","")).casefold()==name.casefold()
          and re.fullmatch(r"[A-Za-z0-9_.!{}-]{1,250}",str(a.get("AppID","")))]
    if len(rows)!=1:return None
    return {"name":rows[0]["Name"],"app_id":rows[0]["AppID"],"remaining":(match[2] or match[3] or "").strip()}

def foreground_title():
    if os.name!="nt":return ""
    from ctypes import wintypes
    u=ctypes.windll.user32;u.GetForegroundWindow.restype=wintypes.HWND
    h=u.GetForegroundWindow();buf=ctypes.create_unicode_buffer(512)
    if h:u.GetWindowTextW(h,buf,len(buf))
    return buf.value

def launch_registered_app(plan,events):
    """Launch exact registered app ID via Windows shell, no arbitrary program."""
    name=plan["name"];app_id=plan["app_id"]
    def matches(title):return bool(re.search(r"(?<!\w)"+re.escape(name)+r"(?!\w)",title,re.I))
    if matches(foreground_title()):
        return {"verified":True,"name":name,"status":"already_foreground","title":foreground_title()}
    events.emit("desktop_launch","Opening registered app: "+name)
    stamp=_idle_ms()[1];events.check()
    explorer=Path(os.environ.get("WINDIR",r"C:\Windows"))/"explorer.exe"
    subprocess.Popen([str(explorer),"shell:AppsFolder"+chr(92)+app_id],shell=False)
    until=time.monotonic()+8
    while time.monotonic()<until:
        events.check()
        if _idle_ms()[1]!=stamp:raise TaskCancelled("User input changed during app launch verification.")
        title=foreground_title()
        if matches(title):return {"verified":True,"name":name,"status":"opened","title":title}
        time.sleep(.2)
    return {"verified":False,"name":name,"status":"unverified","reason":"The registered application launch was requested but foreground identity was not verified."}

def execute_exact_controls(goal,events,provider=None):
    """Fast generic UIA capability for exact user-intent controls.
    An independently recognized goal and unique control need no expensive
    visual-model guess. Ambiguous/unsupported goals remain with the graph.
    """
    requirements=parse_goal(goal)
    if not requirements or any(r["kind"] not in {"visible","toggle"} for r in requirements):return None
    # MSS establishes per-monitor DPI awareness on first capture. Do it
    # before UIA reads so both snapshots and action points are physical pixels.
    events.check();capture_screen(1)
    provider=provider or WindowsControls()
    try:before=provider.snapshot()
    except (OSError,RuntimeError,ImportError):return None
    if before.issue or not before.scope:return None
    scope=before.scope;receipts=[]
    checks=[assess(r,before) for r in requirements]
    if any(x["status"] not in {"verified","mismatch"} for x in checks):return None
    for req in requirements:
        events.check();snap=provider.snapshot();verdict=assess(req,snap)
        if snap.scope!=scope:return {"status":"paused","reason":"Foreground app changed.","control_receipts":receipts}
        if verdict["status"]=="verified":
            receipts.append({"target":req["name"],"dispatched":False,"verified":True,"verification":verdict});continue
        target=clickable_for(req,snap)
        if verdict["status"]!="mismatch" or not target or CONSEQUENTIAL.search(target.name):
            return {"status":"paused","reason":"Control no longer uniquely safe to invoke.","control_receipts":receipts}
        events.emit("desktop_control","Invoking observed control: "+target.name)
        stamp=_idle_ms()[1];_,info=capture_screen(1)
        point=target.center();action=guarded_click(target.name,point,info)
        latest=provider.snapshot()
        if _idle_ms()[1]!=stamp or latest.scope!=scope or clickable_for(req,latest)!=target:
            return {"status":"paused","reason":"Control changed before invocation.","control_receipts":receipts}
        ok,reason=confirm_point(provider,latest,target,point)
        if not ok:return {"status":"paused","reason":reason,"control_receipts":receipts}
        events.check()
        try:provider.perform(action,target,scope,"invoke" if req["kind"]=="visible" else "toggle")
        except Exception as exc:return {"status":"paused","reason":"Invocation not confirmed; no replay. "+str(exc)[:180],"control_receipts":receipts}
        item={"target":target.name,"dispatched":True,"verified":False};receipts.append(item)
        deadline=time.monotonic()+3
        while time.monotonic()<deadline:
            events.check();after=provider.snapshot()
            if after.scope!=scope:break
            verdict=assess(req,after)
            if verdict["status"]=="verified":item.update(verified=True,evidence=verdict["detail"],verification=verdict);break
            time.sleep(.2)
        if not item["verified"]:return {"status":"paused","reason":"Control invoked once, but independent outcome not established; no replay.","control_receipts":receipts}
    return {"status":"completed","answer":"Requested desktop control state independently verified.","control_receipts":receipts}

def execute_desktop(goal,*,base_url,model,events,timeout=45):
    if CONSEQUENTIAL.search(goal):
        return {"status":"paused","reason":"This request may cause consequential changes. Specific approval and supported action details are required; nothing was dispatched."}
    receipts=[]
    # A direct explicit app open is a generic native capability rather than
    # asking a visual model to reinvent the Windows Start menu. The
    # remaining natural-language task stays with the guarded visual runner.
    if re.match(r"\s*(?:please\s+)?(?:open|launch|start)\b",goal,re.I):
        events.emit("desktop","Reading registered app inventory and preparing the approved app.")
        try:plan=explicit_launch(goal,installed_apps())
        except (OSError,ValueError,subprocess.SubprocessError):plan=None
        if plan:
            proof=launch_registered_app(plan,events);receipts.append(proof)
            if not proof["verified"]:return {"status":"paused","reason":proof["reason"],"app_receipts":receipts}
            if not plan["remaining"]:return {"status":"completed","answer":"Opened and verified "+plan["name"]+".","app_receipts":receipts}
            # Preserve the original requested effect after the actually
            # verified launch. No model-generated replacement goal.
            goal=plan["remaining"]
    exact=execute_exact_controls(goal,events)
    if exact is not None:
        if receipts:exact["app_receipts"]=receipts
        return exact
    routing={"planner":DEFAULT_PLANNER,"executor":DEFAULT_GROUNDING,"planner_input":"vision","transport":"websocket",
        "max_tokens":4096,"planner_max_tokens":4096,"hybrid":True,"strict_contract":True,"live_single_action":True,"langgraph":True,"native_patterns":True}
    events.emit("desktop","Starting guarded desktop agent. Stay within the current approved app.")
    with ScreenAgent(base_url=base_url,model=routing["executor"],planner_model=routing["planner"],transport="websocket",
                     contract_v2=True,max_tokens=4096,timeout=timeout,persist_screenshots=False) as agent:
        missing={routing["executor"],routing["planner"]}.difference(agent.available_models())
        if missing:return {"status":"paused","reason":"Load required local models: "+", ".join(sorted(missing))}
        input_stamp=None
        def analyze(g,frames,context):
            events.emit("desktop_observe","Analyzing current desktop; no screenshot saved.")
            return agent.analyze(g,*frames[-1],task_context=context,earlier_frames=frames[:-1])
        def report(response,state):
            events.check()
            if input_stamp is not None and _idle_ms()[1]!=input_stamp:raise TaskCancelled("User input changed during desktop observation; no action dispatched.")
            check_proposal(response)
            events.emit("desktop_plan",str(response.answer or "Reviewing next guarded action.")[:240])
        def capture():
            nonlocal input_stamp
            events.check();input_stamp=_idle_ms()[1];return capture_screen(1)
        def execute(actions,checkpoint=None):
            events.check()
            # The task engine still performs independent UIA, scope, freshness,
            # receipt and effect verification before this deterministic dispatch.
            return execute_actions(actions,checkpoint=checkpoint)
        state=run_task(goal=goal,resume_id=None,analyze=analyze,capture=capture,execute_batch=execute,
            report=report,provider=WindowsControls(),action_factory=guarded_click,model_routing=routing,
            max_rounds=MAX_FOLLOW_UP_SCREENSHOTS+1,max_actions=MAX_TOTAL_ACTIONS,show_progress=False)
        if events.cancelled and events.cancelled() and state.get("status")!="completed":state["status"]="cancelled"
        if receipts:state["app_receipts"]=receipts
        if state.get("status")=="completed":state["answer"]="Desktop task independently verified."
        return state

"""Opt-in guarded desktop task service for the general agent."""
from __future__ import annotations
import re
from .config import MAX_FOLLOW_UP_SCREENSHOTS,MAX_TOTAL_ACTIONS
from .agent import ScreenAgent
from .task_runner import run_task
from .imaging import capture_screen
from .actions import execute_actions,guarded_click
from .windows_controls import WindowsControls
from .graph_orchestrator import DEFAULT_PLANNER,DEFAULT_GROUNDING
from .task_dispatcher import TaskCancelled
from .notepad_verifier import _idle_ms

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

def execute_desktop(goal,*,base_url,model,events,timeout=45):
    if CONSEQUENTIAL.search(goal):
        return {"status":"paused","reason":"This request may cause consequential changes. Specific approval and supported action details are required; nothing was dispatched."}
    routing={"planner":DEFAULT_PLANNER,"executor":DEFAULT_GROUNDING,"planner_input":"vision","transport":"websocket",
        "max_tokens":4096,"planner_max_tokens":4096,"hybrid":True,"strict_contract":True,"live_single_action":True,"langgraph":True}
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
        if state.get("status")=="completed":state["answer"]="Desktop task independently verified."
        return state

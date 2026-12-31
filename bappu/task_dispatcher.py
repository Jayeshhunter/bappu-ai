"""Typed shared application entry points for CLI and the trusted overlay."""
from __future__ import annotations
from dataclasses import dataclass,replace
from pathlib import Path
from typing import Callable,Literal
from urllib.parse import urlsplit
import time
import os

from .lmstudio_http import _http_json,_extract_response_text,normalize_base_url

Mode=Literal["auto","chat","screen","research","workspace","browser","desktop"]

class TaskCancelled(Exception):pass

@dataclass(frozen=True)
class TaskRequest:
    mode: Mode
    goal: str
    base_url: str
    model: str
    timeout: int=45
    api_key: str | None=None
    research_provider: str="chrome-retailers"
    browser_visible: bool=False
    workspace_root: Path | None=None
    authorized: bool=False
    approved_route: str | None=None
    approved_plan: dict | None=None

@dataclass
class TaskEvents:
    progress: Callable[[str,str],None] | None=None
    cancelled: Callable[[],bool] | None=None
    def check(self):
        if self.cancelled and self.cancelled():raise TaskCancelled("Cancelled before the next operation.")
    def emit(self,stage,message):
        self.check()
        if self.progress:self.progress(stage,message)

def local_endpoint(base_url):
    p=urlsplit(normalize_base_url(base_url))
    if p.scheme not in {"http","https"} or p.hostname not in {"127.0.0.1","localhost","::1"} or p.username or p.password:
        raise ValueError("This shared task route connects only to local LM Studio.")

def dispatch_task(request:TaskRequest,events:TaskEvents|None=None):
    """No arbitrary process arguments or model-selected operations at this boundary."""
    events=events or TaskEvents()
    if request.mode not in {"auto","chat","screen","research","workspace","browser","desktop"}:raise ValueError("Unsupported task mode.")
    if not isinstance(request.goal,str) or not request.goal.strip() or len(request.goal)>4000:raise ValueError("Enter a question between 1 and 4000 characters.")
    if not isinstance(request.model,str) or not request.model or len(request.model)>200:raise ValueError("Select a loaded local model.")
    local_endpoint(request.base_url)
    base=normalize_base_url(request.base_url)
    if request.workspace_root and request.mode!="workspace":raise ValueError("A workspace is valid only in explicit local note execution.")
    if request.authorized and request.mode not in {"workspace","desktop","auto"}:raise ValueError("Execution authorization is valid only in local action modes.")
    if request.browser_visible and request.mode not in {"research","browser","auto"}:raise ValueError("Visible browser is valid only in research mode.")
    if request.mode in {"auto","research","workspace","browser","desktop"} and request.api_key:raise ValueError("This local structured task route does not accept API keys.")
    start=time.monotonic()
    try:
        events.emit("start","Starting "+request.mode+" task.")
        if request.mode=="auto":
            from .browser_agent import route_goal
            from .web_research import LocalResearchModel
            events.emit("route","Understanding your request and choosing tools.")
            router=LocalResearchModel(request.base_url,request.model,min(request.timeout,45))
            route=request.approved_route if request.authorized and request.approved_route in {"workspace","desktop","composite"} else route_goal(request.goal,router)
            events.check()
            from .composite import composite_needed,plan_composite,approval_summary,execute_composite,validate_plan
            if route=="composite" or composite_needed(request.goal):
                plan=validate_plan(request.approved_plan,request.goal) if request.authorized and request.approved_plan else plan_composite(request.goal,router,events)
                if not request.authorized:
                    return {"status":"needs_approval","pending_route":"composite","pending_plan":plan,"reason":"Approve the ordered task and its scoped local effects.",
                        "approval_summary":approval_summary(plan,request.goal)}
                return execute_composite(plan,request.goal,base_url=request.base_url,model=request.model,events=events,timeout=request.timeout)
            # The model chooses a capability, but independent eligibility can
            # prefer the verified create-only tool over general visual input
            # when the requested artifact is exactly within its safe scope.
            if route in {"workspace","desktop"} and not request.authorized:
                import re,tempfile
                from .local_workspace_tools import parse_note_contract,WorkspaceToolError
                try:
                    if not re.search(r"\b(?:TEMP|temporary folder|temporary directory)\b",request.goal,re.I):raise WorkspaceToolError("No disposable TEMP workspace requested.")
                    parse_note_contract(request.goal,Path(tempfile.gettempdir()))
                    route="workspace"
                except WorkspaceToolError:route="desktop"
            if route in {"workspace","desktop"} and not request.authorized:
                return {"status":"needs_approval","pending_route":route,
                        "reason":"Bappu wants to act on your computer. Confirm the requested task first.",
                        "approval_summary":"Create files only in a new disposable TEMP workspace and verify using Notepad." if route=="workspace" else "Run the existing guarded local desktop agent in the current foreground app; sensitive or consequential actions are stopped for separate review."}
            if route=="workspace":
                import tempfile
                from .local_workspace_tools import parse_note_contract,WorkspaceToolError
                # Only create a new disposable folder after explicit approval.
                # Other filesystem/app requests use the guarded desktop route.
                # Validate the contract before allocating a workspace. The
                # user must actually request a temporary workspace, not an
                # arbitrary existing path.
                import re
                try:
                    if not re.search(r"\b(?:TEMP|temporary folder|temporary directory)\b",request.goal,re.I):raise WorkspaceToolError("No disposable TEMP workspace requested.")
                    parse_note_contract(request.goal,Path(tempfile.gettempdir()))
                except WorkspaceToolError:
                    return {"status":"needs_approval","pending_route":"desktop","reason":"This is not a supported create-only note operation.",
                            "approval_summary":"Use the guarded desktop agent to attempt the requested task in the current foreground app instead."}
                root=Path(tempfile.mkdtemp(prefix="BappuAgent_"))
                nested=replace(request,mode="workspace",workspace_root=root,authorized=True)
            elif route=="desktop":nested=replace(request,mode="desktop",authorized=True)
            else:nested=replace(request,mode=route,authorized=False,browser_visible=route=="browser")
            result=dispatch_task(nested,events)
            result["route"]=route
            return result
        if request.mode=="browser":
            from .browser_agent import run_browser
            result=run_browser(request.goal,base_url=request.base_url,model_name=request.model,timeout=min(request.timeout,45),events=events,headless=not request.browser_visible,first_party_only=os.environ.get("BAPPU_PUBLIC_SEARCH_UNAVAILABLE")=="1")
        elif request.mode=="desktop":
            if not request.authorized:raise ValueError("Desktop task requires explicit approval.")
            from .desktop_service import execute_desktop
            result=execute_desktop(request.goal,base_url=request.base_url,model=request.model,events=events,timeout=min(request.timeout,45))
        elif request.mode=="research":
            from .web_research import run_research
            kwargs=dict(base_url=request.base_url,model_name=request.model,provider=request.research_provider,
                        timeout=min(request.timeout,45),browser_visible=request.browser_visible)
            if events.progress or events.cancelled:kwargs["events"]=events
            result=run_research(request.goal,**kwargs)
        elif request.mode=="workspace":
            if not request.authorized or request.workspace_root is None:raise ValueError("Explicit execution authorization and an empty disposable TEMP workspace are required.")
            from .local_workspace_tools import execute_note
            kwargs=dict(base_url=request.base_url,model=request.model,timeout=min(request.timeout,45))
            if events.progress or events.cancelled:kwargs["events"]=events
            result=execute_note(request.goal,request.workspace_root,**kwargs)
        elif request.mode=="screen":
            from .agent import ScreenAgent
            from .imaging import capture_screen
            events.emit("observe","Capturing current desktop in memory.")
            image,info=capture_screen()
            events.emit("model","Analyzing screen with local model.")
            with ScreenAgent(base_url=request.base_url,model=request.model,api_key=request.api_key,max_tokens=2048,timeout=request.timeout,persist_screenshots=False) as agent:
                response=agent.analyze("Answer the user's question using the screenshot. Do not claim or execute actions. "+request.goal,image,info,max_side=1440)
            events.check();result={"status":"completed","answer":response.answer}
        else:
            events.emit("model","Waiting for local model.")
            payload={"model":request.model,"input":request.goal,"system_prompt":"You are Bappu, a local desktop assistant. Answer clearly and briefly. You cannot execute actions or access the desktop in this response. Never claim completion of actions.","temperature":0.2,"max_output_tokens":2048,"store":False}
            response=_http_json(base+"/chat",payload,api_key=request.api_key,timeout=request.timeout)
            events.check();result={"status":"completed","answer":_extract_response_text(response)}
        if request.mode in {"chat","screen"} and not (isinstance(result.get("answer"),str) and result["answer"].strip()):raise RuntimeError("The model returned no final answer.")
        return result
    except TaskCancelled as exc:
        return {"status":"cancelled","reason":str(exc),"elapsed_seconds":round(time.monotonic()-start,3)}

def overlay_result(result,model,seconds):
    """Render independently verified receipts, never model-invented completion."""
    status=result.get("status","unverified");sources=result.get("sources",[])
    answer=result.get("answer")
    if "verified_offers" in result:
        offers=result["verified_offers"]
        lines=[]
        for offer in offers:
            lines.append(f"{offer['name']}: {offer['ram_gb']} GB RAM / {offer['storage_gb']} GB storage, INR {offer['price_inr']:,}. Specifications: {offer.get('spec_quote') or 'unknown'}. Discount: {offer.get('discount_quote') or 'unknown'}. Warranty: {offer.get('warranty_quote') or 'unknown'}. Stock: {offer.get('availability_quote') or 'unknown'}. Retailer delivery quote: {offer.get('delivery_quote') or 'unknown'}.")
            sources.append({"title":offer["name"],"url":offer["url"]})
        if status=="completed":
            chosen=result["recommended_offer"]
            lines.insert(0,f"Recommended: {chosen['name']} — INR {chosen['price_inr']:,}.")
            lines.extend(x["verified_comparison"] for x in result["recommendation"]["comparisons"])
        else:lines.insert(0,"Research incomplete: "+result.get("reason","No verified recommendation."))
        lines.append("Delivery to your location is not verified. No order placed.")
        answer="\n\n".join(lines)
    if not answer:answer=result.get("pause_reason") or result.get("reason") or "Task did not establish completion."
    if status!="completed" and result.get("receipts"):
        answer+="\n\nVerified steps: "+", ".join(r.get("op",r.get("tool","stage")) for r in result["receipts"])+". Any created files are retained."
    if result.get("partial_path") and status!="completed":answer+="\n\nCreated file retained: "+result["partial_path"]
    return {"ok":True,"answer":answer,"status":status,"model":model,"seconds":seconds,"sources":sources,
            "pendingRoute":result.get("pending_route"),"approvalSummary":result.get("approval_summary"),"pendingPlan":result.get("pending_plan")}

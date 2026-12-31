"""General bounded composition of verified capability outputs."""
from __future__ import annotations
import re,json,tempfile,time
from pathlib import Path
from jsonschema import Draft202012Validator
from .task_dispatcher import TaskCancelled
from .control_verifier import parse_goal
from .calculator_service import expressions,evaluate
from .local_workspace_tools import WorkspaceTools,_parts
from .desktop_service import CONSEQUENTIAL

TOOLS=("browser_lookup","open_app","calculate","desktop_control","write_note")
PLAN_SCHEMA={"type":"object","additionalProperties":False,"required":["stages"],"properties":{"stages":{"type":"array","minItems":2,"maxItems":6,"items":{
 "type":"object","additionalProperties":False,"required":["id","tool","instruction","depends_on","refs"],
 "properties":{"id":{"type":"string","pattern":"^S[1-6]$"},"tool":{"enum":list(TOOLS)},"instruction":{"type":"string","minLength":1,"maxLength":500},
 "depends_on":{"type":"array","maxItems":5,"uniqueItems":True,"items":{"type":"string","pattern":"^S[1-6]$"}},
 "refs":{"type":"array","maxItems":5,"uniqueItems":True,"items":{"type":"string","pattern":"^S[1-6]$"}}}}}}}
class CompositeError(ValueError):pass

def requested_file(goal):
    folder=re.search(r'\bfolder named\s+["\']?([A-Za-z0-9_-]{1,80})',goal,re.I)
    file=re.search(r'\b(?:text )?file named\s+["\']?([A-Za-z0-9_.-]{1,100})',goal,re.I)
    return (folder[1],file[1]) if folder and file else None

def composite_needed(goal):
    # General guard against a single route silently omitting explicit
    # cross-capability outcomes. The model still selects the ordered tools.
    file=bool(re.search(r"\b(?:create|save|write)\b.{0,200}\b(?:file|note|folder)\b",goal,re.I|re.S))
    browser=bool(re.search(r"\b(?:website|browser|chrome|research|look up|online|source url)\b",goal,re.I))
    return file and (browser or bool(expressions(goal)))

def validate_plan(plan,goal):
    error=next(Draft202012Validator(PLAN_SCHEMA).iter_errors(plan),None)
    if error:raise CompositeError(error.message[:180])
    stages=plan["stages"];prior={};computed=set(expressions(goal));notes=requested_file(goal)
    if re.search(r"\b(?:do not|don't|never)\s+(?:open|launch|start|calculate|create|save|write|reopen)\b",goal,re.I):
        raise CompositeError("Conflicting explicit prohibition; a composite plan cannot override it.")
    for s in stages:
        sid=s["id"];tool=s["tool"];ins=s["instruction"]
        if sid in prior or any(d not in prior for d in s["depends_on"]):raise CompositeError("Stage IDs must be unique and dependencies must reference earlier stages.")
        if any(r not in s["depends_on"] for r in s["refs"]):raise CompositeError("Data refs must be explicit earlier dependencies.")
        if tool!="write_note" and s["refs"]:raise CompositeError("Only note rendering consumes evidence data refs.")
        if tool=="browser_lookup":
            domains=re.findall(r"\b[A-Za-z0-9.-]+\.(?:org|com|in|gov|edu|net)\b",goal,re.I)
            if domains and not all(x.casefold() in ins.casefold() for x in domains):raise CompositeError("Browser stage must retain explicitly requested source domain: "+", ".join(domains))
        elif tool=="open_app":
            m=re.fullmatch(r"(?:open|launch|start)\s+(.+)",ins.strip(),re.I)
            if not m or not re.search(r"\b"+re.escape(m[1])+r"\b",goal,re.I):raise CompositeError("App launch must name the explicitly requested app.")
        elif tool=="calculate":
            if ins not in computed:raise CompositeError("Numeric expression must match exact explicitly requested operands and operator: "+ins[:180])
            evaluate(ins)
            if not any(prior[d]["tool"]=="open_app" for d in s["depends_on"]):raise CompositeError("Visible arithmetic requires a verified app launch dependency.")
        elif tool=="desktop_control":
            requirements=parse_goal(ins)
            if not requirements or any(r["kind"] not in {"visible","toggle"} or not re.search(r"\b"+re.escape(r["name"])+r"\b",goal,re.I) for r in requirements):raise CompositeError("Desktop control must be a directly requested independently verifiable control outcome.")
            if not s["depends_on"]:raise CompositeError("Control stage requires prior verified app or arithmetic scope.")
        elif tool=="write_note":
            if not notes or not re.search(r"\b(?:TEMP|temporary folder|temporary directory)\b",goal,re.I):raise CompositeError("Note requires explicit new TEMP folder and .txt file names.")
            folder,filename=notes;_parts(folder+"/"+filename)
            if not filename.casefold().endswith(".txt"):raise CompositeError("Only ordinary .txt receipt notes are supported.")
            if not s["refs"] or any(prior[r]["tool"] not in {"browser_lookup","calculate"} for r in s["refs"]):raise CompositeError("Note must reference verified earlier browser or numeric evidence, not invented text.")
            required={k for k,v in prior.items() if v["tool"] in {"browser_lookup","calculate"}}
            if set(s["refs"])!=required:raise CompositeError("Note must include all earlier requested evidence-producing stages.")
            if set(s["depends_on"])!=set(prior):raise CompositeError("Final note must depend on every earlier stage, including verification controls.")
        prior[sid]=s
    if len({s["tool"] for s in stages})<2:raise CompositeError("Composite plan must contain multiple capabilities.")
    if requested_file(goal) and stages[-1]["tool"]!="write_note":raise CompositeError("Requested file outcome must be final and depend on evidence.")
    if computed and not computed.issubset({s["instruction"] for s in stages if s["tool"]=="calculate"}):raise CompositeError("Plan omitted an explicitly requested calculation.")
    if re.search(r"\b(?:website|chrome|browser|research|look up|source url)\b",goal,re.I) and not any(s["tool"]=="browser_lookup" for s in stages):raise CompositeError("Plan omitted requested browser research.")
    if computed and re.search(r"\b(?:show|open)\b.{0,30}\b(?:history|panel|pane)\b",goal,re.I) and not any(s["tool"]=="desktop_control" for s in stages):raise CompositeError("Plan omitted requested visible control outcome.")
    if CONSEQUENTIAL.search(re.sub(r"\b(?:do not modify existing files|no purchase|do not place an order)\b","",goal,flags=re.I)):raise CompositeError("Consequential composite actions require a separately supported approval flow.")
    return plan

SELECTION_SCHEMA={"type":"object","additionalProperties":False,"required":["tools"],
                  "properties":{"tools":{"type":"array","minItems":2,"maxItems":5,"uniqueItems":True,"items":{"enum":list(TOOLS)}}}}

def compile_selection(selection,goal):
    """Bind selected capabilities to explicit clauses; derive conservative
    dependency edges, not model-guessed input values or result text."""
    stages=[];found=requested_file(goal)
    for tool in selection["tools"]:
        sid="S"+str(len(stages)+1);deps=[s["id"] for s in stages];refs=[]
        if tool=="browser_lookup":
            ins=re.split(r"\b(?:then\s+)?(?:create|save|write)\s+(?:a\s+)?(?:new\s+)?(?:folder|file|note|text)\b",goal,maxsplit=1,flags=re.I)[0].strip().rstrip(",.; ")
        elif tool=="open_app":
            m=re.search(r"\b(?:open|launch|start)\s+(.+?)(?=\s+and\s+|[.;]|$)",goal,re.I)
            if not m:raise CompositeError("Open-app capability needs explicit app name.")
            ins="Open "+m[1].strip()
        elif tool=="calculate":
            candidates=expressions(goal)
            if len(candidates)!=1:raise CompositeError("A single explicit bounded arithmetic expression is required.")
            ins=candidates[0]
        elif tool=="desktop_control":
            m=re.search(r"\b(show|enable|disable|check|uncheck)\s+(.+?)(?=[.;]|\s+then\s+|$)",goal,re.I)
            if not m:raise CompositeError("Control capability needs a directly requested visible outcome.")
            target=re.split(r"\s+in\s+",m[2],flags=re.I)[-1].strip()
            ins=m[1]+" "+target
        elif tool=="write_note":
            if not found:raise CompositeError("Explicit folder and .txt filename required.")
            ins="Create and reopen "+found[0]+"/"+found[1]+" in a new disposable TEMP workspace"
            refs=[s["id"] for s in stages if s["tool"] in {"browser_lookup","calculate"}]
        else:raise CompositeError("Unsupported tool selection.")
        stages.append({"id":sid,"tool":tool,"instruction":ins,"depends_on":deps,"refs":refs})
    return validate_plan({"stages":stages},goal)


def plan_composite(goal,model,events):
    system=("Select ONLY the ordered high-level capabilities required to fulfill all outcomes. "
            "browser_lookup opens Chrome and obtains verified public information. open_app launches an explicitly named local app. "
            "calculate does an explicit arithmetic calculation in the app. desktop_control changes or verifies an explicit control state. "
            "write_note creates the requested disposable TEMP folder, writes prior verified evidence, reopens and verifies in Notepad, ALL in one capability. "
            "Do not add open_app for Chrome or Notepad or individual file operations. No duplicate tools. "
            "For research and save evidence choose browser_lookup,write_note. "
            "For opening an app, numeric calculation, showing a panel then saving the result choose open_app,calculate,desktop_control,write_note. "
            "Return ONLY the ordered tools array using the provided JSON schema. Do not generate instructions, text, values, or paths.")
    failure=""
    for attempt in range(2):
        events.emit("composite_plan","Planning all requested stages." if not attempt else "Repairing rejected composite plan before execution.")
        selection=model.predict("composite_plan",system,goal+("\nValidation failure: "+failure+". Choose only required capabilities in execution order." if failure else ""),SELECTION_SCHEMA,max_tokens=130)
        try:return compile_selection(selection,goal)
        except (CompositeError,ValueError) as exc:failure=str(exc)
    raise CompositeError(failure or "Composite planning failed.")

def approval_summary(plan,goal):
    names=requested_file(goal)
    rows=["Proposed verified stages:"]
    rows.extend(f"{s['id']}: {s['tool'].replace('_',' ')} — {s['instruction']}" for s in plan["stages"])
    if names:rows.append("New disposable Windows TEMP child only; create "+names[0]+"/"+names[1]+". No overwrite.")
    rows.append("Each stage must be independently verified before the next. Cancel stops at safe checkpoints; completed writes are retained.")
    return "\n".join(rows)

def note_text(refs,receipts):
    lines=[]
    for sid in refs:
        r=receipts[sid]
        if not r.get("verified"):raise CompositeError("Missing verified referenced evidence.")
        if r["tool"]=="browser_lookup":
            for claim in r["claims"]:
                # The browser validated the contiguous quote against actual
                # observed source text; no invented model answer is copied.
                lines.extend([str(claim["quote"]).strip(),"Source: "+claim["source_url"],""])
        elif r["tool"]=="calculate":
            lines.extend(["Calculation: "+r["expression"]+" = "+r["result"],"Verified from "+r["source"],""])
        else:raise CompositeError("Unsupported receipt reference.")
    if not lines:raise CompositeError("No verified note content.")
    return "\n".join(lines).strip()+"\n"

def validate_receipt(tool,r):
    if not isinstance(r,dict) or r.get("verified") is not True:
        raise CompositeError("Stage did not independently verify: "+str(r.get("reason","unknown") if isinstance(r,dict) else "invalid receipt"))
    if tool=="browser_lookup" and (not r.get("claims") or any(not c.get("quote") or not str(c.get("source_url","")).startswith("https://") for c in r["claims"])):
        raise CompositeError("Missing verified browser quote and source URL.")
    if tool=="open_app" and not r.get("name"):raise CompositeError("Missing observed app identity.")
    if tool=="calculate":
        if not all(r.get(k) is not None for k in ("expression","result","observed","source","scope")):raise CompositeError("Missing independent numeric display receipt.")
        if evaluate(r["expression"])!=r["result"] or str(r["observed"])!=str(r["result"]):raise CompositeError("Numeric receipt disagrees with expected and observed result.")
    if tool=="desktop_control" and (not r.get("scope") or not r.get("control_receipts") or any(x.get("verified") is not True for x in r["control_receipts"])):
        raise CompositeError("Missing independently verified control state receipt.")
    if tool=="write_note" and (not r.get("path") or r.get("disk_verified") is not True or not r.get("notepad",{}).get("verified")):
        raise CompositeError("Missing disk or actual Notepad verification receipt.")

def summarize_receipts(receipts):
    lines=[]
    for r in receipts:
        label=r["id"]+": "
        if r["tool"]=="browser_lookup":
            lines.append(label+"Verified source evidence: "+ "; ".join(c["quote"]+" ("+c["source_url"]+")" for c in r["claims"]))
        elif r["tool"]=="open_app":lines.append(label+"Registered app foreground verified: "+r["name"])
        elif r["tool"]=="calculate":lines.append(label+"Calculator display independently read: "+r["expression"]+" = "+r["observed"]+" ("+str(len(r.get("actions",[])))+" native input actions)")
        elif r["tool"]=="desktop_control":
            checks=[]
            for c in r.get("control_receipts",[]):
                v=c.get("verification",{});checks.append(c.get("target","control")+": "+v.get("detail",c.get("evidence","verified"))+" ["+str(v.get("role") or "observed control")+"]")
            lines.append(label+"Verified desktop state: "+("; ".join(checks) or "independently verified"))
        elif r["tool"]=="write_note":lines.append(label+"Disk and reopened Notepad text verified: "+r["path"])
    return "\n\n".join(lines)

def execute_composite(plan,goal,*,base_url,model,events,timeout=45,handlers=None):
    validate_plan(plan,goal);receipts={};start=time.monotonic();handlers=handlers or {}
    result={"status":"paused","receipts":[],"sources":[]}
    try:
        for stage in plan["stages"]:
            sid=stage["id"];tool=stage["tool"];ins=stage["instruction"]
            events.check()
            if any(not receipts.get(d,{}).get("verified") for d in stage["depends_on"]):raise CompositeError("Missing verified dependency; stage blocked.")
            events.emit("composite_stage",f"{sid}: {tool.replace('_',' ')}")
            if tool in handlers:receipt=handlers[tool](stage,receipts)
            elif tool=="browser_lookup":
                from .browser_agent import run_browser
                import os
                r=run_browser(ins,base_url=base_url,model_name=model,timeout=min(timeout,45),events=events,headless=False,first_party_only=os.environ.get("BAPPU_PUBLIC_SEARCH_UNAVAILABLE")=="1",require_evidence=True)
                claims=r.get("verified_claims",[])
                if r.get("status")!="completed" or not claims or any(not c.get("source_url") or not c.get("quote") for c in claims):
                    raise CompositeError("Browser did not establish source-quoted evidence; dependent write stopped.")
                receipt={"verified":True,"claims":claims,"sources":r["sources"]}
                result["sources"].extend(r["sources"])
            elif tool=="open_app":
                from .desktop_service import explicit_launch,installed_apps,launch_registered_app
                events.emit("composite_local","Opening the approved app.")
                launch=explicit_launch(ins,installed_apps())
                if not launch:raise CompositeError("Exact registered app unavailable or ambiguous.")
                receipt=launch_registered_app(launch,events)
            elif tool=="calculate":
                from .calculator_service import calculate_on_desktop
                events.emit("composite_local","Verifying the actual Calculator result.")
                receipt=calculate_on_desktop(ins,events)
            elif tool=="desktop_control":
                from .desktop_service import execute_exact_controls
                from .windows_controls import WindowsControls
                from .imaging import capture_screen
                events.emit("composite_local","Verifying the requested desktop control state.")
                # Preserve exact previously observed Calculator scope if present.
                scopes={receipts[d]["scope"] for d in stage["depends_on"] if receipts[d].get("scope")}
                capture_screen(1);scope=WindowsControls().snapshot().scope
                if scopes and scopes!={scope}:raise CompositeError("Desktop scope changed before control step.")
                r=execute_exact_controls(ins,events)
                if not r or r.get("status")!="completed":raise CompositeError("Requested control state not independently verified.")
                receipt={"verified":True,"scope":scope,"control_receipts":r.get("control_receipts",[])}
            elif tool=="write_note":
                from .notepad_verifier import open_and_verify_notepad
                folder,name=requested_file(goal);text=note_text(stage["refs"],receipts)
                events.emit("composite_local","Creating a new TEMP note from verified receipts.")
                events.check();root=Path(tempfile.mkdtemp(prefix="BappuAgent_"));ws=WorkspaceTools(root)
                ws.mkdir(folder);events.check();path=ws.write_text(folder+"/"+name,text)
                result["partial_path"]=str(path)
                if ws.read_text(folder+"/"+name)!=text:raise CompositeError("Independent disk verification failed.")
                events.emit("composite_local","Reopening exact receipt note in Notepad.")
                proof=open_and_verify_notepad(path,text,events=events)
                if not proof.get("verified") or ws.read_text(folder+"/"+name)!=text:raise CompositeError("Notepad/disk verification incomplete; created note retained.")
                receipt={"verified":True,"path":str(path),"references":stage["refs"],"notepad":proof,"disk_verified":True}
            else:raise CompositeError("Unsupported capability.")
            validate_receipt(tool,receipt)
            receipts[sid]={"id":sid,"tool":tool,**receipt};result["receipts"].append(receipts[sid])
            events.emit("composite_verified",sid+" independently verified.")
        if len(receipts)!=len(plan["stages"]):raise CompositeError("Composite completion missing stages.")
        result["status"]="completed"
        paths=[r["path"] for r in receipts.values() if r.get("path")]
        result["answer"]="All "+str(len(receipts))+" requested stages independently verified.\n\n"+summarize_receipts(result["receipts"])+(("\n\nSaved and reopened: "+", ".join(paths)) if paths else "")
    except TaskCancelled as exc:result.update(status="cancelled",reason=str(exc))
    except Exception as exc:result["reason"]=str(exc)
    if result["status"]!="completed" and result["receipts"]:
        result["answer"]=result.get("reason","Task paused.")+"\n\nVerified before stopping:\n"+summarize_receipts(result["receipts"])
    result["elapsed_seconds"]=round(time.monotonic()-start,3)
    return result

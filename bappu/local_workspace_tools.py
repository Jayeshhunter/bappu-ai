"""Opt-in create-only local note capability. No screenshots, shell, or GUI input.

The model proposes a small typed plan; independent parsing of the authorized
user goal bounds exact names and required text. All operations are validated
before any side effect. This is intentionally not the visual desktop runner.
"""
from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path
import json
import os
import re
import stat
import tempfile
import time
from jsonschema import Draft202012Validator
from .lmstudio_socket import NativeWebSocket
from .verification import parse_workspace_goal

DEFAULT_TOOL_MODEL="qwen/qwen3-vl-4b"
MAX_BYTES=8192
OPS=("mkdir","write_text","verify_text","open_notepad","report")
def _op_schema(write=False):
    props={"path":{"type":"string","minLength":1,"maxLength":220}}
    if write:props["text"]={"type":"string","minLength":1,"maxLength":4096}
    return {"type":"object","additionalProperties":False,"required":list(props),"properties":props}

PLAN_SCHEMA={"type":"object","additionalProperties":False,"required":list(OPS),
             "properties":{op:_op_schema(op=="write_text") for op in OPS}}

class WorkspaceToolError(ValueError):
    """Validation failure; safe to report without executing an untrusted plan."""

def _reparse(path):
    info=path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info,"st_file_attributes",0)&0x400)

def _safe_component(value):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_. -]{0,99}",value) or value.endswith((".", " ")):
        raise WorkspaceToolError("Unsafe or unsupported relative path component.")
    if value.split(".")[0].casefold() in {"con","prn","aux","nul",*(f"com{i}" for i in range(1,10)),*(f"lpt{i}" for i in range(1,10))}:
        raise WorkspaceToolError("Reserved device name is not a workspace path.")
    return value

def _parts(relative):
    # Use slash-only wire format; reject absolute, drive, UNC, NTFS ADS,
    # alternate separators, traversal and Windows path normalization tricks.
    if not isinstance(relative,str) or relative.startswith("/") or "\\" in relative or ":" in relative:
        raise WorkspaceToolError("Only slash-separated relative paths within the authorized workspace are permitted.")
    parts=relative.split("/")
    if not 1<=len(parts)<=4:raise WorkspaceToolError("Path depth outside supported workspace capability.")
    return tuple(_safe_component(x) for x in parts)

def _checked_directory(path):
    if not path.is_dir() or _reparse(path):raise WorkspaceToolError("Directory missing or linked/reparse point.")

class WorkspaceTools:
    """All writes are create-only under a freshly authorized TEMP child."""
    def __init__(self,root):
        raw=Path(root)
        if not raw.is_absolute() or not raw.exists():raise WorkspaceToolError("Provide an existing absolute disposable TEMP workspace.")
        # Resolve only after detecting reparse on the supplied root.
        _checked_directory(raw)
        self.root=raw.resolve()
        system_temp=Path(tempfile.gettempdir()).resolve()
        if self.root.parent!=system_temp:raise WorkspaceToolError("Workspace must be a direct, explicitly authorized child of Windows TEMP.")
        _checked_directory(system_temp)
        # No inherited existing artifacts, even if names happen to match.
        if any(self.root.iterdir()):raise WorkspaceToolError("Workspace must be empty; create-only operations never overwrite.")
    def path(self,relative,*,existing=False):
        parts=_parts(relative);_checked_directory(self.root)
        current=self.root
        for part in parts[:-1]:
            current=current/part;_checked_directory(current)
        target=current/parts[-1]
        if target.parent.resolve()!=current or self.root not in target.resolve().parents:
            raise WorkspaceToolError("Resolved path escapes the authorized workspace.")
        if os.path.lexists(target):
            if _reparse(target):raise WorkspaceToolError("Symbolic link/reparse target rejected.")
        elif existing:raise WorkspaceToolError("Requested artifact does not exist.")
        return target
    def mkdir(self,relative):
        path=self.path(relative)
        path.mkdir(exist_ok=False);_checked_directory(path)
        return path
    def write_text(self,relative,text):
        path=self.path(relative)
        if path.suffix.casefold()!=".txt":raise WorkspaceToolError("Only ordinary .txt note files are supported.")
        data=text.encode("utf-8")
        if not data or len(data)>MAX_BYTES or any(ord(ch)<32 and ch not in "\r\n\t" for ch in text):raise WorkspaceToolError("Invalid or oversized note text.")
        with path.open("xb") as f:
            f.write(data);f.flush();os.fsync(f.fileno())
        if _reparse(path) or not path.is_file():raise WorkspaceToolError("Created file identity is not an ordinary file.")
        return path
    def read_text(self,relative):
        path=self.path(relative,existing=True)
        if not path.is_file() or _reparse(path) or path.stat().st_size>MAX_BYTES:
            raise WorkspaceToolError("Not an approved bounded ordinary text file.")
        return path.read_bytes().decode("utf-8")

def _normalize(text):
    return text.replace("\r\n","\n").replace("\r","\n").rstrip("\n")

def _required_lines(text,required):
    """Title and requested tasks must appear as exact ordered, separate lines."""
    lines=[x.strip() for x in _normalize(text).split("\n") if x.strip()]
    if not required or len(lines)!=len(required) or lines[0]!=required[0]:return False
    actual=[re.sub(r"^(?:[-*•]\s+|\d+[.)]\s+)","",x) for x in lines[1:]]
    return actual==list(required[1:])

def parse_note_contract(goal,root):
    contract=parse_workspace_goal(goal,root)
    if not contract or not contract.get("reopen_required") or len(contract.get("required",[]))<2:
        raise WorkspaceToolError("Local note route needs an explicitly named folder/file, quoted title, task list, and reopen request.")
    if not re.search(r"\b(?:create|new folder)\b",goal,re.I) or not re.search(r"\bsave\b",goal,re.I):
        raise WorkspaceToolError("Only create-and-save note requests are supported.")
    # The title/task strings are document content, not additional commands.
    directives=goal
    for phrase in contract["required"]:
        directives=re.sub(re.escape(phrase),"[note text]",directives,flags=re.I)
    # Do not silently override prohibitions or extra external side effects.
    if re.search(r"\b(?:do not|don't|never)\s+(?:create|save|write|open|reopen)\b",directives,re.I):
        raise WorkspaceToolError("Contradictory explicit restriction; no local note tools executed.")
    directives=re.sub(r"\b(?:without overwriting|do not overwrite|don't overwrite|never overwrite)\b","",directives,flags=re.I)
    if re.search(r"\b(?:upload|email|send|publish|delete|overwrite)\b",directives,re.I):
        raise WorkspaceToolError("Unsupported additional or destructive operation; use a separate approved workflow.")
    folder=_safe_component(contract["folder"]);filename=_safe_component(contract["file"])
    if not filename.casefold().endswith(".txt"):raise WorkspaceToolError("A .txt file is required.")
    contract["relative_file"]=folder+"/"+filename
    return contract

def validate_plan(raw,contract):
    def no_duplicate(pairs):
        result={}
        for key,val in pairs:
            if key in result:raise WorkspaceToolError("Duplicate JSON key in tool plan.")
            result[key]=val
        return result
    try:plan=json.loads(raw,object_pairs_hook=no_duplicate)
    except (TypeError,ValueError) as exc:raise WorkspaceToolError("Valid JSON tool plan required: "+str(exc)[:150]) from exc
    err=next(Draft202012Validator(PLAN_SCHEMA).iter_errors(plan),None)
    if err:raise WorkspaceToolError("Invalid typed plan: "+err.message[:180])
    # Separate typed operations avoid forcing meaningless empty text fields.
    actions=[{"op":op,**plan[op]} for op in OPS]
    for i,x in enumerate(actions):
        _parts(x["path"])
        expected=contract["folder"] if i==0 else contract["relative_file"]
        if x["path"]!=expected:raise WorkspaceToolError("Plan path does not exactly match the independently requested artifact.")
    if not _required_lines(actions[1]["text"],contract["required"]):
        raise WorkspaceToolError("Text must contain the exact requested title and task lines, in order; no additions.")
    if len(actions[1]["text"].encode("utf-8"))>MAX_BYTES:
        raise WorkspaceToolError("Text exceeds the safe note bound.")
    return actions

def predict_plan(goal,contract,*,base_url,model=DEFAULT_TOOL_MODEL,timeout=35,max_tokens=768):
    """One initial model call and at most one repair, before any side effect."""
    prompt=("You select typed LOCAL tools in a disposable Windows TEMP workspace. "
            "Return only JSON matching the supplied schema. Choose actual relative paths and text from the user request. "
            "Return an object with exactly five named tool operations: mkdir, write_text, verify_text, open_notepad, report. "
            "Each named object contains its path. Only write_text additionally contains the actual complete requested text. "
            "Use the folder only for mkdir; other paths are folder/file.txt with slash separators. "
            "Write each requested line separately using JSON newline escapes. "
            "No shell, tools outside workspace, additional files, or explanations.")
    user=goal+"\nThe only authorized path is relative to the new empty disposable TEMP workspace. "
    socket=NativeWebSocket(base_url,None);usage=[]
    with ExitStack() as resources:
        sdk,client=socket.open(resources)
        for attempt in range(2):
            start=time.monotonic()
            try:
                prediction=socket.predict(sdk,client,model,prompt,user,[],0,max_tokens,timeout,PLAN_SCHEMA)
            except Exception as exc:
                usage.append({"model":model,"elapsed_seconds":round(time.monotonic()-start,3),"error":str(exc)[:240]})
                exc.attempts=usage
                raise
            usage.append({"model":model,"elapsed_seconds":round(time.monotonic()-start,3),"usage":prediction.usage or {}})
            try:return validate_plan(prediction.text,contract),usage
            except WorkspaceToolError as exc:
                usage[-1]["validation_error"]=str(exc)
                if attempt:
                    exc.attempts=usage
                    raise
                user+="\nThe previous response was rejected before any tool ran: "+str(exc)+" Return the corrected full JSON plan."
    raise AssertionError("Unreachable plan loop.")

def execute_note(goal,root,*,base_url,model=DEFAULT_TOOL_MODEL,planner=None,opener=None,timeout=35,events=None):
    """Return only verified outcomes, plus explicit partial receipts on failure."""
    start=time.monotonic();tools=WorkspaceTools(root);contract=parse_note_contract(goal,tools.root)
    state={"status":"paused","mode":"local_workspace_tools","model":model,"receipts":[],"calls":[],"verification":{}}
    try:
        if events:events.emit("plan","Planning exact create-only workspace operations.")
        if planner is None:
            actions,calls=predict_plan(goal,contract,base_url=base_url,model=model,timeout=timeout)
        else:
            raw,calls=planner(goal,contract)
            actions=validate_plan(raw,contract)
        state["calls"]=calls
        relative=contract["relative_file"];written=actions[1]["text"]
        for action in actions:
            op=action["op"];path=action["path"]
            if events:events.emit(op,"Running "+op+" in authorized workspace.")
            if op=="mkdir":tools.mkdir(path)
            elif op=="write_text":tools.write_text(path,action["text"])
            elif op=="verify_text":
                read=tools.read_text(path)
                if read!=written or not _required_lines(read,contract["required"]):raise WorkspaceToolError("Independent disk text mismatch.")
                state["verification"]["disk_verified"]=True
            elif op=="open_notepad":
                if not state["verification"].get("disk_verified"):raise WorkspaceToolError("Disk verification required before open.")
                real_opener=opener is None
                if real_opener:
                    from .notepad_verifier import open_and_verify_notepad
                    opener=open_and_verify_notepad
                proof=opener(tools.path(path,existing=True),written,events=events) if events and real_opener else opener(tools.path(path,existing=True),written)
                state["verification"]["notepad"]=proof
                if not isinstance(proof,dict) or not proof.get("verified"):
                    raise WorkspaceToolError("Actual Notepad reopen/content verification did not succeed: "+str(proof.get("reason") if isinstance(proof,dict) else "no proof"))
            elif op=="report":
                final=tools.read_text(relative)
                if final!=written:raise WorkspaceToolError("Disk content changed after reopen.")
                state["path"]=str(tools.path(relative,existing=True))
                state["answer"]="Saved and independently verified by reopening in Notepad: "+state["path"]
                state["status"]="completed";state["verification"]["status"]="verified"
            state["receipts"].append({"op":op,"path":path,"status":"verified"})
    except (Exception,KeyboardInterrupt) as exc:
        if getattr(exc,"attempts",None):state["calls"]=exc.attempts
        from .task_dispatcher import TaskCancelled
        if isinstance(exc,TaskCancelled):state["status"]="cancelled"
        state["pause_reason"]=str(exc) or type(exc).__name__
        state["verification"]["status"]="unverified"
    state["elapsed_seconds"]=round(time.monotonic()-start,3)
    return state

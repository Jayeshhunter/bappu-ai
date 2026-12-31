"""Trusted overlay transport for shared Bappu application tasks."""
from __future__ import annotations

import json
import os
import sys
import time
from threading import Event,Thread
from pathlib import Path
from urllib.parse import urlsplit

from .config import PROJECT_ROOT, DEFAULT_BASE_URL
from .lmstudio_http import _http_json, normalize_base_url
from .task_dispatcher import TaskRequest,TaskEvents,dispatch_task,overlay_result

DEFAULT_VOSK = PROJECT_ROOT / "models" / "vosk-model-small-en-us-0.15"


def model_path():
    return Path(os.environ.get("VOSK_MODEL_PATH", str(DEFAULT_VOSK)))


def connection():
    base = normalize_base_url(os.environ.get("LM_STUDIO_URL", DEFAULT_BASE_URL))
    p = urlsplit(base)
    if p.scheme not in ("http", "https") or p.hostname not in ("127.0.0.1", "localhost", "::1") or p.username or p.password:
        raise ValueError("The overlay only connects to a local LM Studio server.")
    return base, os.environ.get("LM_STUDIO_API_KEY")


def loaded_models(base, key):
    data = _http_json(base + "/models", api_key=key, timeout=6)
    result = []
    for item in data.get("models", []):
        if item.get("type") != "llm":
            continue
        for inst in item.get("loaded_instances") or []:
            if inst.get("id"):
                result.append({"id": inst["id"], "key": item.get("key", inst["id"]),
                               "vision": bool(item.get("capabilities", {}).get("vision")),
                               "reasoning": item.get("reasoning")})
    return result


def health():
    try:
        base, key = connection()
        models = loaded_models(base, key)
        return {"ok": True, "models": [m["id"] for m in models],
                "micReady": (model_path() / "conf" / "model.conf").is_file()}
    except (RuntimeError, ValueError, OSError) as exc:
        return {"ok": False, "models": [], "micReady": (model_path() / "conf" / "model.conf").is_file(),
                "error": str(exc)}


def transcribe():
    from .clicky import transcribe_voice
    from vosk import SetLogLevel
    if not (model_path() / "conf" / "model.conf").is_file():
        raise RuntimeError("Vosk speech model is missing; configure VOSK_MODEL_PATH.")
    SetLogLevel(-1)
    text = transcribe_voice(model_path(), seconds=15)
    if not text:
        raise RuntimeError("No speech detected. Tap the microphone and try again.")
    return {"ok": True, "transcript": text}


def ask(request,events=None):
    question=request.get("question","")
    if not isinstance(question,str) or not question.strip() or len(question)>4000:raise ValueError("Enter a question between 1 and 4000 characters.")
    mode=request.get("mode")
    if mode is None:
        if request.get("webResearch") is True and request.get("includeScreen") is True:raise ValueError("Web research and desktop screenshots are separate modes.")
        mode="research" if request.get("webResearch") is True else "screen" if request.get("includeScreen") is True else "auto"
    if mode not in {"auto","chat","screen","research","workspace"}:raise ValueError("Unsupported overlay mode.")
    if request.get("authorized") is True and mode not in {"workspace","auto"}:raise ValueError("Unexpected execution authorization.")
    base,key=connection()
    models=loaded_models(base,key);ids=[m["id"] for m in models]
    wanted=request.get("model") or os.environ.get("BAPPU_OVERLAY_MODEL")
    if wanted and wanted not in ids:raise ValueError("The selected model is not loaded in LM Studio.")
    if not ids:raise RuntimeError("Load a model in LM Studio first.")
    model=wanted or next((m for m in ids if "qwen3-vl-4b" in m),ids[0])
    root=request.get("workspaceRoot")
    if root is not None and (not isinstance(root,str) or len(root)>1024):raise ValueError("Invalid workspace root.")
    if mode=="workspace" and (request.get("authorized") is not True or not root):raise ValueError("Explicitly authorize an existing empty TEMP workspace.")
    provider=request.get("researchProvider","chrome-retailers")
    if provider not in {"chrome","chrome-retailers"}:raise ValueError("Overlay web research is Chrome-only.")
    began=time.monotonic()
    task=TaskRequest(mode,question.strip(),base,model,120 if mode=="chat" else 90 if mode=="screen" else 45,key,
        research_provider=provider,browser_visible=request.get("browserVisible") is True,
        workspace_root=Path(root) if root else None,authorized=request.get("authorized") is True,approved_route=request.get("approvedRoute"),approved_plan=request.get("approvedPlan"))
    result=dispatch_task(task,events)
    return overlay_result(result,model,round(time.monotonic()-began,2))


def main():
    streaming=False
    try:
        request=json.loads(sys.stdin.readline())
        if not isinstance(request,dict):raise ValueError("Expected a JSON object.")
        action=request.get("action")
        if action=="health":result=health()
        elif action=="transcribe":result=transcribe()
        elif action=="ask":
            streaming=request.get("stream") is True
            if streaming:
                stop=Event()
                def listen():
                    try:
                        pending=b""
                        while True:
                            chunk=os.read(sys.stdin.fileno(),4096)
                            if not chunk:break
                            pending+=chunk
                            while b"\n" in pending:
                                line,pending=pending.split(b"\n",1)
                                if json.loads(line).get("action")=="cancel":stop.set();return
                    except (ValueError,AttributeError,OSError):stop.set()
                Thread(target=listen,daemon=True).start()
                def progress(stage,message):
                    print(json.dumps({"event":"progress","stage":stage,"message":message},ensure_ascii=True),flush=True)
                result=ask(request,TaskEvents(progress,stop.is_set))
            else:result=ask(request)
        else:raise ValueError("Unsupported overlay operation.")
    except (ValueError,RuntimeError,OSError,ImportError) as exc:result={"ok":False,"error":str(exc)}
    print(json.dumps({"event":"result","result":result} if streaming else result,ensure_ascii=True),flush=True)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

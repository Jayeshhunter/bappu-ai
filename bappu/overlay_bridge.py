"""Local, read-only voice overlay bridge. JSON over stdio; no desktop action dispatch."""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

from .config import PROJECT_ROOT, DEFAULT_BASE_URL
from .lmstudio_http import _http_json, _extract_response_text, normalize_base_url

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


def ask(request):
    question = request.get("question", "")
    if not isinstance(question, str) or not question.strip() or len(question) > 4000:
        raise ValueError("Enter a question between 1 and 4000 characters.")
    question = question.strip()
    base, key = connection()
    models = loaded_models(base, key)
    ids = [m["id"] for m in models]
    wanted = request.get("model") or os.environ.get("BAPPU_OVERLAY_MODEL")
    if wanted and wanted not in ids:
        raise ValueError("The selected model is not loaded in LM Studio.")
    if not ids:
        raise RuntimeError("Load a model in LM Studio first.")
    model = wanted or next((m for m in ids if "qwen3-vl-4b" in m), ids[0])
    began = time.monotonic()
    if request.get("webResearch") is True:
        if request.get("includeScreen") is True:
            raise ValueError("Web research and desktop screenshots are separate modes.")
        from .web_mcp_client import answer as web_answer
        try:
            result = web_answer(question, base, key, model)
        except Exception as exc:
            raise RuntimeError("Web MCP request failed: " + str(exc)[:500]) from exc
        return {"ok": True, **result, "model": model, "seconds": round(time.monotonic()-began, 2)}
    if request.get("includeScreen") is True:
        from .agent import ScreenAgent
        from .imaging import capture_screen
        image, info = capture_screen()
        with ScreenAgent(base_url=base, model=model, api_key=key, max_tokens=2048, timeout=90) as agent:
            response = agent.analyze("Answer the user's question using the screenshot. Do not claim or execute actions. " + question,
                                     image, info, max_side=1440)
        answer = response.answer
    else:
        payload = {"model": model, "input": question, "system_prompt":
                   "You are Bappu, a local desktop assistant. Answer clearly and briefly. "
                   "You cannot execute actions or access the desktop in this response. Never claim completion of actions.",
                   "temperature": 0.2, "max_output_tokens": 2048, "store": False}
        response = _http_json(base + "/chat", payload, api_key=key, timeout=120)
        answer = _extract_response_text(response)
    if not isinstance(answer, str) or not answer.strip():
        raise RuntimeError("The model returned no final answer.")
    return {"ok": True, "answer": answer.strip(), "model": model,
            "seconds": round(time.monotonic() - began, 2)}


def main():
    try:
        request = json.load(sys.stdin)
        if not isinstance(request, dict):
            raise ValueError("Expected a JSON object.")
        action = request.get("action")
        if action == "health":
            result = health()
        elif action == "transcribe":
            result = transcribe()
        elif action == "ask":
            result = ask(request)
        else:
            raise ValueError("Unsupported overlay operation.")
    except (ValueError, RuntimeError, OSError, ImportError) as exc:
        result = {"ok": False, "error": str(exc)}
    print(json.dumps(result, ensure_ascii=True), flush=True)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

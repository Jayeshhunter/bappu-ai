"""Native LM Studio HTTP requests and response envelope handling."""

import json
import urllib.error
import urllib.request
from typing import Any

from .config import DEFAULT_BASE_URL, DEFAULT_TIMEOUT
from .lmstudio_socket import LMStudioRequestError


def normalize_base_url(base_url: str) -> str:
    url = base_url.rstrip("/")
    if url.endswith("/api/v1/chat"):
        return url[: -len("/chat")]
    if url.endswith("/api/v1") or url.endswith("/v1"):
        return url
    return f"{url}/api/v1"


def _http_json(
    url: str,
    payload: dict[str, Any] | None = None,
    api_key: str | None = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    headers = {"Accept": "application/json"}
    data = None
    method = "GET"
    if payload is not None:
        method = "POST"
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace").strip()
        raise LMStudioRequestError(
            f"LM Studio request failed ({exc.code} {exc.reason}) at {url}: {detail}"
        ) from exc
    except TimeoutError as exc:
        raise LMStudioRequestError(f"LM Studio request timed out at {url}.") from exc
    except urllib.error.URLError as exc:
        raise LMStudioRequestError(
            f"Could not connect to LM Studio at {url}: {exc.reason}. "
            "Make sure LM Studio's local server is running."
        ) from exc

    try:
        return json.loads(body)
    except json.JSONDecodeError as exc:
        raise LMStudioRequestError(f"Invalid JSON from LM Studio at {url}: {body[:500]}") from exc


def list_models(base_url: str = DEFAULT_BASE_URL, api_key: str | None = None, timeout: int = 15) -> list[str]:
    """Return model IDs currently available on the LM Studio endpoint."""
    url = f"{normalize_base_url(base_url)}/models"
    data = _http_json(url, api_key=api_key, timeout=timeout)
    if isinstance(data.get("models"), list):
        return [
            m.get("key") or m.get("id")
            for m in data["models"]
            if isinstance(m, dict) and (m.get("key") or m.get("id"))
        ]
    models = data.get("data", [])
    return [m["id"] for m in models if isinstance(m, dict) and m.get("id")]


def _extract_response_text(data: dict[str, Any]) -> str:
    """Extract assistant message text from an LM Studio /api/v1/chat response."""
    output = data.get("output")
    if isinstance(output, list):
        messages = [
            str(item.get("content", ""))
            for item in output
            if isinstance(item, dict) and item.get("type") == "message"
        ]
        if messages:
            return "\n".join(messages)
        fallback = [
            str(item.get("content", ""))
            for item in output
            if isinstance(item, dict) and item.get("type") != "reasoning" and item.get("content")
        ]
        if fallback:
            return "\n".join(fallback)

    # Fallback for string output or OpenAI-compatible choices format
    if isinstance(output, str):
        return output
    choices = data.get("choices")
    if isinstance(choices, list) and choices:
        content = choices[0].get("message", {}).get("content", "")
        if isinstance(content, list):
            return "\n".join(part.get("text", "") for part in content if isinstance(part, dict))
        return str(content)

    raise RuntimeError("LM Studio did not return a final message in the expected response format.")

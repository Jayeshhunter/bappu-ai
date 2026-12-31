"""Optional native LM Studio WebSocket transport using the official Python SDK."""

import asyncio
from dataclasses import dataclass
from urllib.parse import urlsplit


class LMStudioRequestError(RuntimeError):
    """The selected LM Studio API did not provide a prediction."""


@dataclass(frozen=True)
class FinalPrediction:
    text: str
    reasoning_separated: bool
    stop_reason: str | None = None
    usage: dict | None = None


class NativeWebSocket:
    def __init__(self, base_url, api_key):
        address = urlsplit(base_url)
        if (
            address.scheme != "http" or address.hostname not in {"localhost", "127.0.0.1", "::1"}
            or address.username is not None
        ):
            raise ValueError("WebSocket mode needs a local LM Studio HTTP base URL to identify the SDK host.")
        if api_key:
            raise ValueError("This WebSocket adapter supports a local server without API tokens. Use HTTP for --api-key.")
        host = f"[{address.hostname}]" if address.hostname == "::1" else address.hostname
        self.api_host = f"{host}:{address.port or 80}"

    def open(self, resources):
        try:
            import lmstudio
        except ImportError as exc:
            raise RuntimeError(
                "WebSocket mode needs the official SDK. Install requirements-websocket.txt in this environment."
            ) from exc
        try:
            client = resources.enter_context(lmstudio.Client(self.api_host))
        except Exception as exc:
            raise LMStudioRequestError(f"LM Studio SDK connection failed at {self.api_host}: {exc}") from exc
        return lmstudio, client

    def predict(
        self, sdk, client, model, system_prompt, user_text, images,
        temperature, max_tokens, timeout, response_schema,
    ):
        # The SDK sync timeout is not a total response deadline. Its streaming
        # iterator can wait indefinitely for server events. Use the public async
        # SDK so cancellation closes the per-prediction channel and client.
        async def request():
            async with asyncio.timeout(timeout):
                async with sdk.AsyncClient(self.api_host) as connection:
                    loaded = {handle.identifier: handle for handle in await connection.llm.list_loaded()}
                    if model not in loaded:
                        raise ValueError(f"{model!r} is not loaded. Loaded LLM IDs: {', '.join(loaded) or '(none)'}")
                    chat = sdk.Chat(system_prompt)
                    chat.add_user_message(user_text, images=[await connection.files.prepare_image(frame) for frame in images])
                    final_parts = []
                    saw_reasoning = False

                    def accumulate(fragment):
                        nonlocal saw_reasoning
                        if fragment.reasoning_type == "none":
                            final_parts.append(fragment.content)
                        else:
                            saw_reasoning = True

                    response = await loaded[model].respond(
                        chat,
                        config={"temperature": temperature, "maxTokens": max_tokens},
                        response_format={"type": "json", "jsonSchema": response_schema} if response_schema else None,
                        on_prediction_fragment=accumulate,
                    )
                    return FinalPrediction(
                        "".join(final_parts) if saw_reasoning else response.content, saw_reasoning,
                        getattr(getattr(response, "stats", None), "stop_reason", None),
                        {k:getattr(response.stats,k) for k in ("prompt_tokens_count","predicted_tokens_count","total_tokens_count","tokens_per_second") if getattr(getattr(response,"stats",None),k,None) is not None},
                    )
        try:
            # This is a synchronous interface. Do not fire and forget or retry
            # a cancelled request while its remote outcome is uncertain.
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            raise LMStudioRequestError("Use the synchronous ScreenAgent in a worker thread, not an active asyncio loop.")
        try:
            return asyncio.run(request())
        except TimeoutError as exc:
            raise LMStudioRequestError(f"LM Studio prediction deadline expired after {timeout}s; stopped without dispatch or retry.") from exc
        except Exception as exc:
            raise LMStudioRequestError(f"LM Studio SDK request failed for {model}: {exc}") from exc

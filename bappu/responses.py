"""Parse model replies into the shared screenshot response format."""

import json
import re
from typing import Any

from .coordinates import (
    _apply_offset_bbox, _apply_offset_point, _parse_action_point, _parse_bbox,
    _parse_point, _scale_bbox, _scale_point,
)
from .desktop_protocol import MAX_ACTION_STEPS
from .types import ActionResponse, ActionStep


VALID_ACTIONS = (
    "click",
    "double_click",
    "right_click",
    "middle_click",
    "move",
    "drag",
    "type",
    "press",
    "hotkey",
    "scroll",
    "read",
    "wait",
    "none",
)


class ModelResponseError(ValueError):
    def __init__(self, message, response):
        super().__init__(message)
        self.response = response


def _split_final_response(content):
    """Discard an explicitly tagged thinking prefix before any JSON parsing."""
    content = content.strip()
    if content.startswith("<think>"):
        _, separator, final = content.partition("</think>")
        return final.strip() if separator else "", True
    marker = "__LM_STUDIO_INTERNAL_LSEP_SYNTHETIC_REASONING_END_"
    if marker in content:
        return "", True
    return content, False


def extract_json_object(text: str) -> dict[str, Any]:
    """Extract and parse a JSON object from raw model output."""
    cleaned = text.strip()
    if not cleaned:
        raise ValueError("Model returned an empty response.")

    # Strip <think>...</think> blocks emitted by reasoning models if present.
    cleaned = re.sub(r"<think>.*?</think>", "", cleaned, flags=re.DOTALL).strip()

    # Fast path: entire response is valid JSON.
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    # Look inside fenced code blocks (```json ... ```).
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, flags=re.DOTALL | re.IGNORECASE)
    if fence_match:
        try:
            parsed = json.loads(fence_match.group(1))
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass

    # Fallback: scan for the first balanced {...} object.
    start = cleaned.find("{")
    if start != -1:
        depth = 0
        in_string = False
        escape = False
        for i in range(start, len(cleaned)):
            ch = cleaned[i]
            if escape:
                escape = False
                continue
            if ch == "\\" and in_string:
                escape = True
                continue
            if ch == '"':
                in_string = not in_string
                continue
            if in_string:
                continue
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    candidate = cleaned[start : i + 1]
                    parsed = json.loads(candidate)
                    if isinstance(parsed, dict):
                        return parsed
                    break

    preview = text[:300]
    ending = text[-200:] if len(text) > 300 else ""
    raise ValueError(
        "Could not extract a complete JSON object from model output. "
        "The response may have been truncated by the model output-token limit. "
        "Increase --max-tokens (try 2048 or 4096) and keep task_state compact. "
        f"Received {len(text)} characters. Start: {preview!r}; end: {ending!r}"
    )


def _parse_keys(value):
    if isinstance(value, list) and all(isinstance(key, str) for key in value):
        return value
    return []


def parse_response(content, *, capture, send_width, send_height, coord_mode, text_only,
                   persistent, response_model, model_input_paths, transport_reasoning):
    """Decode the final answer and translate coordinates to capture and desktop pixels."""
    response_text, tagged_reasoning = _split_final_response(str(content))
    try:
        parsed = json.loads(response_text) if text_only else extract_json_object(response_text)
        if not isinstance(parsed, dict):
            raise ValueError("Expected a JSON object.")
    except ValueError as exc:
        if persistent or response_text.startswith("{"):
            raise ModelResponseError(
                f"Invalid model JSON: {exc}", "" if text_only else response_text,
            ) from exc
        parsed = {
            "answer": response_text,
            "found": bool(response_text),
            "action": "none",
        }

    action = str(parsed.get("action", "none")).strip().lower()
    if action not in VALID_ACTIONS:
        action = "none"
    found = parsed.get("found", action != "none") is True

    bbox = _parse_bbox(parsed.get("bbox"), send_width, send_height, coord_mode)
    coordinates = _parse_point(parsed.get("coordinates"), send_width, send_height, coord_mode)
    if coordinates is None and bbox is not None:
        coordinates = {
            "x": (bbox["x1"] + bbox["x2"]) // 2,
            "y": (bbox["y1"] + bbox["y2"]) // 2,
        }
    end_coordinates = _parse_point(
        parsed.get("end_coordinates"), send_width, send_height, coord_mode
    )
    bbox = _scale_bbox(bbox, send_width, send_height, capture.width, capture.height)
    coordinates = _scale_point(
        coordinates, send_width, send_height, capture.width, capture.height
    )
    end_coordinates = _scale_point(
        end_coordinates, send_width, send_height, capture.width, capture.height
    )

    keys = _parse_keys(parsed.get("keys"))

    raw_amount = parsed.get("amount")
    amount = int(raw_amount) if isinstance(raw_amount, (int, float)) else None

    raw_wait = parsed.get("wait_seconds")
    wait_seconds = float(raw_wait) if isinstance(raw_wait, (int, float)) else None

    raw_conf = parsed.get("confidence")
    confidence = float(raw_conf) if isinstance(raw_conf, (int, float)) else None

    raw_actions = parsed.get("actions")
    action_steps: list[ActionStep] = []
    if raw_actions is not None:
        if not isinstance(raw_actions, list):
            raise ValueError("Model field 'actions' must be a JSON array.")
        if len(raw_actions) > MAX_ACTION_STEPS:
            raise ValueError(
                f"Model returned {len(raw_actions)} actions; maximum is "
                f"{MAX_ACTION_STEPS} per screenshot."
            )
        for index, raw_step in enumerate(raw_actions, start=1):
            if not isinstance(raw_step, dict):
                raise ValueError(f"Model action {index} must be a JSON object.")
            step_action = str(raw_step.get("action", "none")).strip().lower()
            step_coordinates = _parse_action_point(
                raw_step.get("coordinates"), send_width, send_height, coord_mode
            )
            step_end_coordinates = _parse_action_point(
                raw_step.get("end_coordinates"),
                send_width,
                send_height,
                coord_mode,
            )
            step_coordinates = _scale_point(
                step_coordinates, send_width, send_height, capture.width, capture.height
            )
            step_end_coordinates = _scale_point(
                step_end_coordinates, send_width, send_height, capture.width, capture.height
            )
            step_amount = raw_step.get("amount")
            step_wait = raw_step.get("wait_seconds")
            action_steps.append(
                ActionStep(
                    action=step_action,
                    element_id=raw_step.get("element_id"),
                    found=raw_step.get("found", step_action != "none") is True,
                    target=(
                        str(raw_step["target"])
                        if raw_step.get("target") is not None
                        else None
                    ),
                    coordinates=step_coordinates,
                    screen_coordinates=_apply_offset_point(
                        step_coordinates, capture.offset_x, capture.offset_y
                    ),
                    end_coordinates=step_end_coordinates,
                    screen_end_coordinates=_apply_offset_point(
                        step_end_coordinates, capture.offset_x, capture.offset_y
                    ),
                    text=(
                        str(raw_step["text"])
                        if raw_step.get("text") is not None
                        else None
                    ),
                    keys=_parse_keys(raw_step.get("keys")),
                    direction=(
                        str(raw_step["direction"])
                        if raw_step.get("direction") is not None
                        else None
                    ),
                    amount=(
                        step_amount
                        if type(step_amount) is int
                        else None
                    ),
                    wait_seconds=(
                        float(step_wait) if isinstance(step_wait, (int, float)) else None
                    ),
                )
            )
    elif action != "none":
        action_point = _scale_point(
            _parse_action_point(parsed.get("coordinates"), send_width, send_height, coord_mode),
            send_width, send_height, capture.width, capture.height,
        )
        action_end = _scale_point(
            _parse_action_point(parsed.get("end_coordinates"), send_width, send_height, coord_mode),
            send_width, send_height, capture.width, capture.height,
        )
        action_steps.append(
            ActionStep(
                action=action,
                found=found,
                target=str(parsed["target"]) if parsed.get("target") is not None else None,
                coordinates=action_point,
                screen_coordinates=_apply_offset_point(
                    action_point, capture.offset_x, capture.offset_y
                ),
                end_coordinates=action_end,
                screen_end_coordinates=_apply_offset_point(
                    action_end, capture.offset_x, capture.offset_y
                ),
                text=str(parsed["text"]) if parsed.get("text") is not None else None,
                keys=keys,
                direction=(
                    str(parsed["direction"])
                    if parsed.get("direction") is not None
                    else None
                ),
                amount=raw_amount if type(raw_amount) is int else None,
                wait_seconds=wait_seconds,
            )
        )

    reason = str(parsed.get("reason") or "").strip()
    answer = str(parsed.get("answer") or parsed.get("text") or "").strip()
    if action == "none" and not action_steps:
        if not reason:
            reason = "The model proposed no action and did not explain why."
        if not answer:
            answer = reason
    elif not answer:
        answer = reason or "The model did not provide an answer."

    return ActionResponse(
        answer=answer,
        found=found,
        action=action,
        target=str(parsed["target"]) if parsed.get("target") is not None else None,
        coordinates=coordinates,
        screen_coordinates=_apply_offset_point(coordinates, capture.offset_x, capture.offset_y),
        bbox=bbox,
        screen_bbox=_apply_offset_bbox(bbox, capture.offset_x, capture.offset_y),
        end_coordinates=end_coordinates,
        screen_end_coordinates=_apply_offset_point(end_coordinates, capture.offset_x, capture.offset_y),
        text=str(parsed["text"]) if parsed.get("text") is not None else None,
        keys=keys,
        direction=str(parsed["direction"]) if parsed.get("direction") is not None else None,
        amount=amount,
        wait_seconds=wait_seconds,
        confidence=confidence,
        reason=reason,
        task_complete=parsed.get("task_complete") is True,
        needs_screenshot=parsed.get("needs_screenshot") is True,
        coord_space="screen_pixels",
        image_size={"width": capture.width, "height": capture.height},
        monitor_offset={"x": capture.offset_x, "y": capture.offset_y},
        model=response_model,
        model_input_path=model_input_paths[-1] if model_input_paths else "",
        model_input_paths=model_input_paths,
        actions=action_steps,
        raw_coordinates={
            "coordinates": parsed.get("coordinates"),
            "bbox": parsed.get("bbox"),
            "end_coordinates": parsed.get("end_coordinates"),
            "mode": coord_mode,
        },
        raw_response=response_text,
        reasoning_separated=transport_reasoning or tagged_reasoning,
        loopback_required=(
            parsed.get("loopback_required") is True
            or parsed.get("needs_screenshot") is True
        ),
        task_state=(
            parsed.get("task_state")
            if isinstance(parsed.get("task_state"), dict)
            else {}
        ),
        next_step=(
            str(parsed["next_step"]) if parsed.get("next_step") is not None else None
        ),
    )

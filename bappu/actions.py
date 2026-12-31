"""Validate model proposals and dispatch desktop input."""

import sys
from typing import Any

from .desktop_protocol import (
    EXECUTABLE_ACTIONS, KEY_ACTIONS, MAX_ACTION_STEPS, MAX_HOTKEY_KEYS,
    MAX_SCROLL_AMOUNT, POINTER_ACTIONS, SCROLL_DIRECTIONS,
)
from .types import ActionStep


def _validate_action(step: ActionStep, pyautogui: Any) -> None:
    if step.action not in EXECUTABLE_ACTIONS:
        raise ValueError(
            f"Action {step.action!r} is not executable. "
            f"Supported actions: {', '.join(EXECUTABLE_ACTIONS)}."
        )
    if not step.found:
        raise ValueError("The target was not found; refusing to execute the action.")

    if step.action in POINTER_ACTIONS:
        _validate_screen_point(step.screen_coordinates, "Target", pyautogui)
    if step.action == "drag":
        _validate_screen_point(step.screen_end_coordinates, "Drag endpoint", pyautogui)
    if step.action == "type" and (not isinstance(step.text, str) or not step.text):
        raise ValueError("The type action has no text to enter.")
    if step.action in KEY_ACTIONS:
        keys = step.keys
        if not isinstance(keys, list):
            raise ValueError("Key actions require a list of key names.")
        if step.action == "press" and len(keys) != 1:
            raise ValueError("Press requires exactly one key.")
        if step.action == "hotkey" and not 2 <= len(keys) <= MAX_HOTKEY_KEYS:
            raise ValueError(f"Hotkey requires 2-{MAX_HOTKEY_KEYS} distinct keys.")
        if any(not isinstance(key, str) or not pyautogui.isValidKey(key.lower()) for key in keys):
            raise ValueError("Unsupported PyAutoGUI key name.")
        if len(set(key.lower() for key in keys)) != len(keys):
            raise ValueError("Hotkey requires distinct keys.")
    if step.action == "scroll":
        if step.direction not in SCROLL_DIRECTIONS:
            raise ValueError("The scroll action direction must be up, down, left, or right.")
        if type(step.amount) is not int or not 1 <= step.amount <= MAX_SCROLL_AMOUNT:
            raise ValueError(f"Scroll amount must be between 1 and {MAX_SCROLL_AMOUNT}.")


def _validate_screen_point(point, label, pyautogui):
    if not isinstance(point, dict) or any(type(point.get(axis)) is not int for axis in ("x", "y")):
        raise ValueError(f"{label} requires valid integer coordinates.")
    x, y = point["x"], point["y"]
    if not pyautogui.onScreen(x, y):
        raise ValueError(f"{label} coordinates ({x}, {y}) are outside the screen.")


def execute_action(step: ActionStep) -> None:
    """Execute one supported action using PyAutoGUI."""
    try:
        import pyautogui
    except ImportError as exc:
        raise RuntimeError(
            "The 'pyautogui' package is required for action execution. "
            "Install it with: python -m pip install -r requirements.txt"
        ) from exc

    _validate_action(step, pyautogui)
    if step.action in POINTER_ACTIONS:
        x, y = step.screen_coordinates["x"], step.screen_coordinates["y"]

    if step.action == "click":
        pyautogui.click(x, y)
    elif step.action == "double_click":
        pyautogui.doubleClick(x, y, interval=0.1)
    elif step.action == "right_click":
        pyautogui.rightClick(x, y)
    elif step.action == "move":
        pyautogui.moveTo(x, y)
    elif step.action == "drag":
        pyautogui.moveTo(x, y)
        end = step.screen_end_coordinates
        pyautogui.dragTo(end["x"], end["y"], duration=0.4, button="left")
    elif step.action == "type":
        pyautogui.write(step.text)
    elif step.action == "press":
        pyautogui.press(step.keys[0].lower())
    elif step.action == "hotkey":
        pyautogui.hotkey(*(key.lower() for key in step.keys))
    elif step.action == "scroll":
        pyautogui.moveTo(x, y)
        signed_amount = step.amount * (1 if step.direction in ("up", "right") else -1)
        if step.direction in ("left", "right"):
            _horizontal_scroll(signed_amount, pyautogui)
        else:
            pyautogui.scroll(signed_amount)


def _horizontal_scroll(amount, pyautogui):
    if sys.platform == "win32":
        # PyAutoGUI routes Windows hscroll to vertical scrolling.
        import ctypes

        pyautogui.failSafeCheck()
        ctypes.windll.user32.mouse_event(0x01000, 0, 0, amount * 120, 0)
    else:
        pyautogui.hscroll(amount)


def execute_actions(actions: list[ActionStep], *, checkpoint=None) -> bool:
    """Validate and execute one ordered action batch."""
    if not actions:
        return True

    try:
        import pyautogui
    except ImportError as exc:
        raise RuntimeError(
            "The 'pyautogui' package is required for action execution. "
            "Install it with: python -m pip install -r requirements.txt"
        ) from exc

    if len(actions) > MAX_ACTION_STEPS:
        raise ValueError(
            f"The model may propose at most {MAX_ACTION_STEPS} actions per screenshot."
        )
    for step in actions:
        _validate_action(step, pyautogui)

    print(f"Proposed action sequence ({len(actions)} steps):", file=sys.stderr)
    for index, step in enumerate(actions, start=1):
        print(
            f"  {index}. {step.action} "
            f"(coordinates={step.screen_coordinates}, text={step.text!r}, "
            f"direction={step.direction!r}, amount={step.amount!r})", file=sys.stderr
        )
    for index, step in enumerate(actions, start=1):
        if checkpoint:
            checkpoint(index - 1, "in_flight")
        execute_action(step)
        if checkpoint:
            checkpoint(index - 1, "dispatched")
        print(f"Dispatched action {index}/{len(actions)}.", file=sys.stderr)
    return True


def guarded_click(target, screen_point, capture):
    return ActionStep(
        action="click", found=True, target=target,
        coordinates={"x": screen_point["x"] - capture.offset_x, "y": screen_point["y"] - capture.offset_y},
        screen_coordinates=screen_point, end_coordinates=None, screen_end_coordinates=None,
        text=None, keys=[], direction=None, amount=None, wait_seconds=None,
    )

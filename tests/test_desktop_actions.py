"""Focused tests for the desktop action contract. No desktop input is emitted."""

import ctypes
import io
import json
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import Mock, call, patch

from bappu import agent as model_agent
from bappu import cli
from bappu.coordinates import _parse_action_point
from bappu.control_verifier import validate_click
from bappu.responses import parse_response
from bappu.desktop_protocol import ACTION_PROMPT, EXECUTABLE_ACTIONS, task_response_schema
from tests.desktop_fixture import Desktop, OPEN, click, reply
from bappu.actions import execute_action, execute_actions
from bappu.agent import ScreenAgent
from bappu.types import ActionStep

START = {"x": 20, "y": 40}
END = {"x": 80, "y": 75}


def step(name, point=START, **fields):
    defaults = {
        "action": name, "found": True, "target": "fixture", "coordinates": point,
        "screen_coordinates": point, "end_coordinates": None, "screen_end_coordinates": None,
        "text": None, "keys": [], "direction": None, "amount": None, "wait_seconds": None,
    }
    return ActionStep(**(defaults | fields))


class ExecutorTests(unittest.TestCase):
    def setUp(self):
        self.gui = Mock()
        self.gui.isValidKey.side_effect = lambda key: key in ("alt", "ctrl", "enter", "f", "shift", "tab")
        self.gui.onScreen.side_effect = lambda x, y: 0 <= x < 505 and 0 <= y < 265
        mock_import = patch.dict(sys.modules, {"pyautogui": self.gui})
        mock_import.start()
        self.addCleanup(mock_import.stop)

    def test_each_action_dispatches(self):
        user32 = Mock()
        with patch.object(ctypes, "windll", Mock(user32=user32), create=True), patch.object(sys, "platform", "win32"):
            execute_action(step("click"))
            execute_action(step("double_click"))
            execute_action(step("right_click"))
            execute_action(step("move"))
            execute_action(step("drag", screen_end_coordinates=END))
            execute_action(step("scroll", direction="down", amount=2))
            execute_action(step("scroll", direction="left", amount=3))
            execute_action(step("scroll", direction="right", amount=3))
            execute_action(step("type", None, text="hello"))
            execute_action(step("press", None, keys=["Enter"]))
            execute_action(step("hotkey", None, keys=["Ctrl", "f"]))
        dispatch = [entry for entry in self.gui.mock_calls if entry[0] not in ("onScreen", "isValidKey")]
        self.assertEqual(dispatch, [
            call.click(20, 40), call.doubleClick(20, 40, interval=0.1), call.rightClick(20, 40),
            call.moveTo(20, 40), call.moveTo(20, 40), call.dragTo(80, 75, duration=0.4, button="left"),
            call.moveTo(20, 40), call.scroll(-2), call.moveTo(20, 40), call.failSafeCheck(),
            call.moveTo(20, 40), call.failSafeCheck(), call.write("hello"), call.press("enter"),
            call.hotkey("ctrl", "f"),
        ])
        self.assertEqual(user32.mock_calls, [
            call.mouse_event(0x1000, 0, 0, -360, 0),
            call.mouse_event(0x1000, 0, 0, 360, 0),
        ])

    def test_bad_action_rejects_entire_batch(self):
        invalid = [
            step("drag"), step("drag", screen_end_coordinates={"x": 506, "y": 80}),
            step("right_click", {"x": True, "y": 40}),
            step("double_click", None), step("press", None, keys=["enter", "enter"]),
            step("hotkey", None, keys=["ctrl", "ctrl"]), step("hotkey", None, keys=["ctrl", "bogus"]),
            step("hotkey", None, keys=["alt", "ctrl", "enter", "f", "shift"]),
            step("scroll", direction="left", amount=True), step("scroll", direction="left", amount=11),
            step("type", None), replace(step("click"), found=False), step("none", None),
        ]
        receipt = Mock()
        for action in invalid:
            with self.subTest(action=action), self.assertRaises(ValueError):
                execute_actions([step("click"), action], checkpoint=receipt)
        self.assertFalse(self.gui.click.called)
        self.assertFalse(receipt.called)

    def test_dispatch_receipts_wrap_input(self):
        trace = Mock()
        trace.attach_mock(self.gui.press, "press")
        execute_actions([step("press", None, keys=["tab"])], checkpoint=trace.checkpoint)
        self.assertEqual(trace.mock_calls, [
            call.checkpoint(0, "in_flight"), call.press("tab"), call.checkpoint(0, "dispatched"),
        ])


def context(phase):
    return {
        "task_id": "task", "phase": phase, "current_step": {"id": "assigned-step"},
        "upcoming": [{"id": "assigned-step"}],
    }


class ProtocolTests(unittest.TestCase):
    def test_live_terminal_output_does_not_invalidate_action_but_external_drift_does(self):
        # Flushing stderr does not guarantee that the terminal has painted the line.
        desktop = Desktop()
        _, info = desktop.capture()
        terminal = io.StringIO()
        visible_terminal = b""
        revision = 0
        proposals = 0
        round_messages = []

        def repaint(seconds):
            nonlocal visible_terminal
            self.assertGreater(seconds, 0)
            visible_terminal = terminal.getvalue().encode()

        def capture(monitor):
            return (visible_terminal + bytes([revision]), info)

        def analyze(goal, image, capture_info, *, task_context, **kwargs):
            nonlocal revision, proposals
            # The phase announcement must already be visible in this round's input.
            lines = image[:-1].decode().splitlines()
            self.assertTrue(lines, "The terminal had not repainted before capture")
            line = lines[-1]
            round_messages.append(line)
            self.assertEqual(line, f"Round {len(round_messages)}/{cli.MAX_FOLLOW_UP_SCREENSHOTS + 1} "
                                   f"starting ({task_context['phase']}).")
            if task_context["phase"] == "plan":
                return reply(plan=[{"objective": "Open the panel", "check": "Panel is visible"}])
            if task_context["phase"] == "act":
                proposals += 1
                if proposals == 1:
                    revision += 1
                return reply(actions=[click(OPEN)], action_step_id=task_context["current_step"]["id"])
            return reply()

        run_task = cli.run_task
        args = cli.build_parser().parse_args(["--execute", "Inspect the panel"])
        args.task_routing = None
        with tempfile.TemporaryDirectory() as folder:
            def isolated_run(**kwargs):
                return run_task(**kwargs, database=Path(folder) / "task.sqlite3")

            with (
                patch.object(cli, "run_task", side_effect=isolated_run),
                patch.object(cli, "capture_screen", side_effect=capture),
                patch.object(cli, "WindowsControls", return_value=desktop),
                patch.object(cli, "execute_actions", side_effect=desktop.execute),
                patch("bappu.task_runner.time.sleep", side_effect=repaint),
                redirect_stderr(terminal), redirect_stdout(io.StringIO()),
            ):
                cli._run_live_task(Mock(analyze=analyze), args, "Inspect the panel")
        self.assertEqual(proposals, 2)
        self.assertEqual(len(round_messages), 4)
        self.assertEqual([target for _, target in desktop.executed], [OPEN])

    def test_each_phase_accepts_its_response_fields(self):
        for phase in ("plan", "verify", "goal"):
            with self.subTest(phase=phase):
                shapes = task_response_schema(context(phase), 504, 264, 1)["anyOf"]
                self.assertTrue(all(shape["properties"]["actions"]["maxItems"] == 0 for shape in shapes))
        shapes = task_response_schema(context("act"), 504, 264, 1)["anyOf"]
        act_shape = shapes[0]["properties"]
        self.assertEqual(act_shape["task_state"]["properties"], {"action_step_id": {"const": "assigned-step"}})
        action_variants = act_shape["actions"]["items"]["anyOf"]
        actions = {variant["properties"]["action"]["const"]: variant for variant in action_variants}
        self.assertEqual(set(actions), set(EXECUTABLE_ACTIONS))
        for name in actions:
            self.assertIn(name, ACTION_PROMPT)
        self.assertIn("end_coordinates", actions["drag"]["required"])
        self.assertIn("coordinates", actions["click"]["required"])
        for name, variant in actions.items():
            if name in ("click", "double_click", "right_click"):
                self.assertIn("target", variant["required"])
                self.assertEqual(variant["properties"]["target"], {"type": "string", "minLength": 1})
            else:
                self.assertNotIn("target", variant["required"])
        self.assertIn("keys", actions["press"]["required"])
        self.assertIn("keys", actions["hotkey"]["required"])
        self.assertEqual(actions["click"]["properties"]["coordinates"]["properties"]["x"]["maximum"], 504)
        verify = task_response_schema(context("verify"), 504, 264, 1)["anyOf"][0]["properties"]
        step_schema = verify["task_state"]["properties"]["step"]["properties"]
        self.assertEqual(step_schema["frame"]["maximum"], 1)
        self.assertEqual(step_schema["id"]["const"], "assigned-step")

    def test_click_target_round_trip_and_missing_labels(self):
        desktop = Desktop()
        _, info = desktop.capture()
        point = click(OPEN).coordinates
        for field, expected in (({"target": OPEN}, OPEN), ({}, None), ({"target": None}, None)):
            with self.subTest(field=field):
                payload = {"target": OPEN, "actions": [
                    {"action": "click", "found": True, "coordinates": point, **field},
                ]}
                response = parse_response(
                    json.dumps(payload), capture=info, send_width=info.width, send_height=info.height,
                    coord_mode="pixels", text_only=False, persistent=True, response_model="fixture",
                    model_input_paths=["fixture.png"], transport_reasoning=False,
                )
                action, = response.actions
                self.assertEqual(action.target, expected)
                failure = validate_click(desktop, desktop.snapshot(), action)
                if expected is None:
                    self.assertIn("exact UI Automation control name", failure)
                else:
                    self.assertIsNone(failure)

    def test_integer_coordinate_scaling_and_input_rejection(self):
        get_point = _parse_action_point
        self.assertEqual(get_point([1, 1], 1920, 1080, "normalized"), {"x": 2, "y": 1})
        self.assertEqual(get_point([1000, 1000], 505, 265, "normalized"), {"x": 504, "y": 264})
        self.assertEqual(get_point([1, 1], 505, 265, "pixels"), {"x": 1, "y": 1})
        for bad in ([505, 10], [-1, 5], [True, 5], ["100", 12], ["NaN", 1], [float("inf"), 0], [1.2, 0], "(12,34)"):
            self.assertIsNone(get_point(bad, 505, 265, "pixels"))

    def test_http_prompt_and_websocket_schema_follow_same_coordinates(self):
        image, capture = Desktop().capture()
        payload = {
            "actions": [{"action": "drag", "found": True,
                         "coordinates": {"x": 80, "y": 90}, "end_coordinates": {"x": 100, "y": 120}}],
            "answer": "fixture", "reason": "fixture", "task_state": {"action_step_id": "assigned-step"},
        }
        document = json.dumps(payload)
        http_response = {"output": [{"type": "message", "content": document}]}
        with tempfile.TemporaryDirectory() as folder, redirect_stderr(io.StringIO()) as messages, patch.object(
            model_agent, "MODEL_INPUT_SCREENSHOT_DIR", Path(folder),
        ):
            for transport in ("http", "websocket"):
                with self.subTest(transport=transport), ScreenAgent(
                    model="ui-tars-1.5-7b", transport=transport, persist_screenshots=True,
                ) as agent:
                    with (
                        patch.object(model_agent, "_http_json", return_value=http_response) as http,
                        patch.object(agent, "_connect_sdk", return_value=(Mock(), Mock())),
                    ):
                        if transport == "websocket":
                            with patch.object(agent._socket, "predict", return_value=document) as predict:
                                result = agent.analyze("goal", image, capture, task_context=context("act"))
                            prompt = predict.call_args.args[3]
                            self.assertEqual(predict.call_args.args[-1], task_response_schema(context("act"), 504, 264, 1))
                        else:
                            result = agent.analyze("goal", image, capture, task_context=context("act"))
                            prompt = http.call_args.kwargs["payload"]["system_prompt"]
                        self.assertIn("Phase: ACT", prompt)
                        self.assertIn("include target inside each action object", prompt)
                        self.assertIn("valid x from 0 to 504 and y from 0 to 264", prompt)
                        self.assertIn("end_coordinates", prompt)
                        self.assertEqual(result.actions[0].screen_coordinates, {"x": 80, "y": 90})
                        self.assertEqual(result.actions[0].screen_end_coordinates, {"x": 100, "y": 120})
                        self.assertEqual(Path(result.model_input_paths[0]).read_bytes(), image)
                        self.assertNotIn("Saved exact model input screenshot", messages.getvalue())


if __name__ == "__main__":
    unittest.main()

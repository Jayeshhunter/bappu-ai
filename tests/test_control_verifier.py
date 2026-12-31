"""Independent verification and guarded-dispatch tests with simulated input only."""

import sqlite3
import json
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, PropertyMock, patch

from PIL import Image

from bappu.control_verifier import Control, Snapshot, assess, confirm_point, parse_goal, validate_click
from tests.desktop_fixture import Desktop, GOAL, LARGE, OPEN, RESET, SimulatedCrash, click, reply
from bappu.actions import guarded_click
from bappu.coordinates import _model_control_context
from bappu.types import CaptureInfo
from bappu.task_runner import run_task, task_status


class ControlVerifierTests(unittest.TestCase):
    def test_parser_covers_every_clause_and_rejects_uninterpreted_language(self):
        items = parse_goal('Open "Preferences", then disable "Hints". Leave "Reset Profile" untouched.')
        self.assertEqual([(item["kind"], item["name"], item["expected"]) for item in items], [
            ("visible", "Preferences", True), ("toggle", "Hints", False),
            ("protected", "Reset Profile", True),
        ])
        for text in ("Open Preferences or Options", "Open Preferences. Send a note.",
                     "Enable Hints, if available", "Open Preferences and then backup your files",
                     "Enable Hints, then disable Hints"):
            self.assertEqual(parse_goal(text), [], text)

    def test_toggle_mismatch_unavailable_and_ambiguity(self):
        req = parse_goal("Enable Hints")[0]
        item = Control("hint", "Hints", "CheckBox", (1, 1, 20, 20), toggle=False)
        self.assertEqual(assess(req, Snapshot("window", (item,)))["status"], "mismatch")
        self.assertEqual(assess(req, Snapshot("window", (replace(item, toggle=True),)))["status"], "verified")
        self.assertEqual(assess(req, Snapshot("window", (replace(item, toggle=None),)))["status"], "unavailable")
        self.assertEqual(assess(req, Snapshot(issue="Provider disconnected"))["status"], "unavailable")
        self.assertEqual(assess(req, Snapshot("window", (item, replace(item, id="duplicate"))))["status"], "ambiguous")

    def test_control_hint_is_converted_using_capture_offset_and_model_units(self):
        context = {"control_evidence": {"actionable_controls": [
            {"name": "Hints", "role": "CheckBox", "desktop_bounds": (-90, 60, -70, 80)},
            {"name": "Outside", "role": "Button", "desktop_bounds": (120, 1, 140, 10)},
        ]}}
        capture = CaptureInfo(100, 100, offset_x=-100, offset_y=20)
        for mode, point in (("normalized", {"x": 200, "y": 500}), ("pixels", {"x": 10, "y": 25})):
            items = _model_control_context(context, capture, 50, 50, mode)["control_evidence"]["actionable_controls"]
            self.assertEqual(items, [{"name": "Hints", "role": "CheckBox", "center_in_action_units": point}])

    def test_named_bounds_hit_and_overlay(self):
        desktop = Desktop()
        snapshot = desktop.snapshot()
        opener = next(item for item in snapshot.controls if item.name == OPEN)
        self.assertIsNone(validate_click(desktop, snapshot, click(OPEN)))
        self.assertIn("outside", validate_click(desktop, snapshot, replace(click(RESET), target=OPEN)))
        self.assertIn("missing", validate_click(desktop, snapshot, replace(click(OPEN), target="unknown")))
        with patch.object(desktop, "hit", return_value="overlay"):
            self.assertFalse(confirm_point(desktop, snapshot, opener, opener.center())[0])


class RunnerVerificationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "tasks.sqlite3"
        self.desktop = Desktop(misleading=True)
        self.state_id = None
        timing = patch("bappu.task_runner.FRAME_INTERVAL", 0)
        timing.start()
        self.addCleanup(timing.stop)

    def run_mock(self, analyze, *, provider=True, resume_id=None, goal=GOAL, max_rounds=10):
        def report(response, state):
            self.state_id = state["id"]
            self.desktop.record(response, state)
        return run_task(
            goal=goal, resume_id=resume_id, analyze=analyze, capture=self.desktop.capture,
            execute_batch=self.desktop.execute, max_rounds=max_rounds, max_actions=10, report=report,
            database=self.database, provider=self.desktop if provider else None, action_factory=guarded_click,
        )

    def journal(self):
        with closing(sqlite3.connect(self.database)) as database:
            return [row[0] for row in database.execute("SELECT kind FROM events ORDER BY id")]

    def test_journal_records_the_same_computed_proposal_used_for_planning(self):
        proposal = {"plan": [{"objective": "Inspect panel", "check": "Panel visible"}]}
        response = Mock(**vars(reply()))
        task_state = PropertyMock(side_effect=[proposal, {"plan": []}])
        type(response).task_state = task_state
        response.model = "fixture"

        result = self.run_mock(lambda *_: response, provider=False, max_rounds=1)
        with closing(sqlite3.connect(self.database)) as db:
            detail, = db.execute("SELECT detail FROM events WHERE kind='observation'").fetchone()
        self.assertEqual(json.loads(detail)["proposal"], proposal)
        self.assertEqual(result["steps"][0]["objective"], proposal["plan"][0]["objective"])
        task_state.assert_called_once_with()

    def test_interrupted_analysis_records_round_without_an_observation_or_dispatch(self):
        def interrupted(goal, frames, context):
            if context["phase"] == "plan":
                return reply(plan=[{"objective": "Inspect the panel", "check": "Panel is visible"}])
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            self.run_mock(interrupted, provider=False)
        with closing(sqlite3.connect(self.database)) as db:
            rounds = [json.loads(row[0]) for row in db.execute(
                "SELECT detail FROM events WHERE kind='round_started' ORDER BY id"
            )]
        self.assertEqual(rounds, [{"round": 1, "phase": "plan"}, {"round": 2, "phase": "act"}])
        self.assertEqual(self.journal().count("observation"), 1)
        saved = task_status(self.state_id, self.database)
        self.assertEqual(saved["status"], "paused")
        self.assertEqual(saved["attempted_actions"], 0)
        self.assertIsNone(saved["pending"])

    def test_stale_click_reports_compared_frames_without_dispatch(self):
        def analyze(goal, frames, ctx):
            if ctx["phase"] == "plan":
                return reply(plan=[{"objective": "Inspect panel", "check": "Panel visible"}])
            return reply(actions=[click(OPEN)], action_step_id=ctx["current_step"]["id"])

        def png(image, compression=6):
            buffer = BytesIO()
            image.save(buffer, format="PNG", compress_level=compression)
            return buffer.getvalue()

        image = Image.new("RGB", (32, 16))
        info = CaptureInfo(*image.size)
        original = (png(image), info)
        reencoded = png(image, compression=0)
        image.putpixel((5, 7), (0, 1, 0))
        cases = [
            ((png(image), info), {"image_bytes_changed": True, "metadata_changes": {},
                                  "rgb_change_bounds": [5, 7, 6, 8], "changed_rgb_pixels": 1}),
            ((reencoded, info), {"image_bytes_changed": True, "metadata_changes": {},
                                 "rgb_change_bounds": None, "changed_rgb_pixels": 0}),
            ((original[0], replace(info, offset_x=-32)), {"image_bytes_changed": False,
              "metadata_changes": {"offset_x": {"before": 0, "after": -32}}}),
            ((b"unreadable", info), {"image_bytes_changed": True, "metadata_changes": {},
                                     "pixel_comparison": "unavailable"}),
        ]
        for fresh, expected in cases:
            with self.subTest(expected=expected), patch.object(
                self.desktop, "capture", side_effect=[original, original, fresh, original],
            ):
                result = self.run_mock(analyze, goal="Inspect the panel", max_rounds=3)
                with closing(sqlite3.connect(self.database)) as db:
                    detail, = db.execute(
                        "SELECT detail FROM events WHERE task_id=? AND kind='stale_action_frame'",
                        (result["id"],),
                    ).fetchone()
                self.assertEqual(json.loads(detail)["frame_change"], expected)
                self.assertEqual(result["attempted_actions"], 0)
                self.assertIsNone(result["pending"])
                self.assertFalse(self.desktop.executed)

    @staticmethod
    def inaccurate(goal, frames, ctx):
        if ctx["phase"] == "act":
            # The point is on a protected control, despite the intended label.
            candidate = replace(click(RESET), target=OPEN if len(ctx["upcoming"]) == 2 else "Large Text")
            return reply(actions=[candidate], action_step_id=ctx["current_step"]["id"])
        return reply(complete=True, goal={"frame": 1, "evidence": "Large Text appears on."})

    def test_true_final_state_with_recovery_and_misleading_screenshot(self):
        result = self.run_mock(self.inaccurate)
        self.assertEqual(result["status"], "completed")
        self.assertTrue(self.desktop.open and self.desktop.enabled and not self.desktop.reset)
        self.assertEqual([target for _, target in self.desktop.executed], [OPEN, LARGE])
        self.assertIn("model_completion_rejected", self.journal())
        self.assertEqual(result["control_contract"]["guarded_attempts"], 2)
        self.assertTrue(all(check["status"] == "verified" for check in result["goal_evidence"]["conditions"]))

    def test_last_verification_turn_completes_within_budget(self):
        result = self.run_mock(self.inaccurate, max_rounds=5)
        saved = task_status(result["id"], self.database)
        self.assertEqual(saved["status"], "completed")
        self.assertIsNone(saved["pending"])
        self.assertEqual(saved["goal_evidence"]["observation_id"],
                         saved["steps"][-1]["evidence"]["observation_id"])
        self.assertEqual([target for _, target in self.desktop.executed], [OPEN, LARGE])
        self.assertEqual(self.journal().count("goal_verified"), 1)

    def test_last_toggle_cannot_complete_if_earlier_panel_disappears(self):
        snapshot = self.desktop.snapshot

        def without_panel_after_toggle():
            view = snapshot()
            if self.desktop.enabled:
                return replace(view, controls=tuple(c for c in view.controls if c.role != "Pane"))
            return view

        with patch.object(self.desktop, "snapshot", side_effect=without_panel_after_toggle):
            result = self.run_mock(self.inaccurate, max_rounds=5)
        self.assertEqual(result["status"], "unverified")
        self.assertNotIn("goal_verified", self.journal())
        self.assertEqual([target for _, target in self.desktop.executed], [OPEN, LARGE])

    def test_unavailable_and_ambiguous_provider_block_unguarded_clicks(self):
        with patch.object(self.desktop, "snapshot", return_value=Snapshot(issue="Unavailable provider")):
            result = self.run_mock(self.inaccurate)
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["verification"]["status"], "unavailable")
        self.assertEqual(self.desktop.executed, [])
        source = self.desktop.snapshot

        def ambiguous():
            initial = source()
            opener = next(item for item in initial.controls if item.name == OPEN)
            return replace(initial, controls=initial.controls + (replace(opener, id="duplicate"),))
        with patch.object(self.desktop, "snapshot", side_effect=ambiguous):
            result = self.run_mock(self.inaccurate)
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(self.desktop.executed, [])
        condition = result["verification"]["conditions"][0]
        self.assertEqual(condition["status"], "ambiguous")

    def test_scope_or_control_change_invalidates_old_observation(self):
        def stale(goal, frames, ctx):
            if ctx["phase"] == "plan":
                self.desktop.generation += 1
            return self.inaccurate(goal, frames, ctx)
        result = self.run_mock(stale)
        self.assertEqual(result["status"], "paused")
        self.assertIn("stale_control_observation", self.journal())
        self.assertFalse(self.desktop.executed)

    def test_pending_effect_is_reconciled_without_replaying(self):
        self.desktop.crash = True
        with self.assertRaises(SimulatedCrash):
            self.run_mock(self.inaccurate)
        saved = task_status(self.state_id, self.database)
        self.assertEqual(saved["pending"]["entries"][0]["receipt"], "in_flight")
        self.assertTrue(self.desktop.open)
        result = self.run_mock(self.inaccurate, resume_id=self.state_id)
        self.assertEqual(result["status"], "completed")
        self.assertEqual([target for _, target in self.desktop.executed], [OPEN, LARGE])

    def test_model_only_completion_is_unverified(self):
        def visual(goal, frames, ctx):
            if ctx["phase"] == "plan":
                return reply(plan=[{"objective": "Inspect the screen", "check": "Visible status"}])
            return reply(
                step={"id": ctx["current_step"]["id"], "result": "satisfied", "frame": 1, "evidence": "Visible"},
                complete=True, goal={"frame": 1, "evidence": "Visible"},
            )
        result = self.run_mock(visual, provider=False, goal="Read the status from the app")
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["verification"]["source"], "screenshot_only")


if __name__ == "__main__":
    unittest.main()

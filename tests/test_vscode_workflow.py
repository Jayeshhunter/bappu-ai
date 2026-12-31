"""Durable workflow tests. App dependencies are injected where error cases require them."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

from bappu.task_runner import task_status
from bappu.vscode_workflow import EXPECTED, _browser_click, run_workflow, serve_program
from tests.desktop_fixture import click, reply, RESET
from urllib.request import urlopen
from urllib.error import HTTPError


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.db = Path(temporary.name) / "tasks.sqlite3"
        self.editor = Mock(side_effect=self.write)
        self.browser = Mock(return_value={"score_observations": ["0", "2", "4", "0"]})

    @staticmethod
    def write(root, workspace):
        (workspace / "index.html").write_bytes(EXPECTED)
        return {"editor": "test"}

    def run_task(self, **kwargs):
        return run_workflow(database=self.db, editor=self.editor, browser=self.browser, **kwargs)

    def test_checkpoint_then_resume_dispatches_editor_once(self):
        part = self.run_task(stop_after="editor")
        self.assertEqual(part["status"], "paused")
        self.assertEqual(task_status(part["id"], self.db)["phase"], "browser")
        result = self.run_task(resume_id=part["id"])
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["verification"]["status"], "verified")
        self.run_task(resume_id=part["id"])
        self.editor.assert_called_once()
        self.browser.assert_called_once()
        self.assertEqual(self.browser.call_args.args, (EXPECTED,))
        self.assertTrue(callable(self.browser.call_args.kwargs["observe"]))

    def test_browser_error_is_unverified_and_retry_does_not_repeat_editor(self):
        self.browser.side_effect = RuntimeError("Browser oracle mismatch")
        result = self.run_task()
        self.assertEqual(result["status"], "unverified")
        self.assertIn("Browser oracle mismatch", result["pause_reason"])
        self.browser.side_effect = None
        repaired = self.run_task(resume_id=result["id"])
        self.assertEqual(repaired["status"], "completed")
        self.assertEqual(self.browser.call_count, 2)
        self.editor.assert_called_once()

    def test_changed_file_is_preserved_and_never_served(self):
        part = self.run_task(stop_after="editor")
        file = Path(part["workspace"]) / "index.html"
        file.write_text("test-owned edit", encoding="utf8")
        result = self.run_task(resume_id=part["id"])
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(file.read_text(encoding="utf8"), "test-owned edit")
        self.browser.assert_not_called()

    def test_ambiguous_editor_restart_does_not_replay(self):
        self.editor.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.run_task()
        with closing(sqlite3.connect(self.db)) as conn:
            task_id = conn.execute("SELECT id FROM tasks").fetchone()[0]
        result = self.run_task(resume_id=task_id)
        self.assertEqual(result["status"], "unverified")
        self.editor.assert_called_once()
        self.browser.assert_not_called()
        target = Path(result["workspace"]) / "index.html"
        target.write_bytes(EXPECTED)
        result = self.run_task(resume_id=task_id)
        self.assertEqual(result["status"], "completed")
        self.editor.assert_called_once()

    def test_model_point_outside_expected_dom_control_is_rejected(self):
        page = Mock(viewport_size={"width": 505, "height": 265})
        control = Mock()
        control.evaluate.return_value = False
        agent = Mock()
        response = reply(actions=[click(RESET)], action_step_id="browser-click")
        response.model = "test-vision"
        agent.analyze.return_value = response
        result = _browser_click(agent, {}, "fixture", page, control, "Add two", "0")
        self.assertEqual(result["source"], "locator_recovery")
        page.mouse.click.assert_not_called()

    def test_server_only_serves_exact_fixture_route(self):
        with serve_program(EXPECTED) as (url, requests):
            with urlopen(url, timeout=3) as response:
                self.assertEqual(response.read(), EXPECTED)
            with self.assertRaises(HTTPError) as error:
                urlopen(url + "/unpublished", timeout=3)
            self.assertEqual(error.exception.code, 404)
            error.exception.close()
            self.assertEqual(len(requests), 1)


if __name__ == "__main__":
    unittest.main()

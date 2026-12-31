import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

from bappu.web_authoring import BehaviorFailure, run_authoring, validate_source
from bappu.vscode_workflow import PROGRAM

OTHER = PROGRAM.replace("Score counter", "Repaired counter")


class WebAuthoringTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "task.sqlite3"
        self.author = Mock(side_effect=[(PROGRAM, {"model": "fake"}), (OTHER, {"model": "fake"})])
        self.editor = Mock(side_effect=self.edit)
        self.verify = Mock(side_effect=[BehaviorFailure("Expected the counter to change"), {"checks": []}])

    @staticmethod
    def edit(root, workspace, *, program):
        target = workspace / "index.html"
        with target.open("xb") as stream:
            stream.write(program.encode("utf-8"))
        return {"editor": "test"}

    def run_case(self, **kwargs):
        return run_authoring(database=self.db, author=self.author, editor=self.editor, verify=self.verify, **kwargs)

    def test_independent_failure_is_forwarded_to_one_repair_in_new_workspace(self):
        state = self.run_case(case="temperature", goal="Make a converter", routing={"planner":"fake"})
        self.assertEqual(state["status"], "completed")
        self.assertEqual(len(state["attempts"]), 2)
        self.assertIn("Expected the counter", self.author.call_args.args[3])
        self.assertEqual(self.author.call_args.args[4], PROGRAM)
        original, repaired = [Path(candidate["file"]) for candidate in state["attempts"]]
        self.assertNotEqual(original.parent, repaired.parent)
        self.assertEqual(original.read_text(), PROGRAM)
        self.assertEqual(repaired.read_text(), OTHER)
        self.run_case(resume_id=state["id"])
        self.assertEqual(self.editor.call_count, 2)
        self.assertEqual(self.verify.call_count, 2)

    def test_completed_resume_refuses_a_changed_document(self):
        self.verify.side_effect = None
        self.verify.return_value = {"checks": []}
        result = self.run_case(case="filter", goal="Make a filter", routing={"planner":"fake"})
        target = Path(result["attempts"][0]["file"])
        target.write_text("test-owned drift", encoding="utf8")
        checked = self.run_case(resume_id=result["id"])
        self.assertEqual(checked["status"], "unverified")
        self.assertEqual(target.read_text(encoding="utf8"), "test-owned drift")
        self.editor.assert_called_once()
        self.verify.assert_called_once()

    def test_repair_budget_exhaustion_stays_unverified(self):
        self.verify.side_effect = BehaviorFailure("Oracle mismatch")
        state = self.run_case(case="filter", goal="Make a filter", routing={"planner":"fake"})
        self.assertEqual(state["status"], "unverified")
        self.assertEqual(self.author.call_count, 2)
        self.run_case(resume_id=state["id"])
        self.assertEqual(self.author.call_count, 2)

    def test_edit_interruption_does_not_dispatch_again(self):
        self.editor.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.run_case(case="filter", goal="Make a filter", routing={"planner":"fake"})
        with closing(sqlite3.connect(self.db)) as conn:
            task = conn.execute("SELECT id FROM tasks").fetchone()[0]
        result = self.run_case(resume_id=task)
        self.assertEqual(result["status"], "unverified")
        self.assertIn("no replay", result["pause_reason"])
        self.author.assert_called_once()
        self.editor.assert_called_once()
        self.verify.assert_not_called()

    def test_rejects_unsupported_or_network_source(self):
        self.assertEqual(validate_source(PROGRAM), PROGRAM)
        for forbidden in ('<img src="https://example.invalid/">',
                          '<button onclick="x()">x</button>', '<iframe></iframe>', 'url(https://example.invalid/)',
                          '<script src="https://example.invalid/a.js"></script>'):
            with self.subTest(forbidden=forbidden), self.assertRaises(BehaviorFailure):
                validate_source(PROGRAM.replace("<h1>", forbidden + "<h1>"))
        with self.assertRaises(BehaviorFailure):
            validate_source(PROGRAM.replace("let score = 0;", "fetch('https://example.invalid/');"))


if __name__ == "__main__":
    unittest.main()

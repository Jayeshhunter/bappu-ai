"""Command defaults and overrides without generating any desktop input."""

import unittest
from unittest.mock import patch

from bappu import clicky
from bappu import cli as agent


class DesktopDefaultsTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict("os.environ", {}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def resolve(self, *flags, saved=None):
        return agent._desktop_routing(agent.build_parser().parse_args(flags), saved)

    def test_default_desktop_profile(self):
        with patch.object(agent, "find_spec", return_value=object()):
            route = self.resolve("--execute")
        self.assertEqual(route, {
            "planner": "mellum2.1-12b-a2.5b-thinking", "executor": "ui-tars-1.5-7b",
            "planner_input": "text", "planner_max_tokens": 4096, "max_tokens": 2048,
            "transport": "websocket",
        })

    def test_socket_fallback_and_explicit_override(self):
        with patch.object(agent, "find_spec", return_value=None):
            self.assertEqual(self.resolve("--execute")["transport"], "http")
            self.assertEqual(self.resolve("--execute", "--transport", "websocket")["transport"], "websocket")
        with patch.object(agent, "find_spec", return_value=object()):
            self.assertEqual(self.resolve("--api-key", "test-only", "--execute")["transport"], "http")
            self.assertEqual(self.resolve("--base-url", "https://example.invalid/api/v1")["transport"], "http")

    def test_cli_and_environment_overrides(self):
        with patch.dict("os.environ", {
            "LM_STUDIO_MODEL": "env-model", "LM_STUDIO_PLANNER_MODEL": "env-planner",
            "LM_STUDIO_TRANSPORT": "http",
        }):
            self.assertEqual(self.resolve()["planner"], "env-planner")
            self.assertEqual(self.resolve()["executor"], "env-model")
            custom = self.resolve("--planner-model", "other", "--model", "action", "--planner-input", "text",
                                  "--transport", "websocket", "--max-tokens", "2500")
        self.assertEqual(custom, {
            "planner": "other", "executor": "action", "planner_input": "text",
            "planner_max_tokens": 2500, "max_tokens": 2500, "transport": "websocket",
        })
        single = self.resolve("--model", "only")
        self.assertEqual(single["executor"], "only")
        self.assertIsNone(single["planner"])
        self.assertEqual(single["max_tokens"], single["planner_max_tokens"])
        with patch.dict("os.environ", {"LM_STUDIO_PLANNER_MODEL": "env-planner"}):
            explicit_single = self.resolve("--single-model")
        self.assertIsNone(explicit_single["planner"])
        self.assertEqual(explicit_single["executor"], agent.DEFAULT_MODEL)

    def test_saved_models_transport_and_budget_precede_new_defaults(self):
        saved = {"planner": "old", "executor": "legacy", "planner_input": "vision", "transport": "http",
                 "max_tokens": 1900, "planner_max_tokens": 2200}
        with patch.dict("os.environ", {"LM_STUDIO_MODEL": "env-model", "LM_STUDIO_TRANSPORT": "websocket"}):
            self.assertEqual(self.resolve("--resume", "existing", saved=saved), saved)
            edited = self.resolve("--resume", "existing", "--model", "replacement", "--transport", "websocket",
                                  saved=saved)
        self.assertEqual(edited, saved | {"executor": "replacement", "transport": "websocket"})
        old = self.resolve("--resume", "legacy", saved={"executor": "single"})
        self.assertEqual(old["executor"], "single")
        self.assertIsNone(old["planner"])
        self.assertEqual(old["transport"], "http")
        self.assertIsNone(self.resolve("--resume", "existing", "--single-model", saved=saved)["planner"])

    def test_passthrough_screenshot_and_missing_models(self):
        with patch.object(agent, "_run_command", return_value=0) as run:
            self.assertEqual(agent.main(["--image", "fixture.png", "Inspect"]), 0)
        client, args = run.call_args.args
        self.assertEqual(client.model, agent.DEFAULT_MODEL)
        self.assertEqual(client.transport, agent.DEFAULT_TRANSPORT)
        self.assertEqual(args.task_routing, {})
        with patch.object(agent, "find_spec", return_value=object()), patch.object(
            agent.ScreenAgent, "available_models", return_value=[agent.DESKTOP_EXECUTOR_MODEL],
        ), patch.object(agent, "_run_command") as run:
            self.assertEqual(agent.main(["--execute", "Sample"]), 1)
        run.assert_not_called()

    def test_clicky_typed_and_voice_use_default_entry_point(self):
        with patch.object(clicky, "screen_agent_main", return_value=0) as run:
            self.assertEqual(clicky.run_instruction("Sample", execute=True), 0)
        run.assert_called_once_with(["--execute", "--", "Sample"])
        with patch.object(clicky.sys, "argv", ["clicky.py", "--execute", "--voice", "--vosk-model", "."]), patch.object(
            clicky, "transcribe_voice", return_value="Spoken goal",
        ), patch.object(clicky, "screen_agent_main", return_value=0) as run:
            self.assertEqual(clicky.main(), 0)
        run.assert_called_once_with(["--execute", "--", "Spoken goal"])


if __name__ == "__main__":
    unittest.main()

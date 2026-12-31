import unittest
from unittest.mock import patch
from bappu import overlay_bridge as bridge

class OverlayBridgeTests(unittest.TestCase):
    def test_text_query_remains_local_and_is_not_stored(self):
        base = "http://127.0.0.1:1234/api/v1"
        with patch.object(bridge, "connection", return_value=(base, None)), patch.object(
            bridge, "loaded_models", return_value=[{"id":"qwen"}]
        ), patch("bappu.task_dispatcher._http_json",return_value={"output":[{"type":"message","content":"Hello from Bappu"}]}) as http:
            result=bridge.ask({"question":"Hello","model":"qwen","mode":"chat"})
            self.assertEqual(result["answer"],"Hello from Bappu")
            self.assertFalse(http.call_args.args[1]["store"])
            self.assertEqual(http.call_args.args[0],base+"/chat")

    def test_rejects_unloaded_model(self):
        with patch.object(bridge,"connection",return_value=("http://localhost:1234/api/v1",None)), patch.object(bridge,"loaded_models",return_value=[{"id":"one"}]):
            with self.assertRaisesRegex(ValueError,"not loaded"):
                bridge.ask({"question":"Hello","model":"not-installed"})

    def test_rejects_cloud_destination(self):
        with patch.dict("os.environ",{"LM_STUDIO_URL":"https://example.com"}):
            with self.assertRaisesRegex(ValueError,"local LM Studio"):
                bridge.connection()

    def test_rejects_empty_question(self):
        with self.assertRaises(ValueError): bridge.ask({"question":"  "})

    def test_shared_text_chat_cli(self):
        from bappu.cli import main
        with patch("bappu.task_dispatcher._http_json",return_value={"output":[{"type":"message","content":"hello"}]}) as chat:
            self.assertEqual(main(["--chat","Hello"]),0)
            self.assertFalse(chat.call_args.args[1]["store"])

    def test_chrome_overlay_uses_same_research_as_cli(self):
        with patch.object(bridge,"connection",return_value=("http://localhost:1234/api/v1",None)),patch.object(bridge,"loaded_models",return_value=[{"id":"qwen"}]),patch("bappu.web_research.run_research",return_value={"status":"unverified","reason":"No sources","verified_offers":[]}) as run:
            result=bridge.ask({"question":"research","mode":"research","researchProvider":"chrome-retailers"})
            self.assertEqual(result["status"],"unverified")
            self.assertEqual(run.call_args.kwargs["provider"],"chrome-retailers")
            self.assertIn("No sources",result["answer"])

    def test_execution_requires_explicit_authorization(self):
        with patch.object(bridge,"connection",return_value=("http://localhost:1234/api/v1",None)),patch.object(bridge,"loaded_models",return_value=[{"id":"qwen"}]),patch("bappu.local_workspace_tools.execute_note") as execute:
            with self.assertRaises(ValueError):bridge.ask({"question":"write","mode":"workspace","workspaceRoot":"C:/Temp/scope"})
            execute.assert_not_called()

    def test_workspace_dispatch_parity(self):
        from pathlib import Path
        with patch.object(bridge,"connection",return_value=("http://localhost:1234/api/v1",None)),patch.object(bridge,"loaded_models",return_value=[{"id":"qwen"}]),patch("bappu.local_workspace_tools.execute_note",return_value={"status":"completed","answer":"verified"}) as execute:
            r=bridge.ask({"question":"write","mode":"workspace","workspaceRoot":"C:/Temp/scope","authorized":True})
            self.assertEqual(r["answer"],"verified")
            self.assertEqual(execute.call_args.args[1],Path("C:/Temp/scope"))

if __name__=="__main__":
    unittest.main()

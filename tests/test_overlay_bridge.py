import unittest
from unittest.mock import patch
from bappu import overlay_bridge as bridge

class OverlayBridgeTests(unittest.TestCase):
    def test_text_query_remains_local_and_is_not_stored(self):
        base = "http://127.0.0.1:1234/api/v1"
        with patch.object(bridge, "connection", return_value=(base, None)), patch.object(
            bridge, "_http_json", side_effect=[
                {"models":[{"type":"llm","key":"qwen","loaded_instances":[{"id":"qwen"}]}]},
                {"output":[{"type":"message","content":"Hello from Bappu"}]},
            ]
        ) as http:
            result=bridge.ask({"question":"Hello","model":"qwen","includeScreen":False})
            self.assertEqual(result["answer"],"Hello from Bappu")
            self.assertFalse(http.call_args_list[1].args[1]["store"])
            self.assertEqual(http.call_args_list[1].args[0],base+"/chat")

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

if __name__=="__main__":
    unittest.main()

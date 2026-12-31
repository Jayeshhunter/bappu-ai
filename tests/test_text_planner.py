import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from tests.desktop_fixture import Desktop
from bappu.lmstudio_socket import NativeWebSocket
from bappu.agent import ScreenAgent
from bappu.responses import ModelResponseError

PLAN = {"answer": "Ready", "reason": "", "task_complete": False, "actions": [],
        "task_state": {"plan": [], "constraints": []}}
CONTEXT = {"task_id": "test", "phase": "plan", "upcoming": [],
           "model_routing": {"planner": "text-model", "executor": "vision-model", "planner_input": "text"}}


class TextPlannerTests(unittest.TestCase):
    def test_http_sends_no_images_and_uses_only_final_message(self):
        data = {"output": [{"type": "reasoning", "content": "ignore"}, {"type": "message", "content": json.dumps(PLAN)}]}
        with tempfile.TemporaryDirectory() as tmp, patch("bappu.agent.MODEL_INPUT_SCREENSHOT_DIR", Path(tmp)), \
                patch("bappu.agent._http_json", return_value=data) as request, ScreenAgent(transport="http") as agent:
            result = agent.analyze("Some goal", *Desktop().capture(), task_context=CONTEXT)
            self.assertEqual(result.model, "text-model")
            self.assertTrue(result.reasoning_separated)
            self.assertEqual(result.model_input_paths, [])
            self.assertFalse(list(Path(tmp).iterdir()))
            self.assertEqual([part["type"] for part in request.call_args.kwargs["payload"]["input"]], ["text"])
            self.assertEqual(json.loads(result.raw_response), PLAN)

    def test_websocket_accumulates_only_final_fragments(self):
        transport = NativeWebSocket("http://localhost:1234/api/v1", None)
        model = Mock(identifier="text-model")
        async def respond(chat, **kwargs):
            add = kwargs["on_prediction_fragment"]
            add(SimpleNamespace(reasoning_type="reasoning", content="ignore"))
            add(SimpleNamespace(reasoning_type="reasoningEndTag", content="ignore"))
            add(SimpleNamespace(reasoning_type="none", content=json.dumps(PLAN)))
            return SimpleNamespace(content="mixed")
        model.respond = AsyncMock(side_effect=respond)
        sdk, client = Mock(), Mock()
        client.llm.list_loaded = AsyncMock(return_value=[model])
        context=AsyncMock();context.__aenter__.return_value=client;sdk.AsyncClient.return_value=context
        result = transport.predict(sdk, client, "text-model", "system", "goal", [], 0, 100, 30, {"type": "object"})
        self.assertTrue(result.reasoning_separated)
        self.assertEqual(json.loads(result.text), PLAN)
        client.files.prepare_image.assert_not_called()

    def test_websocket_prediction_deadline_cancels_and_stops_without_retry(self):
        import asyncio
        from bappu.lmstudio_socket import LMStudioRequestError
        transport=NativeWebSocket("http://localhost:1234/api/v1",None)
        cancelled=[]
        async def blocked(*args,**kwargs):
            try:await asyncio.sleep(100)
            finally:cancelled.append(True)
        model=Mock(identifier='vision');model.respond=AsyncMock(side_effect=blocked)
        sdk,client=Mock(),Mock();client.llm.list_loaded=AsyncMock(return_value=[model])
        context=AsyncMock();context.__aenter__.return_value=client;sdk.AsyncClient.return_value=context
        with self.assertRaisesRegex(LMStudioRequestError,'deadline expired'):
            transport.predict(sdk,client,'vision','system','goal',[],0,100,0.01,None)
        self.assertEqual(cancelled,[True]);self.assertEqual(model.respond.await_count,1);context.__aexit__.assert_awaited_once()

    def test_incomplete_thinking_is_not_salvaged_as_a_plan(self):
        data = {"output": "<think>" + json.dumps(PLAN)}
        with patch("bappu.agent._http_json", return_value=data), ScreenAgent(transport="http") as agent:
            with self.assertRaises(ModelResponseError) as raised:
                agent.analyze("Some goal", *Desktop().capture(), task_context=CONTEXT)
            self.assertEqual(raised.exception.response, "")


if __name__ == "__main__":
    unittest.main()

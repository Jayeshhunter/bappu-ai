import unittest
from unittest.mock import Mock,patch
from bappu.browser_agent import allowed_navigation,verified_answer,run_browser,route_goal,homepage_url,recovery_candidates
from bappu.task_dispatcher import TaskRequest,TaskEvents,dispatch_task
from bappu.web_research import ResearchError
BASE="http://localhost:1234/api/v1"
class AutoAgentTests(unittest.TestCase):
    def test_router_model_not_keyword_dispatch(self):
        model=Mock()
        for goal,route in [("find me paracetamol","browser"),("explain binary search","chat"),("open Notepad","desktop"),("write note","workspace")]:
            model.predict.return_value={"route":route}
            self.assertEqual(route_goal(goal,model),route)
            self.assertEqual(model.predict.call_args.args[2],goal)
    def test_public_navigation_guard(self):
        for url in ["file:///C:/test","https://a.com/checkout","https://a.com/login","https://a.com/a?password=x","http://a.com"]:
            with self.assertRaises(ValueError):allowed_navigation(url,lambda u:u)
        self.assertEqual(allowed_navigation("https://a.com/search?q=phone",lambda u:u),"https://a.com/search?q=phone")
    def test_unobserved_deep_url_rejected(self):
        with self.assertRaises(ValueError):homepage_url("https://example.com/guessed-product")
    def test_quote_grounding(self):
        pages={"P1":{"url":"https://example.com/","title":"Example","text":"In stock today."}}
        with self.assertRaises(ResearchError):verified_answer([{"source_id":"P1","claim":"buy now","quote":"not actually in source"}],pages)
        r=verified_answer([{"source_id":"P1","claim":"Listed in stock","quote":"In stock today."}],pages)
        self.assertEqual(r["sources"][0]["url"],pages["P1"]["url"])
        pages["P1"]["url"]="https://www.bing.com/search?q=example"
        with self.assertRaises(ResearchError):verified_answer([{"source_id":"P1","claim":"Listed in stock","quote":"In stock today."}],pages)
    def test_iterative_browser_model_calls(self):
        model=Mock();model.calls=[]
        model.predict.side_effect=[
            {"search_terms":"public search","homepage":""},
            {"action":"search","argument":"public search","claims":[]},
            {"action":"navigate","argument":"https://example.com","claims":[]},
            {"action":"answer","argument":"","claims":[{"source_id":"P1","claim":"Observed","quote":"Public information verified."}]}
        ]
        browser=Mock();browser.__enter__=Mock(return_value=browser);browser.__exit__=Mock(return_value=False)
        browser.search.return_value={"status":"blocked","reason":"Human verification"}
        browser.navigate.return_value={"status":"ok","url":"https://example.com","title":"Example","text":"Public information verified.","links":[]}
        with patch("bappu.browser_agent.homepage_url",side_effect=lambda u:u):
            r=run_browser("research",base_url=BASE,model_name="qwen",model=model,browser_factory=lambda **_:browser)
        self.assertEqual(r["status"],"completed");browser.search.assert_called_once();browser.navigate.assert_called_once()
    def test_blocked_google_and_failed_homepage_force_one_independent_search(self):
        model=Mock();model.calls=[]
        model.predict.side_effect=[
            {"search_terms":"corrected query","homepage":"https://example.com"},
            {"action":"follow","argument":"L1","claims":[]},{"action":"answer","argument":"","claims":[{"source_id":"P2","claim":"Observed","quote":"Public information verified."}]}
        ]
        browser=Mock();browser.blocked=set();browser.__enter__=Mock(return_value=browser);browser.__exit__=Mock(return_value=False)
        browser.navigate.return_value={"status":"failed","reason":"DNS failed"}
        browser.search_alt.return_value={"status":"ok","url":"https://www.bing.com","title":"Public search","text":"Public information verified.","links":[{"title":"Official","url":"https://example.com/official"}]}
        browser.navigate.side_effect=[{"status":"failed","reason":"DNS failed"},{"status":"ok","url":"https://example.com/official","title":"Official","text":"Public information verified.","links":[]}]
        with patch("bappu.browser_agent.homepage_url",side_effect=lambda u:u):
            r=run_browser("research",base_url=BASE,model_name="qwen",model=model,browser_factory=lambda **_:browser,known_search_blocked=True)
        self.assertEqual(r["status"],"completed")
        browser.search.assert_not_called()
        browser.search_alt.assert_called_once_with("corrected query")

    def test_recovery_excludes_same_page_and_internal_search_nav(self):
        page={"url":"https://www.bing.com/search?q=example","links":[
            {"id":"L1","url":"https://www.bing.com/search?q=example#","title":"More"},
            {"id":"L2","url":"https://www.bing.com/images?q=example","title":"Images"},
            {"id":"L3","url":"https://example.com/official","title":"Official"},
            {"id":"L4","url":"https://www.bing.com/ck/a?id=1","title":"Result"}]}
        self.assertEqual([x["id"] for x in recovery_candidates(page)],["L3","L4"])

    def test_premature_stop_recovers_one_observed_result(self):
        model=Mock();model.calls=[]
        model.predict.side_effect=[{"search_terms":"query","homepage":""},
            {"action":"search_alt","argument":"query","claims":[]},
            {"action":"stop","argument":"no evidence","claims":[]},{"link_id":"L1"},
            {"action":"answer","argument":"","claims":[{"source_id":"P2","claim":"Official result","quote":"Official public detail."}]}]
        browser=Mock();browser.__enter__=Mock(return_value=browser);browser.__exit__=Mock(return_value=False)
        browser.search_alt.return_value={"status":"ok","url":"https://www.bing.com","title":"Search","text":"Results","links":[{"title":"Official source","url":"https://example.com/official"}]}
        browser.navigate.return_value={"status":"ok","url":"https://example.com/official","title":"Official","text":"Official public detail.","links":[]}
        r=run_browser("query",base_url=BASE,model_name="qwen",model=model,browser_factory=lambda **_:browser)
        self.assertEqual(r["status"],"completed")
        browser.navigate.assert_called_once_with("https://example.com/official")

    def test_unverified_stop_does_not_return_model_invented_claim(self):
        model=Mock();model.calls=[]
        model.predict.side_effect=[{"search_terms":"query","homepage":""},{"action":"search_alt","argument":"query","claims":[]},{"action":"stop","argument":"Invented pharmacy price and dosing","claims":[]}]
        browser=Mock();browser.__enter__=Mock(return_value=browser);browser.__exit__=Mock(return_value=False)
        browser.search_alt.return_value={"status":"ok","url":"https://www.bing.com","title":"Search","text":"No specific product proof.","links":[]}
        r=run_browser("query",base_url=BASE,model_name="qwen",model=model,browser_factory=lambda **_:browser)
        self.assertEqual(r["status"],"unverified")
        self.assertNotIn("Invented",r["reason"])

    def test_dynamic_temp_note_scope(self):
        from tests.test_local_workspace_tools import GOAL
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as root,patch("tempfile.mkdtemp",return_value=root),patch("bappu.local_workspace_tools.execute_note",return_value={"status":"completed"}) as execute:
            r=dispatch_task(TaskRequest("auto",GOAL+" in Windows temporary folder",BASE,"qwen",authorized=True,approved_route="workspace"))
            self.assertEqual(r["status"],"completed");execute.assert_called_once()

    def test_eligible_temp_note_prefers_verified_tool_even_if_router_desktop(self):
        from tests.test_local_workspace_tools import GOAL
        with patch("bappu.browser_agent.route_goal",return_value="desktop"):
            r=dispatch_task(TaskRequest("auto",GOAL+" in Windows temporary folder",BASE,"qwen"))
            self.assertEqual(r["pending_route"],"workspace")

    def test_desktop_needs_explicit_approval(self):
        with patch("bappu.browser_agent.route_goal",return_value="desktop"),patch("bappu.desktop_service.execute_desktop") as execute:
            result=dispatch_task(TaskRequest("auto","open Notepad",BASE,"qwen"))
            self.assertEqual(result["status"],"needs_approval");execute.assert_not_called()
    def test_approved_desktop_route_calls_guarded_runner(self):
        with patch("bappu.desktop_service.execute_desktop",return_value={"status":"completed"}) as execute:
            r=dispatch_task(TaskRequest("auto","open Notepad",BASE,"qwen",authorized=True,approved_route="desktop"))
            self.assertEqual(r["status"],"completed");execute.assert_called_once()
    def test_auto_browser_routes_visible_actual_tool(self):
        with patch("bappu.browser_agent.route_goal",return_value="browser"),patch("bappu.browser_agent.run_browser",return_value={"status":"completed"}) as run:
            r=dispatch_task(TaskRequest("auto","find a medicine",BASE,"qwen"))
            self.assertEqual(r["route"],"browser");self.assertFalse(run.call_args.kwargs["headless"])
    def test_reject_consequential_desktop_action(self):
        from bappu.desktop_service import check_proposal
        action=Mock(action="click",target="Place order",text=None,keys=[])
        with self.assertRaises(ValueError):check_proposal(Mock(actions=[action]))

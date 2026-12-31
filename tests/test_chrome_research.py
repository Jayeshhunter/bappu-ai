import unittest
from unittest.mock import Mock, patch
from bappu.chrome_research import allowed_url,is_blocked,chrome_extract_sources,chrome_search_queries
from bappu.web_research import ResearchError,run_research
from tests.test_web_research import GOAL

class BrowserResearchTests(unittest.TestCase):
    def test_navigation_guard(self):
        self.assertTrue(allowed_url("https://www.amazon.in/s?k=16GB", "amazon.in"))
        for url in ("https://evil.com/a","https://amazon.in.evil.com/a","https://amazon.in/checkout","https://amazon.in/signin","https://amazon.in/captcha","https://amazon.in:1234/a","http://amazon.in/a"):
            self.assertFalse(allowed_url(url,"amazon.in"),url)
    def test_challenge_stops(self):
        self.assertTrue(is_blocked("https://www.amazon.in/a","Robot Check","",200))
        self.assertTrue(is_blocked("https://www.amazon.in/a","Phone","",429))
        self.assertFalse(is_blocked("https://www.amazon.in/a","Phone","16GB RAM",200))
    def test_invented_source_not_opened(self):
        with patch("bappu.chrome_research.sync_playwright") as browser:
            with self.assertRaises(ResearchError):chrome_extract_sources([],["S9"],"test")
            browser.assert_not_called()
    def test_explicit_browser_mode_no_api(self):
        model=Mock();model.calls=[];model.predict.return_value={"queries":["India smartphone 16GB RAM 256GB storage","16GB RAM 256GB smartphones"]}
        with patch("bappu.chrome_research.chrome_search_queries",return_value=[{"data":{"status":"blocked","reason":"Human verification required"}}]) as search,patch("bappu.web_research.search_queries",side_effect=AssertionError("API")):
            result=run_research(GOAL,base_url="http://localhost:1234/api/v1",model=model,provider="chrome")
        self.assertEqual(result["status"],"unverified");self.assertEqual(result["verified_offers"],[])
        search.assert_called_once()

    def test_retailer_only_excludes_google_and_croma(self):
        with patch("bappu.chrome_research.sync_playwright"), patch("bappu.chrome_research._search_google_sync") as google, patch("bappu.chrome_research._visit",return_value={"status":"ok","results":[]}) as visit:
            result=chrome_search_queries(["Google discovery","online retailers: 16GB RAM 256GB phones, price warranty"],retailers_only=True,headless=False)
            google.assert_not_called()
            self.assertEqual([x["args"]["retailer"] for x in result],["amazon.in","flipkart.com"])
            self.assertEqual([call.args[2] for call in visit.call_args_list],["amazon.in","flipkart.com"])
            self.assertEqual(result[0]["args"]["query"],"16GB RAM 256GB phones")
    def test_visible_cli_explicit_mode(self):
        from bappu.cli import main
        with patch("bappu.web_research.run_research",return_value={"status":"completed"}) as run:
            self.assertEqual(main(["--web-research","--research-provider","chrome-retailers","--browser-visible",GOAL]),0)
            self.assertTrue(run.call_args.kwargs["browser_visible"])

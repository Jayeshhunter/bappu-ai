"""Offline web evidence guard checks; no network or paid services."""
import unittest
from unittest.mock import patch,Mock
from bappu.web_research import verify_offer,_json_result,RateLimited,ResearchError,extract_sources,run_research,recommend,_model_key
GOAL='I want to buy a new smartphone in India with at least 16 GB of physical RAM and 256 GB of internal storage. Compare retailers and find a best-value deal. Do not place an order.'
def source(text=None):
    return {"id":"S1","url":"https://www.flipkart.com/example-phone/p/example","title":"Example Phone","text":text or "Example Phone 16 GB RAM 256 GB ROM INR 39,999 In stock 1 year warranty. Snapdragon processor.","retrieved_utc":"2026-12-31T00:00:00Z"}
def offer(**updates):
    data={"name":"Example Phone","ram_gb":16,"storage_gb":256,"price_inr":39999,
          "ram_quote":"16 GB RAM","storage_quote":"256 GB ROM","price_quote":"INR 39,999",
          "discount_quote":"","warranty_quote":"1 year warranty","availability_quote":"In stock",
          "delivery_quote":"","spec_quote":"Snapdragon processor."}
    return data|updates

class WebResearchTests(unittest.TestCase):
    def test_exact_same_variant_and_real_direct_link(self):
        verified,errors=verify_offer(source(),offer(),16,256)
        self.assertFalse(errors);self.assertEqual(verified["url"],source()["url"])
        self.assertEqual(verified["price_inr"],39999);self.assertIsNone(verified["delivery_quote"])
        self.assertEqual(verified["warranty_quote"],"1 year warranty")

    def test_out_of_stock_offer_is_not_recommendable(self):
        verified,errors=verify_offer(source("Example Phone 16 GB RAM 256 GB ROM INR 39,999 Out of stock"),offer(availability_quote="Out of stock"),16,256)
        self.assertIsNone(verified);self.assertTrue(any("not available" in x for x in errors))

    def test_virtual_ram_in_source_context_even_if_quote_truncated(self):
        s=source("Example Phone up to 16 GB RAM with virtual memory. 256 GB ROM INR 39,999 In stock")
        verified,errors=verify_offer(s,offer(),16,256)
        self.assertIsNone(verified);self.assertTrue(any("virtual" in x for x in errors))

    def test_conditional_price_wrong_variant_and_non_direct_link(self):
        for s,o in ((source("Example Phone 16 GB RAM 256 GB ROM MRP INR 39,999"),offer()),
                    (source("Example Phone 16 GB RAM 256 GB ROM "+("data "*400)+" INR 39,999"),offer()),
                    (source(),offer(price_inr=29999,price_quote="INR 29,999")),
                    (source()|{"url":"https://www.flipkart.com/search?q=example"},offer())):
            with self.subTest(s=s["url"],o=o["price_inr"]):
                verified,errors=verify_offer(s,o,16,256);self.assertIsNone(verified);self.assertTrue(errors)

    def test_optional_invented_fields_are_unknown_not_facts(self):
        verified,errors=verify_offer(source(),offer(delivery_quote="Delivered tomorrow",discount_quote="Save INR 5000"),16,256)
        self.assertFalse(errors);self.assertIsNone(verified["delivery_quote"]);self.assertIsNone(verified["discount_quote"])
        self.assertEqual(_model_key("Example Phone (Blue, 256 GB)"),_model_key("Example Phone (Black, 512 GB)"))

    def test_keyless_rate_limit_structured_success_not_evidence(self):
        result=Mock(isError=False,structuredContent={"code":"ip_rate_limit_exceeded","retry_after_seconds":60})
        with self.assertRaises(RateLimited):_json_result(result)

    def test_source_id_allowlist_blocks_arbitrary_url(self):
        with self.assertRaises(ResearchError):extract_sources([source()],["invented-url"],"phone details",call=lambda *_:self.fail("Must not call"))

    def test_provider_block_no_speculation_or_checkout(self):
        class Fake:
            calls=[]
            def predict(self,stage,*_args,**_kwargs):
                self.calls.append({"stage":stage})
                self.assert_stage=stage
                return {"queries":["16 GB RAM 256GB smartphone India current price","India retailer 16 GB RAM 256GB warranty"]}
        fake=Fake()
        result=run_research(GOAL,base_url="http://localhost:1234/api/v1",model=fake,
            searcher=lambda *_:[{"data":{"status":"rate_limited","reason":"Free limit reached"}}],
            extractor=lambda *_:self.fail("Must not fetch without sources"))
        self.assertEqual(result["status"],"unverified");self.assertEqual(result["reason"],"Free limit reached")
        self.assertEqual(result["verified_offers"],[]);self.assertTrue(result["no_order_placed"])
        self.assertEqual(fake.calls,[{"stage":"plan"}])

    def test_model_recommendation_only_validated_alternatives(self):
        original=verify_offer(source(),offer(),16,256)[0]
        rows=[original,original|{"id":"S2","name":"Other Phone","price_inr":44000},original|{"id":"S3","name":"Third Phone","price_inr":45000}]
        model=Mock();model.predict.return_value={"recommended_id":"S1","comparisons":[{"alternative_id":"S2","basis":"price"},{"alternative_id":"S3","basis":"memory"}]}
        result=recommend(GOAL,rows,model)
        self.assertEqual(result["recommended_id"],"S1")
        self.assertIn("39,999",result["comparisons"][0]["verified_comparison"])
        model.predict.return_value={"recommended_id":"S99","comparisons":[{"alternative_id":"S2","basis":"price"},{"alternative_id":"S3","basis":"memory"}]}
        with self.assertRaises(ResearchError):recommend(GOAL,rows,model)

    def test_cli_read_only_route(self):
        from bappu.cli import main
        with patch("bappu.web_research.run_research",return_value={"status":"completed"}) as run:
            self.assertEqual(main(["--web-research","--research-provider","firecrawl",GOAL]),0)
            self.assertEqual(run.call_args.kwargs["provider"],"firecrawl")

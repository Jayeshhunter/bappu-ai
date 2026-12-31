import unittest
from unittest.mock import patch
import socket
from bappu.web_mcp_server import public_https,safe_query,PageText
from bappu.web_mcp_client import answer

class WebMCPTests(unittest.TestCase):
    def test_reject_local_and_non_https(self):
        for url in ["http://example.com","https://localhost","https://192.168.1.1","file:///C:/test","https://name:secret@example.com","https://example.com:8080"]:
            with self.subTest(url=url):
                with self.assertRaises(ValueError):public_https(url)

    @patch("bappu.web_mcp_server.socket.getaddrinfo")
    def test_reject_private_dns_resolution(self,resolve):
        resolve.return_value=[(socket.AF_INET,socket.SOCK_STREAM,6,"",("10.0.0.5",443))]
        with self.assertRaises(ValueError):public_https("https://example.com")

    def test_search_terms_only(self):
        self.assertEqual(safe_query("Python docs"),"Python docs")
        for q in ["email me at person@example.com","my OTP: 123456","123456789012"]:
            with self.assertRaises(ValueError):safe_query(q)

    def test_visible_text_no_scripts(self):
        p=PageText();p.feed("<title>Demo</title><h1>Hello</h1><script>secret_code</script><a href='/guide'>Guide</a>")
        self.assertNotIn("secret_code"," ".join(p.parts))
        self.assertIn("Hello"," ".join(p.parts))
        self.assertEqual(p.links[0]["label"],"Guide")

    @patch("bappu.web_mcp_client._http_json")
    @patch("bappu.web_mcp_client.invoke_tools")
    def test_blocked_search_not_synthesized(self,invoke,http):
        invoke.return_value={"tool":"search_google","evidence":{"status":"blocked","url":"https://www.google.com/search?q=python","reason":"Human verification required."}}
        r=answer("python","http://localhost:1234/api/v1",None,"qwen")
        self.assertEqual(r["toolStatus"],"blocked")
        self.assertIn("Human verification",r["answer"])
        http.assert_not_called()

if __name__=="__main__":unittest.main()

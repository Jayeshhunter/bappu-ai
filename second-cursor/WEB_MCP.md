# Web research MCP (read-only MVP)

Enable **Web research (public MCP)** in the floating Bappu panel. This sends the public query or supplied HTTPS URL to the web; do not include private information. Desktop screenshot mode is mutually exclusive. The AI is still local.

## Architecture
React overlay -> Electron narrow IPC -> Bappu Python MCP host -> official MCP SDK stdio -> local public-web MCP server. The host calls search_google for a public query or open_web_page for a supplied HTTPS URL, reads one accessible search result when available, and sends bounded evidence to local LM Studio. No MCP permission changes in LM Studio are required. Sources are displayed under the response; the user can click one to open it in the default browser.

Tools:
- search_google: an isolated, unauthenticated Chrome search; stops at rate limits/human verification. Google blocked the smoke test. A manual search link is provided; there is no automatic CAPTCHA action. Google Custom Search JSON API is not available to new customers as of the verified official documentation.
- open_web_page: bounded public HTTPS GET, redirects validated, HTML text and links; no sign-in, JavaScript on retrieved pages, forms, private/local hosts, or file access.

## Checkout boundary
No order placement, carts, account sign-ins, saved-payment use, purchases, or checkout actions are implemented in this MVP. Future shopping tools should separate product research, cart preparation, reviewable total/merchant/item/quantity/shipping information, and a user-confirmed final purchase. Sensitive inputs and credentials must remain in a user-controlled handoff; no stored payment data in model prompts or web MCP.

## Run
From Bappu root:
```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-mcp.txt
.\.venv\Scripts\python.exe -m unittest tests.test_web_mcp tests.test_overlay_bridge
cd second-cursor
npm.cmd run desktop
```

Live smoke test: public Python tutorial was retrieved over MCP, and Qwen 4B returned a grounded answer with the source in 7.71 seconds. Google search returned a human-verification/blocked result; the pipeline did not solve it.

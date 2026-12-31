"""Read-only public web tools exposed over local MCP stdio.

No account sessions, browser control on the user's normal profile, downloads,
local-file access, carts, purchases, or payment operations.
"""
from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit, quote_plus

import httpx
from mcp.server.fastmcp import FastMCP
from playwright.sync_api import sync_playwright

mcp = FastMCP("bappu-public-web")
MAX_BYTES = 1_000_000
MAX_TEXT = 9000


def public_https(url: str) -> str:
    if not isinstance(url, str) or len(url) > 2048:
        raise ValueError("Invalid URL.")
    p = urlsplit(url)
    if p.scheme != "https" or not p.hostname or p.username or p.password or p.port not in (None, 443):
        raise ValueError("Only public HTTPS URLs on port 443 are supported.")
    host = p.hostname.rstrip(".")
    if host == "localhost" or host.endswith((".local", ".internal", ".lan", ".localhost")):
        raise ValueError("Private or local destinations are not allowed.")
    addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(a[4][0].split("%")[0]).is_global for a in addresses):
        raise ValueError("Private, reserved, or non-public addresses are not allowed.")
    return url


def safe_query(query: str) -> str:
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 240:
        raise ValueError("Search query must be 1-240 characters.")
    if re.search(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|(?:\d[\s-]?){10,}|(?:password|api[_ -]?key|otp)\s*[:=]", query, re.I):
        raise ValueError("Search appears to contain personal or credential data. Use public search terms only.")
    return query.strip()


class PageText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden = 0
        self.in_title = False
        self.parts = []
        self.title = []
        self.links = []
        self.link = None
    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "svg", "template", "iframe"):
            self.hidden += 1
        if tag == "title":
            self.in_title = True
        if tag == "a" and not self.hidden:
            href = dict(attrs).get("href", "")
            if href:
                self.link = {"href": href, "label": ""}
        if tag in ("p", "h1", "h2", "h3", "li", "br", "div"):
            self.parts.append("\n")
    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "svg", "template", "iframe") and self.hidden:
            self.hidden -= 1
        if tag == "title":
            self.in_title = False
        if tag == "a" and self.link:
            self.links.append(self.link)
            self.link = None
    def handle_data(self, data):
        if self.in_title:
            self.title.append(data)
        if not self.hidden:
            self.parts.append(data)
            if self.link:
                self.link["label"] += data


@mcp.tool()
def open_web_page(url: str) -> dict:
    """Read a public HTTPS HTML page without signing in or interacting with its forms."""
    current = public_https(url)
    with httpx.Client(timeout=12, follow_redirects=False, trust_env=False,
                      headers={"User-Agent": "Bappu-public-web/0.1 (read-only)", "Accept": "text/html,text/plain"}) as client:
        for _ in range(5):
            with client.stream("GET", current) as resp:
                if resp.is_redirect:
                    current = public_https(urljoin(current, resp.headers.get("location", "")))
                    continue
                if resp.status_code in (401,403,429):
                    return {"status":"blocked","url":current,"reason":f"HTTP {resp.status_code}; no login, retry, or access bypass attempted."}
                resp.raise_for_status()
                content_type=resp.headers.get("content-type","")
                if not content_type.startswith(("text/html","text/plain","application/xhtml+xml")):
                    return {"status":"unsupported","url":current,"reason":"Only text/HTML pages are read."}
                chunks=bytearray()
                for chunk in resp.iter_bytes():
                    chunks.extend(chunk[:MAX_BYTES-len(chunks)])
                    if len(chunks)>=MAX_BYTES: break
                page=chunks.decode(resp.encoding or "utf-8",errors="replace")
                parser=PageText()
                parser.feed(page)
                text=" ".join(" ".join(parser.parts).split())[:MAX_TEXT]
                if "verify you are human" in text.casefold() or "unusual traffic" in text.casefold() or "captcha" in current.casefold():
                    return {"status":"blocked","url":current,"reason":"Human verification required; no bypass attempted."}
                links=[]
                for l in parser.links:
                    dest=urljoin(current,l["href"])
                    if l["label"].strip() and dest.startswith("https://") and len(links)<20:
                        links.append({"title":" ".join(l["label"].split())[:120],"url":dest[:2048]})
                return {"status":"ok","url":current,"title":" ".join(parser.title).strip()[:200],
                        "text":text,"links":links,"truncated":len(chunks)>=MAX_BYTES or len(text)>=MAX_TEXT}
    return {"status":"blocked","url":current,"reason":"Redirect limit reached."}


def _search_google_sync(query: str, *, headless: bool = True) -> dict:
    """Search Google using a fresh isolated Chrome context; stop if human verification appears."""
    query=safe_query(query)
    url=public_https("https://www.google.com/search?q="+quote_plus(query))
    with sync_playwright() as pw:
        browser=pw.chromium.launch(channel="chrome",headless=headless)
        context=browser.new_context(accept_downloads=False, viewport={"width":1280,"height":800})
        def route_guard(route):
            request=route.request
            # Keep this search profile on Google; no sign-ins, submits or external navigation.
            p=urlsplit(request.url)
            host=p.hostname or ""
            if request.method not in ("GET","HEAD","OPTIONS") or p.scheme not in ("https","data","blob"):
                route.abort()
            elif request.is_navigation_request() and not (host=="google.com" or host.endswith(".google.com")):
                route.abort()
            elif host and not (host=="google.com" or host.endswith((".google.com",".gstatic.com",".googleusercontent.com")) or host in ("gstatic.com","googleusercontent.com")):
                route.abort()
            else:
                route.continue_()
        context.route("**/*",route_guard)
        page=context.new_page()
        try:
            response=page.goto(url,wait_until="domcontentloaded",timeout=20000)
            body=page.locator("body").inner_text(timeout=8000)
            if any(s in (page.url+" "+body).casefold() for s in ("unusual traffic","verify you are human","i'm not a robot","/sorry/","captcha")) or (response and response.status in (403,429)):
                return {"status":"blocked","query":query,"url":url,"reason":"Google needs human verification or denied automated access. No challenge was attempted."}
            results=page.locator("h3").evaluate_all("""items => items.map(h => {
              const a=h.closest('a'); if(!a)return null;
              const box=h.closest('[data-ved]') || a.parentElement;
              return {title:h.innerText,url:a.href,snippet:(box?.innerText||'').slice(0,350)};
            }).filter(Boolean)""")
            clean=[]
            for item in results:
                if len(clean)>=5:break
                u=item.get("url","")
                p=urlsplit(u)
                if p.scheme=="https" and p.hostname and not p.hostname.endswith(".google.com") and p.hostname!="google.com":
                    clean.append({"title":item["title"][:200],"url":u[:2048],"snippet":item["snippet"][:350]})
            if not clean:
                return {"status":"no_results","url":url,"query":query,"reason":"No extractable organic results on this page."}
            return {"status":"ok","query":query,"url":url,"results":clean}
        finally:
            context.close()
            browser.close()


@mcp.tool()
async def search_google(query: str) -> dict:
    """Search Google using a fresh Chrome profile; stop on human verification."""
    return await asyncio.to_thread(_search_google_sync, query)


if __name__=="__main__":
    mcp.run(transport="stdio")

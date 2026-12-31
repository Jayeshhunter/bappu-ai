"""Guarded read-only Chrome DOM research. No search APIs or user profile."""
from __future__ import annotations
import re
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit,quote_plus
from playwright.sync_api import sync_playwright
from .web_mcp_server import safe_query,public_https,_search_google_sync

RETAIL_SEARCH={
    "amazon.in":"https://www.amazon.in/s?k=",
    "flipkart.com":"https://www.flipkart.com/search?q=",
    "croma.com":"https://www.croma.com/searchB?q=",
}
DENIED_PATH=re.compile(r"/(?:signin|login|logout|account|checkout|cart|basket|buy|payment|register)(?:/|$)",re.I)
CHALLENGE=("verify you are human","unusual traffic","i'm not a robot","enter the characters you see below",
           "sorry, we just need to make sure","access denied","security check","verify that you are human",
           "press and hold","robot check","human verification")

def allowed_url(url,retailer):
    try:
        p=urlsplit(url);host=p.hostname or ""
        return (p.scheme=="https" and not p.username and not p.password and p.port in (None,443)
                and (host==retailer or host.endswith("."+retailer))
                and not DENIED_PATH.search(p.path) and not re.search(r"/(?:captcha|challenge|sorry)(?:/|$)",p.path,re.I))
    except ValueError:return False

def is_blocked(url,title,body,status):
    text=(url+" "+title+" "+body[:3000]).casefold()
    return (status in (401,403,429,503) or any(x in text for x in CHALLENGE)
            or bool(re.search(r"/(?:captcha|challenge|sorry)(?:/|\?|$)",url,re.I)))

def _visit(browser,url,retailer,*,collect_links=False):
    public_https(url)
    if not allowed_url(url,retailer):raise ValueError("URL outside approved retailer navigation.")
    context=browser.new_context(accept_downloads=False,service_workers="block",viewport={"width":1280,"height":900})
    def guard(route):
        r=route.request
        if r.method not in ("GET","HEAD","OPTIONS") or not allowed_url(r.url,retailer):
            route.abort()
        else:route.continue_()
    context.route("**/*",guard)
    page=context.new_page()
    try:
        response=page.goto(url,wait_until="domcontentloaded",timeout=16000)
        page.wait_for_timeout(1400)
        body=page.locator("body").inner_text(timeout=5000)
        title=page.title()
        status=response.status if response else None
        if is_blocked(page.url,title,body,status):
            return {"status":"blocked","url":page.url,"reason":"Retailer needs verification or denied access; no bypass attempted.","http_status":status}
        if not allowed_url(page.url,retailer):return {"status":"blocked","url":url,"reason":"Navigation left retailer allowlist."}
        output={"status":"ok","url":page.url,"title":title[:220],"text":body[:30000],"http_status":status}
        if not collect_links and retailer=="amazon.in":
            # Exact product-detail DOM, no recommendations, reviews, protection
            # plans, or other variant prices. Each field is its observed text.
            selectors=("#productTitle","#productOverview_feature_div","#twister","#corePriceDisplay_desktop_feature_div",
                       "#corePrice_feature_div","#availability","#deliveryBlockMessage","#mir-layout-DELIVERY_BLOCK-slot-PRIMARY_DELIVERY_MESSAGE_LARGE",
                       "#feature-bullets","#warranty")
            parts=[]
            for selector in selectors:
                loc=page.locator(selector).first
                if loc.count() and loc.is_visible():
                    value=loc.inner_text(timeout=1500).strip()
                    if value and len(value)<6000 and value not in parts:parts.append(value)
            if len(parts)>=3:
                output["text"]="\n".join(parts)[:15000]
                output["dom_scope"]="amazon_primary_product"
        if not collect_links and retailer=="flipkart.com":
            # Do not accept a recommendation whose primary listing is unavailable.
            primary=body.split("Ratings and Reviews")[0][:4500]
            if re.search(r"\bout of stock\b|\bsold out\b|currently unavailable",primary,re.I):
                output["status"]="unavailable"
                output["reason"]="Primary product page reports out of stock."

        if collect_links:
            from .web_research import _direct_page,_retailer
            links=page.locator("a[href]").evaluate_all("""links => links.map(a => ({url:a.href,title:(a.innerText || a.getAttribute('aria-label') || '').trim(), content:(a.closest('[data-component-type=s-search-result]')?.innerText || a.parentElement?.innerText || '').trim().slice(0,600)}))""")
            unique={}
            for row in links:
                u=row.get("url","");label=row.get("title","")
                if not label or not allowed_url(u,retailer) or _retailer(u)!=retailer or not _direct_page(u):continue
                if re.search(r"cart|checkout|add to|buy now|sign in",label,re.I):continue
                key=urlsplit(u).path
                if key not in unique:unique[key]=row
            # Prefer visible exact-variant phrases; retain others for local model selection.
            output["results"]=sorted(unique.values(),key=lambda r:bool(re.search(r"16\s*gb",r["title"]+" "+r["content"],re.I)),reverse=True)[:12]
            output.pop("text",None)
        return output
    except Exception as exc:
        return {"status":"failed","url":url,"reason":str(exc)[:300]}
    finally:context.close()

def chrome_search_queries(queries,country=None,*,headless=True,retailers_only=False,events=None):
    """One Google browser search then independent first-party retailer searches.
    A blocked site is not revisited or challenged; no identity rotation or API."""
    out=[]
    if not retailers_only:
        if events:events.emit('browse','Opening Google search.')
        query=safe_query(queries[0]);start=time.monotonic()
        try:data=_search_google_sync(query,headless=headless)
        except Exception as exc:data={"status":"failed","reason":str(exc)[:300]}
        out.append({"tool":"chrome_google_search","args":{"query":query},"seconds":round(time.monotonic()-start,3),"data":data})
    # Retailer search uses a separately planned compact onsite term, never a search API.
    terms=safe_query(queries[1])
    # Strip planning labels and shopping-analysis suffixes, retain actual product terms.
    terms=re.sub(r"^.*?:\s*","",terms).split(",")[0].strip()
    with sync_playwright() as pw:
        browser=pw.chromium.launch(channel="chrome",headless=headless)
        try:
            for retailer,prefix in RETAIL_SEARCH.items():
                if retailers_only and retailer not in {"amazon.in","flipkart.com"}:continue
                if events:events.emit("browse","Searching "+retailer+".")
                url=prefix+quote_plus(terms);start=time.monotonic()
                try:data=_visit(browser,url,retailer,collect_links=True)
                except (ValueError,OSError) as exc:data={"status":"failed","reason":str(exc)[:300],"url":url}
                out.append({"tool":"chrome_retailer_search","args":{"retailer":retailer,"query":terms},"seconds":round(time.monotonic()-start,3),"data":data})
        finally:browser.close()
    from .web_research import _retailer
    denied={row['args'].get('retailer') for row in out if row['data'].get('status')=='blocked'}
    for row in out:
        if 'results' in row['data']:
            row['data']['results']=[r for r in row['data']['results'] if _retailer(r.get('url','')) not in denied]
    return out

def chrome_extract_sources(sources,ids,query,*,headless=True,events=None):
    from .web_research import _retailer,_direct_page,ResearchError
    by_id={r["id"]:r for r in sources}
    if not ids or len(ids)>8 or len(set(ids))!=len(ids) or any(i not in by_id for i in ids):
        raise ResearchError("Only exact retrieved source IDs can be opened.")
    out=[];evidence=[];blocked=set()
    with sync_playwright() as pw:
        browser=pw.chromium.launch(channel="chrome",headless=headless)
        try:
            for i in ids:
                source=by_id[i];url=source["url"];retailer=_retailer(url)
                if not retailer or retailer in blocked or not _direct_page(url) or not allowed_url(url,retailer):continue
                if events:events.emit("browse","Reading observed product "+i+".")
                start=time.monotonic()
                try:data=_visit(browser,url,retailer)
                except (ValueError,OSError) as exc:data={"status":"failed","reason":str(exc)[:300],"url":url}
                if data["status"]=="blocked":blocked.add(retailer)
                # Preserve actual DOM evidence, never a screenshot or credential.
                out.append({"tool":"chrome_open_product","args":{"source_id":i,"url":url},"seconds":round(time.monotonic()-start,3),"data":data})
                if data["status"]=="ok" and _direct_page(data["url"]):
                    evidence.append({**source,"url":data["url"],"title":data["title"],"text":data["text"],"retrieved_utc":datetime.now(timezone.utc).isoformat()})
        finally:browser.close()
    return out,evidence

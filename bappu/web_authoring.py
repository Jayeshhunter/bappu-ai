"""Bounded model-authored static apps and separately implemented browser oracles."""

from contextlib import closing
from hashlib import sha256
from html.parser import HTMLParser
import json
import re
import sqlite3
from uuid import uuid4

from .config import TASK_DB
from .responses import _split_final_response
from .task_runner import TaskJournal, desktop_lock
from .vscode_workflow import _chrome_executable, _code_executable, _owned, edit_in_vscode, serve_program


WORKFLOW = "author-web-app"
CASES = ("temperature", "filter")
MAX_ATTEMPTS = 2
ALLOWED_TAGS = set("html head meta title style body main header section h1 h2 p br div span label input button output ul li strong small script".split())
ALLOWED_ATTRS = set("lang charset id class for type step min max value placeholder aria-label aria-live role hidden".split())
UNSAFE_SCRIPT = re.compile(
    r"\b(?:fetch|XMLHttpRequest|WebSocket|EventSource|Worker|SharedWorker|importScripts|navigator|"
    r"eval|Function|location|open|postMessage|localStorage|sessionStorage|indexedDB|serviceWorker|"
    r"setInterval|setTimeout|document\.write|import|require|process)\b",
)


class BehaviorFailure(ValueError):
    """A rejected source or a browser result that fails the independent oracle."""


class StaticPage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.script_count = 0
        self.declaration = False

    def handle_decl(self, decl):
        if decl.casefold() != "doctype html":
            raise BehaviorFailure("Only the HTML doctype is supported.")
        self.declaration = True

    def handle_starttag(self, tag, attrs):
        if tag not in ALLOWED_TAGS or any(name not in ALLOWED_ATTRS for name, _ in attrs):
            raise BehaviorFailure(f"Unsupported element or attribute in <{tag}>.")
        if tag == "input" and any(name == "type" and (value or "").casefold() == "file" for name, value in attrs):
            raise BehaviorFailure("File inputs are unsupported.")
        if tag == "script":
            self.script_count += 1

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)


def validate_source(source):
    if not isinstance(source, str) or not 60 <= len(source.encode("utf-8")) <= 10000:
        raise BehaviorFailure("Return one complete HTML file of at most 10,000 UTF-8 bytes.")
    if re.search(r"\b(?:url)\s*\(|@import|</?\s*(?:iframe|object|embed|base|link|form)\b", source, re.I):
        raise BehaviorFailure("External resources, form submission and embedded contexts are unsupported.")
    source = source.replace("\r\n", "\n").replace("\r", "\n")
    parser = StaticPage()
    parser.feed(source)
    parser.close()
    scripts = re.findall(r"<script\b[^>]*>(.*?)</script\s*>", source, re.I | re.S)
    if not parser.declaration or parser.script_count != 1 or len(scripts) != 1:
        raise BehaviorFailure("Include the HTML doctype and one closed inline script.")
    if UNSAFE_SCRIPT.search(scripts[0]):
        raise BehaviorFailure("Use only synchronous DOM interactions and local in-page computation.")
    return source


def generate_source(agent, routing, goal, feedback=None, previous=None):
    if agent.transport != "websocket":
        raise RuntimeError("App authoring requires the local WebSocket structured-output adapter.")
    sdk, client = agent._connect_sdk()
    model = routing.get("planner") or agent.resolve_model()
    system = (
        "Author the actual source of a small working static web app. Return one JSON object with an html string "
        "containing a complete HTML document, starting with <!doctype html>. Use one inline vanilla JavaScript "
        "script. No network, storage, timers, imports, external assets, forms, navigation, or host calls. "
        "Use native input, button, output and list elements and use the exact labels in the request. "
        "For each input use a label with a for attribute equal to the input id. A label adjacent to an input without for does not count. "
        "Buttons must have type=button, no inline event attributes; use addEventListener. "
        "Use class/id for styling and output selection, no custom attributes. Keep the source short. "
        "Generate real logic for arbitrary input, not just examples. Return final JSON, no code fences."
    )
    prompt = {"task": goal}
    if feedback:
        prompt.update(verification_failure=feedback[:450], previous_html=(previous or "")[:2500])
    result = agent._socket.predict(
        sdk, client, model, system, json.dumps(prompt), [], agent.temperature,
        routing.get("planner_max_tokens", 4096), agent.timeout,
        {"type": "object", "required": ["html"], "properties": {"html": {"type": "string"}}, "additionalProperties": False},
    )
    final_text, tagged = _split_final_response(result.text)
    try:
        source = json.loads(final_text)["html"]
    except (ValueError, KeyError, TypeError) as exc:
        stop = f" Stop reason: {result.stop_reason}." if result.stop_reason else ""
        raise BehaviorFailure(f"The authoring model did not return final source JSON.{stop}") from exc
    return source, {"model": model, "reasoning_separated": result.reasoning_separated or tagged,
                    "stop_reason": result.stop_reason}


def _expected(actual, expected, name, observations):
    observations.append({"check": name, "expected": expected, "actual": actual})
    if actual != expected:
        raise BehaviorFailure(f"{name}: received {actual!r}; expected {expected!r}."[:440])


def _temperature(page, observations):
    field = page.get_by_label("Celsius", exact=True)
    if field.count() != 1:
        raise BehaviorFailure('Associate exactly one input with the Celsius label using matching label for and input id attributes.')
    button = page.get_by_role("button", name="Convert", exact=True)
    result = page.locator("output")
    for celsius, fahrenheit in (("-40", -40), ("0", 32), ("37", 98.6), ("21.5", 70.7)):
        field.fill(celsius)
        button.click()
        text = result.inner_text().strip()
        match = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*(?:°\s*)?F\s*", text, re.I)
        number = float(match[1]) if match else None
        _expected(number if number is not None else text, fahrenheit, f"Celsius {celsius}", observations)
    page.get_by_role("button", name="Reset", exact=True).click()
    _expected(field.input_value(), "", "Reset input", observations)
    _expected(result.inner_text().strip(), "", "Reset output", observations)


def _filter(page, observations):
    field = page.get_by_label(re.compile(r"^Search:?$"))
    if field.count() != 1:
        raise BehaviorFailure('Associate Search with exactly one input. Use <label for="searchInput">Search</label> and input id="searchInput".')
    rows = page.locator("li:visible")
    all_rows = ["Apple", "Apricot", "Banana", "Blueberry"]
    texts = lambda: [text.strip() for text in rows.all_inner_texts()]
    _expected(texts(), all_rows, "Initial list", observations)
    for query, expected in (("AP", ["Apple", "Apricot"]), ("nAn", ["Banana"]), ("zzz", [])):
        field.fill(query)
        _expected(texts(), expected, f"Search {query}", observations)
    page.get_by_role("button", name="Clear", exact=True).click()
    _expected(field.input_value(), "", "Clear input", observations)
    _expected(texts(), all_rows, "Clear restores list", observations)


def verify_app(program, case):
    from playwright.sync_api import Error, sync_playwright

    with serve_program(program, sandbox=True) as (url, requests), sync_playwright() as playwright:
        with playwright.chromium.launch(
            executable_path=_chrome_executable(), headless=True, args=["--disable-background-networking"],
        ) as browser:
            with browser.new_context(service_workers="block", accept_downloads=False) as context:
                def route(request_route):
                    req = request_route.request
                    if req.url == url and req.is_navigation_request() and not requests:
                        request_route.continue_()
                    else:
                        request_route.abort()
                context.route("**/*", route)
                page = context.new_page()
                page.set_default_timeout(2400)
                errors = []
                observations = []
                page.on("pageerror", lambda error: errors.append(str(error)[:200]))
                page.on("dialog", lambda dialog: dialog.dismiss())
                try:
                    response = page.goto(url, timeout=6000)
                    if not response or response.status != 200 or response.body() != program:
                        raise BehaviorFailure("Chrome did not receive the exact saved source.")
                    (_temperature if case == "temperature" else _filter)(page, observations)
                    if errors:
                        raise BehaviorFailure(f"Browser JavaScript error: {errors[0]}")
                except (BehaviorFailure, Error) as exc:
                    failure = BehaviorFailure(str(exc)[:450])
                    failure.observations = observations
                    raise failure from exc
                return {"browser": "Chrome", "version": browser.version, "http_status": response.status,
                        "checks": observations, "page_errors": errors, "loopback_only": True,
                        "inputs": "scripted independent oracle"}


def run_authoring(*, case=None, goal=None, resume_id=None, agent=None, routing=None,
                  database=TASK_DB, author=generate_source, editor=edit_in_vscode, verify=verify_app):
    with desktop_lock(database), closing(sqlite3.connect(database)) as connection:
        journal = TaskJournal(connection)
        if resume_id:
            state = journal.load(resume_id)
            if state.get("workflow") != WORKFLOW:
                raise ValueError("This is not a generated web-app task.")
        else:
            if case not in CASES or not goal or len(goal) > 1500:
                raise ValueError("Choose an oracle and provide a natural-language task of at most 1500 characters.")
            state = {"id": uuid4().hex, "workflow": WORKFLOW, "goal": goal, "case": case,
                     "attempts": [], "status": "ready", "phase": "author"}
            journal.save(state, "authoring_created")
        if routing:
            state["model_routing"] = routing
        root = _owned(database.parent.resolve(), database.parent.resolve() / "workflows" / state["id"])
        root.mkdir(parents=True, exist_ok=True)
        try:
            if state["status"] == "completed":
                target = _owned(root, root / f"app-{len(state['attempts'])}" / "index.html")
                if sha256(target.read_bytes()).hexdigest() != state["verification"]["sha256"]:
                    raise RuntimeError("The verified app changed after completion. It was left untouched.")
                return state
            state.pop("pause_reason", None)
            state["status"] = "running"
            journal.save(state, "authoring_started")
            while True:
                attempts = state["attempts"]
                current = attempts[-1] if attempts else None
                if current is None or "failure" in current:
                    if len(attempts) >= MAX_ATTEMPTS:
                        raise BehaviorFailure(current["failure"])
                    previous = current
                    current = {}
                    attempts.append(current)
                    state["phase"] = "author"
                    journal.save(state, "candidate_requested")
                    try:
                        source, metadata = author(
                            agent, state["model_routing"], state["goal"],
                            previous.get("failure") if previous else None, previous.get("source") if previous else None,
                        )
                        current["author"] = metadata
                        current["source"] = source = validate_source(source)
                        current["sha256"] = sha256(source.encode("utf8")).hexdigest()
                        journal.save(state, "candidate_validated", metadata | {"sha256": current["sha256"]})
                    except BehaviorFailure as exc:
                        current["failure"] = str(exc)
                        journal.save(state, "candidate_rejected", current["failure"])
                        continue
                if "source" not in current:
                    # The prior authoring call has no file effect. Its reserved slot may be retried.
                    attempts.pop()
                    continue

                state["phase"] = "editor"
                workspace = _owned(root, root / f"app-{len(attempts)}")
                workspace.mkdir(exist_ok=True)
                target = _owned(root, workspace / "index.html")
                program = validate_source(current["source"]).encode("utf8")
                if sha256(program).hexdigest() != current["sha256"]:
                    raise RuntimeError("The persisted source digest does not match the validated candidate.")
                if not target.exists():
                    if current.get("editor_started"):
                        raise RuntimeError("Interrupted editor write has no saved file; no replay was sent.")
                    if editor is edit_in_vscode:
                        _code_executable()
                    current["editor_started"] = True
                    journal.save(state, "generated_editor_started")
                    current["editor"] = editor(root, workspace, program=current["source"])
                if target.read_bytes() != program:
                    raise RuntimeError("The editor file differs from the validated candidate. It was left untouched.")
                current.setdefault("editor", {"editor": "reconciled from file"})
                current["file"] = str(target)
                state["phase"] = "browser"
                journal.save(state, "generated_editor_verified", {"file": str(target), "sha256": current["sha256"]})
                try:
                    current["browser"] = verify(program, state["case"])
                except BehaviorFailure as exc:
                    current["failure"] = str(exc)[:450]
                    current["observations"] = getattr(exc, "observations", [])
                    journal.save(state, "generated_browser_rejected", {
                        "failure": current["failure"], "observations": current["observations"],
                    })
                    continue
                state.update(status="completed", phase="done",
                             verification={"status": "verified", "source": "independent_browser_oracle",
                                           "sha256": current["sha256"]})
                journal.save(state, "generated_browser_verified", current["browser"])
                return state
        except (Exception, KeyboardInterrupt) as exc:
            state.update(status="unverified", pause_reason=str(exc)[:450] or "Interrupted.",
                         verification={"status": "unavailable", "source": "independent_browser_oracle"})
            journal.save(state, "authoring_unverified", state["pause_reason"])
            if isinstance(exc, KeyboardInterrupt):
                raise
            return state

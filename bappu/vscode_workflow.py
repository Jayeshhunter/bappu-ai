"""A bounded, resumable VS Code → loopback → Chromium workflow."""

from contextlib import closing, contextmanager
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
from threading import Thread
import time
from uuid import uuid4

from .config import TASK_DB
from .task_runner import TaskJournal, desktop_lock
from .types import CaptureInfo


WORKFLOW = "vscode-browser"
WORKFLOW_VERSION = 1
GOAL = "Write a score counter in VS Code, run it on loopback, verify increments and reset in Chrome."
PROGRAM = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<title>Bappu score counter</title>
<h1>Score counter</h1>
<button type="button" id="add">Add two</button>
<button type="button" id="reset">Reset</button>
<output aria-label="Score" id="score">0</output>
<script>
let score = 0;
const display = document.querySelector('#score');
function update() { display.textContent = String(score); }
document.querySelector('#add').onclick = () => { score += 2; update(); };
document.querySelector('#reset').onclick = () => { score = 0; update(); };
</script>
</html>
"""
EXPECTED = PROGRAM.encode("utf-8")


def _owned(root, path):
    if not path.resolve().is_relative_to(root) or path.is_symlink():
        raise ValueError("Workflow resource escapes its task directory.")
    return path


def _code_executable():
    launcher = shutil.which("code.cmd") or shutil.which("code")
    if launcher:
        executable = Path(launcher).resolve().parent.parent / "Code.exe"
        if executable.is_file() and not executable.with_name("data").exists():
            return executable
    raise RuntimeError("Install desktop VS Code with 'code' on PATH and a non-portable installation.")


def _chrome_executable():
    for name in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        prefix = os.environ.get(name)
        if prefix:
            exe = Path(prefix) / "Google" / "Chrome" / "Application" / "chrome.exe"
            if exe.is_file():
                return exe
    raise RuntimeError("Install Google Chrome to run the controlled browser check.")


def edit_in_vscode(root, workspace, *, program=PROGRAM):
    attempt = _owned(root, root / f"vscode-{uuid4().hex[:10]}")
    attempt.mkdir()
    receipt = attempt / "receipt.json"
    user_data = attempt / "profile"
    settings = user_data / "User"
    settings.mkdir(parents=True)
    (settings / "settings.json").write_text(json.dumps({
        "workbench.startupEditor": "none", "telemetry.telemetryLevel": "off", "update.mode": "none",
        "extensions.autoUpdate": False, "extensions.autoCheckUpdates": False,
        "files.eol": "\n", "files.encoding": "utf8",
    }), encoding="utf-8")
    executable = _code_executable()
    env = os.environ.copy()
    env.pop("ELECTRON_RUN_AS_NODE", None)
    env.update(BAPPU_DEMO_WORKSPACE=str(workspace), BAPPU_DEMO_RECEIPT=str(receipt),
               BAPPU_DEMO_PROGRAM=program)
    with (attempt / "code.log").open("wb") as log:
        process = subprocess.Popen([
            str(executable), "--new-window", "--skip-add-to-recently-opened",
            "--user-data-dir", str(user_data), "--extensions-dir", str(attempt / "extensions"),
            "--extensionDevelopmentPath=" + str(Path(__file__).with_name("demo_editor")),
            "--disable-workspace-trust", str(workspace),
        ], stdout=log, stderr=subprocess.STDOUT, env=env)
        try:
            deadline = time.monotonic() + 35
            while not receipt.is_file() and time.monotonic() < deadline:
                if process.poll() is not None:
                    break
                time.sleep(0.15)
            if not receipt.is_file():
                raise RuntimeError(f"VS Code did not return its save receipt. Check {attempt / 'code.log'}.")
            result = json.loads(receipt.read_text(encoding="utf-8"))
            if not result.get("ok"):
                raise RuntimeError(f"Controlled VS Code edit failed: {result.get('error', 'unknown error')}")
            return result
        finally:
            if process.poll() is None:
                try:
                    process.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    process.terminate()
                    process.wait(timeout=4)


@contextmanager
def serve_program(program, *, sandbox=False):
    route = "/" + uuid4().hex
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != route:
                self.send_error(404)
                return
            requests.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(program)))
            self.send_header("Cache-Control", "no-store")
            policy = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"
            if sandbox:
                policy += "; sandbox allow-scripts; frame-ancestors 'none'"
            self.send_header("Content-Security-Policy", policy)
            self.end_headers()
            self.wfile.write(program)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}{route}", requests
        finally:
            server.shutdown()
            worker.join(timeout=3)


def _browser_click(agent, routing, task_id, page, control, label, observed):
    """Use a model point only if the controlled DOM resolves it to the expected button."""
    image = page.screenshot()
    viewport = page.viewport_size
    step_id = "browser-click"
    context = {
        "task_id": task_id, "phase": "act", "model_routing": routing,
        "split_routing": bool(routing.get("planner")),
        "current_step": {"id": step_id, "objective": f"Click the {label} button once"},
        "upcoming": [{"id": step_id}], "last_observation": {"score": observed},
    }
    decision = {"label": label, "score_before": observed}
    try:
        result = agent.analyze(
            GOAL, image, CaptureInfo(viewport["width"], viewport["height"]), task_context=context,
        )
        decision["model"] = result.model
        if (not result.task_complete and result.task_state == {"action_step_id": step_id}
                and len(result.actions) == 1 and result.actions[0].action == "click"
                and result.actions[0].found and result.actions[0].screen_coordinates):
            point = result.actions[0].screen_coordinates
            decision["proposed_point"] = point
            if control.evaluate(
                "(el, p) => { const hit = document.elementFromPoint(p.x, p.y); return hit && el.contains(hit); }",
                point,
            ):
                return decision | {"source": "model_point"}
        return decision | {"source": "locator_recovery", "reason": "No proposal passed the DOM hit check."}
    except (ValueError, RuntimeError) as exc:
        return decision | {"source": "locator_recovery", "reason": str(exc)[:160]}


def verify_in_browser(program, *, agent=None, routing=None, task_id=None, observe=None):
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError("Install requirements-workflow.txt for isolated Chrome verification.") from exc
    with serve_program(program) as (url, requests), sync_playwright() as playwright:
        with playwright.chromium.launch(
            executable_path=_chrome_executable(), headless=True, args=["--disable-background-networking"],
        ) as browser:
            with browser.new_context(service_workers="block") as context:
                context.route("**/*", lambda route: route.continue_() if route.request.url == url else route.abort())
                page = context.new_page()
                page.set_default_timeout(5000)
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                response = page.goto(url)
                if response is None or not response.ok or response.body() != program or not requests:
                    raise RuntimeError("Chrome did not load the verified file from the loopback server.")
                score = page.locator("#score")
                values = [score.inner_text()]
                if observe:
                    observe("browser_loaded", {"http_status": response.status, "score": values[0]})
                if values[0] != "0":
                    raise RuntimeError(f"Browser initial score was {values[0]!r}; expected '0'.")
                decisions = []
                for label, expected in (("Add two", "2"), ("Add two", "4"), ("Reset", "0")):
                    control = page.get_by_role("button", name=label, exact=True)
                    decision = _browser_click(agent, routing, task_id, page, control, label, values[-1]) if agent else {
                        "label": label, "source": "fixed_workflow",
                    }
                    if decision["source"] == "model_point":
                        point = decision["proposed_point"]
                        page.mouse.click(point["x"], point["y"])
                    else:
                        control.click()
                    decisions.append(decision)
                    values.append(score.inner_text())
                    if observe:
                        observe("browser_observed", decision | {"score_after": values[-1], "expected": expected})
                    if values[-1] != expected:
                        raise RuntimeError(f"Browser action {label} produced score {values[-1]!r}; expected {expected}.")
                if values != ["0", "2", "4", "0"] or errors:
                    raise RuntimeError(f"Browser output did not match the oracle: {values}.")
                return {"browser": "Google Chrome", "version": browser.version, "http_status": response.status,
                        "bind": "127.0.0.1", "score_observations": values, "page_errors": errors, "actions": decisions}


def run_workflow(*, resume_id=None, stop_after=None, database=TASK_DB, editor=edit_in_vscode,
                 browser=verify_in_browser, agent=None, model_routing=None):
    with desktop_lock(database), closing(sqlite3.connect(database)) as connection:
        journal = TaskJournal(connection)
        if resume_id:
            state = journal.load(resume_id)
            if state.get("workflow") != WORKFLOW:
                raise ValueError("Task is not a VS Code browser workflow.")
        else:
            state = {"id": uuid4().hex, "workflow": WORKFLOW, "workflow_version": WORKFLOW_VERSION, "goal": GOAL, "status": "ready",
                     "steps": ["editor", "browser"], "evidence": {}, "phase": "editor"}
            journal.save(state, "workflow_created")
        if model_routing:
            state["model_routing"] = model_routing
        workspace_root = database.parent.resolve() / "workflows"
        root = _owned(database.parent.resolve(), workspace_root / state["id"])
        root.mkdir(parents=True, exist_ok=True)
        workspace = _owned(root, root / "project")
        workspace.mkdir(exist_ok=True)
        target = _owned(root, workspace / "index.html")
        state["workspace"] = str(workspace)
        try:
            existing = target.read_bytes() if target.is_file() else None
            if existing is not None and existing != EXPECTED:
                raise ValueError("The saved program differs from the fixture. It was left untouched.")
            if existing is None and "editor" in state["evidence"]:
                raise ValueError("The previously verified editor document is missing.")
            if state["status"] == "completed":
                return state

            state["status"] = "running"
            state.pop("pause_reason", None)
            if agent and "model_plan" not in state and "editor" not in state["evidence"]:
                routing = state["model_routing"]
                result = agent.analyze(
                    GOAL, b"", CaptureInfo(1, 1), task_context={
                        "phase": "plan", "task_id": state["id"], "upcoming": [],
                        "model_routing": routing, "split_routing": bool(routing.get("planner")),
                        "available_steps": ["VS Code save", "loopback server", "Chrome counter verification"],
                        "constraints": ["Use only the isolated workspace and loopback browser"],
                    },
                )
                proposal = result.task_state.get("plan")
                if result.actions or result.task_complete or not isinstance(proposal, list) or not proposal:
                    raise RuntimeError("The planner did not return a usable read-only plan.")
                state["model_plan"] = {
                    "model": result.model,
                    "steps": [
                        {"objective": str(step.get("objective", ""))[:160], "check": str(step.get("check", ""))[:160]}
                        for step in proposal[:8] if isinstance(step, dict)
                    ],
                    "execution_contract": "Fixed workflow owns the program, workspace and action allowlist.",
                }
                journal.save(state, "workflow_plan_observed", state["model_plan"])
            if "editor" not in state["evidence"]:
                if existing is None:
                    if state.get("in_flight") == "editor":
                        # An older host could still write. Require an explicit fresh retry by
                        # reconciling its exit first instead of issuing another create.
                        raise RuntimeError("An interrupted editor write has no file evidence yet.")
                    if editor is edit_in_vscode:
                        _code_executable()
                    state["in_flight"] = "editor"
                    journal.save(state, "editor_started")
                    receipt = editor(root, workspace)
                else:
                    receipt = {"editor": "reconciled from file"}
                if _owned(root, target).read_bytes() != EXPECTED:
                    raise RuntimeError("Saved contents differ from the requested fixture.")
                state["evidence"]["editor"] = receipt | {"file": str(target), "sha256": sha256(EXPECTED).hexdigest()}
                state.pop("in_flight", None)
                state["phase"] = "browser"
                journal.save(state, "editor_verified", state["evidence"]["editor"])

            if stop_after == "editor":
                state["status"] = "paused"
                state["pause_reason"] = "Stopped after the verified VS Code save."
                journal.save(state, "workflow_paused")
                return state

            state["in_flight"] = "browser"
            journal.save(state, "browser_started")
            def observe(kind, details):
                state["last_browser_observation"] = details
                journal.save(state, kind, details)

            options = {"observe": observe}
            if agent:
                options.update(agent=agent, routing=state.get("model_routing"), task_id=state["id"])
            state["evidence"]["browser"] = browser(target.read_bytes(), **options)
            state.pop("in_flight", None)
            state["phase"] = "done"
            state["status"] = "completed"
            state["verification"] = {"status": "verified", "source": "file_and_browser"}
            journal.save(state, "workflow_verified", state["evidence"]["browser"])
        except (Exception, KeyboardInterrupt) as exc:
            state["status"] = "unverified"
            state["verification"] = {"status": "unavailable", "source": "file_and_browser"}
            state["pause_reason"] = str(exc)[:350] or "Interrupted."
            journal.save(state, "workflow_interrupted")
            if isinstance(exc, KeyboardInterrupt):
                raise
        return state

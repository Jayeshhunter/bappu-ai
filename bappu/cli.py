"""Screenshot and persistent desktop task command line interface."""

import argparse
import json
import os
import sqlite3
import sys
from contextlib import ExitStack
from importlib.util import find_spec
from pathlib import Path
from urllib.parse import urlsplit

from .actions import execute_actions, guarded_click
from .agent import ScreenAgent
from .config import (
    DEFAULT_BASE_URL, DEFAULT_MAX_TOKENS, DEFAULT_MODEL, DEFAULT_TIMEOUT, DEFAULT_TRANSPORT,
    DESKTOP_EXECUTOR_MODEL, DESKTOP_PLANNER_MAX_TOKENS, DESKTOP_PLANNER_MODEL,
    MAX_FOLLOW_UP_SCREENSHOTS, MAX_TOTAL_ACTIONS,
)
from .desktop_protocol import MAX_ACTION_STEPS
from .imaging import annotate_image, capture_screen, load_image
from .lmstudio_http import normalize_base_url
from .lmstudio_socket import LMStudioRequestError
from .task_runner import run_task, task_status
from .types import ActionResponse
from .vscode_workflow import WORKFLOW, run_workflow
from .web_authoring import CASES as APP_CASES, WORKFLOW as AUTHOR_WORKFLOW, run_authoring
from .windows_controls import WindowsControls



def _native_command(args):
    from dataclasses import asdict
    from .ui_mate import NativeAgent, MODEL
    from .native_task import run_native
    agent=NativeAgent(args.base_url,args.api_key,model=args.model or MODEL,timeout=args.timeout,max_tokens=args.max_tokens or 4096,temperature=args.temperature,persist_screenshots=args.debug_save_screenshots)
    if not args.execute:
        frame=load_image(args.image) if args.image else capture_screen(args.monitor)
        p=agent.propose(args.instruction,*frame)
        print(json.dumps({k:([asdict(a) for a in v] if k=='actions' else v) for k,v in p.items() if k!='image'},ensure_ascii=False,indent=2))
        return 0
    def approve(actions,proposal=None):
        if not sys.stdin.isatty():return False
        print(json.dumps([asdict(a) for a in actions],ensure_ascii=False),file=sys.stderr)
        return input('Approve this exact action batch? Type YES: ').strip()=='YES'
    state=run_native(goal=args.instruction,agent=agent,capture=lambda:capture_screen(args.monitor),execute_batch=execute_actions,approve=approve,provider=WindowsControls(),allow_fallback=args.native_fallback)
    if state.get('native_fallback_eligible') and sys.stdin.isatty() and input('No native action dispatched. Start UI-Mate + Qwen4B hybrid? Type YES: ').strip()=='YES':
        print(json.dumps(state,ensure_ascii=False),file=sys.stderr)
        route={'planner':MODEL,'executor':'qwen/qwen3-vl-4b','planner_input':'vision','transport':'websocket','max_tokens':4096,'planner_max_tokens':4096}
        with ScreenAgent(base_url=args.base_url,model=route['executor'],planner_model=route['planner'],transport='websocket',api_key=args.api_key,timeout=args.timeout,max_tokens=4096,persist_screenshots=args.debug_save_screenshots) as hybrid:
            def analyze(goal,frames,context):return hybrid.analyze(goal,*frames[-1],task_context=context,earlier_frames=frames[:-1])
            def guarded_execute(actions,checkpoint=None):
                before=capture_screen(args.monitor)
                if not approve(actions):raise KeyboardInterrupt("User declined hybrid batch")
                if capture_screen(args.monitor)!=before:raise KeyboardInterrupt("Screen changed during approval; no hybrid dispatch")
                return execute_actions(actions,checkpoint=checkpoint)
            state=run_task(goal=args.instruction,resume_id=None,analyze=analyze,capture=lambda:capture_screen(args.monitor),execute_batch=guarded_execute,max_rounds=MAX_FOLLOW_UP_SCREENSHOTS+1,max_actions=MAX_TOTAL_ACTIONS,provider=WindowsControls(),action_factory=guarded_click,model_routing=route)
    return _print_task_result(state,args.compact)

def _run_once(
    agent: ScreenAgent,
    instruction: str,
    image_path: Path | None,
    monitor: int,
    max_side: int | None,
    annotate_path: Path | None,
    compact: bool,
    captured_frame=None,
) -> ActionResponse:
    """Analyze a single screenshot without executing actions."""
    image_bytes, capture = captured_frame if captured_frame is not None else load_image(image_path) if image_path else capture_screen(monitor)
    response = agent.analyze(instruction, image_bytes, capture, max_side=max_side)
    if annotate_path:
        annotate_image(image_bytes, response, annotate_path)
    if not compact:
        print(f"Answer: {response.answer}\n")
    print(json.dumps(response.to_dict(), ensure_ascii=False, indent=None if compact else 2))
    return response


def _print_task_result(state, compact):
    print(json.dumps(state, ensure_ascii=False, indent=None if compact else 2))
    return 0 if state["status"] == "completed" else 2


def _run_live_task(agent, args, instruction=None):
    def analyze(goal, frames, context):
        image_bytes, capture = frames[-1]
        response = agent.analyze(
            goal, image_bytes, capture, max_side=args.max_side,
            task_context=context, earlier_frames=frames[:-1],
        )
        if args.annotate:
            annotate_image(image_bytes, response, args.annotate)
        return response

    state = run_task(
        goal=instruction, resume_id=args.resume, analyze=analyze,
        capture=lambda: capture_screen(args.monitor), execute_batch=execute_actions,
        max_rounds=MAX_FOLLOW_UP_SCREENSHOTS + 1, max_actions=MAX_TOTAL_ACTIONS,
        provider=WindowsControls(), action_factory=guarded_click,
        model_routing=args.task_routing, show_progress=not args.compact,
    )
    return _print_task_result(state, args.compact)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Ask about a screenshot, or request a suggested action sequence."
        )
    )
    parser.add_argument(
        "instruction",
        nargs="?",
        help='What to locate, read, or do (e.g. "click the search bar").',
    )
    parser.add_argument(
        "--transport", choices=("http", "websocket"),
        help="LM Studio connection method. Desktop tasks prefer local WebSocket when available.",
    )
    parser.add_argument(
        "--base-url",
        default=DEFAULT_BASE_URL,
        help=f"LM Studio native v1 API base URL (default: {DEFAULT_BASE_URL}).",
    )
    parser.add_argument(
        "--model", "--executor-model",
        default=None,
        help="Select one model, or the executor when a separate planner is configured.",
    )
    planners = parser.add_mutually_exclusive_group()
    planners.add_argument("--planner-model", help="LM Studio model for planning and replanning only.")
    planners.add_argument("--single-model", action="store_true", help="Use one model for every phase.")
    parser.add_argument("--debug-save-screenshots", action="store_true", help="Explicitly persist exact model-input screenshots locally for debugging (default off).")
    parser.add_argument("--native-patterns", action="store_true", help="Experimental guarded UIA Invoke/Toggle with --hybrid.")
    parser.add_argument("--agent", action="store_true", help="General natural-language tool agent, same as floating overlay.")
    parser.add_argument("--approve", action="store_true", help="Explicitly approve routine scoped local desktop/file work in --agent mode.")
    parser.add_argument("--chat", action="store_true", help="Use shared read-only local text chat, without a screenshot.")
    parser.add_argument("--screen-question", action="store_true", help="Use shared read-only screen question, without action execution.")
    parser.add_argument("--web-research", action="store_true", help="Opt-in bounded local-model read-only smartphone research with Chrome or free keyless search.")
    parser.add_argument("--browser-visible", action="store_true", help="Show isolated Chrome windows during explicit Chrome research (default headless).")
    parser.add_argument("--research-provider", choices=("tavily","firecrawl","chrome","chrome-retailers"), default="tavily", help="Explicit Chrome or official keyless search provider; never auto-switch around limits.")
    parser.add_argument("--local-tools", action="store_true", help="Opt-in create-only local note tool route; requires an explicitly authorized empty TEMP workspace.")
    parser.add_argument("--workspace-root", type=Path, help="Absolute existing empty disposable TEMP child for --local-tools.")
    parser.add_argument("--langgraph", action="store_true", help="Experimental local LangGraph orchestration; implies guarded hybrid execution and separate planner.")
    parser.add_argument("--hybrid", action="store_true", help="Opt in to observation-local UI targets and independent progress checks.")
    parser.add_argument("--strict-contract", action="store_true", help="Opt in to strict-v2 local validation and structured model communication.")
    parser.add_argument("--native-ui-mate", action="store_true", help="Experimental UI-Mate native reactive mode (explicit approval before each live batch).")
    parser.add_argument("--native-fallback", action="store_true", help="Allow an explicit hybrid fallback only if native rejects before any action dispatch.")
    parser.add_argument(
        "--planner-input", choices=("text", "vision"),
        help="Planner input mode. Mellum defaults to text, other planners default to vision.",
    )
    parser.add_argument(
        "--api-key",
        default=os.environ.get("LM_STUDIO_API_KEY"),
        help="Optional API key for the endpoint.",
    )
    parser.add_argument(
        "--image",
        type=Path,
        default=None,
        help="Use an existing screenshot file instead of capturing the live screen.",
    )
    parser.add_argument(
        "--monitor",
        type=int,
        default=1,
        help="Monitor index for live capture (1=primary, 0=all monitors combined).",
    )
    parser.add_argument(
        "--coord-mode",
        choices=("normalized", "pixels"),
        default=None,
        help=(
            "Coordinate format requested from the model before converting to screen pixels "
            "(default: normalized 0..1000, or pixels for live UI-TARS 1.5 tasks)."
        ),
    )
    parser.add_argument(
        "--max-side",
        type=int,
        default=None,
        help="Optional max image side in pixels before sending (requires Pillow).",
    )
    parser.add_argument(
        "--annotate",
        type=Path,
        default=None,
        help="Optional path to save a screenshot annotated with the returned coordinates (requires Pillow).",
    )
    parser.add_argument(
        "--temperature",
        type=float,
        default=0.0,
        help="Sampling temperature (default: 0.0).",
    )
    parser.add_argument(
        "--max-tokens",
        type=int,
        help="Override the response budget for all phases. Defaults to 4096 for Mellum planning and 2048 otherwise.",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_TIMEOUT,
        help=f"Request inactivity timeout in seconds (default: {DEFAULT_TIMEOUT}).",
    )
    parser.add_argument(
        "--models",
        action="store_true",
        help="List models currently available on the LM Studio endpoint and exit.",
    )
    parser.add_argument(
        "--interactive",
        action="store_true",
        help="Run in interactive prompt loop mode.",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help=(
            "Execute supported actions (click, double-click, right-click, drag, move, type, key press, hotkey, or scroll) on the live "
            "primary monitor. The model may request follow-up screenshots; execution "
            f"is limited to {MAX_FOLLOW_UP_SCREENSHOTS + 1} model calls per run, "
            f"{MAX_ACTION_STEPS} actions per batch, and {MAX_TOTAL_ACTIONS} actions total."
        ),
    )
    tasks = parser.add_mutually_exclusive_group()
    tasks.add_argument("--workflow", choices=(WORKFLOW, AUTHOR_WORKFLOW), help="Run a controlled static app workflow in VS Code and Chrome.")
    parser.add_argument("--app-case", choices=APP_CASES, help="Independent browser oracle for generated apps.")
    parser.add_argument("--workflow-models", action="store_true", help="Use local planning and screenshot click proposals in the controlled workflow.")
    parser.add_argument("--stop-after", choices=("editor",), help="Pause the controlled workflow after the verified editor save.")
    tasks.add_argument("--resume", metavar="TASK_ID", help="Resume a persisted desktop task.")
    tasks.add_argument("--task-status", metavar="TASK_ID", help="Read a task checkpoint and exit.")
    parser.add_argument(
        "--compact",
        action="store_true",
        help="Print compact single-line JSON output.",
    )
    return parser


def _local_socket_available(base_url, api_key):
    address = urlsplit(normalize_base_url(base_url))
    return (
        address.scheme == "http" and address.hostname in {"localhost", "127.0.0.1", "::1"}
        and address.username is None and not api_key and find_spec("lmstudio") is not None
    )


def _desktop_routing(args, saved=None):
    saved = saved or {}
    graph=bool(getattr(args,"langgraph",False) or saved.get("langgraph"))
    if graph:
        from .graph_orchestrator import DEFAULT_PLANNER,DEFAULT_GROUNDING
        if args.single_model:raise ValueError("LangGraph requires separate planner and grounding models.")
        planner=args.planner_model or saved.get("planner") or DEFAULT_PLANNER
        executor=args.model or saved.get("executor") or DEFAULT_GROUNDING
        if planner==executor:raise ValueError("LangGraph planning and grounding models must be distinct.")
        return {"planner":planner,"executor":executor,"planner_input":args.planner_input or saved.get("planner_input") or ("text" if planner==DESKTOP_PLANNER_MODEL else "vision"),
                "max_tokens":args.max_tokens or saved.get("max_tokens") or DEFAULT_MAX_TOKENS,
                "planner_max_tokens":args.max_tokens or saved.get("planner_max_tokens") or 4096,
                "transport":args.transport or saved.get("transport") or "websocket",
                "langgraph":True,"hybrid":True,"strict_contract":True,"live_single_action":True}
    env_model = os.environ.get("LM_STUDIO_MODEL")
    env_planner = os.environ.get("LM_STUDIO_PLANNER_MODEL")
    env_transport = os.environ.get("LM_STUDIO_TRANSPORT")
    legacy_model = env_model or DEFAULT_MODEL

    if args.resume:
        executor = args.model or saved.get("executor") or legacy_model
        planner = args.planner_model or saved.get("planner")
        if not saved and not args.planner_model:
            planner = env_planner
    else:
        planner = args.planner_model or env_planner
        if not planner and not (args.single_model or args.model or env_model):
            planner = DESKTOP_PLANNER_MODEL
        executor = args.model or env_model or (DESKTOP_EXECUTOR_MODEL if planner and not args.single_model else legacy_model)
    if args.single_model:
        planner = None

    same_planner = args.resume and planner == saved.get("planner")
    planner_input = args.planner_input or (saved.get("planner_input") if same_planner else None)
    if not planner_input:
        planner_input = "text" if planner == DESKTOP_PLANNER_MODEL else "vision"

    tokens = args.max_tokens if args.max_tokens is not None else saved.get("max_tokens", DEFAULT_MAX_TOKENS)
    planner_tokens = args.max_tokens if args.max_tokens is not None else (
        saved.get("planner_max_tokens") if same_planner else None
    )
    if planner_tokens is None:
        planner_tokens = DESKTOP_PLANNER_MAX_TOKENS if planner == DESKTOP_PLANNER_MODEL else tokens

    transport = args.transport or saved.get("transport") or env_transport
    if not transport:
        auto_socket = (not args.resume or bool(args.planner_model)) and planner == DESKTOP_PLANNER_MODEL
        transport = "websocket" if auto_socket and _local_socket_available(args.base_url, args.api_key) else "http"

    return {
        "executor": executor, "planner": planner, "planner_input": planner_input,
        "max_tokens": tokens, "planner_max_tokens": planner_tokens, "transport": transport,
    }


def _run_authoring_workflow(parser, args, saved_task):
    if args.image or args.models or args.interactive or args.stop_after:
        parser.error("generated app authoring accepts a goal and --app-case, or --resume")
    if not args.resume and (not args.app_case or not args.instruction):
        parser.error("generated app authoring requires --app-case and a natural-language goal")
    if args.resume and args.app_case:
        parser.error("resume uses the saved browser oracle")
    route = _desktop_routing(args, saved_task.get("model_routing"))
    with ScreenAgent(
        base_url=args.base_url, model=route["executor"], planner_model=route["planner"],
        transport=args.transport or "websocket", api_key=args.api_key, timeout=args.timeout, persist_screenshots=args.debug_save_screenshots,
        temperature=args.temperature,
    ) as app_agent:
        route["transport"] = app_agent.transport
        state = run_authoring(
            case=args.app_case, goal=args.instruction, resume_id=args.resume, agent=app_agent, routing=route,
        )
    return _print_task_result(state, args.compact)


def _run_vscode_workflow(parser, args, saved_task):
    if args.instruction or args.image or args.models or args.interactive:
        parser.error("the controlled workflow uses a fixed program; omit instruction, --image, --models and --interactive")
    saved_routing = saved_task.get("model_routing", {})
    with ExitStack() as stack:
        workflow_agent = None
        route = None
        if (args.workflow_models or saved_routing) and saved_task.get("status") != "completed":
            route = _desktop_routing(args, saved_routing)
            route["planner_input"] = "text"
            workflow_agent = stack.enter_context(ScreenAgent(
                base_url=args.base_url, model=route["executor"], planner_model=route["planner"],
                transport=route["transport"], api_key=args.api_key, timeout=args.timeout, persist_screenshots=args.debug_save_screenshots,
            ))
        state = run_workflow(
            resume_id=args.resume, stop_after=args.stop_after, agent=workflow_agent, model_routing=route,
        )
    return _print_task_result(state, args.compact)


def main(argv: list[str] | None = None, *, captured_frame=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    args.captured_frame=captured_frame
    if captured_frame is not None and (args.execute or args.resume or args.image or args.interactive or args.native_ui_mate or args.workflow):
        parser.error("In-memory pre-capture is only for one read-only shared screenshot analysis")

    if (args.resume or args.task_status) and (args.instruction or args.interactive or args.models):
        parser.error("task resume and status use the saved goal; omit instruction, --interactive and --models")
    if args.task_status:
        try:
            print(json.dumps(task_status(args.task_status), ensure_ascii=False, indent=None if args.compact else 2))
        except (ValueError, OSError, sqlite3.Error) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        return 0
    args.execute = args.execute or bool(args.resume)
    if args.browser_visible and not (args.web_research and args.research_provider in {"chrome","chrome-retailers"}):
        parser.error("--browser-visible requires --web-research --research-provider chrome.")
    if args.approve and not args.agent:parser.error("--approve requires --agent.")
    if args.agent:
        if not args.instruction or any((args.chat,args.screen_question,args.web_research,args.local_tools,args.execute,args.resume,args.image,args.interactive,args.models,args.workflow,args.native_ui_mate,args.langgraph,args.hybrid,args.debug_save_screenshots,args.annotate,args.workspace_root,args.api_key)):
            parser.error("--agent accepts a single goal and optional --approve; do not combine explicit modes.")
        try:
            from .task_dispatcher import TaskRequest,TaskEvents,dispatch_task
            events=TaskEvents(lambda stage,message:print(message,file=sys.stderr,flush=True))
            r=dispatch_task(TaskRequest("auto",args.instruction,args.base_url,args.model or DEFAULT_MODEL,args.timeout,authorized=args.approve),events)
            print(json.dumps(r,ensure_ascii=False,indent=None if args.compact else 2));return 0 if r["status"]=="completed" else 2
        except (ValueError,RuntimeError,OSError) as exc:
            print(f"Error: {exc}",file=sys.stderr);return 1
    if args.chat or args.screen_question:
        if sum(bool(x) for x in (args.chat,args.screen_question,args.web_research,args.local_tools,args.execute,args.resume,args.image,args.interactive,args.models,args.workflow,args.native_ui_mate,args.langgraph,args.hybrid,args.debug_save_screenshots,args.annotate,args.workspace_root))!=1:
            parser.error("Shared read-only chat/screen mode cannot be combined with other execution or capture modes.")
        try:
            from .task_dispatcher import TaskRequest,dispatch_task
            r=dispatch_task(TaskRequest("chat" if args.chat else "screen",args.instruction,args.base_url,args.model or DEFAULT_MODEL,args.timeout,args.api_key))
            print(json.dumps(r,ensure_ascii=False,indent=None if args.compact else 2));return 0 if r["status"]=="completed" else 2
        except (ValueError,RuntimeError,OSError) as exc:
            print(f"Error: {exc}",file=sys.stderr);return 1
    if args.web_research:
        if not args.instruction or args.execute or args.local_tools or args.resume or args.image or args.interactive or args.models or args.workflow or args.native_ui_mate or args.langgraph or args.hybrid or args.debug_save_screenshots or args.annotate or args.api_key:
            parser.error("--web-research is a read-only explicit question, separate from execution and screenshot modes.")
        try:
            from .task_dispatcher import TaskRequest,dispatch_task
            result=dispatch_task(TaskRequest("research",args.instruction,args.base_url,args.planner_model or args.model or DEFAULT_MODEL,args.timeout,research_provider=args.research_provider,browser_visible=args.browser_visible))
            print(json.dumps(result,ensure_ascii=False,indent=None if args.compact else 2))
            return 0 if result["status"]=="completed" else 2
        except (ValueError,RuntimeError,OSError) as exc:
            print(f"Error: {exc}",file=sys.stderr);return 1
    if args.local_tools:
        if not args.execute or not args.instruction or not args.workspace_root or args.resume or args.interactive or args.image or args.models or args.workflow or args.native_ui_mate or args.langgraph or args.hybrid or args.native_patterns or args.debug_save_screenshots or args.annotate or args.api_key:
            parser.error("--local-tools needs --execute, an explicit goal, and --workspace-root; it is separate from visual/workflow modes and uses only local LM Studio.")
        try:
            from .task_dispatcher import TaskRequest,dispatch_task
            result=dispatch_task(TaskRequest("workspace",args.instruction,args.base_url,args.planner_model or args.model or DEFAULT_MODEL,args.timeout,workspace_root=args.workspace_root,authorized=True))
            print(json.dumps(result,ensure_ascii=False,indent=None if args.compact else 2))
            return 0 if result["status"]=="completed" else 2
        except (ValueError,RuntimeError,OSError) as exc:
            print(f"Error: {exc}",file=sys.stderr);return 1
    if args.workspace_root:parser.error("--workspace-root requires --local-tools.")
    if args.execute and args.image is not None:
        parser.error("--execute requires a live screen capture; it cannot be used with --image")
    if args.execute and args.monitor != 1:
        parser.error("--execute currently supports only the primary monitor (--monitor 1)")

    try:
        saved_task = task_status(args.resume) if args.resume else {}
        if saved_task.get("native_mode"):
            parser.error("Native tasks cannot be resumed; inspect the screen and start a new task.")
        if (args.hybrid or args.native_patterns or args.langgraph) and (args.native_ui_mate or args.workflow or saved_task.get("workflow")):
            parser.error("Hybrid mode is only available for ordinary persistent desktop tasks.")
        if args.native_fallback and not args.native_ui_mate:
            parser.error("--native-fallback requires --native-ui-mate")
        if args.native_ui_mate:
            if args.resume or args.interactive or args.workflow or not args.instruction:
                parser.error("Native mode requires a fresh explicit goal")
            return _native_command(args)
        workflow = args.workflow or saved_task.get("workflow")
        if workflow == AUTHOR_WORKFLOW:
            return _run_authoring_workflow(parser, args, saved_task)
        if args.app_case:
            parser.error("--app-case requires --workflow author-web-app")
        if workflow:
            return _run_vscode_workflow(parser, args, saved_task)
        if args.stop_after or args.workflow_models:
            parser.error("--stop-after and --workflow-models require the controlled workflow")
        graph=args.langgraph or saved_task.get("model_routing",{}).get("langgraph",False)
        if graph:
            if not args.execute or args.models or args.interactive or args.debug_save_screenshots or args.annotate:
                parser.error("LangGraph requires ordinary persistent --execute/--resume, without screenshot output.")
            address=urlsplit(normalize_base_url(args.base_url))
            if address.scheme!="http" or address.hostname not in {"localhost","127.0.0.1","::1"} or address.username:
                parser.error("LangGraph is limited to local LM Studio loopback.")
            if find_spec("langgraph") is None:
                parser.error("Install requirements-langgraph.txt to use --langgraph.")
        args.task_routing = (
            _desktop_routing(args, saved_task.get("model_routing"))
            if args.execute and not args.models else {}
        )
        hybrid = graph or args.hybrid or saved_task.get("model_routing", {}).get("hybrid", False)
        if args.hybrid and (not args.execute or args.models):
            parser.error("--hybrid requires live --execute mode")
        if hybrid:
            args.task_routing["hybrid"] = True
        if args.native_patterns and not hybrid:
            parser.error("--native-patterns requires --hybrid")
        if args.native_patterns or saved_task.get("model_routing", {}).get("native_patterns"):
            args.task_routing["native_patterns"] = True
        if args.execute and (hybrid or args.strict_contract or saved_task.get("model_routing",{}).get("strict_contract")):
            args.task_routing["strict_contract"]=True
            args.task_routing["live_single_action"]=True
        routing = args.task_routing
        with ScreenAgent(
            base_url=args.base_url,
            model=routing.get("executor") or args.model or DEFAULT_MODEL,
            planner_model=routing.get("planner"),
            contract_v2=args.strict_contract or routing.get("strict_contract",False),
            persist_screenshots=args.debug_save_screenshots,
            api_key=args.api_key,
            coord_mode=args.coord_mode,
            temperature=args.temperature,
            max_tokens=routing.get("max_tokens") or args.max_tokens or DEFAULT_MAX_TOKENS,
            timeout=args.timeout,
            transport=routing.get("transport") or args.transport or DEFAULT_TRANSPORT,
        ) as agent:
            if args.models:
                print(json.dumps({"base_url": agent.base_url, "models": agent.available_models()}, indent=2))
                return 0
            if (routing.get("planner") == DESKTOP_PLANNER_MODEL
                    and saved_task.get("status") != "completed"):
                required = {routing["planner"], routing["executor"]}
                missing = required.difference(agent.available_models())
                if missing:
                    raise LMStudioRequestError(
                        "Load the desktop task models in LM Studio: " + ", ".join(sorted(missing)) +
                        ". Use --planner-model and --executor-model to select other models."
                    )
            return _run_command(agent, args)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


def _run_command(agent, args):
    if args.resume or (args.execute and args.instruction and not args.interactive):
        try:
            return _run_live_task(agent, args, args.instruction)
        except KeyboardInterrupt:
            return 130
        except Exception as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

    if args.interactive or not args.instruction:
        print("Screen Agent interactive mode. Type an instruction, or 'quit' to exit.", file=sys.stderr)
        while True:
            try:
                instruction = input("\nInstruction> ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\nExiting.", file=sys.stderr)
                return 0
            if not instruction:
                continue
            if instruction.lower() in ("exit", "quit", "q"):
                return 0
            try:
                if args.execute:
                    _run_live_task(agent, args, instruction)
                    continue
                _run_once(
                    agent=agent,
                    instruction=instruction,
                    image_path=args.image,
                    monitor=args.monitor,
                    max_side=args.max_side,
                    annotate_path=args.annotate,
                    compact=args.compact,
                    captured_frame=getattr(args,"captured_frame",None),
                )
            except Exception as exc:
                print(f"Error: {exc}", file=sys.stderr)

    try:
        _run_once(
            agent=agent,
            instruction=args.instruction,
            image_path=args.image,
            monitor=args.monitor,
            max_side=args.max_side,
            annotate_path=args.annotate,
            compact=args.compact,
            captured_frame=getattr(args,"captured_frame",None),
        )
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0

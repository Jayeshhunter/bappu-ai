"""Opt-in local LangGraph control flow over Bappu's shared guarded stage engine.

Only metadata is graph state. Screenshots/proposals, COM objects, and the
SQLite journal stay in the single serialized runtime. Resume reconstructs
from existing receipts, not from a replayable graph dispatch checkpoint.
"""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from typing import TypedDict

DEFAULT_PLANNER="tencent_ui-mate-9b"
DEFAULT_GROUNDING="qwen/qwen3-vl-4b"
MAX_RECOVERIES=2

class GraphState(TypedDict, total=False):
    route: str
    stage: str
    task_id: str
    current_step_id: str | None
    pending_receipts: list[str]
    round: int
    phase: str | None
    status: str
    plan_id: str | None
    attempted_actions: int
    verified_steps: int
    pending_batch: bool
    unchanged_rounds: int
    recovery_count: int
    reason: str | None

def _metadata(engine, stage, route):
    s=engine.state
    return {"route":route,"stage":stage,"task_id":s["id"],"round":engine.turn+1,
            "current_step_id":next((x["id"] for x in s["steps"] if "evidence" not in x),None),
            "pending_receipts":[x["receipt"] for x in (s.get("pending") or {}).get("entries",[])],
            "phase":engine.phase,"status":s["status"],"plan_id":s.get("plan_id"),
            "attempted_actions":s["attempted_actions"],"verified_steps":sum("evidence" in x for x in s["steps"]),
            "pending_batch":bool(s.get("pending")),"unchanged_rounds":s.get("semantic_progress",{}).get("unchanged_rounds",0),
            "recovery_count":s.get("replan_requests",0),"reason":engine.reason}

def _recover(engine):
    """Only independent no-progress evidence can authorize bounded replanning.

    A pending or ambiguous effect must reconcile before any new plan. Safety
    denials, missing scope, budget exhaustion, and explicit stops stay final.
    """
    s=engine.state;reason=engine.reason or ""
    eligible=reason.startswith(("Repeated observation without semantic progress",
                                "Repeated action on unchanged evidence",
                                "Model blocked:"))
    no_progress=s.get("semantic_progress",{}).get("unchanged_rounds",0)>=2
    if (not eligible or not no_progress or s.get("pending") or not s.get("plan_id")
            or s.get("status")!="running" or s.get("replan_requests",0)>=MAX_RECOVERIES
            or engine.turn+1>=engine.max_rounds or s.get("attempted_actions",0)>=engine.max_actions):
        return "end"
    s["replan_requests"]=s.get("replan_requests",0)+1
    s["replan_request"]="Independent repeated observation established no progress. Inspect the current state and choose a distinct safe remaining route; never replay uncertain effects."
    s["check"]=None
    s.pop("semantic_progress",None)
    engine.reason=None
    engine.journal.save(s,"graph_recovery_requested",{"reason":reason,"count":s["replan_requests"]})
    return "observe"

def run_graph(engine):
    try:
        from langgraph.graph import StateGraph, START, END
        from langsmith import tracing_context
    except ImportError as exc:
        raise RuntimeError("LangGraph mode requires requirements-langgraph.txt; install it in the project environment.") from exc

    # LangGraph may schedule sync nodes on different workers. UIA requires a
    # consistent COM thread; SQLite writes and desktop side effects are serial.
    cancel=Event()
    original_execute=engine.execute_batch
    def execute(actions, checkpoint=None):
        if cancel.is_set():raise KeyboardInterrupt("Graph cancelled before dispatch.")
        def before_effect(index, receipt):
            if cancel.is_set() and receipt=="in_flight":raise KeyboardInterrupt("Graph cancelled before action.")
            if checkpoint is not None:checkpoint(index,receipt)
        return original_execute(actions,checkpoint=before_effect)
    engine.execute_batch=execute

    from .windows_controls import WindowsControls
    if isinstance(engine.provider,WindowsControls) and engine.provider.uia is not None:
        raise ValueError("Graph mode requires a fresh UI Automation provider owned by its serial runtime.")

    def initialize():
        try:
            import pythoncom
            pythoncom.CoInitialize()
        except ImportError:
            pass

    def finalize():
        if isinstance(engine.provider,WindowsControls):
            # Release thread-bound COM references in their owning thread.
            engine.provider.cache=None
            engine.provider.uia=None
        try:
            import pythoncom
            pythoncom.CoUninitialize()
        except ImportError:
            pass

    # Never expose task data to LangSmith or a remote model client.
    with tracing_context(enabled=False), ThreadPoolExecutor(max_workers=1,initializer=initialize) as runtime:
        def perform(stage):
            if cancel.is_set():raise KeyboardInterrupt("Graph cancelled.")
            with tracing_context(enabled=False):
                route=_recover(engine) if stage=="recover" else engine.step(stage)
                if route=="finish": route="recover"
                data=_metadata(engine,stage,route)
                engine.journal.save(engine.state,"graph_transition",data)
                return data
        def node(stage):
            def step_node(_state: GraphState):
                return runtime.submit(perform,stage).result()
            return step_node

        stages=("observe","plan","recovery_plan","ground","verify","validate","guarded_dispatch","transition","dispatch","recover")
        allowed={
            "observe":("observe","plan","recovery_plan","ground","verify","recover"),
            "plan":("validate",),"recovery_plan":("validate",),"ground":("validate",),"verify":("validate",),
            "validate":("observe","guarded_dispatch","transition","recover"),
            "guarded_dispatch":("observe","recover"),"transition":("observe","dispatch","recover"),
            "dispatch":("observe","recover"),"recover":("observe","end"),
        }
        workflow=StateGraph(GraphState)
        for stage in stages:workflow.add_node(stage,node(stage))
        for stage in stages:
            workflow.add_conditional_edges(stage,lambda state: state["route"],
                {route:(END if route=="end" else route) for route in allowed[stage]})
        workflow.add_edge(START,"observe")
        app=workflow.compile()
        try:
            app.invoke({"route":"observe"},{"recursion_limit":max(10,engine.max_rounds*8+8),"max_concurrency":1})
        except BaseException:
            cancel.set()
            raise
        finally:
            runtime.submit(finalize).result()
            engine.execute_batch=original_execute
    return engine.reason

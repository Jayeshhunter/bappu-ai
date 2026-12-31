"""Deterministic bounded arithmetic and independently observed real Calculator inputs."""
from __future__ import annotations
import re
import time
from fractions import Fraction
from decimal import Decimal,localcontext
from .task_dispatcher import TaskCancelled
from .desktop_service import foreground_title
from .imaging import capture_screen
from .windows_controls import WindowsControls
from .control_verifier import confirm_point
from .actions import guarded_click
from .notepad_verifier import _idle_ms

OPS={"*":"Multiply by","/":"Divide by","+":"Plus","-":"Minus"}
WORDS={"multiplied by":"*","times":"*","x":"*","×":"*","divided by":"/","÷":"/","plus":"+","minus":"-"}
DIGITS=dict(zip("0123456789",("Zero","One","Two","Three","Four","Five","Six","Seven","Eight","Nine")))
EXPRESSION=re.compile(r"(?<![\d.])(\d{1,6})\s*(multiplied by|divided by|times|plus|minus|[×÷*+/\-x])\s*(\d{1,6})(?!\d|\.\d)",re.I)

def expressions(text):
    result=[]
    for m in EXPRESSION.finditer(text):
        a,op,b=m.groups();op=WORDS.get(op.casefold(),op)
        if op in OPS:result.append(str(int(a))+op+str(int(b)))
    return list(dict.fromkeys(result))

def evaluate(expression):
    m=re.fullmatch(r"(\d{1,6})([+*/-])(\d{1,6})",expression)
    if not m:raise ValueError("Only a bounded, explicit arithmetic expression is supported.")
    a,op,b=m.groups();a=int(a);b=int(b)
    if op=="/" and b==0:raise ValueError("Division by zero is not a valid result.")
    n={"+":lambda:Fraction(a+b),"-":lambda:Fraction(a-b),"*":lambda:Fraction(a*b),"/":lambda:Fraction(a,b)}[op]()
    if abs(n)>10**12:raise ValueError("Arithmetic result exceeds supported display range.")
    d=n.denominator
    for factor in (2,5):
        while d%factor==0:d//=factor
    if d!=1:raise ValueError("Repeating decimal requires a precision policy not supplied.")
    with localcontext() as ctx:
        ctx.prec=24;value=Decimal(n.numerator)/Decimal(n.denominator)
    text=format(value,"f")
    return text.rstrip("0").rstrip(".") if "." in text else text

def display(provider,scope):
    """Read exact CalculatorResults element, not a model-generated screenshot interpretation."""
    provider._connect();hwnd,current=provider._window()
    if current!=scope or not hwnd:return None
    api=provider.api;root=provider.uia.ElementFromHandle(hwnd)
    condition=provider.uia.CreatePropertyCondition(api.UIA_AutomationIdPropertyId,"CalculatorResults")
    nodes=root.FindAll(api.TreeScope_Subtree,condition)
    if nodes.Length!=1:return None
    e=nodes.GetElement(0)
    if e.CurrentIsOffscreen:return None
    name=str(e.CurrentName)
    m=re.fullmatch(r"Display is\s+([−+\-\d,. ]+)",name,re.I)
    if not m:return None
    value=m[1].replace(",", "").replace(" ","").replace("−","-")
    try:return format(Decimal(value),"f")
    except Exception:return None

def calculate_on_desktop(expression,events,provider=None):
    expected=evaluate(expression);match=re.fullmatch(r"(\d+)([+*/-])(\d+)",expression)
    if not match or "calculator" not in foreground_title().casefold():raise ValueError("Approved Calculator is not foreground.")
    events.check();capture_screen(1);provider=provider or WindowsControls()
    snap=provider.snapshot();scope=snap.scope
    if snap.issue or not scope:raise ValueError("Calculator UIA scope unavailable.")
    receipts=[]
    startup_stamp=_idle_ms()[1]
    # A newly registered app can expose a foreground window before its
    # controls have settled. Wait only for a readable display, no input.
    until=time.monotonic()+3
    while time.monotonic()<until:
        events.check()
        if _idle_ms()[1]!=startup_stamp:raise TaskCancelled("User input changed during Calculator readiness check.")
        current=provider.snapshot()
        if current.scope!=scope:raise TaskCancelled("Calculator scope changed during readiness check.")
        if not current.issue and (current.named("Clear",{"Button"}) or current.named("Close history flyout",{"Button"})):
            snap=current
            if display(provider,scope) is not None or current.named("Close history flyout",{"Button"}):break
        time.sleep(.15)
    else:raise ValueError("Calculator controls did not settle.")
    def invoke(name):
        # Retry only pre-dispatch observation when an app animation changed
        # geometry. Never repeat an actual/ambiguous UIA Invoke.
        for attempt in range(3):
            events.check();stamp=_idle_ms()[1];before=provider.snapshot()
            if before.scope!=scope or before.issue:raise TaskCancelled("Calculator scope changed; no further action.")
            matches=before.named(name,{"Button"})
            if len(matches)!=1 or not matches[0].enabled or not matches[0].invoke:
                if attempt<2:time.sleep(.15);continue
                raise ValueError("Unique enabled Calculator control unavailable: "+name)
            c=matches[0];_,info=capture_screen(1);point=c.center()
            latest=provider.snapshot()
            if _idle_ms()[1]!=stamp or latest.scope!=scope:raise TaskCancelled("Calculator scope or user input changed before invocation.")
            if latest.named(name,{"Button"})!=[c]:
                if attempt<2:time.sleep(.15);continue
                raise ValueError("Calculator control did not stabilize before invocation: "+name)
            ok,reason=confirm_point(provider,latest,c,point)
            if not ok:raise ValueError(reason)
            events.check();provider.perform(guarded_click(c.name,point,info),c,scope,"invoke")
            receipts.append(name);events.check();return
        raise ValueError("Calculator preflight exhausted without dispatch.")
    # If History is already open and hides the number pad, close only the
    # observed flyout, never delete history or memory.
    if not snap.named("One",{"Button"}) and snap.named("Close history flyout",{"Button"}):invoke("Close history flyout")
    events.emit("composite_numeric","Entering the explicit arithmetic expression in Calculator.")
    invoke("Clear")
    a,op,b=match.groups()
    for digit in a:invoke(DIGITS[digit])
    invoke(OPS[op])
    for digit in b:invoke(DIGITS[digit])
    invoke("Equals")
    events.check();observed=None;until=time.monotonic()+2
    while time.monotonic()<until:
        events.check();observed=display(provider,scope)
        if observed is not None and Decimal(observed)==Decimal(expected):break
        time.sleep(.12)
    else:raise ValueError("Calculator display did not independently match the expected arithmetic result; no replay.")
    return {"expression":expression,"result":expected,"observed":observed,"verified":True,"source":"CalculatorResults UI Automation","scope":scope,"actions":receipts}

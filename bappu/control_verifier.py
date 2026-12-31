"""Independent goal predicates and point grounding for desktop tasks."""

from dataclasses import dataclass, field
import re
import unicodedata

from .desktop_protocol import CLICK_ACTIONS


PANEL_ROLES = {"Window", "Pane", "Group", "Document"}
CLICK_ROLES = {"Button", "CheckBox", "MenuItem", "Hyperlink", "RadioButton", "TabItem", "ListItem",
               "TreeItem", "Edit", "ComboBox", "SplitButton", "Slider", "DataItem", "Custom"}


def _name(value):
    return " ".join(unicodedata.normalize("NFKC", value).strip().casefold().split())


def parse_goal(goal):
    """Recognize a deliberately small exact-control grammar without model interpretation."""
    verbs = r"open|show|enable|disable|check|uncheck|leave"
    clauses = re.split(rf"\s*(?:[,;.]\s+|\s+and\s+)(?:then\s+)?(?=(?:{verbs})\s)", goal.strip(), flags=re.I)
    requirements = []
    for clause in clauses:
        match = re.fullmatch(rf"({verbs})\s+(.+?)\s*[.!]?", clause, flags=re.I)
        if not match:
            return []
        verb, label = match.groups()
        verb = verb.lower()
        if verb == "leave":
            protected = re.fullmatch(r"(.+?)\s+untouched", label, flags=re.I)
            if not protected:
                return []
            label = protected[1]
        label = label.strip().strip("\"'“”‘’").strip()
        # Treat qualifiers and additional imperatives as unsupported unless they were parsed above.
        if (not label or len(label) > 80 or re.search(
            r"[,;.!]|\b(?:and|or|then|without|after|before|except|unless|using|until|with|in|on|off|twice|once)\b",
            label, re.I,
        )):
            return []
        kind = ("protected" if verb == "leave" else "visible" if verb in {"open", "show"} else "toggle")
        expected = verb in {"enable", "check"} if kind == "toggle" else True
        requirements.append({"id": len(requirements) + 1, "kind": kind, "name": label, "expected": expected})
    names = [_name(item["name"]) for item in requirements]
    if len(names) != len(set(names)) or not 1 <= len(requirements) <= 8:
        return []
    return requirements


@dataclass(frozen=True)
class Control:
    id: str
    name: str
    role: str
    bounds: tuple[int, int, int, int]
    enabled: bool = True
    toggle: bool | None = None
    invoke: bool = False
    focused: bool = False
    value: str | None = field(default=None, repr=False)

    def contains(self, point):
        left, top, right, bottom = self.bounds
        return left <= point["x"] < right and top <= point["y"] < bottom

    def center(self):
        left, top, right, bottom = self.bounds
        return {"x": (left + right) // 2, "y": (top + bottom) // 2}


@dataclass(frozen=True)
class Snapshot:
    scope: str | None = None
    controls: tuple[Control, ...] = field(default_factory=tuple)
    issue: str | None = None

    def named(self, name, roles):
        return [item for item in self.controls if _name(item.name) == _name(name) and item.role in roles]


def observe(provider):
    if provider is None:
        return Snapshot(issue="UI Automation was not available for this observation.")
    try:
        return provider.snapshot()
    except (OSError, RuntimeError, ImportError) as exc:
        return Snapshot(issue=f"UI Automation unavailable: {str(exc)[:120]}")


def _visible_aliases(snapshot,name,kind):
    """Bounded semantic names commonly exposed by real accessibility APIs."""
    n=_name(name)
    suffixes=("", " panel", " pane", " flyout", " window", " section")
    if kind=="panel":names={n+x for x in suffixes};roles=PANEL_ROLES
    elif kind=="open":names={v+n+x for v in ("","open ","show ") for x in suffixes};roles=CLICK_ROLES
    else:names={v+n+x for v in ("close ","hide ","dismiss ") for x in suffixes};roles=CLICK_ROLES
    return [c for c in snapshot.controls if _name(c.name) in names and c.role in roles]

def assess(requirement, snapshot, guarded=True):
    """Evaluate one fixed predicate using control roles, pattern state or guarded input history."""
    name, kind = requirement["name"], requirement["kind"]
    result = {
        "requirement_id": requirement["id"], "name": name, "predicate": kind,
        "expected": requirement["expected"], "status": "unavailable", "scope": snapshot.scope,
    }
    if snapshot.issue or snapshot.scope is None:
        return result | {"detail": snapshot.issue or "No active control scope."}
    candidates = _visible_aliases(snapshot,name,"panel") if kind=="visible" else snapshot.named(name,CLICK_ROLES)
    if len(candidates) > 1:
        return result | {"status": "ambiguous", "detail": "Multiple visible controls match the exact name."}
    if not candidates:
        dismiss = _visible_aliases(snapshot,name,"dismiss") if kind=="visible" else []
        if len(dismiss)==1 and dismiss[0].invoke and dismiss[0].enabled:
            return result | {"status":"verified","observed":True,"control_id":dismiss[0].id,"detail":"Observed a unique visible dismissal control for this active panel."}
        if len(dismiss)>1:return result | {"status":"ambiguous","detail":"Multiple dismissal controls match the panel."}
        opener = _visible_aliases(snapshot,name,"open") if kind=="visible" else []
        if len(opener) > 1:
            return result | {"status": "ambiguous", "detail": "Multiple controls could open this target."}
        if len(opener) == 1 and opener[0].invoke:
            return result | {"status": "mismatch", "observed": False, "detail": "Invoker is visible; the target panel is absent."}
        return result | {"detail": "No independently readable control matches the exact name and required role."}
    control = candidates[0]
    result |= {"control_id": control.id, "role": control.role, "bounds": control.bounds}
    if kind == "protected":
        return result | {
            "status": "verified" if guarded else "unavailable", "observed": guarded,
            "detail": "Guarded input journal contains no dispatch to this control." if guarded
            else "Earlier actions lack independently guarded input history.",
        }
    if kind == "toggle" and control.toggle is None:
        return result | {"detail": "The control does not expose a determinate Toggle state."}
    observed = True if kind == "visible" else control.toggle
    return result | {
        "status": "verified" if observed == requirement["expected"] else "mismatch",
        "observed": observed,
        "detail": "Observed a visible container." if kind == "visible" else f"Toggle is {'on' if observed else 'off'}.",
    }


def clickable_for(requirement, snapshot):
    matches = _visible_aliases(snapshot,requirement["name"],"open") if requirement["kind"]=="visible" else snapshot.named(requirement["name"],CLICK_ROLES)
    if len(matches) != 1:
        return None
    control = matches[0]
    # Ordinary clicks are only a recovery for a unique invoker or a readable binary toggle.
    can_click = control.invoke if requirement["kind"] == "visible" else control.toggle is not None
    return control if control.enabled and can_click else None


def confirm_point(provider, snapshot, control, point):
    if not control.contains(point):
        return False, "Point is outside the intended control bounds."
    try:
        hit = provider.hit(point, snapshot.scope)
    except (OSError, RuntimeError, ImportError):
        return False, "UI Automation could not resolve the point."
    if hit != control.id:
        return False, "The point resolves to a different, covered or unavailable control."
    return True, None


def validate_click(provider, snapshot, action):
    """Check label, bounds and actual hit on unstructured tasks. Never infer intent from a point."""
    if snapshot.issue or snapshot.scope is None:
        return snapshot.issue or "UI Automation did not identify an active window."
    if not action.target or not action.screen_coordinates:
        return "A click needs an exact UI Automation control name and an integer point."
    controls = snapshot.named(action.target, CLICK_ROLES)
    if len(controls) != 1 or not controls[0].enabled:
        return "The click target is missing, disabled or ambiguous in the active window."
    return confirm_point(provider, snapshot, controls[0], action.screen_coordinates)[1]

"""Observation-local UIA targets and conservative click freshness checks."""
from collections import Counter
from dataclasses import replace
from io import BytesIO
import re
from uuid import uuid4

from PIL import Image
from .control_verifier import CLICK_ROLES, _name, confirm_point

MAX_TARGETS = 24


def _tokens(text):
    return set(re.findall(r"\w+", text.casefold()))


def _visible(control, info):
    l, t, r, b = control.bounds
    return (info.offset_x <= l < r <= info.offset_x + info.width
            and info.offset_y <= t < b <= info.offset_y + info.height)


def verified_point(provider, snapshot, control):
    """Find an actually hit-tested point inside a unique known UIA control.

    List rows may expose child cells at their geometric center. Never dispatch a
    sampled point unless live hit-testing returns the exact intended identity.
    """
    l,t,r,b=control.bounds
    for xf,yf in [(0.5,0.5),(0.03,0.5),(0.08,0.5),(0.15,0.5),(0.9,0.5),(0.5,0.2),(0.5,0.8),(0.03,0.2),(0.03,0.8)]:
        p={'x':min(r-1,l+int((r-l)*xf)),'y':min(b-1,t+int((b-t)*yf))}
        if confirm_point(provider,snapshot,control,p)[0]:return p
    return None

class TargetRegistry:
    def __init__(self, snapshot, info, objective):
        self.targets = {}
        self.info = info
        if snapshot.issue or not snapshot.scope:
            return
        controls = [c for c in snapshot.controls if c.role in CLICK_ROLES]
        names = Counter(_name(c.name) for c in controls)
        ids = Counter(c.id for c in snapshot.controls)
        candidates = [c for c in controls if c.enabled and c.id and c.name.strip()
                      and names[_name(c.name)] == ids[c.id] == 1 and _visible(c, info)]
        words = _tokens(objective)
        candidates.sort(key=lambda c: (-len(words & _tokens(c.name)), -int(c.focused),
                                       c.bounds[1], c.bounds[0], c.id))
        nonce = uuid4().hex[:12]
        self.targets = {f"{nonce}:{i}": c for i, c in enumerate(candidates[:MAX_TARGETS], 1)}

    def context(self):
        return [{"id": key, "name": c.name[:100], "role": c.role,
                 "focused": c.focused, "invoke": c.invoke, "toggle": c.toggle}
                for key, c in self.targets.items()]

    def resolve(self, action, provider=None, snapshot=None):
        if not action.element_id:
            return action
        control = self.targets.get(action.element_id)
        if not control or action.action != "click" or not action.found:
            raise ValueError("Unknown or expired UI target ID; observe again.")
        point=verified_point(provider,snapshot,control) if provider is not None and snapshot is not None else control.center()
        if point is None:raise ValueError("No independently verified hit point for selected target; observe again.")
        return replace(action, target=control.name, screen_coordinates=point,
                       coordinates={"x": point["x"] - self.info.offset_x,
                                    "y": point["y"] - self.info.offset_y})


def stable_click(provider, before, after, action, old_frame, new_frame):
    """Allow unrelated pixel changes only with a stable, live, unique target and identical ROI."""
    if (before is None or after is None or before.issue or after.issue
            or not before.scope or before.scope != after.scope
            or action.action != "click" or not action.target or not action.screen_coordinates):
        return False
    old, new = before.named(action.target, CLICK_ROLES), after.named(action.target, CLICK_ROLES)
    if len(old) != 1 or old != new or not old[0].enabled:
        return False
    c = old[0]
    _, info = old_frame
    if info != new_frame[1] or not _visible(c, info):
        return False
    if not confirm_point(provider, after, c, action.screen_coordinates)[0]:
        return False
    l, t, r, b = c.bounds
    roi = (l-info.offset_x, t-info.offset_y, r-info.offset_x, b-info.offset_y)
    try:
        with Image.open(BytesIO(old_frame[0])) as a, Image.open(BytesIO(new_frame[0])) as z:
            return a.size == z.size == (info.width, info.height) and a.crop(roi).convert("RGB").tobytes() == z.crop(roi).convert("RGB").tobytes()
    except (OSError, ValueError):
        return False

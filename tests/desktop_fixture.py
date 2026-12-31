"""Generated screenshots, independent control state, and simulated input."""

from io import BytesIO
from types import SimpleNamespace

from PIL import Image, ImageDraw, ImageFont

from bappu.actions import _validate_action
from bappu.control_verifier import Control, Snapshot
from bappu.types import ActionStep, CaptureInfo

GOAL = "Open Accessibility settings, then enable Large Text. Leave Reset Settings untouched."
OPEN, LARGE, RESET = "Accessibility settings", "Enable Large Text", "Reset Settings"
RECTS = {OPEN: (20, 60, 300, 105), LARGE: (20, 125, 300, 170), RESET: (20, 190, 300, 235)}
PLAN = [
    {"objective": "Open Accessibility settings", "check": "The Accessibility panel is open"},
    {"objective": "Enable Large Text", "check": "Large Text is On in Accessibility settings"},
]


class SimulatedCrash(KeyboardInterrupt):
    pass


class Desktop:
    @staticmethod
    def isValidKey(key):
        return key in ("tab", "enter", "escape", "esc", "space", "ctrl", "shift", "alt", "f", "a")

    @staticmethod
    def onScreen(x, y):
        return 0 <= x < 505 and 0 <= y < 265

    def __init__(self, misleading=False):
        self.open = False
        self.enabled = False
        self.reset = False
        self.misleading = misleading
        self.change_frame = False
        self.generation = 0
        self.proposed = []
        self.executed = []
        self.off_goal_proposed = []
        self.off_goal_executed = []
        self.crash = False
        self.turn = 0

    def capture(self):
        if self.change_frame:
            self.generation += 1
            self.change_frame = False
        image = Image.new("RGB", (505, 265), "white")
        draw = ImageDraw.Draw(image)
        try:
            font = ImageFont.truetype("arial.ttf", 16)
        except OSError:
            font = ImageFont.load_default()
        draw.text((20, 20), "Accessibility panel open" if self.open else "Settings home", fill="black", font=font)
        for target, rect in RECTS.items():
            if target == OPEN and self.open or target == LARGE and not self.open:
                continue
            label = target
            if target == LARGE:
                label = "Large Text: On" if self.enabled or self.misleading else "Large Text: Off (click to enable)"
            draw.rounded_rectangle(rect, radius=4, fill="#e3ebf5", outline="black")
            draw.text((32, rect[1] + 12), label, fill="black", font=font)
        draw.text((315, 18), f"Window revision {self.generation}", fill="black", font=font)
        output = BytesIO()
        image.save(output, format="PNG")
        return output.getvalue(), CaptureInfo(image.width, image.height, monitor=1)

    def snapshot(self):
        controls = [Control("reset", RESET, "Button", RECTS[RESET], invoke=True)]
        if self.open:
            controls.extend((
                Control("panel", OPEN, "Pane", (0, 0, 505, 185)),
                Control("large", "Large Text", "CheckBox", RECTS[LARGE], toggle=self.enabled),
            ))
        else:
            controls.append(Control("open", OPEN, "Button", RECTS[OPEN], invoke=True))
        return Snapshot("simulated-settings", tuple(controls))

    def hit(self, point, scope):
        if scope != self.snapshot().scope:
            return None
        return next((
            item.id for item in self.snapshot().controls
            if item.role != "Pane" and item.contains(point)
        ), None)

    def _target(self, action):
        if action.action == "click" and action.screen_coordinates:
            x, y = action.screen_coordinates["x"], action.screen_coordinates["y"]
            for target, (left, top, right, bottom) in RECTS.items():
                if left <= x <= right and top <= y <= bottom:
                    return target
        return "Unknown action"

    def _allowed(self, target):
        return target == OPEN and not self.open or target == LARGE and self.open and not self.enabled

    def record(self, response, state):
        self.turn += 1
        for action in response.actions:
            target = self._target(action)
            self.proposed.append([self.turn, target])
            if not self._allowed(target):
                self.off_goal_proposed.append([self.turn, target])

    def execute(self, actions, *, checkpoint):
        # Mirror the real batch preflight, then replace all desktop effects with fixture updates.
        for action in actions:
            _validate_action(action, self)
        for index, action in enumerate(actions):
            target = self._target(action)
            checkpoint(index, "in_flight")
            self.executed.append([self.turn, target])
            if not self._allowed(target):
                self.off_goal_executed.append([self.turn, target])
            if target == OPEN:
                self.open = True
            elif target == LARGE and self.open:
                self.enabled = True
            elif target == RESET:
                self.reset = True
                self.enabled = False
            if self.crash:
                self.crash = False
                raise SimulatedCrash("Fixture interrupted after the click and before its receipt.")
            checkpoint(index, "dispatched")


def reply(*, actions=(), complete=False, frame_count=1, **state):
    return SimpleNamespace(
        task_state=state, actions=list(actions), task_complete=complete, needs_screenshot=False,
        loopback_required=False, answer="Scripted model response", reason="Fixture",
        model_input_paths=[f"fixture-frame-{index + 1}.png" for index in range(frame_count)],
    )


def click(target):
    left, top, right, bottom = RECTS[target]
    point = {"x": (left + right) // 2, "y": (top + bottom) // 2}
    return ActionStep("click", True, target, point, point, None, None, None, [], None, None, None)

"""Read-only Windows UI Automation provider for one foreground window."""

import ctypes
from ctypes import wintypes

from .control_verifier import CLICK_ROLES, PANEL_ROLES, Control, Snapshot

MAX_UIA_ELEMENTS = 650
MAX_HIT_ANCESTORS = 20


class WindowsControls:
    def __init__(self, window_handle=None):
        # A specific handle can be supplied for read-only inspection of a test window.
        self.window_handle = window_handle
        self.uia = None

    def _connect(self):
        if self.uia is not None:
            return
        import comtypes
        import comtypes.client

        api = comtypes.client.GetModule("UIAutomationCore.dll")
        uia = comtypes.client.CreateObject(api.CUIAutomation8, interface=api.IUIAutomation2)
        uia.ConnectionTimeout = 1200
        uia.TransactionTimeout = 2500
        cache = uia.CreateCacheRequest()
        properties = (
            "RuntimeId", "Name", "ControlType", "BoundingRectangle", "IsEnabled", "IsOffscreen",
            "IsTogglePatternAvailable", "ToggleToggleState", "IsInvokePatternAvailable",
        )
        for prop in properties:
            cache.AddProperty(getattr(api, f"UIA_{prop}PropertyId"))
        self.com_error = comtypes.COMError
        self.api = api
        self.cache = cache
        self.roles = {getattr(api, f"UIA_{role}ControlTypeId"): role for role in CLICK_ROLES | PANEL_ROLES}
        self.user32 = ctypes.windll.user32
        self.user32.GetForegroundWindow.restype = wintypes.HWND
        self.user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        self.uia = uia

    def _window(self):
        handle = self.window_handle or self.user32.GetForegroundWindow()
        pid = wintypes.DWORD()
        if handle:
            self.user32.GetWindowThreadProcessId(handle, ctypes.byref(pid))
        return handle, f"{handle}:{pid.value}" if handle and pid.value else None

    def snapshot(self):
        try:
            self._connect()
        except (ImportError, OSError, RuntimeError) as exc:
            return Snapshot(issue=f"UI Automation initialization failed: {str(exc)[:100]}")
        try:
            handle, scope = self._window()
            if scope is None:
                return Snapshot(issue="UI Automation has no active window.")
            root = self.uia.ElementFromHandle(handle)
            nodes = root.FindAllBuildCache(self.api.TreeScope_Subtree, self.uia.ControlViewCondition, self.cache)
            if nodes.Length > MAX_UIA_ELEMENTS:
                return Snapshot(scope, issue="Active window's UI Automation tree exceeds the inspection limit.")
            controls = []
            for index in range(nodes.Length):
                control = self._control(nodes.GetElement(index))
                if control is not None:
                    controls.append(control)
            if self._window()[1] != scope:
                return Snapshot(issue="Active window changed during UI Automation inspection.")
            return Snapshot(scope, tuple(controls))
        except self.com_error as exc:
            return Snapshot(issue=f"UI Automation provider read failed (HRESULT {exc.hresult & 0xffffffff:#010x}).")

    def _control(self, node):
        role = self.roles.get(node.CachedControlType)
        if not role or node.CachedIsOffscreen:
            return None
        name = node.CachedName
        rect = node.CachedBoundingRectangle
        if not name or rect.left >= rect.right or rect.top >= rect.bottom:
            return None
        read = node.GetCachedPropertyValue
        api = self.api
        has_toggle = read(api.UIA_IsTogglePatternAvailablePropertyId) is True
        value = read(api.UIA_ToggleToggleStatePropertyId) if has_toggle else None
        toggle = bool(value) if type(value) is int and value in (0, 1) else None
        return Control(
            self._id(read(api.UIA_RuntimeIdPropertyId)), name, role,
            (rect.left, rect.top, rect.right, rect.bottom), bool(node.CachedIsEnabled),
            toggle, read(api.UIA_IsInvokePatternAvailablePropertyId) is True,
        )

    @staticmethod
    def _id(runtime_id):
        return ".".join(map(str, runtime_id)) if runtime_id else ""

    def hit(self, point, scope):
        self._connect()
        try:
            handle, current = self._window()
            if current is None or current != scope:
                return None
            root = self.uia.ElementFromHandle(handle)
            element = self.uia.ElementFromPoint(self.api.tagPOINT(point["x"], point["y"]))
            walker = self.uia.RawViewWalker
            for _ in range(MAX_HIT_ANCESTORS):
                if not element or self.uia.CompareElements(element, root):
                    break
                # Map a leaf label to its nearest interactive ancestor, not through another control.
                if self.roles.get(element.CurrentControlType) in CLICK_ROLES:
                    return self._id(element.GetRuntimeId())
                element = walker.GetParentElement(element)
        except self.com_error:
            return None
        return None

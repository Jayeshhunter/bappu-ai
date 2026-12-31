"""Windows UI Automation provider: read-only by default, optional guarded patterns."""

import ctypes
import ntpath
from ctypes import wintypes

from .control_verifier import CLICK_ROLES, PANEL_ROLES, Control, Snapshot

MAX_UIA_ELEMENTS = 650
MAX_UIA_SCAN = 4000
MAX_HIT_ANCESTORS = 20


class WindowsControls:
    def __init__(self, window_handle=None):
        # A specific handle can be supplied for read-only inspection of a test window.
        self.window_handle = window_handle
        self.uia = None
        self.value_target = None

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
            "HasKeyboardFocus", "IsPassword", "IsValuePatternAvailable",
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

    def foreground_hints(self):
        """Known keyboard affordances only for the independently observed active app."""
        h,scope=self._window()
        if not h or not scope:return None
        try:
            pid=int(scope.rsplit(':',1)[1]);k=ctypes.windll.kernel32
            k.OpenProcess.restype=wintypes.HANDLE;k.OpenProcess.argtypes=(wintypes.DWORD,wintypes.BOOL,wintypes.DWORD)
            handle=k.OpenProcess(0x1000,False,pid)
            if not handle:return None
            try:
                buf=ctypes.create_unicode_buffer(1024);size=wintypes.DWORD(len(buf))
                k.QueryFullProcessImageNameW.argtypes=(wintypes.HANDLE,wintypes.DWORD,wintypes.LPWSTR,ctypes.POINTER(wintypes.DWORD))
                if not k.QueryFullProcessImageNameW(handle,0,buf,ctypes.byref(size)):return None
                app=ntpath.basename(buf.value).casefold()
            finally:k.CloseHandle.argtypes=(wintypes.HANDLE,);k.CloseHandle(handle)
            if app=='explorer.exe':return 'Windows File Explorer: Ctrl+Shift+N creates a new folder in the current directory. Enter confirms its name. Use a fresh observation after each effect; F2 renames only the selected item. Prefer the shortcut when New-menu targeting is rejected.'
            if app=='notepad.exe':return 'Windows Notepad: type one line then press Enter for a line break. Ctrl+S saves and may open a Save As dialog. Verify real file evidence after saving.'
        except (OSError,ValueError):return None
        return None

    def foreground_directory(self):
        """Read only the current Explorer HWND location; selected item is not navigation."""
        self._connect();h,scope=self._window()
        if not h or not scope:return None
        try:
            import win32com.client
            from urllib.parse import urlparse,unquote
            from pathlib import Path
            for window in win32com.client.Dispatch('Shell.Application').Windows():
                try:
                    if int(window.HWND)!=int(h):continue
                    u=urlparse(window.LocationURL)
                    if u.scheme!='file':return None
                    path=Path(unquote(u.path).lstrip('/')).resolve()
                    return str(path) if self._window()[1]==scope else None
                except Exception:continue
        except (ImportError,OSError):return None
        return None

    def workspace_editor_text(self, filename, scope):
        """Bounded text only from the exact named, active Notepad document."""
        self._connect();h,current=self._window()
        if not h or current!=scope:return None
        try:
            title=ctypes.create_unicode_buffer(512);kind=ctypes.create_unicode_buffer(128)
            self.user32.GetWindowTextW(h,title,512);self.user32.GetClassNameW(h,kind,128)
            allowed={filename.casefold(),ntpath.splitext(filename)[0].casefold()}
            actual=title.value.strip().lstrip('*').strip().casefold()
            if kind.value not in ('Notepad','NotepadApp') or not any(actual in (x,x+' - notepad') for x in allowed):return None
            e=self.uia.GetFocusedElement()
            if self.roles.get(e.CurrentControlType) not in ('Document','Edit') or not e.CurrentHasKeyboardFocus or not e.CurrentIsEnabled or e.CurrentIsPassword:return None
            pattern=e.GetCurrentPattern(self.api.UIA_TextPatternId).QueryInterface(self.api.IUIAutomationTextPattern)
            value=pattern.DocumentRange.GetText(65537)
            if self._window()[1]!=scope or not isinstance(value,str) or len(value)>65536:return None
            selection=pattern.GetSelection()
            if selection.Length!=1:return None
            selected=selection.GetElement(0);offsets=[]
            for endpoint in (self.api.TextPatternRangeEndpoint_Start,self.api.TextPatternRangeEndpoint_End):
                prefix=pattern.DocumentRange.Clone()
                prefix.MoveEndpointByRange(self.api.TextPatternRangeEndpoint_End,selected,endpoint)
                part=prefix.GetText(65537)
                if not isinstance(part,str) or len(part)>65536:return None
                offsets.append(len(part))
            if self._window()[1]!=scope:return None
            return {'control_id':self._id(e.GetRuntimeId()),'text':value,'selection':offsets}
        except (self.com_error,AttributeError,ValueError,OSError):return None

    def owned_popup_handles(self, root, scope):
        """Only visible, same-process, directly owned native menu surfaces; no unrelated windows."""
        if not root or not scope:return []
        u=self.user32;u.GetWindow.restype=wintypes.HWND;u.GetWindow.argtypes=(wintypes.HWND,wintypes.UINT);u.GetTopWindow.restype=wintypes.HWND;u.GetTopWindow.argtypes=(wintypes.HWND,);u.GetClassNameW.argtypes=(wintypes.HWND,wintypes.LPWSTR,ctypes.c_int)
        out=[];pid=int(scope.rsplit(':',1)[1]);h=u.GetTopWindow(None)
        for _ in range(1000):
            if not h:break
            if h!=root and u.IsWindowVisible(h) and u.GetWindow(h,4)==root:
                n=wintypes.DWORD();u.GetWindowThreadProcessId(h,ctypes.byref(n));name=ctypes.create_unicode_buffer(128);u.GetClassNameW(h,name,128)
                if n.value==pid and name.value in ('#32768','Microsoft.UI.Content.PopupWindowSiteBridge'):
                    out.append(h)
            h=u.GetWindow(h,2)
        return out

    def snapshot(self):
        try:
            self._connect()
        except (ImportError, OSError, RuntimeError) as exc:
            return Snapshot(issue=f"UI Automation initialization failed: {str(exc)[:100]}")
        try:
            handle, scope = self._window()
            if scope is None:
                return Snapshot(issue="UI Automation has no active window.")
            popups=self.owned_popup_handles(handle,scope)
            controls=[];seen={};total=0
            for hwnd in [handle,*popups]:
                root=self.uia.ElementFromHandle(hwnd)
                nodes=root.FindAllBuildCache(self.api.TreeScope_Subtree,self.uia.ControlViewCondition,self.cache)
                total+=nodes.Length
                if total>MAX_UIA_SCAN:return Snapshot(scope,issue="Active UI Automation trees exceed inspection limit.")
                for index in range(nodes.Length):
                    control=self._control(nodes.GetElement(index))
                    if control is None:continue
                    if control.id in seen:
                        if seen[control.id]!=control:return Snapshot(scope,issue="Conflicting duplicate UI Automation target identity.")
                        continue
                    seen[control.id]=control;controls.append(control)
                    if len(controls)>MAX_UIA_ELEMENTS:return Snapshot(scope,issue="Too many visible interactive controls for complete inspection.")
            if popups!=self.owned_popup_handles(handle,scope):return Snapshot(scope,issue="Owned menu state changed during inspection.")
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
        field_value = None
        if (self.value_target and role in {"Edit", "ComboBox"}
                and name.strip().casefold() == self.value_target.strip().casefold()
                and read(api.UIA_IsPasswordPropertyId) is False
                and read(api.UIA_IsValuePatternAvailablePropertyId) is True):
            raw = node.GetCurrentPropertyValue(api.UIA_ValueValuePropertyId)
            if isinstance(raw, str):
                field_value = raw
        return Control(
            self._id(read(api.UIA_RuntimeIdPropertyId)), name, role,
            (rect.left, rect.top, rect.right, rect.bottom), bool(node.CachedIsEnabled),
            toggle, read(api.UIA_IsInvokePatternAvailablePropertyId) is True,
            read(api.UIA_HasKeyboardFocusPropertyId) is True, field_value,
        )

    @staticmethod
    def _id(runtime_id):
        return ".".join(map(str, runtime_id)) if runtime_id else ""

    def _hit_element(self, point, scope):
        self._connect()
        try:
            handle, current = self._window()
            if current is None or current != scope:
                return None
            roots = [self.uia.ElementFromHandle(h) for h in [handle,*self.owned_popup_handles(handle,scope)]]
            element = self.uia.ElementFromPoint(self.api.tagPOINT(point["x"], point["y"]))
            walker = self.uia.RawViewWalker
            candidate = None
            for _ in range(MAX_HIT_ANCESTORS):
                if not element:
                    break
                if any(self.uia.CompareElements(element, root) for root in roots):
                    return candidate
                # Map a leaf label to its nearest interactive ancestor, not through another control.
                if candidate is None and self.roles.get(element.CurrentControlType) in CLICK_ROLES:
                    candidate = element
                element = walker.GetParentElement(element)
        except self.com_error:
            return None
        return None

    def hit(self, point, scope):
        element = self._hit_element(point, scope)
        return self._id(element.GetRuntimeId()) if element else None

    def perform(self, action, control, scope, operation):
        """Invoke only a previously verified guarded target; never retry after a COM call."""
        if self.window_handle is not None:
            raise ValueError("Explicit window handles are read-only.")
        element = self._hit_element(action.screen_coordinates, scope)
        if (not element or self._id(element.GetRuntimeId()) != control.id
                or not element.CurrentIsEnabled or self._window()[1] != scope):
            raise ValueError("Native pattern target lost its foreground identity.")
        api = self.api
        if operation == "toggle" and control.toggle is not None:
            pattern = element.GetCurrentPattern(api.UIA_TogglePatternId).QueryInterface(api.IUIAutomationTogglePattern)
            if pattern.CurrentToggleState != int(control.toggle):
                raise ValueError("Native toggle state changed before execution.")
            pattern.Toggle()
        elif operation == "invoke" and control.invoke:
            pattern = element.GetCurrentPattern(api.UIA_InvokePatternId).QueryInterface(api.IUIAutomationInvokePattern)
            pattern.Invoke()
        else:
            raise ValueError("No allowed native pattern for the guarded target.")

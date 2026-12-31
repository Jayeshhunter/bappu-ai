"""Verify actual Windows Notepad file opening without mouse/keyboard/screenshots."""
from __future__ import annotations
import ctypes as C
import ctypes.wintypes as W
import os
from pathlib import Path
import subprocess
import time
from .windows_controls import WindowsControls

def _normalize(text):
    return text.replace("\r\n","\n").replace("\r","\n").rstrip("\n")

def _idle_ms():
    class Last(C.Structure):
        _fields_=[("cbSize",W.UINT),("dwTime",W.DWORD)]
    u=C.windll.user32
    q=Last(C.sizeof(Last),0)
    if not u.GetLastInputInfo(C.byref(q)):raise RuntimeError("Cannot establish desktop input activity.")
    C.windll.kernel32.GetTickCount.restype=W.DWORD
    return ((C.windll.kernel32.GetTickCount()-q.dwTime)&0xffffffff),q.dwTime

def _notepad_windows():
    u=C.windll.user32;fn=C.WINFUNCTYPE(W.BOOL,W.HWND,W.LPARAM);handles=[]
    u.GetClassNameW.argtypes=(W.HWND,W.LPWSTR,C.c_int)
    @fn
    def callback(h,_):
        if u.IsWindowVisible(h):
            buf=C.create_unicode_buffer(128);u.GetClassNameW(h,buf,128)
            if buf.value in ("Notepad","NotepadApp"):handles.append(int(h))
        return True
    u.EnumWindows(callback,0)
    return handles

def _matches(label,filename):
    label=label.casefold().strip().lstrip("*").strip()
    names=(filename.casefold(),Path(filename).stem.casefold())
    return any(label==x or label.startswith(x+". ") or label==x+" - notepad" for x in names)

def _matching_tabs(provider,filename):
    """Inspect only matching tab metadata across Notepad windows, not contents."""
    provider._connect();api=provider.api;uia=provider.uia
    condition=uia.CreatePropertyCondition(api.UIA_ControlTypePropertyId,api.UIA_TabItemControlTypeId)
    out=[]
    for hwnd in _notepad_windows():
        root=uia.ElementFromHandle(hwnd)
        tabs=root.FindAll(api.TreeScope_Subtree,condition)
        if tabs.Length>250:raise RuntimeError("Cannot safely identify matching tab in an oversized tab tree.")
        for i in range(tabs.Length):
            tab=tabs.GetElement(i)
            if not _matches(tab.CurrentName,filename):continue
            ident=provider._id(tab.GetRuntimeId())
            if not ident:raise RuntimeError("Matching Notepad tab lacks stable identity.")
            selected=tab.GetCurrentPattern(api.UIA_SelectionItemPatternId).QueryInterface(api.IUIAutomationSelectionItemPattern).CurrentIsSelected
            out.append((hwnd,ident,bool(selected)))
    return out

def _document_text(provider,hwnd,filename,identity):
    # Read only the newly selected matching tab's one visible Document.
    selected=[(w,i) for w,i,s in _matching_tabs(provider,filename) if s and w==hwnd]
    if selected!=[(hwnd,identity)]:return None
    api=provider.api;root=provider.uia.ElementFromHandle(hwnd)
    condition=provider.uia.CreatePropertyCondition(api.UIA_ControlTypePropertyId,api.UIA_DocumentControlTypeId)
    nodes=root.FindAll(api.TreeScope_Subtree,condition)
    if nodes.Length>5:return None
    docs=[]
    for i in range(nodes.Length):
        node=nodes.GetElement(i)
        if not node.CurrentIsOffscreen and not node.CurrentIsPassword:docs.append(node)
    if len(docs)!=1:return None
    doc=docs[0]
    text=doc.GetCurrentPattern(api.UIA_TextPatternId).QueryInterface(api.IUIAutomationTextPattern).DocumentRange.GetText(8193)
    # A tab switch during the read invalidates the evidence.
    selected_after=[(w,i) for w,i,s in _matching_tabs(provider,filename) if s and w==hwnd]
    if selected_after!=selected:return None
    return text if isinstance(text,str) and len(text)<=8192 else None

def open_and_verify_notepad(path,expected,*,wait_seconds=30,idle_wait_seconds=30,events=None):
    """Explicit exact-file launch, then a new matching tab and equal editor text.

    No shell invocation or synthetic keys. If user input occurs during launch
    verification, stop observing. Existing same-name tabs are never read.
    """
    if os.name!="nt":return {"verified":False,"reason":"Windows Notepad is required."}
    path=Path(path)
    if not path.is_absolute() or path.suffix.casefold()!=".txt" or not path.is_file():
        return {"verified":False,"reason":"Expected an approved existing absolute .txt file."}
    # The workspace capability has already checked directory and file identity.
    if path.is_symlink() or getattr(path.lstat(),"st_file_attributes",0)&0x400:
        return {"verified":False,"reason":"Refusing symbolic link or reparse file."}
    try:
        provider=WindowsControls()
        until=time.monotonic()+idle_wait_seconds
        while time.monotonic()<until:
            if events:events.check()
            idle,stamp=_idle_ms()
            if idle>=2500:break
            time.sleep(.25)
        else:return {"verified":False,"reason":"User is actively using the desktop; saved file left unchanged."}
        executable=Path(os.environ.get("WINDIR",r"C:\Windows"))/"System32"/"notepad.exe"
        if not executable.is_file():return {"verified":False,"reason":"Windows Notepad executable unavailable."}
        # Register identities just before launch; abort if user input occurred
        # during read-only inventory. Existing same-name tabs are never read.
        before={(w,i) for w,i,_ in _matching_tabs(provider,path.name)}
        _,latest=_idle_ms()
        if latest!=stamp:return {"verified":False,"reason":"User input interrupted Notepad setup; saved file left unchanged."}
        # Exact approved file argument, never model-supplied command line.
        if events:events.check()
        subprocess.Popen([str(executable),str(path)],shell=False)
        end=time.monotonic()+wait_seconds
        last="No new selected exact-name Notepad tab was established."
        while time.monotonic()<end:
            if events:events.check()
            _,current=_idle_ms()
            if current!=stamp:return {"verified":False,"reason":"User input interrupted Notepad verification; no further desktop action."}
            try:
                candidates=[(w,i) for w,i,s in _matching_tabs(provider,path.name) if s and (w,i) not in before]
                if len(candidates)==1:
                    hwnd,identity=candidates[0]
                    content=_document_text(provider,hwnd,path.name,identity)
                    if content is not None and _normalize(content)==_normalize(expected):
                        u=C.windll.user32;u.GetForegroundWindow.restype=W.HWND
                        return {"verified":True,"source":"exact_path_launch_new_selected_tab_text_pattern",
                                "tab_identity":identity,"foreground":int(u.GetForegroundWindow() or 0)==hwnd,
                                "text_matches_disk":True}
                    last="New selected exact-name Notepad tab appeared; editor text not independently established."
                elif len(candidates)>1:last="Multiple new matching selected tabs; identity ambiguous."
            except Exception as exc:last="Notepad UI Automation evidence unavailable: "+str(exc)[:100]
            time.sleep(.25)
        return {"verified":False,"reason":last}
    except Exception as exc:
        return {"verified":False,"reason":"Notepad verification error: "+str(exc)[:180]}

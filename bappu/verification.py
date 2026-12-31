"""Narrow independent predicates derived solely from the complete user request."""
from pathlib import Path
import re
import stat

MAX_CONTENT_BYTES = 65536


def parse_independent_goal(goal):
    field = re.fullmatch(r'Set field "([^"\r\n]+)" to "([^"\r\n]*)"', goal.strip(), re.I)
    if field:
        return {"kind": "field_value", "name": field[1], "expected": field[2]}
    file = re.fullmatch(r'Create file "([^"\r\n]+)" containing "([^"\r\n]*)"', goal.strip(), re.I)
    if file:
        path = Path(file[1])
        if path.is_absolute() and not str(path).startswith(("//", "\\\\")) and ".." not in path.parts:
            return {"kind": "file_content", "path": str(path), "expected": file[2]}
    return None


def evaluate(contract, snapshot, scope):
    kind = contract["kind"]
    status = "unavailable"
    if kind == "field_value":
        if snapshot and not snapshot.issue and scope and snapshot.scope == scope:
            candidates = snapshot.named(contract["name"], {"Edit", "ComboBox"})
            if len(candidates) == 1 and candidates[0].value is not None:
                status = "verified" if candidates[0].value == contract["expected"] else "mismatch"
    elif kind == "file_content":
        path = Path(contract["path"])
        try:
            # No traversal of symlinks/reparse points or unbounded reads.
            if any(p.is_symlink() or getattr(p.lstat(), "st_file_attributes", 0) & 0x400
                   for p in (path, *path.parents)):
                return {"source": kind, "status": status}
            if stat.S_ISREG(path.stat().st_mode):
                with path.open("rb") as f:
                    data = f.read(MAX_CONTENT_BYTES + 1)
                status = "verified" if data == contract["expected"].encode("utf-8") else "mismatch"
        except FileNotFoundError:
            status = "mismatch"
        except (OSError, ValueError):
            pass
    return {"source": kind, "status": status}


def parse_workspace_goal(goal, workspace):
    """Bounded explicit local-artifact grammar; workspace is trusted caller input, never model output."""
    if not workspace:return None
    root=Path(workspace)
    if not root.is_absolute() or not root.is_dir() or root.is_symlink():return None
    folder=re.search(r'\bfolder named\s+["“]?([A-Za-z0-9_-]{1,80})',goal,re.I)
    file=re.search(r'\b(?:text )?file named\s+["“]?([A-Za-z0-9_.-]{1,100})',goal,re.I)
    if not folder or not file or file[1] in ('.','..'):return None
    title=re.search(r'\btitle\s+["“]([^"”\r\n]{1,150})["”]',goal,re.I)
    tasks=re.search(r'\btasks:\s*([^.;]+)',goal,re.I)
    required=([title[1]] if title else [])+([x.strip() for x in re.split(r',\s*(?:and\s+)?|\s+and\s+',tasks[1]) if x.strip()] if tasks else [])
    return {'root':str(root.resolve()),'folder':folder[1],'file':file[1],'required':required,'reopen_required':bool(re.search(r'\breopen\b',goal,re.I))}


def workspace_status(contract):
    root=Path(contract['root']);folder=root/contract['folder'];file=folder/contract['file']
    result={'folder_exists':False,'file_exists':False,'required_content_present':False}
    try:
        for p in (root,folder,file):
            if p.exists() and (p.is_symlink() or getattr(p.lstat(),'st_file_attributes',0)&0x400):return result
        result['folder_exists']=folder.is_dir(); result['file_exists']=file.is_file()
        if result['file_exists'] and file.stat().st_size<=MAX_CONTENT_BYTES:
            content=file.read_text(encoding='utf-8-sig',errors='strict');result['required_content_present']=all(x in content for x in contract['required'])
    except (OSError,ValueError,UnicodeError):pass
    return result


def workspace_step_predicate(contract, objective, status, editor=None):
    """Only infer artifact milestones explicitly named by both user and current plan step."""
    o=objective.casefold()
    if re.search(r'\b(?:type|enter)\b',o) and (re.search(r'\b(?:content|text|title|tasks?)\b',o) or any(x.casefold() in o for x in contract['required'])):
        if not editor:return False
        named=[x for x in contract['required'] if x.casefold() in o]
        return all(x in editor['present_required'] for x in named) if named else editor['all_content_present']
    if re.search(r'\bsave\b',o) and re.search(r'\b(?:file|content|text)\b',o):return status['file_exists'] and status['required_content_present']
    if contract['file'].casefold() in o and re.search(r'\b(?:create|save|write)\b',o):return status['file_exists'] and status['required_content_present']
    if contract['folder'].casefold() in o and re.search(r'\bcreate\b',o) and contract['file'].casefold() not in o:return status['folder_exists']
    return None


def workspace_stage(contract,status,directory):
    """Independent milestone and actual Explorer navigation state, not model narrative."""
    target=Path(contract['root'])/contract['folder']
    inside=bool(directory and Path(directory)==target)
    if not status['folder_exists']:stage='create_folder';hint='Create the exact folder only once. Name it and confirm with Enter.'
    elif directory and not inside:stage='enter_folder';hint='The named folder already exists. Open it (double-click its exact row or Enter on selected row), not merely select it. Do not create another folder.'
    elif not status['file_exists']:stage='create_file';hint='Explorer is inside the named folder. New > Text Document creates a text FILE; do not choose Folder. Name it as requested and confirm.'
    elif not status['required_content_present']:stage='edit_file';hint='Open the exact text file in Notepad, type the requested content one line at a time, save Ctrl+S, verify actual file content.'
    else:stage='reopen_verify';hint='Disk content is present. Reopen the same saved text file and verify all requested text, then report the actual path.'
    return {'stage':stage,'inside_target_folder':inside,'active_directory':directory,'next_required':hint}


def workspace_rename_state(contract, directory, snapshot):
    """Only an unambiguous focused inline file rename in the exact authorized folder."""
    folder=Path(contract['root'])/contract['folder']
    if not directory or Path(directory)!=folder or not snapshot or snapshot.issue:return None
    expected=Path(contract['file']);ext=expected.suffix
    if not ext:return None
    focused=[c for c in snapshot.controls if c.role=='Edit' and c.enabled and c.focused]
    if len(focused)!=1:return None
    edit=focused[0]
    rows=[c for c in snapshot.controls if c.role=='ListItem' and c.contains(edit.center())]
    if len(rows)!=1:return None
    row=rows[0]
    try:
        files=[p for p in folder.iterdir() if p.is_file() and not p.is_symlink() and not getattr(p.lstat(),'st_file_attributes',0)&0x400 and p.suffix.casefold()==ext.casefold() and p.name.casefold()!=expected.name.casefold() and row.name.casefold() in (p.name.casefold(),p.stem.casefold())]
    except OSError:return None
    if len(files)!=1:return None
    hidden=row.name.casefold()==files[0].stem.casefold()
    desired=expected.stem if hidden else expected.name
    current=edit.value if edit.value is not None else edit.name
    return {'expected_input':desired,'current_input':current,'extension_hidden':hidden,'ready_to_confirm':current.casefold()==desired.casefold()}


def workspace_editor_evidence(contract, provider, snapshot, origin_scope):
    """Do not read unrelated documents: require prior verified file-open from another scope."""
    import hashlib
    if not origin_scope or not snapshot or snapshot.issue or snapshot.scope==origin_scope:return None
    read=getattr(provider,'workspace_editor_text',None)
    if not callable(read):return None
    data=read(contract['file'],snapshot.scope)
    if not isinstance(data,dict) or not isinstance(data.get('text'),str):return None
    focused=[c for c in snapshot.controls if c.focused and c.enabled and c.role in ('Document','Edit')]
    if len(focused)!=1 or focused[0].id!=data.get('control_id'):return None
    if not isinstance(data.get('selection'),list) or len(data['selection'])!=2:return None
    text=data['text'];present=[x for x in contract['required'] if x in text]
    return {'scope':snapshot.scope,'control_id':focused[0].id,'bounds':focused[0].bounds,'selection':data['selection'],'text_hash':hashlib.sha256(text.encode('utf-8')).hexdigest(),'present_required':present,'all_content_present':len(present)==len(contract['required'])}


def stable_workspace_editor(previous,current,before_frame,after_frame):
    """Only tiny rendering noise with identical independently read content and selection."""
    if not previous or current!=previous:return False
    from .imaging import describe_frame_change
    diff=describe_frame_change(before_frame,after_frame)
    return not diff['metadata_changes'] and (not diff['image_bytes_changed'] or diff.get('changed_rgb_pixels',129)<=128)


def workspace_reopen_progress(state, status, editor, inside_directory):
    """Independent saved editor -> directory -> later open -> matching editor transition."""
    if status['required_content_present'] and editor and editor['all_content_present']:
        if state.get('workspace_reopen_pending') and state.get('workspace_saved_observed') and state.get('workspace_returned_after_save'):
            state['workspace_reopened']=True
        state['workspace_saved_observed']=True
    if state.get('workspace_saved_observed') and status['required_content_present'] and inside_directory and not editor:
        state['workspace_returned_after_save']=True
    return bool(state.get('workspace_reopened') and status['required_content_present'])

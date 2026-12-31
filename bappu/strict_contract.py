"""Opt-in strict shared desktop contract: local validation and bounded repair."""
import json,re
from jsonschema import Draft202012Validator
from .control_verifier import parse_goal
from .responses import ModelResponseError,_split_final_response


def constraints(goal):
    # Narrow explicit source-language guard extraction; no model-created policy.
    return [m.group(0).strip() for m in re.finditer(r'\b(?:without|do not|don\x27t|never|avoid)\s+[^,.;]+|\bleave\s+[^,.;]+?\s+untouched\b',goal,re.I)]


def _tokens(s):return set(re.findall(r'[a-z0-9]+',s.casefold()))-{'the','a','an','any','anything','it','to','and','of','do','not','don','t','without','never','avoid','leave','untouched','no','on','off','from','in','with'}


def validate(content,schema,goal,context):
    final,_=_split_final_response(str(content))
    def unique(pairs):
        d={}
        for k,v in pairs:
            if k in d:raise ValueError('Duplicate key '+k)
            d[k]=v
        return d
    try:obj=json.loads(final,object_pairs_hook=unique,parse_constant=lambda x: (_ for _ in ()).throw(ValueError('Nonfinite number '+x)))
    except ValueError as exc:raise ModelResponseError('Strict JSON required: '+str(exc),final) from exc
    if not isinstance(obj,dict):raise ModelResponseError('Expected one JSON object',final)
    variants=[v for v in schema['anyOf'] if v['properties'].get('outcome',{}).get('const')==obj.get('outcome')]
    if not variants:raise ModelResponseError('Missing or invalid outcome: use one allowed phase outcome',final)
    errors=[list(Draft202012Validator(v).iter_errors(obj)) for v in variants]
    if not any(not x for x in errors):
        best=min(errors,key=len);err=best[0];loc='.'.join(str(p) for p in err.absolute_path)
        if err.context:
            nested=min(err.context,key=lambda e:len(e.message));loc='.'.join(str(p) for p in nested.absolute_path);err=nested
        raise ModelResponseError(('Invalid '+loc+': '+err.message)[:500],final)
    for a in obj.get('actions',[]):
        if a['action']=='type' and (not a.get('text') or any(ord(ch)<32 for ch in a['text'])):raise ModelResponseError('Type requires nonempty text without control characters',final)
        if a['action'] in ('press','hotkey') and (any(not k.strip() for k in a['keys']) or len(set(k.casefold() for k in a['keys']))!=len(a['keys'])):raise ModelResponseError('Key names must be nonempty and distinct',final)
    state=obj['task_state']
    if 'plan' in state:
        steps=state['plan']; joined=' '.join(s['objective']+' '+s['check'] for s in steps)
        if any(not s['objective'].strip() or not s['check'].strip() for s in steps):raise ModelResponseError('Every plan step needs nonempty objective and observable check',final)
        # Constraints describe invariants, never extra executable steps. A guard-only
        # objective can provoke a destructive action (e.g. Cancel after a draft is complete).
        for step in steps:
            objective=step['objective'].strip()
            if re.match(r"^(?:avoid|do not|don't|never|refrain from|ensure (?:you )?(?:do not|don't)|leave\s+.+\s+untouched)\b",objective,re.I):
                raise ModelResponseError('Guard-only objective must be in constraints, not executable plan steps: '+objective,final)
            check=step['check'].strip()
            # Readiness is a prerequisite, not evidence of a created artifact or saved file.
            if re.search(r'\b(?:create|save|write|open|rename)\b',objective,re.I) and re.search(r'\b(?:ready\s+for|ready\s+to|empty\s+and\s+ready|available\s+to|can\s+be\s+(?:created|saved|opened))\b',check,re.I) and not re.search(r'\b(?:exists|created|saved|opened|contains|present)\b',check,re.I):
                raise ModelResponseError('Readiness is not achieved outcome: '+check,final)
            imperative=re.match(r'^(?:click|tap|press|type|enter)\s+',check,re.I)
            # A check may mention the action if it also specifies a verifiable result.
            # The observed file-search check "Click search text field and verify it's focused"
            # is valid; the editor check "Click the Message input field" is not.
            observable=re.search(r"\b(?:verify|confirm|ensure)\b.+\b(?:focused|visible|opened|present|contains?|displayed|shown|active|ready|loaded|enabled|disabled|closed|selected|updated|saved|completed|changed|on|off)\b|\b(?:is|are|has|have|shows?|contains?)\s+\S+",check,re.I)
            if imperative and not observable:
                raise ModelResponseError('Step check must describe an observable result, not repeat the action: '+step['check'],final)
        guards=' '.join(state.get('constraints',[]))
        for c in constraints(goal):
            # Require significant guard words, plus negative/unchanged intent; no unsupported guess.
            if not _tokens(c)<=_tokens(guards) or not re.search(r'\b(?:without|not|never|avoid|untouched|unchanged|no)\b',guards,re.I):raise ModelResponseError('Plan constraints must preserve explicit guard: '+c,final)
        for req in parse_goal(goal):
            if req['kind']!='protected' and req['name'].casefold() not in joined.casefold():raise ModelResponseError('Plan missing independently parsed required outcome: '+req['name'],final)
    for key in ('step','goal'):
        if key in state and not state[key].get('evidence','').strip():raise ModelResponseError(key+' verdict requires nonempty evidence',final)
    return obj


def compact_context(context):
    if not context:return {}
    # Retain decision-critical evidence; omit model names, task IDs and redundant routing metadata.
    keys=('phase','current_step','upcoming','plan_constraints','recent_verified','pending_batch','last_observation','replan_request','screenshot_check','control_evidence','target_registry','progress_feedback','independent_verification','application_hints','artifact_progress','repair_error')
    return {k:context[k] for k in keys if k in context and context[k] is not None}

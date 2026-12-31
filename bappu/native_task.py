"""Journalled opt-in native reactive execution; never replay unresolved input."""
from __future__ import annotations
from contextlib import closing
from dataclasses import asdict
import sqlite3,time
from uuid import uuid4
from .config import TASK_DB
from .control_verifier import observe,validate_click,CLICK_ROLES,parse_goal,assess
from .task_runner import TaskJournal,desktop_lock,_short
from .ui_mate import NativeRejected


def bind_controls(actions, provider, before):
    if provider is None:return
    if before.issue or before.scope is None:raise NativeRejected('Independent active-window evidence unavailable')
    for a in actions:
        if a.action not in ('click','double_click','right_click','move','type'):raise NativeRejected('Unsupported action')
        if a.action in ('click','double_click','right_click'):
            # Label must be present in the native action description, independently of its point.
            label=(a.target or '').casefold()
            matches=[c for c in before.controls if c.name and c.role in CLICK_ROLES and c.name.casefold() in label and c.contains(a.screen_coordinates)]
            if len(matches)!=1:raise NativeRejected('Native click label/point not independently grounded')
            a.target=matches[0].name
            failure=validate_click(provider,before,a)
            if failure:raise NativeRejected(failure)


def run_native(*,goal,agent,capture,execute_batch,approve,provider=None,database=TASK_DB,max_rounds=11,max_actions=50,allow_fallback=False,report=None):
    if not goal or len(goal)>4000:raise ValueError('Goal required (max 4000 chars)')
    with desktop_lock(database),closing(sqlite3.connect(database)) as con:
        journal=TaskJournal(con);state={'id':uuid4().hex,'goal':goal,'status':'running','native_mode':True,'attempted_actions':0,'pending':None,'native_fallback_eligible':False,'model_routing':{'mode':'ui-mate-native','executor':agent.model}}
        journal.save(state,'native_started')
        reason='Observation limit reached; no automatic resume.'
        requirements=parse_goal(goal); performed=[]
        try:
            for turn in range(max_rounds):
                frame=capture(); before=observe(provider) if provider is not None else None
                proposal=agent.propose(goal,*frame);actions=proposal['actions'];terminal=proposal['terminal']
                frame_ref=proposal.get('frame') or {'id':uuid4().hex,'source':'legacy_reference'}
                journal.save(state,'native_observation',{'frame':frame_ref,'raw':proposal['raw'],'calls':proposal['calls'],'turn':turn+1,'actions':[asdict(a) for a in actions]})
                if report:report(proposal,state)
                if terminal:
                    if terminal['kind']=='wait':agent.commit(proposal);time.sleep(terminal['seconds']);continue
                    if terminal['kind']=='finished':
                        state['verification']={'status':'unavailable','source':'screenshot_only','model_claimed_complete':terminal['status']=='success','model_evidence':proposal['description'],'frame_id':frame_ref['id']}
                        state['status']='unverified' if terminal['status']=='success' else 'paused'
                        reason='Model reported success; independent goal verification unavailable.' if terminal['status']=='success' else 'Model reported failure.'
                        if terminal['status']=='success' and provider is not None and requirements:
                            final=observe(provider)
                            # Protected predicates are verified only from an exclusively click-guarded journal.
                            guarded=all(a.action in ('click','double_click','right_click') for a in performed)
                            evidence=[]
                            for req in requirements:
                                untouched=guarded and not any((a.target or '').casefold()==req['name'].casefold() for a in performed)
                                evidence.append(assess(req,final,guarded=untouched))
                            if all(x['status']=='verified' for x in evidence):
                                state['status']='completed';state['verification']={'status':'verified','source':'uia_predicates','evidence':evidence};reason='Independent UI Automation goal predicates verified.'
                            else:state['verification']['independent_evidence']=evidence
                    else:reason='Model requested user input: '+terminal['text']
                    break
                if state['attempted_actions']+len(actions)>max_actions or turn+1==max_rounds:reason='Action/observation budget exhausted before dispatch.';break
                bind_controls(actions,provider,before)
                if not approve(actions,proposal):reason='User did not approve the action batch.';break
                # Refuse stale screenshots rather than silently act on newly changed content.
                if capture()!=frame:reason='Screen changed after the proposal/approval; no dispatch.';break
                if provider is not None:
                    after=observe(provider)
                    if after.scope!=before.scope:reason='Active window changed after approval.';break
                    for a in actions:
                        if a.action in ('click','double_click','right_click'):
                            failure=validate_click(provider,after,a)
                            if failure:raise NativeRejected(failure)
                state['pending']={'entries':[{'action':asdict(a),'receipt':'queued'} for a in actions]};journal.save(state,'native_batch_prepared',state['pending'])
                def checkpoint(i,r):
                    if r=='in_flight':
                        if provider is not None:
                            latest=observe(provider)
                            if latest.scope!=before.scope:raise NativeRejected('Window scope changed during batch')
                            a=actions[i]
                            if a.action in ('click','double_click','right_click'):
                                error=validate_click(provider,latest,a)
                                if error:raise NativeRejected(error)
                        state['attempted_actions']+=1
                    state['pending']['entries'][i]['receipt']=r;journal.save(state,'native_action_'+r,{'index':i})
                execute_batch(actions,checkpoint=checkpoint)
                if any(x['receipt']!='dispatched' for x in state['pending']['entries']):raise RuntimeError('Executor failed to return complete dispatch receipts')
                performed.extend(actions);state['pending']=None;agent.commit(proposal);journal.save(state,'native_batch_dispatched')
                time.sleep(0.4)
        except NativeRejected as exc:
            reason=str(exc);state['native_fallback_eligible']=bool(allow_fallback and state['attempted_actions']==0 and state['pending'] is None)
        except (Exception,KeyboardInterrupt) as exc:
            reason=str(exc) or type(exc).__name__
        if state['status']=='running':state['status']='paused'
        state['pause_reason']=reason;journal.save(state,'native_stopped',reason);return state

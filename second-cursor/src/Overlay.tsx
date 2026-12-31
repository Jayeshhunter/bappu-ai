import { useEffect, useRef, useState } from 'react';
import './Overlay.css';

type Result = { ok: boolean; error?: string; transcript?: string; answer?: string; model?: string; seconds?: number; models?: string[]; micReady?: boolean; sources?: {title:string;url:string}[]; toolStatus?: string; status?: string; pendingRoute?: string; approvalSummary?: string };
type Progress = {stage:string;message:string};
interface DesktopBridge {
  resize(open: boolean): Promise<void>;
  close(): Promise<void>;
  health(): Promise<Result>;
  transcribe(): Promise<Result>;
  cancel(): Promise<void>;
  ask(request: {question: string; model?: string; approved:boolean}): Promise<Result>;
  onProgress(callback:(event:Progress)=>void):()=>void;
  openSource(url: string): Promise<void>;
}
declare global { interface Window { bappuOverlay?: DesktopBridge } }
type Phase = 'idle' | 'listening' | 'thinking' | 'answer' | 'error';
const Mic = () => <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><rect x="9" y="2" width="6" height="13" rx="3"/><path d="M5 10v2a7 7 0 0 0 14 0v-2M12 19v3M9 22h6"/></svg>;

export default function Overlay() {
  const bridge = window.bappuOverlay;
  const [open,setOpen]=useState(false);
  const [phase,setPhase]=useState<Phase>('idle');
  const [question,setQuestion]=useState('');
  const [answer,setAnswer]=useState('');
  const [error,setError]=useState('');
  const [models,setModels]=useState<string[]>([]);
  const [model,setModel]=useState('');
  const [micReady,setMicReady]=useState(false);
  const [pending,setPending]=useState<{summary:string;question:string}|null>(null);
  const [progress,setProgress]=useState('');
  const [status,setStatus]=useState('');
  const [cancelling,setCancelling]=useState(false);
  const [sources,setSources]=useState<{title:string;url:string}[]>([]);
  const [served,setServed]=useState('');
  const [seconds,setSeconds]=useState<number>();
  const generation=useRef(0);
  const busy=phase==='listening'||phase==='thinking';

  async function refresh() {
    if(!bridge)return;
    try {
      const r=await bridge.health();
      setModels(r.models??[]);
      setMicReady(r.micReady===true);
      setModel(old=>r.models?.includes(old)?old:r.models?.find(m=>m.includes('qwen3-vl-4b'))??r.models?.[0]??'');
      if(!r.ok){setError(r.error??'LM Studio unavailable');setPhase('error');}
    } catch(e) {setError(String(e));setPhase('error');}
  }
  useEffect(()=>{document.documentElement.classList.add('overlay-root'); void refresh(); const off=bridge?.onProgress(event=>setProgress(event.message));return()=>{off?.();document.documentElement.classList.remove('overlay-root');};},[]);
  async function expand(next:boolean){setOpen(next);await bridge?.resize(next);}
  function fail(message:string){setError(message);setPhase('error');}
  async function ask(text:string, id:number, approved=false){
    if(!bridge){fail('Launch the desktop overlay from Electron.');return;}
    if(!text.trim()){fail('Enter a question.');return;}
    setPending(null);setQuestion(text);setError('');setAnswer('');setSources([]);setProgress('Starting local task.');setStatus('');setCancelling(false);setPhase('thinking');
    try {
      const r=await bridge.ask({question:text,model:model||undefined,approved});
      if(generation.current!==id)return;
      setCancelling(false);setStatus(r.status??'completed');if(r.pendingRoute&&r.approvalSummary)setPending({summary:r.approvalSummary,question:text});
      if(!r.ok||!r.answer){fail(r.error??'No final answer returned.');return;}
      setAnswer(r.answer);setSources(r.sources??[]);setServed(r.model??'Local model');setSeconds(r.seconds);setPhase('answer');
    }catch(e){if(generation.current===id){setCancelling(false);fail(String(e));}}
  }
  async function voice() {
    if(busy){await cancel();return;}
    await expand(true);
    if(!bridge){fail('Desktop microphone is available in Electron.');return;}
    if(!micReady){fail('Speech model not ready. You can type a question below.');return;}
    const id=++generation.current;
    setPending(null);setError('');setQuestion('');setAnswer('');setPhase('listening');
    try {
      const r=await bridge.transcribe();
      if(generation.current!==id)return;
      if(!r.ok||!r.transcript){fail(r.error??'No speech detected.');return;}
      await ask(r.transcript,id);
    }catch(e){if(generation.current===id)fail(String(e));}
  }
  async function cancel(){
    if(phase==='thinking'){if(cancelling)return;setCancelling(true);setProgress('Cancelling at next safe checkpoint.');await bridge?.cancel();return;}
    ++generation.current;await bridge?.cancel();setPending(null);setPhase('idle');setError('');
  }
  async function send(){
    if(busy)return;
    await expand(true);
    await ask(question,++generation.current);
  }
  return <div className={'voice-overlay '+(open?'open':'closed')}>
    {open&&<div className="overlay-drag"><span className="brand">BAPPU AI</span><span className="drag-hint">drag to move</span><button title="Minimize" aria-label="Minimize overlay" onClick={()=>{if(busy)void cancel();void expand(false);}}>−</button><button title="Close" aria-label="Close overlay" onClick={()=>void bridge?.close()}>×</button></div>}
    <div className="mic-row">
      <button className={'mic-orb '+phase} aria-label={phase==='listening'?'Stop microphone':busy?'Cancel request':'Start microphone'} title={busy?'Cancel':'Click to speak'} onClick={()=>void voice()}>{busy?<span className="orb-stop">■</span>:<Mic/>}</button>
      {open?<div className="mic-label"><strong>{phase==='listening'?'Listening…':phase==='thinking'?'Thinking…':phase==='answer'?(status==='completed'?'Done':status==='cancelled'?'Cancelled':status==='needs_approval'?'Approval needed':'Partial result'):'Ask Bappu'}</strong><span>{phase==='listening'?'Speak your question':phase==='thinking'?'Local AI is responding':phase==='answer'?'Answer ready':'Local voice assistant'}</span></div>:<button className="expand-small" aria-label="Open assistant panel" title="Open panel" onClick={()=>void expand(true)}>⌄</button>}
    </div>
    {open&&<div className="overlay-content">
      <div className="overlay-status"><span className="status-dot"/><span>Local AI • tools choose automatically</span><button onClick={()=>void refresh()} title="Refresh local model list" disabled={busy}>↻</button></div>
      <label className="model-label">AI model<select aria-label="Local AI model" value={model} disabled={busy} onChange={e=>{setModel(e.target.value);setPending(null)}}><option value="">Select loaded model</option>{models.map(m=><option key={m} value={m}>{m}</option>)}</select></label>
      <form onSubmit={e=>{e.preventDefault();void send()}}><div className="overlay-input"><textarea aria-label="Question" placeholder="Speak or type a question…" value={question} onChange={e=>{setQuestion(e.target.value);setPending(null)}} rows={2} disabled={busy}/><button type="submit" disabled={busy||!question.trim()} aria-label="Send question">➝</button></div>
      </form>
      {pending&&<div className="approval-panel"><strong>Review computer action</strong><p>{pending.summary}</p><button type="button" onClick={()=>void ask(pending.question,++generation.current,true)}>Approve task</button><button type="button" onClick={()=>void cancel()}>Decline</button></div>}
      <div className="overlay-response" aria-live="polite">
        {phase==='listening'?<span className="muted">Listening locally. Speak now or click stop to cancel.</span>:phase==='thinking'?<><div className="loading"><span/><span/><span/></div><p>{progress}</p><button type="button" disabled={cancelling} onClick={()=>void cancel()}>{cancelling?'Cancelling…':'Cancel task'}</button></>:error?<p className="overlay-error">{error}</p>:answer?<><p>{answer}</p><div className="overlay-sources">{sources.map(s=><button key={s.url} type="button" onClick={()=>void bridge?.openSource(s.url).catch(e=>fail(String(e)))}>{s.title} ↗</button>)}</div><small>{served}{seconds!==undefined?' · '+seconds.toFixed(1)+'s':''}</small></>:<span className="muted">Your answer will appear here.</span>}
      </div>
    </div>}
  </div>;
}

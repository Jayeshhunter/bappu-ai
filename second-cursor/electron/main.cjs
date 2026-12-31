const { app, BrowserWindow, ipcMain, screen, session, shell, globalShortcut } = require('electron');
const { spawn } = require('node:child_process');
const path = require('node:path');
const fs = require('node:fs');
const root = path.resolve(__dirname, '..', '..');
const py = path.join(root, '.venv', 'Scripts', 'python.exe');
const collapsed = { width: 86, height: 92 };
const expanded = { width: 400, height: 600 };
let win, activeVoice, activeAsk; let lastSources = new Set(); let pendingApproval;

function resize(open) {
  if (!win || win.isDestroyed()) return;
  const old = win.getBounds();
  const area = screen.getDisplayMatching(old).workArea;
  const { width, height } = open ? expanded : collapsed;
  const x = Math.max(area.x, Math.min(old.x + old.width - width, area.x + area.width - width));
  const y = Math.max(area.y, Math.min(old.y, area.y + area.height - height));
  win.setBounds({x, y, width, height});
}

function trusted(event) {
  if (!win || event.sender !== win.webContents || event.senderFrame?.url !== win.webContents.mainFrame.url) throw new Error('Untrusted renderer');
}

function runBridge(request, timeoutMs, tag) {
  if (!fs.existsSync(py)) return Promise.resolve({ok:false,error:'Python virtual environment is missing.'});
  return new Promise(resolve => {
    const child = spawn(py, ['-B', '-m', 'bappu.overlay_bridge'], {
      cwd: root, windowsHide: true, shell: false, stdio: ['pipe','pipe','pipe'],
      env: {...process.env, PYTHONUTF8: '1'},
    });
    if (tag === 'voice') activeVoice = child;
    if (tag === 'ask') activeAsk = child;
    let out = '', err = '', settled = false, finalResult, oversized = false;
    const done = result => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      if (activeVoice === child) activeVoice = undefined;
      if (activeAsk === child) activeAsk = undefined;
      resolve(result);
    };
    const timer = setTimeout(() => {
      if(tag==='ask'){requestCancel(child); if(win && !win.isDestroyed())win.webContents.send('overlay:progress',{stage:'cancelling',message:'Time limit reached; stopping at next safe checkpoint.'});}
      else {child.kill();done({ok:false,error:'Local operation timed out. Please try again.'});}
    }, timeoutMs);
    child.stdout.setEncoding('utf8'); child.stderr.setEncoding('utf8');
    child.stdout.on('data', data => {
      if(oversized)return;
      out += data;
      if(out.length > 1000000){oversized=true;out='';if(tag==='ask')requestCancel(child);else child.kill();return;}
      if(tag==='ask'){
        let i;
        while((i=out.indexOf('\n'))>=0){
          const line=out.slice(0,i).trim();out=out.slice(i+1);
          if(!line)continue;
          try{
            const msg=JSON.parse(line);
            if(msg.event==='progress' && win && !win.isDestroyed()){win.webContents.send('overlay:progress',{stage:msg.stage,message:msg.message});if(msg.stage==='composite_local')win.hide();}
            else if(msg.event==='result'){finalResult=msg.result;child.stdin.end();}
          }catch{}
        }
      }
    });
    child.stderr.on('data', data => {err = (err+data).slice(-800);});
    child.on('error', e => done({ok:false,error:e.message}));
    child.on('close', () => {
      try { if(oversized){done({ok:false,error:'Response exceeded size limit.'});return;} done(tag==='ask' ? (finalResult || {ok:false,error:err.trim()||'No final task result.'}) : JSON.parse(out.trim())); }
      catch { done({ok:false,error: child.killed ? 'Cancelled.' : (err.trim() || 'Invalid response from local bridge.')}); }
    });
    child.stdin.on('error', () => {});
    if(tag==='ask')child.stdin.write(JSON.stringify({...request,stream:true})+'\n');
    else child.stdin.end(JSON.stringify(request)+'\n');
  });
}

function requestCancel(child) {
  if(child && !child.stdin.destroyed && child.stdin.writable)child.stdin.write(JSON.stringify({action:'cancel'})+'\n');
}

function createWindow() {
  const a = screen.getPrimaryDisplay().workArea;
  win = new BrowserWindow({
    title:'Bappu AI Voice', width:collapsed.width, height:collapsed.height,
    x:a.x+a.width-collapsed.width-20, y:a.y+Math.round(a.height*0.18),
    frame:false, transparent:false, alwaysOnTop:true, resizable:false, skipTaskbar:true,
    backgroundColor:'#131a2d', hasShadow:true, show:false,
    webPreferences:{preload:path.join(__dirname,'preload.cjs'),contextIsolation:true,nodeIntegration:false,sandbox:true},
  });
  win.webContents.setWindowOpenHandler(() => ({action:'deny'}));
  win.webContents.on('will-navigate', e => e.preventDefault());
  win.on('page-title-updated', e => e.preventDefault());
  win.once('ready-to-show', () => { win.show(); win.setAlwaysOnTop(true); });
  win.on('closed', () => {activeVoice?.kill();requestCancel(activeAsk);win=undefined;});
  win.loadFile(path.join(__dirname,'..','dist','index.html'), {query:{overlay:'1'}});
}
app.whenReady().then(() => {
  // A local task can hide the overlay to preserve foreground scope.
  // This explicit stop shortcut remains available without changing focus.
  globalShortcut.register('CommandOrControl+Shift+F12',()=>{pendingApproval=undefined;activeVoice?.kill();requestCancel(activeAsk);});
  session.defaultSession.setPermissionRequestHandler((_wc,_permission,callback)=>callback(false));
  ipcMain.handle('overlay:resize',(e,open)=>{trusted(e);resize(open===true);});
  ipcMain.handle('overlay:close',e=>{trusted(e);win?.close();});
  ipcMain.handle('overlay:health',e=>{trusted(e);return runBridge({action:'health'},10000,'health');});
  ipcMain.handle('overlay:transcribe',e=>{
    trusted(e);
    if(activeVoice || activeAsk) return {ok:false,error:'Bappu is busy.'};
    return runBridge({action:'transcribe'},24000,'voice');
  });
  ipcMain.handle('overlay:cancel',e=>{trusted(e);pendingApproval=undefined;activeVoice?.kill();requestCancel(activeAsk);});
  ipcMain.handle('overlay:ask',async(e,request)=>{
    trusted(e);
    if(activeAsk || activeVoice) return {ok:false,error:'Bappu is busy.'};
    if(!request || typeof request.question!=='string' || request.question.length>4000) return {ok:false,error:'Invalid question.'};
    if(request.model && (typeof request.model!=='string' || request.model.length>200)) return {ok:false,error:'Invalid model.'};
    let approvedRoute, approvedPlan;
    if(request.approved===true){
      if(!pendingApproval||pendingApproval.question!==request.question||pendingApproval.model!==request.model)return {ok:false,error:'No matching pending task approval.'};
      approvedRoute=pendingApproval.route;
      approvedPlan=pendingApproval.plan;
    }
    pendingApproval=undefined;lastSources=new Set();
    const hideForDesktop=approvedRoute==='desktop';
    if(hideForDesktop)win.hide();
    const result=await runBridge({action:'ask',question:request.question,model:request.model,mode:'auto',authorized:!!approvedRoute,approvedRoute,approvedPlan},400000,'ask');
    if((hideForDesktop||approvedRoute==='composite')&&win&&!win.isDestroyed()){win.showInactive();win.setAlwaysOnTop(true);}
    if(result.pendingRoute&&['workspace','desktop','composite'].includes(result.pendingRoute)){
      pendingApproval={question:request.question,model:request.model,route:result.pendingRoute,plan:result.pendingPlan};
    }
    for (const source of result.sources || []) {
      try { const parsed=new URL(source.url); if(parsed.protocol==='https:' && !parsed.username && !parsed.password && (!parsed.port || parsed.port==='443')) lastSources.add(source.url); } catch {}
    }
    return result;
  });
  ipcMain.handle('overlay:open-source',async(e,url)=>{
    trusted(e);
    if(typeof url!=='string' || !lastSources.has(url)) throw new Error('Source is not from the latest web result.');
    await shell.openExternal(url);
  });
  createWindow();
});
app.on('will-quit',()=>globalShortcut.unregisterAll());
app.on('window-all-closed',()=>{if(activeAsk){requestCancel(activeAsk);activeAsk.once('close',()=>app.quit());}else app.quit();});

const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('bappuOverlay', {
  resize: open => ipcRenderer.invoke('overlay:resize', open === true),
  close: () => ipcRenderer.invoke('overlay:close'),
  health: () => ipcRenderer.invoke('overlay:health'),
  transcribe: () => ipcRenderer.invoke('overlay:transcribe'),
  cancel: () => ipcRenderer.invoke('overlay:cancel'),
  openSource: url => ipcRenderer.invoke('overlay:open-source', url),
  onProgress: callback => {const listener=(_event,value)=>callback(value);ipcRenderer.on('overlay:progress',listener);return ()=>ipcRenderer.removeListener('overlay:progress',listener);},
  ask: request => ipcRenderer.invoke('overlay:ask', {question:request.question, model:request.model, mode:request.mode,researchProvider:request.researchProvider,browserVisible:request.browserVisible===true,workspaceRoot:request.workspaceRoot,authorized:request.authorized===true}),
});

const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('bappuOverlay', {
  resize: open => ipcRenderer.invoke('overlay:resize', open === true),
  close: () => ipcRenderer.invoke('overlay:close'),
  health: () => ipcRenderer.invoke('overlay:health'),
  transcribe: () => ipcRenderer.invoke('overlay:transcribe'),
  cancel: () => ipcRenderer.invoke('overlay:cancel'),
  openSource: url => ipcRenderer.invoke('overlay:open-source', url),
  ask: request => ipcRenderer.invoke('overlay:ask', {question:request.question, model:request.model, includeScreen:request.includeScreen===true,webResearch:request.webResearch===true}),
});

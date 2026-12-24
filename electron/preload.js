"use strict";
const { contextBridge, ipcRenderer } = require("electron");
contextBridge.exposeInMainWorld("studio", {
  language: (process.argv.find(a => a.startsWith("--system-language=")) ?? "").split("=")[1] || "en",
  setLanguage: l => ipcRenderer.invoke("language", l),
  pickFolder: (title, start) => ipcRenderer.invoke("pickFolder", title, start),
  pickFile: (title, ext) => ipcRenderer.invoke("pickFile", title, ext),
  reveal: path => ipcRenderer.invoke("reveal", path),
  attention: () => ipcRenderer.invoke("attention"),
  openExternal: url => ipcRenderer.invoke("openExternal", url),
  update: {
    state: () => ipcRenderer.invoke("update:state"),
    check: auto => ipcRenderer.invoke("update:check", auto),
    download: () => ipcRenderer.invoke("update:download"),
    cancel: () => ipcRenderer.invoke("update:cancel"),
    install: () => ipcRenderer.invoke("update:install"),
    onChange: f => { ipcRenderer.on("update", (_, s) => f(s)); },
  },
});

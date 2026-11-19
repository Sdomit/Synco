const {contextBridge, ipcRenderer} = require("electron");
contextBridge.exposeInMainWorld("synco", {
    name: "DaVinci Resolve Studio",
    selection: () => ipcRenderer.invoke("synco:selection"),
    openTimeline: (project, job) => ipcRenderer.invoke("synco:openTimeline", project, job),
    start: (kind, body) => ipcRenderer.invoke("synco:start", kind, body),
    job: (id, cancel) => ipcRenderer.invoke("synco:job", id, cancel),
    release: id => ipcRenderer.invoke("synco:release", id)
});

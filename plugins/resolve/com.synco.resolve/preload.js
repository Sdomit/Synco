const {contextBridge, ipcRenderer} = require("electron");
async function invoke(name, ...args) {
    let reply;
    try { reply = await ipcRenderer.invoke("synco:" + name, ...args); }
    catch (_) { throw new Error("The Resolve panel disconnected. Reopen Synco and try again."); }
    if (reply.error) throw new Error(reply.error);
    return reply.value;
}
contextBridge.exposeInMainWorld("synco", {
    name: "DaVinci Resolve Studio",
    openExternal: url => invoke("openExternal", url),
    serviceVersion: () => invoke("serviceVersion"),
    selection: mode => invoke("selection", mode),
    openTimeline: (context, job, duplicate) => invoke("openTimeline", context, job, duplicate),
    restore: context => invoke("restore", context),
    start: (kind, body) => invoke("start", kind, body),
    job: (id, cancel) => invoke("job", id, cancel),
    release: id => invoke("release", id)
});

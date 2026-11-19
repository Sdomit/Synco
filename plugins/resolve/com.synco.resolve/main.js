"use strict";
const {app, BrowserWindow, ipcMain} = require("electron");
const path = require("path");
const sdk = require("./WorkflowIntegration.node");
const service = require("./service");
let window, resolve;

async function project() {
    if (!resolve) {
        if (!await sdk.InitializePromise("com.synco.resolve")) throw new Error("Resolve Studio could not initialize Synco.");
        resolve = await sdk.GetResolvePromise();
    }
    const manager = await resolve.GetProjectManager();
    const current = await manager.GetCurrentProject();
    if (!current) throw new Error("Open a Resolve project first.");
    return current;
}

async function selection() {
    const current = await project();
    const pool = await current.GetMediaPool();
    let items = await pool.GetSelectedClips();
    if (!items || !items.length) {
        const bin = await pool.GetCurrentFolder();
        items = bin ? await bin.GetClipList() : [];
    }
    const paths = new Set();
    for (const item of items) {
        const file = await item.GetClipProperty("File Path");
        if (file) paths.add(file);
    }
    return {project: await current.GetUniqueId(), paths: Array.from(paths)};
}

async function openTimeline(id, job) {
    const file = await service.timeline(job);
    const current = await project();
    if (await current.GetUniqueId() !== id) throw new Error("The active Resolve project changed.");
    const pool = await current.GetMediaPool();
    const timeline = await pool.ImportTimelineFromFile(file, {importSourceClips: false});
    if (!timeline) throw new Error("Resolve could not import the XML.");
    if (!await current.SetCurrentTimeline(timeline) || !await resolve.OpenPage("edit"))
        throw new Error("Timeline imported. Open it from the Media Pool.");
}

app.whenReady().then(() => {
    window = new BrowserWindow({title: "Synco", width: 460, height: 650, backgroundColor: "#17191c",
        webPreferences: {preload: path.join(__dirname, "preload.js"), sandbox: true,
                         contextIsolation: true, nodeIntegration: false}});
    window.removeMenu();
    window.webContents.on("will-navigate", event => event.preventDefault());
    window.webContents.setWindowOpenHandler(() => ({action: "deny"}));
    const handlers = {selection, openTimeline, start: service.start, job: service.job, release: service.release};
    for (const [name, fn] of Object.entries(handlers)) {
        ipcMain.handle("synco:" + name, (event, ...args) => {
            if (event.senderFrame !== window.webContents.mainFrame) throw new Error("Unknown frame");
            return fn(...args);
        });
    }
    window.loadFile(path.join(__dirname, "index.html"));
});
app.on("window-all-closed", () => app.quit());
app.on("will-quit", () => { if (resolve) sdk.CleanUp(); });

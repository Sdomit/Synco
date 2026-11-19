"use strict";
const {app, BrowserWindow, ipcMain, shell} = require("electron");
const path = require("path");
const sdk = require("./WorkflowIntegration.node");
const service = require("./service");
const {PanelError, source, restore, importTimeline} = require("./timeline");
let window, resolve;
const externalLinks = new Set([
    "https://www.sarmaddomit.com/", "https://github.com/Sdomit", "https://linkedin.com/in/sarmad-domit",
    "https://sarmaddomit.artstation.com/", "https://instagram.com/call.me.sarmad", "https://ko-fi.com/sarmaddomit",
    "https://github.com/Sdomit/Synco", "https://github.com/Sdomit/Synco/issues"]);
if (process.platform === "win32") app.setAppUserModelId("Synco.Resolve");

async function project() {
    if (!resolve) {
        if (!await sdk.InitializePromise("com.synco.resolve")) throw new PanelError("Resolve Studio could not initialize Synco.");
        resolve = await sdk.GetResolvePromise();
    }
    const manager = await resolve.GetProjectManager();
    const current = manager && await manager.GetCurrentProject().catch(() => null);
    if (!current) throw new PanelError("Open a Resolve project first.");
    return current;
}

app.whenReady().then(() => {
    const icon = path.join(__dirname, process.platform === "win32" ? "Synco.ico" : "Synco.png");
    window = new BrowserWindow({title: "Synco", icon, width: 460, height: 720, backgroundColor: "#17191c",
        webPreferences: {preload: path.join(__dirname, "preload.js"), sandbox: true,
                         contextIsolation: true, nodeIntegration: false}});
    window.removeMenu();
    window.webContents.on("will-navigate", event => event.preventDefault());
    window.webContents.setWindowOpenHandler(() => ({action: "deny"}));
    const handlers = {
        openExternal: url => {
            if (!externalLinks.has(url)) throw new PanelError("Unknown external link.");
            return shell.openExternal(url);
        },
        serviceVersion: service.serviceVersion,
        selection: async mode => source(await project(), mode),
        restore: async context => restore(await project(), context),
        openTimeline: async (context, job, duplicate) => {
            const result = await service.completed(job);
            return importTimeline(await project(), resolve, context, result, duplicate);
        },
        start: service.start, job: service.job, release: service.release};
    for (const [name, fn] of Object.entries(handlers)) {
        ipcMain.handle("synco:" + name, async (event, ...args) => {
            if (event.senderFrame !== window.webContents.mainFrame) throw new Error("Unknown frame");
            try { return {value: await fn(...args)}; }
            catch (error) {
                const fallback = {selection: "Resolve could not read this source. Check the project and try again.",
                    openTimeline: "Resolve could not finish the import. Check the Media Pool.",
                    restore: "Resolve could not reopen the original timeline."};
                return {error: error instanceof PanelError ? error.message : fallback[name] || error.message};
            }
        });
    }
    window.loadFile(path.join(__dirname, "index.html"));
});
app.on("window-all-closed", () => app.quit());
app.on("will-quit", () => { if (resolve) sdk.CleanUp(); });

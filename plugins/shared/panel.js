"use strict";
const ui = id => document.getElementById(id);
const host = window.synco;
let context, groups, active, returnTo, busy = false, stopping = false;

const panelVersion = document.querySelector('meta[name="synco-version"]').content;
async function checkVersion() {
    try {
        ui("versionNotice").hidden = await host.serviceVersion() === panelVersion;
    } catch (_) { /* The local service starts on demand. */ }
}

function controls() {
    ui("back").disabled = busy;
    ui("load").disabled = busy;
    ui("sync").disabled = busy || !groups || !Object.keys(groups).length;
    ui("cancel").disabled = !active || stopping;
    for (const el of document.querySelectorAll("input,select")) el.disabled = busy;
    ui("duplicate").disabled = busy || !context || !context.original;
}

function renderGroups() {
    const list = ui("clips");
    list.replaceChildren();
    for (const [file, group] of Object.entries(groups)) {
        const row = document.createElement("div");
        row.className = "clip";
        const name = document.createElement("span");
        name.textContent = file.split(/[\\/]/).pop();
        name.title = file;
        const device = document.createElement("input");
        device.setAttribute("aria-label", "Device for " + name.textContent);
        device.value = group;
        device.onchange = () => { groups[file] = device.value = device.value.trim() || group; };
        row.append(name, device);
        list.append(row);
    }
}

async function run(kind) {
    busy = true;
    stopping = false;
    ui("progress").value = 0;
    controls();
    try {
        let body;
        if (kind === "groups") {
            groups = null;
            ui("clips").replaceChildren();
            ui("status").textContent = "Reading source…";
            context = null;
            ui("destination").textContent = "Read a source to see the result name.";
            context = await host.selection(document.querySelector("input[name=source]:checked").value);
            ui("destination").textContent = context.name + " - Synced";
            if (!context.paths.length) throw new Error("Select media clips or a bin containing media.");
            body = {paths: context.paths, hints: context.hints};
        } else {
            if (!ui("fps").checkValidity()) throw new Error("Enter a frame rate above 0 and at most 240.");
            body = {paths: Object.keys(groups), groups,
                    hints: context.hints,
                    layout: host.restore ? ui("layout").value : "all", format: ui("format").value,
                    sequence: context.name + " - Synced", fps: Number(ui("fps").value) || null};
        }
        ui("status").textContent = "Connecting to Synco…";
        active = await host.start(kind, body);
        controls();
        for (;;) {
            const job = await host.job(active);
            ui("progress").value = job.done;
            ui("status").textContent = job.message + (job.eta > 0 ? " · " + job.eta + " s remaining" : "");
            if (job.state === "error") {
                ui("status").textContent = [job.friendly || job.message, job.log_path && "Details: " + job.log_path]
                    .filter(Boolean).join("\n");
                break;
            }
            if (job.state === "cancelled") break;
            if (job.state === "complete") {
                if (kind === "groups") {
                    groups = job.result.groups;
                    context.hints = job.result.hints || {};
                    renderGroups();
                    ui("status").textContent = [Object.keys(groups).length + " clips loaded",
                        ...(context.warnings || []), ...job.result.warnings].join(" · ");
                } else {
                    ui("status").textContent = "Importing timeline…";
                    try {
                        ui("status").textContent = await host.openTimeline(context, active, ui("duplicate").checked);
                        if (job.result.friendly) {
                            ui("status").textContent += "\n" + job.result.friendly + "\nDetails: " + job.result.log_path;
                        }
                        returnTo = context;
                        ui("back").hidden = !host.restore || !context.original;
                    }
                    catch (error) { throw new Error(error.message + " · Timeline: " + job.result.timeline_path); }
                }
                break;
            }
            await new Promise(resolve => setTimeout(resolve, 250));
        }
    } catch (error) {
        ui("status").textContent = error.message;
    } finally {
        if (active) { host.release(active); checkVersion(); }
        active = null;
        busy = false;
        controls();
    }
}
if (host) {
    ui("author").onclick = async event => {
        event.preventDefault();
        try { await host.openExternal(event.currentTarget.href); }
        catch (error) { ui("status").textContent = error.message; }
    };
    checkVersion();
    window.addEventListener("focus", checkVersion);
    const sequence = host.name === "Premiere Pro";
    ui("timelineLabel").textContent = sequence ? "Active sequence" : "Current timeline";
    ui("title").textContent = sequence ? "Sync active sequence" : "Sync current timeline";
    ui("layoutOption").hidden = ui("layoutHint").hidden = !host.restore;
    ui("layout").onchange = () => { ui("layoutHint").hidden = ui("layout").value !== "devices"; };
    ui("duplicateOption").hidden = !host.restore;
    ui("duplicate").disabled = true;
    ui("sources").onchange = event => {
        context = groups = null;
        ui("title").textContent = {timeline: sequence ? "Sync active sequence" : "Sync current timeline",
            selected: "Sync selected clips", bin: "Sync current bin"}[event.target.value];
        ui("clips").textContent = "No media loaded";
        ui("destination").textContent = "Read a source to see the result name.";
        ui("status").textContent = "Ready";
        ui("progress").value = 0;
        controls();
    };
    ui("back").onclick = async () => {
        busy = true;
        controls();
        try {
            await host.restore(returnTo);
            ui("status").textContent = "Opened original timeline.";
            ui("back").hidden = true;
        } catch (error) { ui("status").textContent = error.message; }
        finally { busy = false; controls(); }
    };
    ui("editor").textContent = host.name;
    ui("load").onclick = () => run("groups");
    ui("sync").onclick = () => run("sync");
    ui("cancel").onclick = async () => {
        stopping = true;
        controls();
        try { await host.job(active, true); }
        catch (error) { stopping = false; controls(); ui("status").textContent = error.message; }
    };
} else {
    ui("load").disabled = true;
    ui("status").textContent = "Reopen Synco from the editor to connect the panel.";
}

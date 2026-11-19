"use strict";
const ui = id => document.getElementById(id);
const host = window.synco;
let context, groups, active, busy = false, stopping = false;

function controls() {
    ui("load").disabled = busy;
    ui("sync").disabled = busy || !groups || !Object.keys(groups).length;
    ui("cancel").disabled = !active || stopping;
    for (const el of document.querySelectorAll("input,select")) el.disabled = busy;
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
            ui("status").textContent = "Reading editor selection…";
            context = await host.selection();
            if (!context.paths.length) throw new Error("Select media clips or a bin containing media.");
            body = {paths: context.paths};
        } else {
            if (!ui("fps").checkValidity()) throw new Error("Enter a frame rate above 0 and at most 240.");
            body = {paths: Object.keys(groups), groups, format: ui("format").value,
                    sequence: ui("sequence").value.trim(), fps: Number(ui("fps").value) || null};
        }
        ui("status").textContent = "Connecting to Synco…";
        active = await host.start(kind, body);
        controls();
        for (;;) {
            const job = await host.job(active);
            ui("progress").value = job.done;
            ui("status").textContent = job.message + (job.eta > 0 ? " · " + job.eta + " s remaining" : "");
            if (job.state === "error" || job.state === "cancelled") break;
            if (job.state === "complete") {
                if (kind === "groups") {
                    groups = job.result.groups;
                    renderGroups();
                    ui("status").textContent = [Object.keys(groups).length + " clips loaded",
                        ...job.result.warnings].join(" · ");
                } else {
                    ui("status").textContent = "Importing timeline…";
                    try { await host.openTimeline(context.project, active); }
                    catch (error) { throw new Error(error.message + " · Timeline: " + job.result.timeline_path); }
                    ui("status").textContent = job.result.summary + " Timeline opened.";
                }
                break;
            }
            await new Promise(resolve => setTimeout(resolve, 250));
        }
    } catch (error) {
        ui("status").textContent = error.message;
    } finally {
        if (active) host.release(active);
        active = null;
        busy = false;
        controls();
    }
}
if (host) {
    ui("editor").textContent = host.name;
    ui("load").onclick = () => run("groups");
    ui("sync").onclick = () => run("sync");
    ui("cancel").onclick = async () => {
        stopping = true;
        controls();
        try { await host.job(active, true); }
        catch (error) { stopping = false; controls(); ui("status").textContent = error.message; }
    };
}

"use strict";
const fs = require("fs").promises;
const path = require("path");
const http = require("http");
const {spawn} = require("child_process");

const folder = path.join(process.env.LOCALAPPDATA, "Synco");
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
const read = async file => JSON.parse(await fs.readFile(path.join(folder, file), "utf8"));

function request(record, method, route, body) {
    return new Promise((resolve, reject) => {
        if (!Number.isInteger(record.port) || record.port < 1 || record.port > 65535 ||
            typeof record.token !== "string") return reject(new Error("Invalid service record"));
        const data = body === undefined ? null : Buffer.from(JSON.stringify(body));
        const headers = {"X-Synco-Token": record.token};
        if (data) Object.assign(headers, {"Content-Type": "application/json", "Content-Length": data.length});
        const req = http.request({hostname: "127.0.0.1", port: record.port, path: route, method, headers}, res => {
            let raw = "";
            res.setEncoding("utf8");
            res.on("error", reject);
            res.on("data", chunk => { raw += chunk; });
            res.on("end", () => {
                try {
                    const value = JSON.parse(raw);
                    if (res.statusCode >= 300) throw new Error(value.error || "Service request failed");
                    resolve(value);
                } catch (error) { reject(error); }
            });
        });
        req.on("error", reject);
        req.setTimeout(6000, () => req.destroy(new Error("Synco service timed out")));
        req.end(data);
    });
}

exports.serviceVersion = async () => {
    const health = await request(await read("service.json"), "GET", "/health");
    return health.version;
};

async function connect() {
    async function probe() {
        const record = await read("service.json");
        await request(record, "GET", "/health");
        return record;
    }
    try { return await probe(); } catch (_) { /* Service is starting or idle. */ }
    const {cli} = await read("plugins.json");
    if (!path.isAbsolute(cli) || path.basename(cli).toLowerCase() !== "synco-cli.exe")
        throw new Error("Reinstall this plugin from the extracted Synco app.");
    const child = spawn(cli, ["serve"], {detached: true, windowsHide: true, stdio: "ignore"});
    await new Promise((resolve, reject) => { child.once("error", reject); child.once("spawn", resolve); });
    child.unref();
    for (let i = 0; i < 80; i++) {
        await pause(250);
        try { return await probe(); } catch (_) { /* Wait for the atomic discovery record. */ }
    }
    throw new Error("Synco did not start. Check the installation in Synco’s Plugins menu.");
}

const connections = new Map();
exports.start = async (kind, body) => {
    if (!["sync", "groups"].includes(kind)) throw new Error("Unknown operation");
    const record = await connect();
    const {id} = await request(record, "POST", "/" + kind, body);
    connections.set(id, record);
    return id;
};
exports.job = async (id, cancel = false) => {
    if (!connections.has(id) || !/^[a-f0-9]{32}$/.test(id)) throw new Error("Unknown job");
    return request(connections.get(id), cancel ? "POST" : "GET", "/jobs/" + id + (cancel ? "/cancel" : ""));
};
exports.release = id => { connections.delete(id); };
exports.completed = async id => {
    const job = await exports.job(id);
    if (job.state !== "complete" || !job.result.timeline_path)
        throw new Error("The timeline is not available.");
    return job.result;
};
exports.timeline = async id => (await exports.completed(id)).timeline_path;

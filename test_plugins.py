"""Offline editor integration tests. Never install to a real editor or contact a live project."""
import argparse
import http.client
import json
import os
import py_compile
import shutil
import struct
import subprocess
import tempfile
import threading
import time
import wave
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import numpy as np
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox
import synco_plugins as plugins
import synco_service as service
from synco_plugin_dialog import PluginDialog


def request(record, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", record["port"], timeout=4)
    try:
        conn.request(method, path, json.dumps(body) if body is not None else None,
                     {"Content-Type": "application/json", "X-Synco-Token": record["token"], **(headers or {})})
        reply = conn.getresponse()
        return reply.status, json.loads(reply.read())
    finally:
        conn.close()


def until(callback):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        answer = callback()
        if answer:
            return answer
        time.sleep(.025)
    raise AssertionError("Timed out waiting for " + callback.__name__)


def test_service(root):
    folder = root / "state"
    with service.Server(folder) as server:
        assert server.server_address[0] == "127.0.0.1" and server.server_port > 0
    thread = threading.Thread(target=service.serve, args=(folder, 2), daemon=True)
    thread.start()
    info = folder / "service.json"
    until(info.is_file)
    record = json.loads(info.read_text())
    assert len(record["token"]) >= 32
    assert service.serve(folder, .1) == 0 and json.loads(info.read_text()) == record
    assert request(record, "GET", "/health", headers={"X-Synco-Token": ""})[0] == 401
    for headers in ({"Host": "example.com"}, {"Origin": "null"}, {"Origin": "https://example.org"}):
        assert request(record, "GET", "/health", headers=headers)[0] == 403
    assert request(record, "POST", "/sync", {"paths": ["relative.wav"]})[0] == 400
    samples = np.random.default_rng(210).integers(-14000, 14000, 14 * 8000, dtype=np.int16)
    paths = []
    for name, signal in (("Recorder", samples), ("Camera", samples[16000:72000])):
        path = root / name / (name + ".wav")
        path.parent.mkdir()
        with wave.open(str(path), "wb") as wav:
            wav.setparams((1, 2, 8000, 0, "NONE", ""))
            wav.writeframes(signal.tobytes())
        paths.append(str(path))
    def submit(route, **args):
        code, job = request(record, "POST", route, dict(paths=paths, **args))
        assert code == 202, job
        return "/jobs/" + job["id"]
    def wait_job(route):
        progress = []
        def poll():
            code, job = request(record, "GET", route)
            assert code == 200
            assert {"eta", "done", "total", "message", "result"} <= job.keys()
            progress.append(job["done"])
            return job if job["state"] not in ("running", "queued") else None
        result = until(poll)
        assert progress == sorted(progress)
        return result
    with patch.object(service.synco_cache, "preferences", return_value={"cache_dir": root / "cache"}):
        assert request(record, "POST", "/groups", dict(paths=paths, hints={"other": "Video 1"}))[0] == 400
        hinted = wait_job(submit("/groups", hints=dict.fromkeys(paths, "Audio 1")))
        assert set(hinted["result"]["groups"].values()) == {"Audio 1"}
        grouped = wait_job(submit("/groups"))
        assert grouped["state"] == "complete", grouped
        groups = grouped["result"]["groups"]
        assert groups.keys() == set(paths)
        ready = wait_job(submit("/sync", groups=groups, names={}, fps=25, format="xml", sequence="Test sequence"))
        assert ready["state"] == "complete" and ready["done"] == ready["total"], ready
        result = ready["result"]
        assert ET.parse(result["timeline_path"]).findtext("sequence/name") == "Test sequence"
        assert all(c["status"] and c["start"] is not None for c in result["clips"]), result
        assert result["summary"] and len(result["clips"]) == 2
        media = ET.parse(result["timeline_path"]).find("sequence/media")
        assert all(len(media.findall(kind + "/track")) == len(names) for kind, names in result["track_names"].items())
        devices = {p: Path(p).stem for p in paths}
        compact = wait_job(submit("/sync", groups=devices, layout="devices"))
        assert compact["state"] == "complete", compact
        assert set(compact["result"]["track_names"]["audio"]) == set(devices.values())
        route = submit("/sync")
        assert request(record, "POST", route + "/cancel")[0] == 200
        assert wait_job(route)["state"] == "cancelled"
        started, resume = threading.Event(), threading.Event()
        read = service.tools.read_media
        def hold_worker(*args, **kwargs):
            started.set()
            assert resume.wait(4)
            return read(*args, **kwargs)
        with patch.object(service.tools, "read_media", side_effect=hold_worker):
            first = submit("/groups")
            try:
                assert started.wait(4)
                queued = submit("/sync")
                assert request(record, "POST", queued + "/cancel")[1]["state"] == "cancelled"
            finally:
                resume.set()
            assert wait_job(first)["state"] == "complete"
    thread.join(5)
    assert not thread.is_alive() and not info.exists()


def fixture_package(file):
    # Release runs use Adobe's actual signed ZXP. A clean offline checkout exercises package structure.
    with zipfile.ZipFile(file, "w") as archive:
        for name in plugins.PREMIERE_FILES:
            source = "shared" if name in plugins.SHARED else "premiere/com.synco.premiere"
            archive.write(plugins.ROOT / "plugins" / source / name, name)
        archive.writestr("META-INF/signatures.xml",
                         '<signatures xmlns:d="http://www.w3.org/2000/09/xmldsig#"><d:SignatureValue>fixture</d:SignatureValue></signatures>')


def png_size(file):
    data = file.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR"
    return struct.unpack_from(">II", data, 16)


def test_install(root):
    programs = root / "Program Files"
    versions = {"Blackmagic Design/DaVinci Resolve/Resolve.exe": "21.0.0.20",
                "Adobe/Adobe Premiere Pro 2026/Adobe Premiere Pro.exe": "26.2.2"}
    for name in versions:
        exe = programs / name
        exe.parent.mkdir(parents=True)
        exe.touch()
    cli = root / "dist/synco-cli.exe"
    cli.parent.mkdir()
    cli.touch()
    machine = root / "programdata"
    native = machine / plugins.SUPPORT / "Developer/Workflow Integrations/Examples/SamplePlugin/WorkflowIntegration.node"
    native.parent.mkdir(parents=True)
    native.write_bytes(b"SDK fixture")
    package = plugins.signed_package()
    if not package.is_file():
        package = root / "fixture.zxp"
        fixture_package(package)
    env = dict(APPDATA=str(root / "roaming"), LOCALAPPDATA=str(root / "local"), ProgramFiles=str(programs))
    with patch.dict(os.environ, env), patch.object(plugins, "program_data", return_value=machine), \
         patch.object(plugins, "cli_path", return_value=cli), patch.object(plugins, "signed_package", return_value=package), \
         patch.object(plugins, "exe_version", side_effect=lambda f: versions[f.relative_to(programs).as_posix()]):
        assert plugins.detect() == dict(resolve="21.0.0.20", utility="21.0.0.20", premiere="26.2.2")
        assert all(v is None for v in plugins.detect(root / "empty").values())
        for key in plugins.LABELS:
            assert plugins.status(key) == "Not installed"
            plugins.apply(key, "install")
            assert plugins.status(key) == "Installed v" + plugins.__version__
            target = plugins.destination(key)
            assert target.is_relative_to(root)
            if key == "resolve":
                assert (target / native.name).read_bytes() == native.read_bytes()
                manifest = ET.parse(target / "manifest.xml").find("Plugin")
                assert manifest.findtext("Id") == "com.synco.resolve"
                assert all(manifest.findtext(k) for k in ("Name", "Description", "Version", "FilePath"))
                assert json.loads((target / "package.json").read_text())["main"] == manifest.findtext("FilePath")
                assert png_size(target / "Synco.png") == (256, 256)
                ico = (target / "Synco.ico").read_bytes()
                reserved, kind, count = struct.unpack_from("<HHH", ico)
                assert (reserved, kind) == (0, 1)
                sizes = set()
                for index in range(count):
                    width, height, _, _, _, _, length, offset = struct.unpack_from("<BBBBHHII", ico, 6 + 16 * index)
                    assert width == height and length and ico[offset:offset + 8] == b"\x89PNG\r\n\x1a\n"
                    sizes.add(width or 256)
                    if not width:
                        assert ico[offset:offset + length] == (target / "Synco.png").read_bytes()
                assert sizes == {16, 24, 32, 48, 64, 128, 256}
                native.rename(native.with_suffix(".bak"))
                try:
                    plugins.apply(key, "install")
                    raise AssertionError("Missing SDK accepted")
                except FileNotFoundError:
                    assert (target / "main.js").is_file()
                native.with_suffix(".bak").rename(native)
            if key == "premiere":
                manifest = ET.parse(target / "CSXS/manifest.xml").getroot()
                assert manifest.find(".//Host").get("Name") == "PPRO"
                assert manifest.find(".//RequiredRuntime").get("Name") == "CSXS"
                assert manifest.findtext(".//Menu") == "Synco" and manifest.findtext(".//Type") == "Panel"
                assert manifest.find(".//ExtensionList/Extension").get("Id") == manifest.find(".//DispatchInfoList/Extension").get("Id")
                icons = manifest.findall(".//UI/Icons/Icon")
                assert {icon.get("Type") for icon in icons} == {"Normal", "RollOver", "DarkNormal", "DarkRollOver"}
                for icon in icons:
                    file = target / icon.text
                    assert png_size(file) == (23, 23)
                    assert png_size(file.with_name(file.stem + "@2X.png")) == (46, 46)
                for tag in ("MainPath", "ScriptPath"):
                    assert (target / manifest.findtext(".//" + tag)).is_file()
            state = plugins.record()
            state["plugins"][key]["version"] = "0.0.1"
            (Path(env["LOCALAPPDATA"]) / "Synco/plugins.json").write_text(json.dumps(state), encoding="utf-8")
            assert plugins.status(key).startswith("Update available")
            plugins.apply(key, "install")
            assert plugins.record()["cli"] == str(cli)
            assert plugins.record()["plugins"][key]["version"] == plugins.__version__
            plugins.apply(key, "uninstall")
            assert not target.exists() and key not in plugins.record()["plugins"]
        app = QApplication.instance() or QApplication([])
        dialog = PluginDialog()
        dialog.show()
        app.processEvents()
        labels = " ".join(w.text() for w in dialog.findChildren(QLabel))
        assert "Premiere Pro" in labels and "DaVinci Resolve" in labels and len(dialog.rows) == 3
        state, install, remove = dialog.rows["premiere"]
        def finished():
            app.processEvents()
            return not dialog.busy
        install.click()
        until(finished)
        assert state.text().startswith("Installed v") and remove.isEnabled()
        remove.click()
        until(finished)
        assert state.text() == "Not installed" and install.isEnabled()
        state, install, _ = dialog.rows["resolve"]
        change = plugins.change_files
        denied = PermissionError(13, "Access denied", str(plugins.destination("resolve").parent))
        with patch.object(plugins, "change_files", side_effect=denied), \
             patch.object(plugins, "elevated_copy", side_effect=lambda action: change("resolve", action)) as helper, \
             patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No) as consent:
            install.click()
            until(finished)
            consent.assert_called_once()
            helper.assert_not_called()
            assert state.text() == "Not installed"
            consent.return_value = QMessageBox.StandardButton.Yes
            install.click()
            until(finished)
            helper.assert_called_once_with("install")
            assert state.text().startswith("Installed v")
        dialog.close()


def test_track_hints():
    infos = [dict(path=f"{i}.mp4", group=label, model=model) for i, (label, model) in enumerate((
        ("Sony A7", "A7"), ("Camera 1", None), ("Canon R5", "R5"), ("Camera 2", None)))]
    hints = {Path(info["path"]): "Video 1" for info in infos}
    hints[Path("2.mp4")] = hints[Path("3.mp4")] = "Video 2"
    service.apply_track_hints(infos, hints)
    assert [i["group"] for i in infos] == ["Sony A7", "Sony A7", "Canon R5", "Canon R5"]
    service.apply_track_hints(infos, dict.fromkeys(hints, "Video 1"))
    assert [i["group"] for i in infos] == ["Sony A7", "Video 1", "Canon R5", "Video 1"]


def test_device_xml(root):
    info = dict(has_audio=True, channels=2, duration=2, sample_rate=48000, fps=25)
    results = [dict(path=str(root / name), info=dict(info, has_video=video), group=device, start=start)
               for name, video, device, start in (("video.mp4", True, "Phone", 0),
                                                   ("20261118_204229.mp4", True, "Phone", 3),
                                                   ("sound.mp3", False, "Recorder", 0))]
    path, tracks = service.export_device_xml(results, root, "Cut - Synced", 25, {}, None)
    assert [(t["kind"], t["name"]) for t in tracks] == [("video", "Phone"), ("audio", "Recorder")]
    media = ET.parse(path).find("sequence/media")
    assert [clip.findtext("name") for clip in media.findall("video/track/clipitem")] == [
        "video.mp4", "20261118_204229.mp4"]
    assert media.findtext("audio/track/clipitem/name") == "sound.mp3"
    assert sum(len(media.findall(kind + "/track")) for kind in ("audio", "video")) == 2


def test_editors(node, base):
    script = r"""
    const assert = require("assert").strict;
    const fs = require("fs"), vm = require("vm");
    const editor = require("./plugins/resolve/com.synco.resolve/timeline");
    const media = path => ({GetClipProperty: key => { assert.equal(key, "File Path"); return path; }});
    const item = path => ({GetMediaPoolItem: () => media(path)});
    const writes = [], calls = [], renames = [], removed = [];
    const tracks = {video: [[item("C:/a.mov"), item("C:/b.mov")], []], audio: [[item("C:/A.mov")], [item("C:/s.wav")]]};
    function timeline(name, id, contents) {
        return {GetName: () => name, GetUniqueId: () => id,
            GetTrackCount: kind => contents[kind].length,
            GetItemListInTrack: (kind, n) => contents[kind][n-1]};
    }
    const original = timeline("Edit", "original", tracks);
    for (const method of ["SetTrackName", "SetName", "DeleteClips", "DeleteTrack", "AddTrack"]) {
        original[method] = () => { writes.push(method); throw Error("Unexpected edit on original"); };
    }
    original.DuplicateTimeline = name => { writes.push(name); return timeline(name, "copy", tracks); };
    const existing = [original, timeline("Edit - Synced", "first", tracks)];
    let fallback = "", current = original;
    const pool = {GetSelectedClips() {throw Error("GetSelectedClips: Error response (errorStr:No media item is selected.) (errorCode:2)");},
        GetCurrentFolder: () => ({GetClipList: () => [media("C:/x.wav")]}),
        ImportTimelineFromFile(file, options) {
            const {timelineName, importSourceClips} = options;
            assert.equal(file, "export.xml");
            calls.push([timelineName, importSourceClips]);
            if (fallback === "throw" && !importSourceClips) throw Error("Cannot relink");
            const t = timeline(timelineName, "new" + calls.length, fallback === "empty" && !importSourceClips ?
                {audio: [], video: []} : tracks);
            t.SetTrackName = (...args) => { renames.push(args); return true; };
            existing.push(t);
            return t;
        },
        DeleteTimelines: ([t]) => { assert.notEqual(t,original); removed.push(t); existing.splice(existing.indexOf(t),1); return true; }
    };
    const p = {GetUniqueId: () => "doc", GetName: () => "Project", GetMediaPool: () => pool,
        GetCurrentTimeline: () => current, GetTimelineCount: () => existing.length,
        GetTimelineByIndex: i => existing[i-1], SetCurrentTimeline: t => {current = t; return true;}};
    async function resolveTest() {
        await assert.rejects(editor.source(p,"selected"), /Select media clips in the Media Pool/);
        assert.deepEqual((await editor.source(p,"bin")).paths, ["C:/x.wav"]);
        const c = await editor.source(p,"timeline");
        assert.deepEqual(c.paths, ["C:/a.mov","C:/b.mov","C:/s.wav"]);
        assert.deepEqual(c.hints, {"C:/a.mov":"Video 1","C:/b.mov":"Video 1","C:/s.wav":"Audio 2"});
        const r = {timeline_path:"export.xml", clips:c.paths.map(path => ({path,start:0})),
            track_names:{video:["Camera"],audio:["Recorder"]}};
        const resolve = {OpenPage: page => { assert.equal(page, "edit"); return true; }};
        assert.match(await editor.importTimeline(p,resolve,c,r,false), /'Edit - Synced 2' with 3 clips on 4 tracks/);
        assert.deepEqual(writes, []);
        assert.deepEqual(calls, [["Edit - Synced 2",false]]);
        assert.deepEqual(renames, [["video",1,"Camera"],["audio",1,"Recorder"]]);
        await editor.restore(p,c);
        assert.equal(current,original);
        fallback = "empty";
        await editor.importTimeline(p,resolve,c,r,true);
        assert.deepEqual(writes, ["Edit - Original copy"]);
        assert.deepEqual(calls.slice(-2), [["Edit - Synced 3",false],["Edit - Synced 3",true]]);
        assert.equal(removed.length,1);
        fallback = "throw";
        await editor.importTimeline(p,resolve,c,r,false);
        assert.deepEqual(calls.slice(-2), [["Edit - Synced 4",false],["Edit - Synced 4",true]]);
        current = null;
        await assert.rejects(editor.source(p,"timeline"), /Open a timeline/);
        await assert.rejects(editor.importTimeline(p,resolve,{...c,project:"other"},r,true), /project changed/);
        assert.deepEqual(writes, ["Edit - Original copy"]);
    }
    function premiereTest() {
        function collection(items, count) { items[count] = items.length; return items; }
        const clip = (path,offline=false) => ({nodeId:path,type:1,isSequence:()=>false,
            isOffline:()=>offline,getMediaPath:()=>path});
        const a = clip("C:/a.mov"), b = clip("C:/sound.wav"), missing = clip("bad",true);
        const list = items => collection([{clips:collection(items.map(projectItem=>({projectItem})), "numItems")}], "numTracks");
        const seq = Object.freeze({name:"Cut",sequenceID:"a",videoTracks:list([a]),audioTracks:list([a,b,missing])});
        const bin = {name:"Synco",type:2,children:collection([],"numItems")};
        const root = {children:collection([],"numItems"),createBin(name) {assert.equal(name,"Synco");return bin;}};
        const project = {documentID:"p",rootItem:root,activeSequence:seq,
            getInsertionBin:()=>({children:collection([b],"numItems")}),
            sequences:collection([seq,{name:"Cut - Synced",sequenceID:"b"}],"numSequences"),
            importFiles(files, suppress, target, stills) {
                assert.equal(files[0],"C:/test.xml"); assert(suppress && !stills); assert.equal(target,bin);
                const imported = {...seq,sequenceID:"new",projectItem:{nodeId:"new",moveBin(dest){assert.equal(dest,bin);return 0;}}};
                this.sequences.push(imported); this.sequences.numSequences++; return true;
            },
            openSequence(id){assert.equal(id,"new");this.activeSequence=this.sequences[2];}
        };
        const app = {project,getProjectViewIDs:()=>["view"],getProjectFromViewID:()=>project,
            getProjectViewSelection:()=>[a]};
        const ctx = {app,ProjectItemType:{BIN:2}};
        vm.runInNewContext(fs.readFileSync("plugins/premiere/com.synco.premiere/synco.jsx","utf8"),ctx);
        const jsx = ctx.SyncoPanel;
        assert.equal(jsx.selection("timeline"),"ok\np\nCut\n1\nC%3A%2Fa.mov\tVideo%201\nC%3A%2Fsound.wav\tAudio%201");
        assert.match(jsx.selection("selected"), /a.mov/);
        assert.match(jsx.selection("bin"), /sound.wav/);
        app.getProjectViewSelection=()=>[missing];
        assert.match(jsx.selection("selected"), /Relink offline/);
        assert.match(jsx.openTimeline("p","C%3A%2Ftest.xml","Cut"), /'Cut - Synced 2' with 3 clips on 2 tracks/);
        assert.equal(seq.name,"Cut");
        project.activeSequence = null;
        assert.match(jsx.selection("timeline"), /Open a sequence/);
        app.project = null;
        assert.match(jsx.selection("selected"), /Open a Premiere project/);
    }
    resolveTest().then(premiereTest).catch(e => {console.error(e);process.exitCode=1;});
    """
    subprocess.run([node, "-e", script], cwd=base, check=True, timeout=10)


def test_sources(root):
    base = Path(__file__).parent
    for src in [*base.glob("synco_*.py"), base / "resolve/Synco Sync.py", base / "packaging/sign_premiere.py"]:
        py_compile.compile(str(src), cfile=str(root / (src.name + "c")), doraise=True)
    node = shutil.which("node")
    if node:
        test_editors(node, base)
        for src in (base / "plugins").rglob("*"):
            if src.suffix in (".js", ".jsx"):
                subprocess.run([node, "--check"], input=src.read_bytes(), check=True)
    else:
        script = (base / "plugins/premiere/com.synco.premiere/synco.jsx").read_text()
        assert script.count("{") == script.count("}")


def test_bundle(root, bundle):
    """Drive the shipped Node client, including on-demand launch of the frozen CLI."""
    cli = bundle / "synco-cli.exe"
    package = bundle / "plugins/premiere/Synco.zxp"
    with zipfile.ZipFile(package) as archive:
        plugins.check_package(archive)
        for name in plugins.SHARED:
            assert archive.read(name) == (plugins.ROOT / "plugins/shared" / name).read_bytes()
    env = dict(os.environ, LOCALAPPDATA=str(root / "bundle-user"), SYNCO_CACHE_DIR=str(root / "bundle-cache"),
               PATH=str(Path(os.environ["SystemRoot"]) / "System32"))
    folder = Path(env["LOCALAPPDATA"]) / "Synco"
    folder.mkdir(parents=True)
    (folder / "plugins.json").write_text(json.dumps({"cli": str(cli)}), encoding="utf-8")
    node = shutil.which("node")
    assert node, "The bundled panel smoke test requires Node"
    script = """
    const assert = require('assert');
    const processes = require('child_process');
    const spawn = processes.spawn;
    const children = [];
    processes.spawn = (...args) => {
        const child = spawn(...args);
        children.push(child);
        return child;
    };
    const service = require(process.argv[1]);
    const paths = process.argv.slice(2);
    async function complete(id) {
        for (let i = 0; i < 150; i++) {
            const job = await service.job(id);
            if (job.state === 'complete') return job.result;
            if (job.state === 'error') throw new Error(job.message);
            await new Promise(resolve => setTimeout(resolve, 100));
        }
        throw new Error('Frozen job timed out');
    }
    (async () => {
        const hints = Object.fromEntries(paths.map((p, i) => [p, "Audio " + (i + 1)]));
        const groups = await complete(await service.start('groups', {paths, hints}));
        assert.deepStrictEqual(groups.hints, hints);
        const id = await service.start('sync', {paths, groups: groups.groups, hints, layout: 'devices', format: 'xml'});
        const result = await complete(id);
        assert.strictEqual(await service.timeline(id), result.timeline_path);
        assert(require('fs').existsSync(result.timeline_path));
        assert(result.clips.every(c => c.start !== null));
        assert.strictEqual(children.length, 1);
    })().catch(error => { console.error(error); process.exitCode = 1; })
        .finally(() => children.forEach(child => child.kill()));
    """
    subprocess.run([node, "-e", script, bundle / "plugins/shared/service.js",
                    root / "Recorder/Recorder.wav", root / "Camera/Camera.wav"],
                   env=env, cwd=root, check=True, timeout=45)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--bundle", type=Path)
    args = parser.parse_args()
    started = time.monotonic()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        test_track_hints()
        test_device_xml(root)
        test_sources(root)
        test_service(root)
        test_install(root)
        if args.bundle:
            test_bundle(root, args.bundle.resolve())
    print(f"Runtime {time.monotonic() - started:.2f} s")
    print("ALL OK")

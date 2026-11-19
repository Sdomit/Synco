"""Offline editor integration tests. Never install to a real editor or contact a live project."""
import argparse
import contextlib
import http.client
import io
import json
import os
import py_compile
import shutil
import subprocess
import sys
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
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox
import synco_plugins as plugins
import synco_service as service
import synco_tools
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
        def run_cli(option):
            with patch.object(sys, "argv", ["synco-cli", "plugins", option]):
                assert synco_tools.main() == 0

        with patch.object(plugins, "elevated_copy", side_effect=AssertionError("Unexpected elevation")):
            run_cli("--install-detected")
            assert all(plugins.status(k).startswith("Installed") for k in plugins.LABELS)
            with patch.object(plugins, "cli_path", return_value=root / "another/synco-cli.exe"):
                run_cli("--uninstall-all")
            assert all(plugins.destination(k).exists() for k in plugins.LABELS)
            run_cli("--uninstall-all")
            assert not any(plugins.destination(k).exists() for k in plugins.LABELS)
            change = plugins.change_files
            def deny_panel(key, action):
                if key == "resolve":
                    raise PermissionError(13, "Access denied", str(plugins.destination(key).parent))
                change(key, action)
            with patch.object(plugins, "change_files", side_effect=deny_panel), contextlib.redirect_stdout(io.StringIO()) as log:
                run_cli("--install-detected")
            assert "Plugins > Install editor plugins" in log.getvalue()
            assert set(plugins.record()["plugins"]) == {"utility", "premiere"}
            run_cli("--uninstall-all")
            with patch.object(plugins, "detect", return_value=dict(resolve=None, utility=None, premiere="25.2")):
                run_cli("--install-detected")
            assert not plugins.record()["plugins"]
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


def test_uninstall_cleanup(root):
    local = root / "cleanup"
    cache = local / "Synco/cache"
    cache.mkdir(parents=True)
    entry = cache / ("a" * 40 + ".audio.npy")
    project = cache / "my project.synco"
    entry.write_bytes(b"cached audio")
    project.write_bytes(b"user project")

    class TestSettings(QSettings):
        def __init__(self, *args):
            super().__init__(str(local / "settings.ini"), QSettings.Format.IniFormat)

    settings = TestSettings()
    settings.setValue("cacheGB", 5)
    settings.sync()
    with patch.dict(os.environ, LOCALAPPDATA=str(local)), patch("PySide6.QtCore.QSettings", TestSettings), \
         patch.object(sys, "argv", ["synco-cli", "--clear-cache-settings"]):
        assert synco_tools.main() == 0
    assert not entry.exists() and project.read_bytes() == b"user project"
    assert not TestSettings().contains("cacheGB")


def test_sources(root):
    base = Path(__file__).parent
    for src in [*base.glob("synco_*.py"), base / "resolve/Synco Sync.py", base / "packaging/sign_premiere.py"]:
        py_compile.compile(str(src), cfile=str(root / (src.name + "c")), doraise=True)
    node = shutil.which("node")
    if node:
        for src in (base / "plugins").rglob("*"):
            if src.suffix in (".js", ".jsx"):
                subprocess.run([node, "--check"], input=src.read_bytes(), check=True)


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
        const groups = await complete(await service.start('groups', {paths}));
        const id = await service.start('sync', {paths, groups: groups.groups, format: 'xml'});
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
        test_sources(root)
        test_service(root)
        test_install(root)
        test_uninstall_cleanup(root)
        if args.bundle:
            test_bundle(root, args.bundle.resolve())
    print(f"Runtime {time.monotonic() - started:.2f} s")
    print("ALL OK")

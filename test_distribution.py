# SPDX-License-Identifier: GPL-3.0-or-later
import argparse
import contextlib
import io
import json
import os
import runpy
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import Mock, patch

import synco_core as core
import synco_update
from test_formats import make_media
from test_synco import gui
from PySide6.QtCore import QCoreApplication, QEvent, QUrl
from PySide6.QtGui import QDesktopServices, QImage
from PySide6.QtWidgets import QApplication, QCheckBox, QDialog, QLineEdit, QPushButton, QToolBar

utility = runpy.run_path(str(Path(__file__).parent / "resolve/Synco Sync.py"))


def test_updates():
    feed, download = "https://updates.example.test/feed", "https://updates.example.test/release"
    release = dict(version="0.10.0", url=download, notes="Release notes")
    with patch.object(synco_update, "urlopen") as fetch, gui() as window:
        def configure(dialog):
            toggle = next(box for box in dialog.findChildren(QCheckBox) if box.text() == "Check for updates")
            field = next(box for box in dialog.findChildren(QLineEdit) if not box.isEnabled() and not box.text())
            assert not toggle.isChecked()
            toggle.click()
            assert field.isEnabled()
            field.setText(feed)
            return QDialog.Accepted

        with patch("synco_app.threading.Thread") as thread:
            window.check_updates()
            window.settings.setValue("updateUrl", feed)
            window.check_updates()
            window.settings.setValue("checkUpdates", True)
            window.settings.setValue("updateUrl", "")
            window.check_updates()
            thread.assert_not_called()
        window.settings.remove("checkUpdates")
        with patch.object(QDialog, "exec", configure):
            window.preferences()
        assert window.settings.value("updateUrl") == feed and window.settings.value("checkUpdates", type=bool)
        caller = threading.get_ident()

        def response(url, timeout):
            assert threading.get_ident() != caller and (url, timeout) == (feed, 5)
            return io.BytesIO(json.dumps(release).encode())

        fetch.side_effect = response
        with patch.object(QDesktopServices, "openUrl") as open_page:
            window.check_updates()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                QApplication.processEvents()
                banner = next((bar for bar in window.findChildren(QToolBar)
                               if bar.windowTitle() == "Update available"), None)
                if banner and banner.isVisible():
                    break
                time.sleep(.005)
            assert banner and banner.isVisible()
            fetch.assert_called_once_with(feed, timeout=5)
            open_page.assert_not_called()
            buttons = {b.text(): b for b in banner.findChildren(QPushButton)}
            buttons["Download"].click()
            open_page.assert_called_once_with(QUrl(download))
            buttons["Dismiss"].click()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
            assert all(b.windowTitle() != "Update available" for b in window.findChildren(QToolBar))
    for record in (dict(release, version="0.0.9"), dict(release, version=core.__version__),
                   dict(release, version="bad"), dict(release, url="file:///app.exe"), {}):
        with patch.object(synco_update, "urlopen", return_value=io.BytesIO(json.dumps(record).encode())):
            assert synco_update.check_update(feed, core.__version__) is None
    with patch.object(synco_update, "urlopen", side_effect=TimeoutError), patch.object(synco_update.logging, "getLogger") as log:
        assert synco_update.check_update(feed, core.__version__) is None
        log.return_value.warning.assert_called_once()


def fake_pool(paths):
    pool = Mock()
    items = [Mock() for _ in paths]
    for item, path in zip(items, paths):
        item.GetClipProperty.return_value = str(path)
    pool.GetCurrentFolder.return_value.GetClipList.return_value = items
    pool.GetSelectedClips.return_value = []
    return pool, items


def test_resolve(root):
    paths = [root / cam / "take.wav" for cam in ("A", "B")]
    for path in paths:
        path.parent.mkdir()
        path.touch()
    pool, items = fake_pool([*paths, paths[0], "", root / "offline.mov"])
    editor = utility["editor"]
    current = Mock()
    current.GetMediaPool.return_value = pool
    current.GetCurrentTimeline.return_value = None
    source = editor.read_source(current, "bin")
    assert source["paths"] == list(map(str, [*paths, root / "offline.mov"]))
    assert source["warnings"] == ["Skipped 1 items without source media."]
    assert all(i.GetClipProperty.call_args.args == ("File Path",) for i in items)
    pool.GetSelectedClips.return_value = [items[1]]
    assert editor.read_source(current, "selected")["paths"] == [str(paths[1])]
    resolve = Mock()
    project = resolve.GetProjectManager.return_value.GetCurrentProject
    project.return_value = None
    with contextlib.redirect_stdout(io.StringIO()) as log:
        assert utility["run"](resolve) is None
        project.return_value = current
        unavailable = Mock()
        unavailable.UIDispatcher.side_effect = RuntimeError("UIManager unavailable")
        assert utility["run"](resolve, bmd=unavailable) is None
        assert "Using timeline source in the console" in log.getvalue()
    assert "Open a Resolve project" in log.getvalue() and "Open a timeline" in log.getvalue()


def live_import(file):
    try:
        resolve = utility["connect"]()
    except (ImportError, OSError, RuntimeError, SystemError) as exc:
        print(f"SKIP live Resolve import: {exc}")
        return
    if not resolve:
        print("SKIP live Resolve import: scripting API could not reach a running Resolve instance.")
        return
    manager = resolve.GetProjectManager()
    name = "Synco test " + uuid.uuid4().hex
    project = manager.GetCurrentProject()
    created = project is None
    if created:
        project = manager.CreateProject(name)
    assert project
    pool = project.GetMediaPool()
    folder, previous = pool.GetCurrentFolder(), project.GetCurrentTimeline()
    scratch = pool.AddSubFolder(folder, name)
    assert scratch
    try:
        assert pool.SetCurrentFolder(scratch)
        assert pool.ImportTimelineFromFile(str(file), {"timelineName": name})
        print("Live Resolve FCPXML import OK")
    finally:
        if previous:
            project.SetCurrentTimeline(previous)
        pool.SetCurrentFolder(folder)
        assert pool.DeleteFolders([scratch])
        if created:
            assert manager.CloseProject(project) and manager.DeleteProject(name)


def smoke(bundle, root, results):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "QT_", "SYNCO_"))}
    env.update(PATH=str(Path(os.environ["SystemRoot"]) / "System32"), LOCALAPPDATA=str(root),
               QT_QPA_PLATFORM="offscreen", SYNCO_CACHE_DIR=str(root / "cache"))
    for name in ("python", "ffmpeg", "ffprobe"):
        assert not shutil.which(name, path=env["PATH"])

    def launch(exe, args):
        started = time.monotonic()
        p = subprocess.run([bundle / exe, *args], cwd=root, env=env, capture_output=True, timeout=90)
        assert p.returncode == 0, (p.returncode, p.stdout[-1200:], p.stderr[-1200:])
        print(f"{exe} {args[0]} OK ({time.monotonic() - started:.2f} s)")

    shot = root / "demo.png"
    launch("Synco.exe", ["--demo-screenshot", shot])
    image = QImage(str(shot))
    assert (image.width(), image.height()) == (1440, 920)
    paths = [r["path"] for r in results]
    xml = root / "sync.xml"
    launch("synco-cli.exe", ["-o", xml, "--no-cache", *paths])
    items = ET.parse(xml).findall(".//clipitem")
    starts = {item.findtext("name"): int(item.findtext("start")) for item in items}
    assert starts == {Path(p).name: n for p, n in zip(paths, (30, 300, 120, 0))}, starts
    launch("synco-cli.exe", ["--format", "otio,aaf", "--out", root, *paths])
    assert next(root.glob("*.otio")).stat().st_size and next(root.glob("*.aaf")).stat().st_size
    resolve = Mock()
    project = resolve.GetProjectManager.return_value.GetCurrentProject.return_value
    pool, items = fake_pool(paths)
    project.GetMediaPool.return_value = pool
    project.GetName.return_value = "Test"
    project.GetCurrentTimeline.return_value = None
    project.GetTimelineCount.return_value = 0
    imported = Mock()
    imported.GetName.return_value = "Test - Synced"
    imported.GetTrackCount.side_effect = {"video": 1, "audio": 0}.__getitem__
    timeline_items = [Mock() for item in items]
    for item, media in zip(timeline_items, items):
        item.GetMediaPoolItem.return_value = media
    imported.GetItemListInTrack.return_value = timeline_items
    def inspect(path, options):
        assert options == {"timelineName": "Test - Synced", "importSourceClips": False}
        sequence = ET.parse(path).find("sequence")
        assert sequence.findtext("name") == "Test - Synced"
        assert len(sequence.findall("media/*/track/clipitem")) == len(paths)
        return imported
    pool.ImportTimelineFromFile.side_effect = inspect
    # Capture just the service this test launches so it can release its temporary state.
    launched = []
    popen = subprocess.Popen
    def start(*args, **kwargs):
        child = popen(*args, **kwargs)
        launched.append(child)
        return child
    with patch.dict(os.environ, env, clear=True), patch.object(subprocess, "Popen", side_effect=start):
        try:
            assert utility["run"](resolve, bundle, mode="bin").startswith("Created timeline")
            project.SetCurrentTimeline.assert_called_once_with(imported)
            resolve.OpenPage.assert_called_once_with("edit")
            assert utility["run"](resolve, bundle, mode="selected") is None
            pool.ImportTimelineFromFile.assert_called_once()
        finally:
            for child in launched:
                child.terminate()
                child.wait(timeout=10)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--bundle", type=Path)
    # ponytail: opt-in; loading fusionscript.dll can crash Python and the check edits the live Resolve project
    parser.add_argument("--live-resolve", action="store_true")
    args = parser.parse_args()
    started = time.monotonic()
    test_updates()
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        test_resolve(root)
        results = make_media(root)
        timeline = root / "live.fcpxml"
        core.export_fcpxml(results, timeline, 30000 / 1001)
        if args.live_resolve:
            live_import(timeline)
        else:
            print("SKIP live Resolve import (run with --live-resolve while Resolve is open)")
        if args.bundle:
            smoke(args.bundle.resolve(), root, results)
    print(f"Runtime {time.monotonic() - started:.2f} s")
    print("ALL OK")

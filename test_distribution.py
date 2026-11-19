# SPDX-License-Identifier: GPL-3.0-or-later
import argparse
import contextlib
import io
import json
import os
import re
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
from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices, QImage
from PySide6.QtWidgets import QApplication, QCheckBox, QDialog, QLabel, QMenu, QPlainTextEdit, QPushButton, QToolBar
from synco_app import AboutDialog

utility = runpy.run_path(str(Path(__file__).parent / "resolve/Synco Sync.py"))


def test_author_metadata():
    base = Path(__file__).resolve().parent
    citation = (base / "CITATION.cff").read_text(encoding="utf-8")
    funding = (base / ".github/FUNDING.yml").read_text(encoding="utf-8")
    expected = {"cff-version": "1.2.0", "title": "Synco", "version": core.__version__,
                "repository-code": "https://github.com/Sdomit/Synco", "url": "https://www.sarmaddomit.com/",
                "license": "GPL-3.0-or-later"}
    try:
        import yaml
    except ImportError:
        assert funding.strip() == "ko_fi: sarmaddomit"
        for key, value in expected.items():
            assert f"{key}: {value}" in citation.replace('"', "").splitlines()
        assert "  - given-names: Sarmad\n    family-names: Domit" in citation
    else:
        assert yaml.safe_load(funding) == {"ko_fi": "sarmaddomit"}
        data = yaml.safe_load(citation)
        assert {key: data[key] for key in expected} == expected
        author, = data["authors"]
        assert (author["given-names"], author["family-names"]) == ("Sarmad", "Domit")


def test_about():
    with gui() as window:
        help_menu = next(menu for menu in window.menuBar().findChildren(QMenu) if menu.title() == "&Help")
        actions = {action.text(): action for action in help_menu.actions()}
        with patch.object(QDesktopServices, "openUrl") as open_url:
            for name, url in (("Report an issue...", "https://github.com/Sdomit/Synco/issues"),
                              ("Support Synco on Ko-fi...", "https://ko-fi.com/sarmaddomit")):
                actions[name].trigger()
                open_url.assert_called_with(QUrl(url))
        with patch.object(QDialog, "exec", QDialog.show):
            actions["About Synco"].trigger()
            about = window.findChild(AboutDialog)
            assert about.isVisible()
            labels = [label for label in about.findChildren(QLabel) if label.isVisible()]
            assert any(not label.pixmap().isNull() for label in labels)
            assert {f"Synco {core.__version__}", "by Sarmad Domit",
                    "Technical Operations & Workflow Automation Specialist"} <= {label.text() for label in labels}
            links = {url for label in labels if label.openExternalLinks()
                     for url in re.findall(r'href="([^"]+)"', label.text())}
            assert links == {"https://www.sarmaddomit.com/", "https://github.com/Sdomit",
                             "https://linkedin.com/in/sarmad-domit", "https://sarmaddomit.artstation.com/",
                             "https://instagram.com/call.me.sarmad", "https://ko-fi.com/sarmaddomit",
                             "https://github.com/Sdomit/Synco/issues"}
            licence = next(label for label in labels if "GPL-3.0-or-later" in label.text())
            assert "Third-party notices" in licence.text()
            urls = re.findall(r'href="([^"]+)"', licence.text())
            assert [Path(QUrl(url).toLocalFile()).name for url in urls] == ["LICENSE", "THIRD_PARTY_NOTICES.txt"]
            for url in urls:
                licence.linkActivated.emit(url)
                viewer = next(dialog for dialog in about.findChildren(QDialog) if dialog.isVisible())
                contents = (Path(__file__).parent / viewer.windowTitle()).read_text(encoding="utf-8")
                assert viewer.findChild(QPlainTextEdit).toPlainText() == contents
                viewer.close()


@patch.object(core, "__version__", "0.1.1")
def test_updates():
    import hashlib
    from PySide6.QtCore import Qt

    binary = b"Windows installer fixture"
    sha = hashlib.sha256(binary).hexdigest()
    def record(tag, preview=False, draft=False):
        name = f"Synco-{tag[1:]}-Setup.exe"
        base = f"{synco_update.REPO}/releases"
        def asset(filename):
            return dict(name=filename, state="uploaded", size=len(binary),
                        browser_download_url=f"{base}/download/{tag}/{filename}")
        return dict(tag_name=tag, prerelease=preview, draft=draft, html_url=f"{base}/tag/{tag}",
                    assets=[dict(asset(name), digest="sha256:" + sha), asset("SHA256SUMS.txt")])

    key = synco_update.version_number
    assert key("v1.10.0") > key("1.9.99") and key("1.0.0+x") == key("1.0.0")
    assert key("1.0.0") > key("1.0.0-rc.2") > key("1.0.0-rc.1") > key("1.0.0-2")
    stable = record("v1.0.0")
    preview = record("v1.1.0-rc.1", True)
    for entry in (dict(stable, tag_name="v0.0.1"), preview, dict(stable, draft=True)):
        assert synco_update.release_info(entry, core.__version__, False) is None
    entries = [record("v3.0.0", draft=True), preview, stable]
    with patch.object(synco_update, "urlopen", return_value=io.BytesIO(json.dumps(entries).encode())) as fetch:
        assert synco_update.check_update(core.__version__, True)["version"] == "1.1.0-rc.1"
        fetch.assert_called_once_with(synco_update.API + "?per_page=100&page=1", timeout=5)

    def wait(predicate):
        deadline = time.monotonic() + 5
        while not predicate() and time.monotonic() < deadline:
            QApplication.processEvents()
            time.sleep(.005)
        assert predicate()

    main_thread = threading.get_ident()
    def get(url, timeout):
        assert threading.get_ident() != main_thread and timeout == 5
        assert url == synco_update.API + "/latest"
        return io.BytesIO(json.dumps(stable).encode())

    with patch.object(synco_update, "urlopen", side_effect=get) as fetch, gui() as window:
        def configure(dialog):
            boxes = {box.text(): box for box in dialog.findChildren(QCheckBox)}
            assert boxes["Check for updates automatically"].isChecked() and not boxes["Include pre-releases"].isChecked()
            boxes["Check for updates automatically"].click()
            return QDialog.Accepted
        with patch.object(QDialog, "exec", configure):
            window.preferences()
        window.check_updates()
        fetch.assert_not_called()
        window.settings.setValue("checkUpdates", True)
        import synco_plugins as plugins
        with patch.object(plugins, "status", return_value="Update available (v0.0.1)"), \
                patch.object(plugins, "record", return_value={}):
            window.startup_updates()
        assert "github.com" in window.statusBar().currentMessage()
        assert any(bar.windowTitle() == "Editor plugins" for bar in window.findChildren(QToolBar))
        wait(lambda: window.update_banner is not None and window.update_banner.isVisible())
        banner = window.update_banner
        assert window.toolBarArea(banner) == Qt.TopToolBarArea and banner.isVisible()
        buttons = {b.text(): b for b in banner.findChildren(QPushButton)}
        with patch.object(QDesktopServices, "openUrl") as open_page:
            buttons["Release notes"].click()
            open_page.assert_called_once_with(QUrl(stable["html_url"]))
        buttons["Later"].click()
        window.check_updates()
        fetch.assert_called_once()
        assert window.update_banner
        next(b for b in window.update_banner.findChildren(QPushButton) if b.text() == "Skip this version").click()
        window.check_updates()
        assert not window.update_banner
        window.settings.setValue("updateStable/time", int(time.time()) - synco_update.DAY)
        window.check_updates()
        wait(lambda: not window.checking_release)
        assert fetch.call_count == 2 and not window.update_banner
        window.settings.setValue("checkUpdates", False)
        window.check_updates(manual=True)
        wait(lambda: window.update_banner is not None)
        assert fetch.call_count == 3

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, LOCALAPPDATA=tmp), \
                patch("synco_app.os.startfile", create=True) as launch, patch("synco_app.QMessageBox.question") as ask:
            def installer_response(data):
                return lambda url, timeout: io.BytesIO(json.dumps(stable).encode() if "/tags/" in url else data)
            fetch.side_effect = installer_response(b"!" * len(binary))
            next(b for b in window.update_banner.findChildren(QPushButton) if b.text() == "Download and install").click()
            wait(lambda: window.download_cancel is None)
            assert "mismatch" in window.statusBar().currentMessage()
            ask.assert_not_called()
            launch.assert_not_called()
            assert not list(Path(tmp).rglob("*.exe"))
            fetch.side_effect = installer_response(binary)
            from PySide6.QtWidgets import QMessageBox
            ask.return_value = QMessageBox.Yes
            with patch.object(window, "close", return_value=True):
                window.download_update(synco_update.release_info(stable, core.__version__, False))
                wait(lambda: window.download_cancel is None)
            launch.assert_called_once()
            assert launch.call_args.args[0].read_bytes() == binary

    release = synco_update.release_info(stable, core.__version__, False)
    asset = release["assets"][release["name"]]
    asset["digest"] = None
    with tempfile.TemporaryDirectory() as tmp:
        folder, cancel = Path(tmp), threading.Event()
        sums = f"{sha}  {release['name']}\n".encode()
        for invalid_manifest in (b"", sums + sums, sums.replace(b"Setup.exe", b"wrong.exe")):
            with patch.object(synco_update, "urlopen", return_value=io.BytesIO(invalid_manifest)):
                try:
                    synco_update.download(release, folder, cancel, lambda n: None)
                    raise AssertionError("Accepted a missing or ambiguous checksum")
                except ValueError as exc:
                    assert "checksum" in str(exc)
        with patch.object(synco_update, "urlopen", side_effect=[io.BytesIO(sums), io.BytesIO(binary)]):
            path, expected = synco_update.download(release, folder, cancel, lambda n: None)
        path.write_bytes(b"replaced")
        try:
            with synco_update.verified_installer(path, expected):
                raise AssertionError("Modified installer passed verification")
        except ValueError:
            pass
        asset["digest"] = "sha256:" + sha
        with patch.object(synco_update, "urlopen", return_value=io.BytesIO(binary)):
            try:
                synco_update.download(release, folder, cancel, lambda n: cancel.set())
                raise AssertionError("Cancelled installer accepted")
            except InterruptedError:
                assert not list(folder.glob("*.part"))


def test_installer_upgrade(root):
    """Exercise the shipping ISS with a disposable identity, shortcuts and tiny CLI fixture."""
    candidates = [os.getenv("SYNCO_ISCC"), shutil.which("ISCC"),
                  *(str(Path(os.getenv(env, "")) / sub / "ISCC.exe") for env, sub in
                    (("LOCALAPPDATA", "Programs/Inno Setup 6"), ("ProgramFiles(x86)", "Inno Setup 6")))]
    compiler = next((p for p in candidates if p and Path(p).is_file()), None)
    if not compiler:
        print("SKIP installer upgrade (Inno Setup 6 ISCC.exe is missing)")
        return
    import ctypes
    import winreg
    project = Path(__file__).resolve().parent
    root.mkdir()
    install = root / "chosen folder"
    shortcuts = root / "shortcuts"
    payload = root / "dist/Synco"
    assets = root / "build/synco"
    scripts = root / "packaging"
    for folder in (payload, assets, scripts):
        folder.mkdir(parents=True)
    identity = "{" + str(uuid.uuid4()) + "}"
    uninstall_parent = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
    key = uninstall_parent + "\\" + identity + "_is1"
    # Windows backs this private HKCU with a file under the temporary test root.
    # Setup, Uninstall and these assertions share the hive without registering a
    # product in the desktop user's profile, even if the test is interrupted.
    hive = root / "hkcu.dat"
    def uninstall_keys():
        try:
            parent = winreg.OpenKey(hkcu, uninstall_parent,
                                    0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY)
        except FileNotFoundError:
            return set()
        with parent:
            return {winreg.EnumKey(parent, i) for i in range(winreg.QueryInfoKey(parent)[0])}

    def registration():
        try:
            with winreg.OpenKey(hkcu, key, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as handle:
                return winreg.QueryValueEx(handle, "DisplayVersion")[0]
        except FileNotFoundError:
            return None
    def run(*args):
        result = subprocess.run(args, capture_output=True, timeout=30)
        if result.returncode:
            log = root / "setup.log"
            detail = log.read_text(encoding="utf-8-sig", errors="replace")[-3500:] if log.exists() else ""
            raise AssertionError((args, result.returncode, result.stdout[-2000:], result.stderr[-2000:], detail))

    # Keep the production upgrade code, task rules, IDs across versions and shortcut names.
    # Redirect every shell-folder destination (including the fallback when reuse fails).
    template = (project / "packaging/synco.iss").read_text()
    assert template.splitlines().count("AppId={{#SyncoId}") == 1
    assert '#define SyncoId "{E2EF4072-80EB-4AFE-860F-42B100DAEF56}"' in template
    assert "UsePreviousPrivileges=yes" in template and "CloseApplications=yes" in template
    for constant, path in (("{autopf}", root / "fallback"), ("{autodesktop}", shortcuts / "desktop"),
                           ("{group}", shortcuts / "menu")):
        template = template.replace(constant, str(path))
    template = "\n".join(line for line in template.splitlines()
                         if not line.startswith(("SetupIconFile=", "WizardImageFile=", "WizardSmallImageFile=")))
    # Only the test installers redirect HKCU. All Inno registration, previous
    # directory selection, [InstallDelete] checks and unregistration run normally.
    template += r"""

function LoadTestHive(FileName: String; var Handle: THandle; Access, Options, Reserved: DWORD): Longint;
  external 'RegLoadAppKeyW@advapi32.dll stdcall';
function UseTestHive(Key, NewKey: THandle): Longint;
  external 'RegOverridePredefKey@advapi32.dll stdcall';

function RedirectTestUser: Boolean;
var
  Handle: THandle;
begin
  Result := (LoadTestHive('HIVE_FILENAME', Handle, $F003F, 0, 0) = 0) and
            (UseTestHive(HKEY_CURRENT_USER, Handle) = 0);
end;

function InitializeSetup: Boolean;
begin
  Result := RedirectTestUser;
end;

<event('InitializeUninstall')>
function InitializeTestUninstaller: Boolean;
begin
  Result := RedirectTestUser;
end;
""".replace("HIVE_FILENAME", str(hive).replace("'", "''"))
    iss = scripts / "synco.iss"
    iss.write_text(template, encoding="utf-8-sig")
    shutil.copyfile(project / "LICENSE", root / "LICENSE")
    source = root / "Fixture.cs"
    trace = root / "cli.log"
    source.write_text('using System.IO; class Fixture { static void Main(string[] args) { '
                      'File.AppendAllText(@"' + str(trace).replace('"', '""') +
                      '", string.Join(" ", args) + System.Environment.NewLine); } }')
    csc = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    run(csc, "/nologo", "/out:" + str(payload / "synco-cli.exe"), source)
    shutil.copyfile(payload / "synco-cli.exe", payload / "Synco.exe")
    ledger = scripts / "released-files.txt"
    ledger.write_text("")
    inventory = runpy.run_path(str(project / "packaging/installer_inventory.py"))["generate"]
    def build(version):
        (payload / "VERSION.txt").write_text(version)
        inventory(payload, ledger, assets / "obsolete.iss", record=True)
        run(compiler, "/Qp", "/DSyncoVersion=" + version, "/DSyncoId=" + identity, iss)
        return root / f"dist/Synco-{version}-Setup.exe"
    (payload / "old-only.dll").write_bytes(b"old")
    old = build("0.1.1")
    (payload / "old-only.dll").unlink()
    new = build("0.1.2-test")
    silent = ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-", "/LOG=" + str(root / "setup.log")]
    def uninstall():
        uninstaller = install / "unins000.exe"
        if uninstaller.is_file():
            run(uninstaller, *silent)
    hive_handle = ctypes.c_void_p()
    error = ctypes.windll.advapi32.RegLoadAppKeyW(str(hive), ctypes.byref(hive_handle),
                                                  winreg.KEY_ALL_ACCESS, 0, 0)
    if error:
        raise ctypes.WinError(error)
    hkcu = hive_handle.value
    try:
        # A volatile create in an empty hive makes all missing ancestors volatile.
        # Seed the stable Windows branch before Setup can create any shell keys.
        # Leave the product key for Inno to create on the first install.
        winreg.CreateKeyEx(hkcu, uninstall_parent, 0, winreg.KEY_WRITE | winreg.KEY_WOW64_64KEY).Close()
        assert not uninstall_keys()
        run(old, *silent, "/CURRENTUSER", "/DIR=" + str(install), "/TASKS=desktopicon,plugins")
        assert registration() == "0.1.1" and (install / "old-only.dll").is_file()
        assert trace.read_text().splitlines() == ["plugins --install-detected"]
        settings = install / "user-settings.ini"
        settings.write_text("preserve this")
        expected = set(shortcuts.rglob("*.lnk"))
        assert len(expected) == 3
        # Force per-user before Inno's startup callback redirects its registry.
        # Omit /DIR and /TASKS to exercise previous folder and task selection.
        run(new, *silent, "/CURRENTUSER")
        assert uninstall_keys() == {identity + "_is1"}
        assert registration() == "0.1.2-test" and (install / "VERSION.txt").read_text() == "0.1.2-test"
        assert [p.name for p in install.glob("unins*.exe")] == ["unins000.exe"]
        assert set(shortcuts.rglob("*.lnk")) == expected and not (install / "old-only.dll").exists()
        assert settings.read_text() == "preserve this" and not (root / "fallback/Synco").exists()
        assert trace.read_text().splitlines() == ["plugins --install-detected", "plugins --update-installed"]
        uninstall()
        deadline = time.monotonic() + 5
        while (install / "unins000.exe").exists() and time.monotonic() < deadline:
            time.sleep(.05)
        assert not uninstall_keys() and set(install.iterdir()) == {settings}
        assert settings.read_text() == "preserve this" and not list(shortcuts.rglob("*.lnk"))
        assert trace.read_text().splitlines()[-1] == "plugins --uninstall-all"
        print("Installer upgrade and uninstall OK")
    finally:
        try:
            if registration() is not None:
                uninstall()
        finally:
            winreg.CloseKey(hkcu)
            # The uninstaller's temporary child and Windows can briefly retain
            # the hive file after the uninstall entry and executable are gone.
            deadline = time.monotonic() + 10
            while True:
                try:
                    hive.unlink()
                    break
                except PermissionError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(.05)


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
    test_author_metadata()
    test_about()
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
        test_installer_upgrade(root / "upgrade")
    print(f"Runtime {time.monotonic() - started:.2f} s")
    print("ALL OK")

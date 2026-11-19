"""Install Synco's bundled editor integrations at the hosts' documented locations."""
import ctypes
from contextlib import suppress
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import synco_state
from synco_core import __version__

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
LABELS = {"resolve": "DaVinci Resolve Studio panel", "utility": "DaVinci Resolve Utility script",
          "premiere": "Adobe Premiere Pro panel"}
SHARED = ("index.html", "panel.css", "panel.js", "service.js")
RESOLVE_FILES = ("manifest.xml", "package.json", "main.js", "preload.js", "host.js", "timeline.js", "Synco.ico", "Synco.png")
PREMIERE_FILES = ("CSXS/manifest.xml", "host.js", "synco.jsx", "Synco.png", "Synco@2X.png", *SHARED)
SUPPORT = Path("Blackmagic Design/DaVinci Resolve/Support")


class PanelFolderPermission(PermissionError):
    """Writing Resolve's machine-wide integration folder requires Windows approval."""


def program_data():
    # CSIDL_COMMON_APPDATA. The elevated helper must resolve the machine location itself.
    buf = ctypes.create_unicode_buffer(32768)
    if ctypes.windll.shell32.SHGetFolderPathW(None, 0x23, None, 0, buf):
        raise OSError("Windows could not locate ProgramData")
    return Path(buf.value)


def destination(key):
    if key == "resolve":
        return program_data() / SUPPORT / "Workflow Integration Plugins/com.synco.resolve"
    roaming = Path(os.environ["APPDATA"])
    if key == "utility":
        return roaming / SUPPORT / "Fusion/Scripts/Utility/Synco Sync.py"
    if key == "premiere":
        return roaming / "Adobe/CEP/extensions/com.synco.premiere"
    raise ValueError("Unknown editor plugin")


def cli_path():
    return (Path(sys.executable).parent if getattr(sys, "frozen", False) else ROOT / "dist/Synco") / "synco-cli.exe"


def utility_files(script):
    support = script.parents[2] / "Synco"
    return {support / "synco_utility.py": ROOT / "resolve/synco_utility.py",
            support / "Synco.png": ROOT / "plugins/resolve/com.synco.resolve/Synco.png",
            script: ROOT / "resolve/Synco Sync.py"}


def signed_package():
    bundled = ROOT / "plugins/premiere/Synco.zxp"
    return bundled if bundled.is_file() else ROOT / "build/editor-plugins/Synco.zxp"


def exe_version(exe):
    lib = ctypes.windll.version
    size = lib.GetFileVersionInfoSizeW(str(exe), None)
    if size:
        buf = ctypes.create_string_buffer(size)
        ptr = ctypes.c_void_p()
        length = ctypes.c_uint()
        if (lib.GetFileVersionInfoW(str(exe), 0, size, buf) and
                lib.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(length))):
            words = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_uint32))
            major, minor = words[2], words[3]
            return f"{major >> 16}.{major & 65535}.{minor >> 16}.{minor & 65535}"
    return ""


def detect(program_files=None):
    root = Path(program_files or os.environ["ProgramFiles"])
    resolve = root / "Blackmagic Design/DaVinci Resolve/Resolve.exe"
    version = exe_version(resolve) if resolve.is_file() else None
    adobe = sorted((root / "Adobe").glob("Adobe Premiere Pro */Adobe Premiere Pro.exe"))
    versions = [exe_version(exe) or exe.parent.name.removeprefix("Adobe Premiere Pro ") for exe in adobe]
    return {"resolve": version, "utility": version, "premiere": ", ".join(versions) if versions else None}


def supported(key, version):
    return version is not None and (key != "premiere" or any(
        v.startswith("26.") or v == "2026" for v in version.split(", ")))


def manage_plugins(install, update_installed=False):
    action = "update" if update_installed else ("install" if install else "uninstall")
    if update_installed:
        keys = [key for key in LABELS if status(key).startswith("Update available")]
    elif install:
        editors = detect()
        keys = [key for key in ("premiere", "utility", "resolve") if supported(key, editors[key]) and not status(key).startswith("Installed")]
    else:
        # A portable copy or another installation may own the current integrations.
        state = record()
        keys = state["plugins"] if Path(state.get("cli", "")) == cli_path() else ()
    failed = False
    for key in keys:
        try:
            try:
                apply(key, action)
            except PanelFolderPermission:
                if not update_installed:
                    raise
                apply(key, action, elevated=True)
            past_tense = {"install": "installed", "update": "updated", "uninstall": "uninstalled"}[action]
            print(f"{LABELS[key]} {past_tense}.")
        except (PermissionError, FileNotFoundError) as exc:
            if key == "resolve" and install and not update_installed:
                print(f"{LABELS[key]} skipped ({exc}). It can be installed later from Plugins > Install editor plugins.")
            else:
                print(f"{LABELS[key]}: {exc}", file=sys.stderr)
                failed = True
        except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError, ET.ParseError, zipfile.BadZipFile) as exc:
            print(f"{LABELS[key]}: {exc}", file=sys.stderr)
            failed = True
    if update_installed and keys and not failed:
        folder = synco_state.directory()
        with synco_state.exclusive(folder / "plugins.lock"):
            state = record()
            state["updatedBy"] = __version__
            synco_state.write_json(folder / "plugins.json", state)
    return int(failed)


def record():
    try:
        return json.loads((synco_state.directory() / "plugins.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"plugins": {}}


def status(key):
    target = destination(key)
    state = record()
    previous = state["plugins"].get(key, {})
    if not target.exists() and (key != "utility" or not any(p.exists() for p in utility_files(target))):
        return "Not installed"
    version = None
    try:
        if key == "utility":
            marker = re.search(r'^PLUGIN_VERSION = "([^"]+)"$', target.read_text(encoding="utf-8-sig"), re.MULTILINE)
            version = marker[1] if marker else None
        elif key == "resolve":
            version = ET.parse(target / "manifest.xml").findtext("Plugin/Version")
        else:
            version = ET.parse(target / "CSXS/manifest.xml").getroot().get("ExtensionBundleVersion")
    except (OSError, UnicodeError, ET.ParseError):
        pass  # An incomplete installation still needs attention in the Plugins dialog.
    required = {"resolve": (*RESOLVE_FILES, *SHARED, "WorkflowIntegration.node"),
                "premiere": (*PREMIERE_FILES, "META-INF/signatures.xml"), "utility": ()}
    files = utility_files(target) if key == "utility" else (target / f for f in required[key])
    if (version == __version__ and previous.get("version") == version and
            state.get("cli") == str(cli_path()) and all(f.is_file() for f in files)):
        return "Installed v" + version
    return "Update available" + (" (v" + version + ")" if version else "")


def check_package(archive):
    files = archive.namelist()
    expected = set(PREMIERE_FILES) | {"META-INF/signatures.xml"}
    if (any(files.count(name) != 1 for name in expected) or
            any(name not in expected and not name.endswith("/") and name != "mimetype" for name in files)):
        raise ValueError("Incomplete or unexpected signed Premiere package contents")
    manifest = ET.fromstring(archive.read("CSXS/manifest.xml"))
    if manifest.get("ExtensionBundleId") != "com.synco.premiere" or manifest.get("ExtensionBundleVersion") != __version__:
        raise ValueError("Wrong Premiere package identity or version")
    signatures = ET.fromstring(archive.read("META-INF/signatures.xml"))
    if not signatures.findall(".//{http://www.w3.org/2000/09/xmldsig#}SignatureValue"):
        raise ValueError("Missing Adobe package signature")


def stage(key, staged):
    staged.mkdir()
    if key == "resolve":
        plugin = ROOT / "plugins/resolve/com.synco.resolve"
        native = program_data() / SUPPORT / "Developer/Workflow Integrations/Examples/SamplePlugin/WorkflowIntegration.node"
        if not native.is_file():
            raise FileNotFoundError("The Resolve Workflow Integrations SDK module is missing. Install Resolve Studio.")
        for name in RESOLVE_FILES:
            shutil.copyfile(plugin / name, staged / name)
        manifest = staged / "manifest.xml"
        tree = ET.parse(manifest)
        tree.find("Plugin/Version").text = __version__
        tree.write(manifest, encoding="utf-8", xml_declaration=True)
        package = staged / "package.json"
        metadata = json.loads(package.read_text(encoding="utf-8"))
        package.write_text(json.dumps(dict(metadata, version=__version__), indent=2), encoding="utf-8")
        for name in SHARED:
            shutil.copyfile(ROOT / "plugins/shared" / name, staged / name)
        page = staged / "index.html"
        page.write_bytes(page.read_bytes().replace(b"@SYNCO_VERSION@", __version__.encode("ascii")))
        shutil.copyfile(native, staged / native.name)
    else:
        with zipfile.ZipFile(signed_package()) as archive:
            check_package(archive)
            for name in (*PREMIERE_FILES, "META-INF/signatures.xml", "mimetype"):
                if name in archive.namelist():
                    out = staged / name
                    out.parent.mkdir(exist_ok=True)
                    out.write_bytes(archive.read(name))


def guard_location(target):
    for path in (target, *target.parents):
        try:
            attrs = path.lstat()
        except FileNotFoundError:
            continue
        if getattr(attrs, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT or path.is_symlink():
            raise ValueError("Plugin target contains a link: " + str(path))


def change_files(key, action):
    target = destination(key)
    if key == "utility":
        return change_utility(target, action)
    guard_location(target)
    if action == "uninstall" and not target.exists():
        return
    if target.exists():
        marker = target / ("manifest.xml" if key == "resolve" else "CSXS/manifest.xml")
        if not marker.is_file():
            raise ValueError(f"The folder {target} lacks a Synco manifest. Check it before replacing it.")
        manifest = ET.parse(marker).getroot()
        identity = manifest.findtext("Plugin/Id") if key == "resolve" else manifest.get("ExtensionBundleId")
        if identity != "com.synco." + key:
            raise ValueError("The existing folder belongs to another plugin.")
    target.parent.mkdir(parents=True, exist_ok=True)
    # Move a complete staged payload on the same volume. A locked editor file leaves the old plugin usable.
    with tempfile.TemporaryDirectory(prefix=".synco-", dir=target.parent, ignore_cleanup_errors=True) as directory:
        staged = Path(directory) / "new"
        backup = Path(directory) / "previous"
        if action == "install":
            stage(key, staged)
        if target.exists():
            target.rename(backup)
        try:
            if action == "install":
                staged.rename(target)
        except BaseException:
            if backup.exists():
                backup.rename(target)
            raise


def change_utility(script, action):
    files = utility_files(script)
    support = script.parents[2] / "Synco"
    cache = support / "__pycache__"
    if action == "uninstall":
        guard_location(cache)
        files.update(dict.fromkeys(cache.glob("synco_utility.*.pyc")))
    for path in files:
        guard_location(path)
        if path.exists() and not path.is_file():
            raise ValueError(f"Expected a plugin file at {path}")
    if action == "uninstall" and not any(path.exists() for path in files):
        return
    script.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".synco-", dir=script.parent, ignore_cleanup_errors=True) as tmp:
        stage = Path(tmp)
        backups, installed = {}, []
        if action == "install":
            for path, source in files.items():
                staged = stage / path.name
                if path == script:
                    code = source.read_text(encoding="utf-8")
                    start = code.index('PLUGIN_VERSION = "')
                    end = code.index("\n", start)
                    staged.write_text(code[:start] + f'PLUGIN_VERSION = "{__version__}"' + code[end:], encoding="utf-8")
                else:
                    shutil.copyfile(source, staged)
            support.mkdir(parents=True, exist_ok=True)
        try:
            for path in files:
                if path.exists():
                    backup = stage / (path.name + ".old")
                    path.rename(backup)
                    backups[path] = backup
                if action == "install":
                    (stage / path.name).rename(path)
                    installed.append(path)
        except BaseException:
            for path in reversed(installed):
                path.unlink()
            for path, backup in backups.items():
                backup.rename(path)
            raise
    if action == "uninstall":
        for folder in (cache, support):
            with suppress(OSError):
                folder.rmdir()  # Preserve any other files in the directory.


def panel_helper(args):
    if args not in (["install"], ["uninstall"]) or not getattr(sys, "frozen", False):
        raise ValueError("Expected a packaged Resolve panel copy or removal")
    change_files("resolve", args[0])
    return 0


def elevated_copy(action):
    # The executable path is data in an environment variable, never PowerShell source.
    cli = cli_path()
    command = ("$ErrorActionPreference='Stop'; $p=Start-Process -FilePath $env:SYNCO_COPY_CLI "
               "-ArgumentList @('--resolve-panel-helper',$env:SYNCO_COPY_ACTION) -Verb RunAs "
               "-WindowStyle Hidden -Wait -PassThru; exit $p.ExitCode")
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-Command", command], check=True,
                   env=dict(os.environ, SYNCO_COPY_CLI=str(cli), SYNCO_COPY_ACTION=action),
                   creationflags=subprocess.CREATE_NO_WINDOW)


def apply(key, action, elevated=False):
    if key not in LABELS or action not in ("install", "update", "uninstall") or elevated and key != "resolve":
        raise ValueError("Unknown plugin operation")
    cli = cli_path()
    if action != "uninstall" and not cli.is_file():
        raise FileNotFoundError("Open Synco.exe from the complete extracted release, including synco-cli.exe.")
    folder = synco_state.directory()
    with synco_state.exclusive(folder / "plugins.lock"):
        if action == "update":
            if not status(key).startswith("Update available"):
                return
            action = "install"
        state = record()
        previous = dict(state, plugins=state["plugins"].copy())
        if action == "uninstall":
            state["plugins"].pop(key, None)
        else:
            state.update(cli=str(cli))
            state["plugins"][key] = dict(version=__version__, path=str(destination(key)))
        receipt = folder / "plugins.json"
        synco_state.write_json(receipt, state)
        try:
            if elevated:
                elevated_copy(action)
            else:
                change_files(key, action)
        except BaseException as exc:
            synco_state.write_json(receipt, previous)
            if key == "resolve" and not elevated and isinstance(exc, PermissionError):
                denied = Path(exc.filename) if exc.filename else None
                plugin_root = destination("resolve").parent
                if denied and (denied.is_relative_to(plugin_root) or denied == plugin_root.parent):
                    raise PanelFolderPermission(str(exc)) from exc
            raise

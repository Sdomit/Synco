import os
import shutil
import subprocess
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

root = Path(SPECPATH).parent
icon = Path(workpath) / "Synco.ico"
icon.parent.mkdir(parents=True, exist_ok=True)
subprocess.run([sys.executable, root / "packaging/make_icon.py", icon], check=True)

ffdir = os.environ.get("SYNCO_FFMPEG_DIR")
if not ffdir:
    installed = (Path(os.environ["LOCALAPPDATA"]) /
        "Microsoft/WinGet/Packages/Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe/ffmpeg-9.0.2-full_build/bin/ffmpeg.exe")
    ffdir = installed.parent if installed.is_file() else Path(shutil.which("ffmpeg") or installed).parent
media_tools = [(str(Path(ffdir) / name), ".") for name in ("ffmpeg.exe", "ffprobe.exe")]
data = [(str(root / "LICENSE"), "."), (str(root / "THIRD_PARTY_NOTICES.txt"), "."),
        (str(root / "resolve/Synco Sync.py"), "resolve"),
        (str(root / "resolve/synco_utility.py"), "resolve"),
        (str(root / "resolve/README.md"), "resolve")]
data += collect_data_files("opentimelineio")
data += [(str(root / "assets"), "assets"), (str(root / "plugins"), "plugins"),
         (str(root / "build/editor-plugins/Synco.zxp"), "plugins/premiere")]
for filename in ("LICENSE", "README.txt"):
    upstream = Path(ffdir).parent / filename
    if upstream.is_file():
        data.append((str(upstream), "licenses/ffmpeg"))
for package in ("opentimelineio", "pyaaf2", "numpy", "PySide6_Essentials", "PySide6_Addons"):
    data += copy_metadata(package)

unused = ("3DCore 3DAnimation 3DExtras 3DInput 3DLogic 3DRender Charts DataVisualization Designer "
          "Graphs GraphsWidgets HttpServer Pdf PdfWidgets Qml Quick Quick3D QuickControls2 QuickWidgets "
          "RemoteObjects Scxml Sql StateMachine Test WebChannel WebEngineCore WebEngineQuick WebEngineWidgets "
          "WebSockets Xml").split()
a = Analysis([str(root / "packaging/launcher.py")], pathex=[str(root)], datas=data + media_tools,
             hiddenimports=collect_submodules("opentimelineio.adapters") + collect_submodules("aaf2"),
             excludes=["PySide6.Qt" + name for name in unused] + ["tkinter", "matplotlib", "IPython", "scipy"])
# The virtual keyboard and PDF image reader pull in Qt Quick/QML and Qt PDF.
omit = {"qtvirtualkeyboardplugin.dll", "qt6virtualkeyboard.dll", "qt6quick.dll", "qpdf.dll", "qt6pdf.dll"}
a.binaries = [entry for entry in a.binaries if Path(entry[0]).name.lower() not in omit
              and not Path(entry[0]).name.lower().startswith("qt6qml")]
pyz = PYZ(a.pure)

def executable(name, console):
    return EXE(pyz, a.scripts, [], exclude_binaries=True, name=name, icon=str(icon),
               version=str(root / "packaging/version_info.txt"), console=console, upx=False, contents_directory=".")

gui = executable("Synco", False)
cli = executable("synco-cli", True)
COLLECT(gui, cli, a.binaries, a.datas, name="Synco", upx=False)

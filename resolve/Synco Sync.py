# SPDX-License-Identifier: GPL-3.0-or-later
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

# Set this to the extracted folder containing synco-cli.exe.
SYNCO_INSTALL = Path(r"C:\Program Files\Synco")


def clip_paths(pool):
    selected = getattr(pool, "GetSelectedClips", None)
    clips = selected() if callable(selected) else None
    if not clips:
        folder = pool.GetCurrentFolder()
        clips = folder.GetClipList() if folder else []
    paths = []
    for clip in clips or []:
        path = clip.GetClipProperty("File Path")
        if path and Path(path).is_file():
            paths.append(Path(path))
    return list(dict.fromkeys(paths))


def group_paths(paths):
    groups = {}
    for path in paths:
        groups.setdefault(path.parent, []).append(path)
    return groups


def run(resolve, install=None):
    manager = resolve.GetProjectManager() if resolve else None
    project = manager.GetCurrentProject() if manager else None
    if not project:
        print("Synco: Open a Resolve project first.")
        return
    pool = project.GetMediaPool()
    groups = group_paths(clip_paths(pool))
    if not groups:
        print("Synco: No clips with accessible file paths in the selection or current folder.")
        return
    paths = []
    for folder, clips in groups.items():
        print(f"Synco: {folder} ({len(clips)} clips)", flush=True)
        paths.extend(str(p) for p in clips)
    cli = Path(install or SYNCO_INSTALL) / "synco-cli.exe"
    if install is None:
        record = Path(os.environ["LOCALAPPDATA"]) / "Synco/plugins.json"
        if record.is_file():
            cli = Path(json.loads(record.read_text(encoding="utf-8"))["cli"])
    if not cli.is_file():
        print(f"Synco: Set SYNCO_INSTALL at the top of the script. Could not find {cli}.")
        return
    with tempfile.TemporaryDirectory(prefix="Synco-") as tmp:
        manifest, timeline = Path(tmp) / "clips.json", Path(tmp) / "Synco.fcpxml"
        manifest.write_text(json.dumps(paths), encoding="utf-8")
        args = [str(cli), "--input-list", str(manifest), "-o", str(timeline), "--sequence", "Synco Sync"]
        with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              encoding="utf-8", errors="replace",
                              env=dict(os.environ, PYTHONIOENCODING="utf-8"),
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
            for line in proc.stdout:
                print(line.rstrip(), flush=True)
            code = proc.wait()
        # The CLI returns 2 when some inputs failed to read but others synced.
        if code not in (0, 2) or not timeline.is_file():
            print(f"Synco: No timeline to import (sync exited with code {code}).")
            return
        imported = pool.ImportTimelineFromFile(str(timeline), {"importSourceClips": False})
        if not imported:
            print("Synco: Resolve could not import the timeline.")
            return
        if project.SetCurrentTimeline(imported) and resolve.OpenPage("edit"):
            print("Synco: Opened the synced timeline on the Edit page.")
        else:
            print("Synco: Timeline imported. Open it from the Media Pool.")
        return imported


def connect():
    api = Path(os.environ.get("RESOLVE_SCRIPT_API") or Path(os.environ["PROGRAMDATA"]) /
               "Blackmagic Design/DaVinci Resolve/Support/Developer/Scripting")
    sys.path.append(str(api / "Modules"))
    import DaVinciResolveScript
    return DaVinciResolveScript.scriptapp("Resolve")


if __name__ == "__main__":
    try:
        run(globals().get("resolve") or connect())
    except (ImportError, OSError, RuntimeError, SystemError) as exc:
        print(f"Synco: {exc}")

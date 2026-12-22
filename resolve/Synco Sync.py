# SPDX-License-Identifier: GPL-3.0-or-later
"""Workspace > Scripts > Synco Sync. Resolve's Python only needs the standard library."""
import builtins
import html
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

here = (Path(__file__).resolve().parent if "__file__" in globals() else
        Path(os.environ["APPDATA"]) / "Blackmagic Design/DaVinci Resolve/Support/Fusion/Scripts/Utility")
# Keep the support files outside Scripts so Resolve lists only this menu entry.
support = here.parent.parent / "Synco"
if (here / "synco_utility.py").is_file():  # Source checkout or manual installation
    support = here
sys.path.insert(0, str(support))
try:
    import synco_utility as editor
finally:
    sys.path.pop(0)

# Optional overrides for a manual install or a Resolve edition without UIManager.
PLUGIN_VERSION = "0.1.3"
SYNCO_INSTALL = None
CONSOLE_SOURCE = "timeline"  # "timeline", "selected", or "bin"
CONSOLE_SEQUENCE = ""        # Default: current timeline/project name + " - Synced"
CONSOLE_DUPLICATE = False

MODES = ("timeline", "selected", "bin")


def sequence_name(text, source):
    name = text.strip() or source["name"]
    return name if text.strip() and name.casefold().endswith(" - synced") else name + " - Synced"


def finish(resolve, source, job, snapshot, duplicate):
    if job.cancelled.is_set() or snapshot["state"] == "cancelled":
        return "Cancelled"
    if snapshot["state"] == "error":
        return snapshot["message"]
    result = snapshot["result"]
    try:
        return editor.import_timeline(resolve, source, result, job.sequence, duplicate)
    except Exception as exc:
        raise editor.UtilityError(f"{exc} · Timeline: {result['timeline_path']}") from exc


def progress(snapshot, warnings):
    message = snapshot["message"]
    if snapshot.get("eta"):
        message += f" · {snapshot['eta']} s remaining"
    return " · ".join([message, *warnings])


def console(resolve, service, mode, sequence, duplicate):
    source = editor.read_source(editor.current_project(resolve), mode)
    job = editor.SyncJob(service, source, sequence_name(sequence, source))
    try:
        while True:
            snapshot = job.step()
            if snapshot["state"] not in ("queued", "running"):
                message = finish(resolve, source, job, snapshot, duplicate)
                print("Synco:", message, flush=True)
                return message
            print(f"Synco: {snapshot['done']}% · {progress(snapshot, job.warnings)}", flush=True)
            time.sleep(.25)
    except KeyboardInterrupt:
        job.cancelled.set()
        job.cancel_active()
        print("Synco: Cancelled", flush=True)


class Window:
    def __init__(self, resolve, service, ui, dispatcher):
        self.resolve, self.service, self.dispatcher = resolve, service, dispatcher
        self.job = self.pending = self.return_to = None
        self.timer = ui.Timer({"ID": "SyncoPoll", "Interval": 250, "SingleShot": False})
        if self.timer is None:
            raise editor.UtilityError("The Resolve UI timer is unavailable.")
        logo = support / "Synco.png"
        if not logo.is_file():
            logo = here.parent / "plugins/resolve/com.synco.resolve/Synco.png"
        header = '<b>Synco</b>'
        if logo.is_file():
            header = f'<img src="{html.escape(logo.as_posix())}" width="32" height="32"> &nbsp;' + header
        self.win = dispatcher.AddWindow({"ID": "SyncoSync", "WindowTitle": "Synco Sync",
                                         "Geometry": [200, 180, 420, 320]}, ui.VGroup([
            ui.Label({"Text": header}),
            ui.Label({"ID": "VersionNotice", "Text": "Synco was updated - reinstall the plugin from Synco > Plugins.", "Hidden": True}),
            ui.HGroup([ui.Label({"Text": "Source"}), ui.ComboBox({"ID": "Source"})]),
            ui.HGroup([ui.Label({"Text": "Sequence name"}), ui.LineEdit({"ID": "Sequence"})]),
            ui.HGroup([ui.Label({"Text": "Track layout"}), ui.ComboBox({"ID": "Layout"})]),
            ui.CheckBox({"ID": "Duplicate", "Text": "Duplicate original first"}),
            ui.HGroup([ui.Button({"ID": "Sync", "Text": "Sync"}), ui.Button({"ID": "Cancel", "Text": "Cancel"})]),
            ui.Label({"ID": "Progress", "Text": "0%"}),
            ui.Label({"ID": "Status", "Text": "Ready", "WordWrap": True}),
            ui.Button({"ID": "Back", "Text": "Back to original timeline", "Hidden": True}),
            ui.Label({"ID": "Author", "OpenExternalLinks": True,
                      "Text": '<small><a href="https://www.sarmaddomit.com/">Synco by Sarmad Domit</a></small>'})
        ]))
        self.items = self.win.GetItems()
        self.items["Source"].AddItems(["Current timeline", "Selected clips", "Current bin"])
        self.items["Layout"].AddItems(["One track per device", "All audio channels and lanes"])
        self.win.On.Sync.Clicked = self.sync
        self.win.On.Cancel.Clicked = self.cancel
        self.win.On.Back.Clicked = self.back
        self.win.On.SyncoSync.Close = lambda event: dispatcher.ExitLoop()
        self.win.On.Source.CurrentIndexChanged = self.refresh_source
        dispatcher.On.Timeout = self.poll
        self.controls(False)
        self.worker = ThreadPoolExecutor(max_workers=1)
        self.version_probe = self.worker.submit(service.probe)
        self.timer.Start()

    def refresh_source(self, event=None):
        try:
            project = editor.current_project(self.resolve)
            original = project.GetCurrentTimeline()
            base = original.GetName() if original else project.GetName()
            self.items["Sequence"].PlaceholderText = base + " - Synced"
            self.items["Duplicate"].Enabled = bool(original)
        except Exception:
            self.items["Sequence"].PlaceholderText = "Timeline name - Synced"
            self.items["Duplicate"].Enabled = False

    def controls(self, busy):
        for key in ("Source", "Sequence", "Layout", "Sync", "Back"):
            self.items[key].Enabled = not busy
        self.items["Cancel"].Enabled = busy
        if busy:
            self.items["Duplicate"].Enabled = False
        else:
            self.refresh_source()

    def status(self, text):
        # Labels accept HTML. Treat project names and service messages as plain text.
        self.items["Status"].Text = "<span>" + html.escape(text) + "</span>"

    def sync(self, event):
        if self.job:
            return
        self.items["Progress"].Text = "0%"
        try:
            source = editor.read_source(editor.current_project(self.resolve), MODES[self.items["Source"].CurrentIndex])
            name = sequence_name(self.items["Sequence"].Text, source)
            layout = ("devices", "all")[self.items["Layout"].CurrentIndex]
            self.duplicate = self.items["Duplicate"].Checked and bool(source["original"])
            self.source = source
            self.job = editor.SyncJob(self.service, source, name, layout)
            self.controls(True)
            self.status("Connecting to Synco…")
            self.pending = self.worker.submit(self.job.step)
            self.timer.Start()
        except Exception as exc:
            self.done()
            self.status(str(exc))

    def poll(self, event):
        if self.version_probe.done():
            version = self.service.version
            self.items["VersionNotice"].Hidden = not isinstance(version, str) or version == PLUGIN_VERSION
            if not self.job:
                self.timer.Stop()
        if not self.job or not self.pending.done():
            return
        try:
            snapshot = self.pending.result()
            self.items["Progress"].Text = f"{snapshot['done']}%"
            if snapshot["state"] in ("queued", "running"):
                self.status(progress(snapshot, self.job.warnings))
                self.pending = self.worker.submit(self.job.step)
                return
            message = finish(self.resolve, self.source, self.job, snapshot, self.duplicate)
            if snapshot["state"] == "complete" and not self.job.cancelled.is_set():
                self.return_to = self.source
                self.items["Back"].Hidden = not bool(self.return_to["original"])
            self.status(message)
        except Exception as exc:
            self.status(str(exc))
        self.done()

    def done(self):
        self.timer.Stop()
        self.pending = self.job = None
        self.controls(False)

    def cancel(self, event):
        if self.job:
            self.job.cancelled.set()
            self.items["Cancel"].Enabled = False
            self.status("Cancelling…")

    def back(self, event):
        try:
            editor.restore(self.resolve, self.return_to)
            self.items["Back"].Hidden = True
            self.status("Opened original timeline.")
        except Exception as exc:
            self.status(str(exc))

    def dispatch(self):
        try:
            self.dispatcher.RunLoop()
        finally:
            self.timer.Stop()
            if self.job:
                self.job.cancelled.set()
                # Ordered after any in-flight submit so even a late job ID is cancelled.
                self.worker.submit(self.job.cancel_active)
            self.worker.shutdown(wait=False)
            self.win.Hide()


def run(resolve, install=None, fusion=None, bmd=None, mode=CONSOLE_SOURCE, sequence=CONSOLE_SEQUENCE,
        duplicate=CONSOLE_DUPLICATE):
    try:
        service = editor.Service(install or SYNCO_INSTALL)
        if bmd is not None:
            try:
                ui = (fusion or resolve.Fusion()).UIManager
                if ui is None:
                    raise editor.UtilityError("Resolve did not provide UIManager.")
                window = Window(resolve, service, ui, bmd.UIDispatcher(ui))
                window.win.Show()
            except Exception as exc:
                print(f"Synco: UI unavailable ({exc}). Using {mode} source in the console.")
            else:
                return window.dispatch()
        return console(resolve, service, mode, sequence, duplicate)
    except Exception as exc:
        print(f"Synco: {exc}", flush=True)


def connect():
    api = Path(os.environ.get("RESOLVE_SCRIPT_API") or Path(os.environ["PROGRAMDATA"]) /
               "Blackmagic Design/DaVinci Resolve/Support/Developer/Scripting")
    sys.path.append(str(api / "Modules"))
    import DaVinciResolveScript
    return DaVinciResolveScript.scriptapp("Resolve")


if __name__ == "__main__":
    try:
        def host_object(name):
            return globals().get(name) or getattr(builtins, name, None)

        run(host_object("resolve") or connect(), fusion=host_object("fu") or host_object("fusion"),
            bmd=host_object("bmd"))
    except (ImportError, OSError, RuntimeError, SystemError) as exc:
        print(f"Synco: {exc}")

import ctypes
import os
import queue
import re
import subprocess
import sys
import threading
import tkinter as tk
import xml.etree.ElementTree as ET
from collections import Counter
from ctypes import wintypes
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter import font as tkfont

import synco_core


IDLE_HINT = ("Add one folder per camera plus the recorder audio. "
             "Clips in the same folder are treated as one camera.")
NO_POSITION = "Nothing to export - no clip has a sync position"
FPS_CHOICES = ("23.976", "24", "25", "29.97", "30", "50", "59.94", "60")


class Cancelled(Exception):
    pass


def last_error(error):
    return (str(error).strip() or type(error).__name__).splitlines()[-1]


def rate_text(fps):
    return f"{fps:.3f}".rstrip("0").rstrip(".")


def timecode(seconds, milliseconds=False):
    if milliseconds:
        seconds, fraction = divmod(round(seconds * 1000), 1000)
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    clock = f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{clock}.{fraction:03d}" if milliseconds else clock


class SyncoApp:
    def __init__(self, root):
        self.root = root
        self.clips = {}
        self.results = None
        self.events = queue.Queue()
        self.dropped = []
        self.busy = False
        self.cancel_event = threading.Event()
        self.syncing = False
        self.exported = False
        self.sort_reverse = {}
        self.fps = tk.StringVar(root, "Auto")
        self.sequence = tk.StringVar(root, "Synco Multicam")
        self.status = tk.StringVar(root, IDLE_HINT)
        self.detail = tk.StringVar(root)
        self.scale = root.winfo_fpixels("1i") / 96
        px = self.pixels

        root.title("Synco")
        root.geometry(f"{px(960)}x{px(550)}")
        root.minsize(px(720), px(380))
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.option_add("*Font", "{Segoe UI} 10")
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure(".", font=("Segoe UI", 10))
        style.configure("TButton", padding=(px(10), px(5)))
        style.configure("Treeview", rowheight=tkfont.Font(root=root, font=("Segoe UI", 10)).metrics("linespace") + 8)
        style.configure("Treeview.Heading", font=("Segoe UI", 10, "bold"))
        style.configure("Horizontal.TProgressbar", background="#2f6fde", troughcolor="#ecebe8")

        panel = ttk.Frame(root, padding=px(16))
        panel.pack(fill="both", expand=True)
        toolbar = ttk.Frame(panel)
        toolbar.pack(fill="x", pady=(0, px(12)))
        self.add_files_button = self.button(toolbar, "Add Files", self.add_files)
        self.add_folder_button = self.button(toolbar, "Add Folder", self.add_folder)
        self.remove_button = self.button(toolbar, "Remove Selected", self.remove_selected)
        self.clear_button = self.button(toolbar, "Clear", self.clear)
        self.cancel_button = self.button(toolbar, "Cancel", self.cancel_event.set)

        table = ttk.Frame(panel)
        table.rowconfigure(0, weight=1)
        table.columnconfigure(0, weight=1)
        columns = ("Name", "Folder", "Type", "Duration", "Start", "Confidence", "Group", "Status")
        self.tree = ttk.Treeview(table, columns=columns, show="headings", selectmode="extended", height=3)
        for column, width in zip(columns, (160, 120, 55, 80, 100, 96, 55, 205)):
            self.tree.heading(column, text=column, command=lambda col=column: self.sort_by(col))
            self.tree.column(column, width=px(width), minwidth=px(width // 2),
                             anchor="w" if column in columns[:2] else "center",
                             stretch=column == "Name")
        self.tree.tag_configure("bad", foreground="#b00020")
        self.tree.tag_configure("weak", foreground="#996000")
        scrollbar = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        self.placeholder = ttk.Label(self.tree, text=IDLE_HINT, wraplength=px(480), justify="center")
        self.placeholder.place(relx=0.5, rely=0.5, anchor="center")
        scrollbar.grid(row=0, column=1, sticky="ns")
        horizontal = ttk.Scrollbar(table, orient="horizontal", command=self.tree.xview)
        self.tree.configure(xscrollcommand=horizontal.set)
        horizontal.grid(row=1, column=0, sticky="ew")
        self.tree.bind("<<TreeviewSelect>>", self.selection_changed)
        self.tree.bind("<Delete>", lambda event: self.remove_button.invoke())
        self.tree.bind("<Control-a>", self.select_all)
        root.bind("<Return>", lambda event: self.sync_button.invoke())

        options = ttk.Frame(panel)
        ttk.Label(options, text="Sequence name").pack(side="left", padx=(0, px(6)))
        self.sequence_entry = ttk.Entry(options, textvariable=self.sequence, width=20)
        self.sequence_entry.pack(side="left", fill="x", expand=True, padx=(0, px(12)))
        ttk.Label(options, text="FPS").pack(side="left", padx=(0, px(6)))
        self.fps_box = ttk.Combobox(options, textvariable=self.fps, width=13, state="readonly",
                                    values=("Auto", *FPS_CHOICES))
        self.fps_box.pack(side="left", padx=(0, px(12)))
        self.sync_button = self.button(options, "Sync", self.sync)
        self.export_button = self.button(options, "Export XML", self.export)

        self.progress = ttk.Progressbar(panel, mode="determinate")
        self.status_label = ttk.Label(panel, textvariable=self.status, justify="left")
        self.status_label.pack(side="bottom", fill="x", pady=(px(6), 0))
        self.progress.pack(side="bottom", fill="x")
        options.pack(side="bottom", fill="x", pady=px(12))
        detail_label = ttk.Label(panel, textvariable=self.detail)
        detail_label.pack(side="bottom", fill="x")
        table.pack(fill="both", expand=True)

        def wrap_labels(event):
            width = max(1, event.width - px(32))
            self.status_label.configure(wraplength=width)
            detail_label.configure(wraplength=width)

        panel.bind("<Configure>", wrap_labels)
        self.update_controls()
        self.poll_timer = root.after(100, self.poll_events)
        root.bind("<Destroy>", self.stop_polling, add="+")
        root.bind("<Map>", self.enable_drops, add="+")

    def pixels(self, value):
        return round(value * self.scale)

    def select_all(self, event):
        self.tree.selection_set(self.tree.get_children())
        return "break"

    def selection_changed(self, event):
        selection = self.tree.selection()
        self.detail.set(self.clips[selection[0]]["path"] if selection else "")
        self.update_controls()

    def enable_drops(self, event):
        if event.widget != self.root or hasattr(self, "_drop_proc") or sys.platform != "win32":
            return
        try:
            shell = ctypes.windll.shell32
            user = ctypes.windll.user32
            hwnd, uint = wintypes.HWND, wintypes.UINT
            long_ptr, wparam, lparam = ctypes.c_ssize_t, ctypes.c_size_t, ctypes.c_ssize_t
            wndproc = ctypes.WINFUNCTYPE(long_ptr, hwnd, uint, wparam, lparam)
            subclass = user.SetWindowLongPtrW if ctypes.sizeof(hwnd) == 8 else user.SetWindowLongW
            subclass.argtypes = (hwnd, ctypes.c_int, long_ptr)
            subclass.restype = long_ptr
            forward = user.CallWindowProcW
            forward.argtypes = (long_ptr, hwnd, uint, wparam, lparam)
            forward.restype = long_ptr
            shell.DragAcceptFiles.argtypes = (hwnd, wintypes.BOOL)
            shell.DragAcceptFiles.restype = None
            query = shell.DragQueryFileW
            query.argtypes = (wintypes.HANDLE, uint, wintypes.LPWSTR, uint)
            query.restype = uint
            shell.DragFinish.argtypes = (wintypes.HANDLE,)
            shell.DragFinish.restype = None
            previous = {}

            @wndproc
            def receive(window, message, wp, lp):
                if message != 0x0233:
                    return forward(previous[window], window, message, wp, lp)
                try:
                    paths = []
                    for i in range(query(wp, 0xffffffff, None, 0)):
                        buf = ctypes.create_unicode_buffer(query(wp, i, None, 0) + 1)
                        if query(wp, i, buf, len(buf)):
                            paths.append(buf.value)
                    self.events.put(("drop", paths))
                except Exception:
                    pass
                finally:
                    shell.DragFinish(wp)
                return 0

            self._drop_proc = receive
            for window in (int(self.root.wm_frame(), 16), self.tree.winfo_id()):
                original = subclass(window, -4, ctypes.cast(receive, ctypes.c_void_p).value)
                if not original:
                    raise ctypes.WinError()
                previous[window] = original
                shell.DragAcceptFiles(window, True)
        except Exception:
            pass

    def stop_polling(self, event):
        if event.widget == self.root and self.poll_timer is not None:
            self.root.after_cancel(self.poll_timer)
            self.poll_timer = None

    def button(self, parent, text, command):
        button = ttk.Button(parent, text=text, command=command)
        button.pack(side="left", padx=(0, self.pixels(6)))
        return button

    def update_controls(self):
        for widget, enabled in (
            (self.add_files_button, True), (self.add_folder_button, True),
            (self.remove_button, bool(self.tree.selection())),
            (self.clear_button, bool(self.clips)), (self.sync_button, bool(self.clips)),
            (self.export_button, any(r["start"] is not None for r in self.results or ())),
            (self.sequence_entry, True), (self.fps_box, True),
        ):
            widget.state(["!disabled" if enabled and not self.busy else "disabled"])
        self.cancel_button.state(["!disabled" if self.busy and self.syncing else "disabled"])

    def start_worker(self, label, work, on_success, determinate=False):
        self.busy = True
        self.cancel_event.clear()
        self.status.set(label)
        self.progress.configure(mode="determinate" if determinate else "indeterminate",
                                maximum=100, value=0)
        if not determinate:
            self.progress.start(15)
        self.update_controls()

        def run():
            try:
                result = work()
            except Cancelled:
                self.events.put(("cancelled",))
            except Exception as exc:
                self.events.put(("error", str(exc) or type(exc).__name__))
            else:
                self.events.put(("done", on_success, result))

        threading.Thread(target=run, daemon=True).start()

    def poll_events(self):
        progress = None
        try:
            while True:
                try:
                    kind, *data = self.events.get_nowait()
                except queue.Empty:
                    break
                if kind == "drop":
                    self.dropped.extend(data[0])
                    continue
                if kind == "progress":
                    progress = data
                    continue
                progress = None
                self.busy = False
                cancelled = kind == "cancelled" or (self.syncing and self.cancel_event.is_set())
                self.syncing = False
                try:
                    self.progress.stop()
                    self.progress.configure(mode="determinate", value=0)
                    if cancelled:
                        if self.results is not None:
                            self.progress.configure(maximum=1, value=1)
                        self.status.set("Sync cancelled")
                    elif kind == "error":
                        self.status.set("Operation failed.")
                        messagebox.showerror("Synco", data[0], parent=self.root)
                    else:
                        callback, result = data
                        callback(result)
                except Exception as exc:
                    self.status.set("Operation failed.")
                    messagebox.showerror("Synco", str(exc) or type(exc).__name__, parent=self.root)
                finally:
                    self.update_controls()
            if progress is not None:
                done, total, message = progress
                self.progress.configure(maximum=max(1, total), value=done)
                self.status.set(message)
            if self.dropped and not self.busy:
                paths, self.dropped = self.dropped, []
                self.add_media(paths)
        finally:
            if self.poll_timer is not None:
                self.poll_timer = self.root.after(100, self.poll_events)

    def add_files(self):
        patterns = " ".join(f"*{ext}" for ext in sorted(synco_core.MEDIA_EXTS))
        paths = filedialog.askopenfilenames(parent=self.root, title="Add media files",
                                            filetypes=[("Media files", patterns)])
        if paths:
            self.add_media(paths)

    def add_folder(self):
        folder = filedialog.askdirectory(parent=self.root, title="Add media folder")
        if folder:
            self.add_media([folder])

    def add_media(self, paths, folder=None):
        seen = set(self.clips)

        def candidates(failures):
            for entry in ([folder] if folder is not None else paths):
                path = Path(entry)
                if path.is_dir():
                    group = os.path.abspath(path)
                    for directory, _, names in os.walk(path, onerror=lambda e: failures.append(last_error(e))):
                        for name in sorted(names, key=str.casefold):
                            yield Path(directory) / name, group
                else:
                    yield path, os.path.abspath(path.parent)

        def work():
            added, failures = [], []
            for path, group in candidates(failures):
                if path.suffix.lower() not in synco_core.MEDIA_EXTS:
                    continue
                try:
                    path = Path(os.path.abspath(path))
                except Exception as exc:
                    failures.append(f"{path.name}: {last_error(exc)}")
                    continue
                key = os.path.normcase(str(path))
                if key in seen:
                    continue
                seen.add(key)
                try:
                    info = synco_core.probe(str(path))
                except Exception as exc:
                    detail = last_error(exc).removeprefix(f"{path}: ")
                    failures.append(f"{path.name}: {detail}")
                    info = dict(path=str(path), error=detail)
                info["group"] = group
                added.append((key, info))
            return added, failures

        self.start_worker("Reading media…", work, self.media_added)

    def media_added(self, outcome):
        added, failures = outcome
        if added:
            if not self.confirm_discard():
                self.status.set("No new media added.")
                return
            self.invalidate_sync()
            for key, info in added:
                self.clips[key] = info
                self.tree.insert("", "end", iid=key)
                self.set_row(key, info)
            self.refresh_folders()
        summary = f"Added {len(added)} clip(s)." if added else "No new media added."
        if failures:
            summary = failures[0]
            if len(failures) > 1:
                summary += f" ... and {len(failures) - 1} more"
        self.status.set(summary)

    @staticmethod
    def row(info, start, confidence):
        path = Path(info["path"])
        kind = "Video" if info.get("has_video") else "Audio" if info.get("has_audio") else ""
        duration = timecode(info["duration"]) if "duration" in info else ""
        return path.name, "", kind, duration, start, confidence

    def set_row(self, key, info, result=None):
        result = result or {}
        start = result.get("start")
        component = result.get("component")
        score = result.get("confidence")
        confidence = ""
        tag = "bad"
        if start is not None:
            status, tag = "synced", "ok"
            if result.get("reference"):
                confidence = "reference"
            elif score is not None:
                weak = score < 2 * synco_core._CONFIDENCE_FLOOR
                tag = "weak" if weak else "ok"
                number = f"{score:.1f}".removesuffix(".0")
                confidence = f"{'weak' if weak else 'good'} {number}"
        elif "error" in result or "error" in info:
            error = result.get("error") or info.get("error") or "Unknown error"
            status = f"unreadable: {last_error(error)}"
        elif info.get("has_audio") is False:
            status = "no audio track"
        elif result.get("ambiguous"):
            status = "matches more than one place"
        elif result:
            status = "no match found"
        else:
            status, tag = "not synced", "ok"
        values = self.row(info, timecode(start, True) if start is not None else "", confidence)
        self.tree.item(key, tags=(tag,), values=(*values, component + 1 if component is not None else "", status))

    def sort_by(self, column):
        results = {os.path.normcase(os.path.abspath(r["path"])): r for r in self.results or ()}

        def value(key):
            if column == "Duration":
                return self.clips[key].get("duration")
            if column in ("Start", "Group", "Confidence"):
                field = "component" if column == "Group" else column.lower()
                return results.get(key, {}).get(field)
            return self.tree.set(key, column).casefold()

        rows = [(key, value(key)) for key in self.tree.get_children()]
        reverse = self.sort_reverse.get(column, False)
        for index, (key, _) in enumerate(sorted(rows, key=lambda row: (row[1] is None, row[1]),
                                                reverse=reverse)):
            self.tree.move(key, "", index)
        self.sort_reverse[column] = not reverse

    def refresh_folders(self):
        if not self.clips:
            self.placeholder.place(relx=0.5, rely=0.5, anchor="center")
            return
        self.placeholder.place_forget()
        groups = {info["group"] for info in self.clips.values()}
        try:
            root = os.path.commonpath(groups)
            labels = {group: os.path.relpath(group, root) for group in groups}
        except ValueError:  # Groups on different drives have no common root.
            labels = {}
        for key, info in self.clips.items():
            group = info["group"]
            label = labels.get(group, ".")
            self.tree.set(key, "Folder", (Path(group).name or group) if label == "." else label)

    def invalidate_sync(self):
        if self.results is not None:
            self.results = None
            self.exported = False
            self.update_auto_fps()
            for key, info in self.clips.items():
                self.set_row(key, info)
            self.progress.configure(value=0)

    def confirm_discard(self, closing=False):
        busy = closing and self.busy
        lines = ["An operation is in progress. Close Synco?"] if busy else []
        if self.results and (not closing or not self.exported):
            lines.append(f"This discards the current sync of {len(self.results)} clips.")
        return not lines or messagebox.askokcancel("Synco", "\n".join(lines), parent=self.root)

    def close(self):
        if self.confirm_discard(closing=True):
            self.cancel_event.set()
            self.root.destroy()

    def remove_selected(self):
        selected = self.tree.selection()
        if any(self.tree.set(key, "Start") for key in selected):
            self.exported = False
        self.tree.delete(*selected)
        for key in selected:
            del self.clips[key]
        if self.results is not None:
            removed = set(selected)
            self.results = [r for r in self.results
                            if os.path.normcase(os.path.abspath(r["path"])) not in removed] or None
            self.update_auto_fps()
        self.refresh_folders()
        self.status.set(f"Removed {len(selected)} clip(s)." if self.clips else IDLE_HINT)
        if self.results and not any(r["start"] is not None for r in self.results):
            self.status.set(NO_POSITION)
        self.update_controls()

    def clear(self):
        if not self.confirm_discard():
            return
        self.tree.delete(*self.clips)
        self.clips.clear()
        self.invalidate_sync()
        self.refresh_folders()
        self.status.set(IDLE_HINT)
        self.update_controls()

    def sync(self):
        groups = {info["path"]: info["group"] for info in self.clips.values()}
        self.syncing = True

        def progress(done, total, message):
            if self.cancel_event.is_set():
                raise Cancelled()
            self.events.put(("progress", done, total, message))

        self.start_worker("Syncing clips…", lambda: synco_core.sync(groups, progress=progress, groups=groups),
                          self.sync_finished, determinate=True)

    def sync_finished(self, results):
        self.results = results
        self.exported = False
        for result in results:
            key = os.path.normcase(os.path.abspath(result["path"]))
            info = dict(result.get("info") or self.clips[key], path=result["path"], group=result["group"])
            self.clips[key] = info
            self.set_row(key, info, result)
        self.refresh_folders()
        self.update_auto_fps()
        self.progress.configure(maximum=1, value=1)
        count = sum(r["start"] is not None for r in results)
        groups = {r["component"] for r in results if r.get("component") is not None}
        status = f"Synced {count} of {len(results)} clips"
        if len(groups) > 1:
            status += f" in {len(groups)} separate groups (groups are laid end to end, not in sync with each other)"
        else:
            status += "."
        if not count:
            status = NO_POSITION
        self.status.set(status)
        self.update_controls()

    def video_rates(self):
        return Counter(round(r["info"]["fps"], 3) for r in self.results or ()
                       if r["start"] is not None and r["info"].get("has_video") and r["info"].get("fps"))

    def update_auto_fps(self):
        rates = self.video_rates()
        fps = rates.most_common(1)[0][0] if rates else synco_core.DEFAULT_FPS
        label = f"Auto ({rate_text(synco_core._snap_rate(fps).fps)})" if self.results else "Auto"
        self.fps_box.configure(values=(label, *FPS_CHOICES))
        if self.fps.get().startswith("Auto"):
            self.fps.set(label)

    def export(self):
        results = self.results or []
        unsynced = [r for r in results if r["start"] is None]
        count = len(results) - len(unsynced)
        if not count:
            self.status.set(NO_POSITION)
            return
        rates = self.video_rates()
        choice = self.fps.get()
        if choice.startswith("Auto"):
            fps = rates.most_common(1)[0][0] if rates else synco_core.DEFAULT_FPS
        else:
            fps = float(choice)
        sequence_rate = rate_text(synco_core._snap_rate(fps).fps)
        lines = []
        if unsynced:
            lines.append(f"{len(unsynced)} of {len(results)} clips have no sync position and will be left out:")
            lines.extend(Path(r["path"]).name for r in unsynced[:10])
            if len(unsynced) > 10:
                lines.append(f"... and {len(unsynced) - 10} more")
        if len(rates) > 1 or (rates and fps not in rates):
            names = [rate_text(rate) for rate in sorted(rates)]
            listed = ", ".join(names[:-1]) + " and " + names[-1] if len(names) > 1 else names[0]
            lines.append(f"Clips are {listed} fps; the sequence will be {sequence_rate} fps")
        if lines and not messagebox.askokcancel("Unsynced clips" if unsynced else "Sequence frame rate",
                                                "\n".join(lines), parent=self.root, icon="warning"):
            return
        sequence = self.sequence.get().strip() or "Synco Multicam"
        filename = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", sequence)[:240].rstrip(". ") or "Synco Multicam"
        if Path(filename).is_reserved():
            filename = "_" + filename
        path = filedialog.asksaveasfilename(parent=self.root, title="Export XML",
                                            initialfile=filename + ".xml",
                                            defaultextension=".xml", filetypes=[("XML", "*.xml")])
        if not path:
            return

        def work():
            synco_core.export_xmeml(results, path, fps, seq_name=sequence)
            return len(ET.parse(path).findall("sequence/media/video/track"))

        def finished(tracks):
            self.exported = True
            summary = (f"Exported {count} clips on {tracks} video tracks at {sequence_rate} fps, "
                       f"{len(unsynced)} skipped")
            self.status.set(summary)
            if messagebox.askyesno("Export XML", f"{summary}\n\nPremiere: File > Import\n"
                                   "Resolve: File > Import > Timeline\n\nShow in Explorer?",
                                   parent=self.root):
                subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])

        self.start_worker("Exporting XML…", work, finished)


def main():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    root = tk.Tk()
    root.withdraw()
    try:
        synco_core.require_ffmpeg()
    except RuntimeError as exc:
        messagebox.showerror("Synco", f"{exc}\n\nInstall FFmpeg with:\nwinget install Gyan.FFmpeg",
                             parent=root)
        root.destroy()
        return
    app = SyncoApp(root)
    if sys.argv[1:]:
        app.add_media(sys.argv[1:])
    root.deiconify()
    root.mainloop()


if __name__ == '__main__':
    main()

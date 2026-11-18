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
from math import ceil, floor, isqrt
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


def make_logo(root, size):
    image = tk.PhotoImage(master=root, width=size, height=size)
    radius = max(1, size // 5)
    for y in range(size):
        dy = max(0, radius - 1 - min(y, size - 1 - y))
        inset = radius - isqrt(radius * radius - dy * dy)
        image.put("#16233f", to=(inset, y, size - inset, y + 1))
    half = min(5, 2 + size // 16)
    n = 2 * half
    span = size - 2 * (size // 8)
    pitch = span // n
    width = max(1, pitch * 2 // 3)
    margin = (size - (n - 1) * pitch - width) // 2
    pattern = (2, 5, 3, 4, 2)
    for i in range(n):
        x = margin + i * pitch
        height = max(1, pattern[min(i, n - 1 - i)] * size // 20)
        top = (size * 2 // 3 - height) // 2
        for y, color in ((top, "#4f8dff"), (size - top - height, "#ffb020")):
            image.put(color, to=(x, y, x + width, y + height))
    return image


def ruler_step(interval):
    unit = 1
    while True:
        for multiple in (1, 2, 5, 10, 15, 30):
            if unit * multiple >= interval:
                return unit * multiple
        unit *= 60


class Timeline(ttk.Frame):
    def __init__(self, table, app):
        super().__init__(table.master)
        self.table = table
        self.app = app
        self.px = app.pixels
        self.font = tkfont.Font(root=self, font=("Segoe UI", 9))
        self.row_height = self.font.metrics("linespace") + self.px(8)
        self.gutter = self.px(128)
        self.base_min = app.root.minsize()
        self.pending = self.hovered = None
        self.bars = {}
        self.groups = []
        self.lanes = []
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        style = dict(background="#ffffff", highlightthickness=0, width=1, height=1)
        self.ruler = tk.Canvas(self, **style)
        self.canvas = tk.Canvas(self, **style)
        self.ruler.grid(row=0, column=0, sticky="ew")
        self.canvas.grid(row=1, column=0, sticky="nsew")
        self.scroll = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.columnconfigure(1, minsize=self.scroll.winfo_reqwidth())
        self.canvas.configure(yscrollcommand=self.scroll.set, yscrollincrement=self.row_height)
        self.master.bind("<Configure>", self.fit_height)
        self.canvas.bind("<Configure>", self.resize)
        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.canvas.bind(sequence, self.wheel)
        self.canvas.tag_bind("clip", "<Button-1>", self.click)
        self.canvas.tag_bind("clip", "<Enter>", self.enter)
        self.canvas.tag_bind("clip", "<Leave>", self.leave)
        self.canvas.bind("<Destroy>", self.cancel_redraw)

    def resize(self, event):
        if self.pending is None:
            self.pending = self.after_idle(self.draw)

    def cancel_redraw(self, event=None):
        if self.pending is not None:
            self.after_cancel(self.pending)
            self.pending = None

    def fit_height(self, event=None):
        if self.lanes:
            height = self.row_height
            table = self.table.winfo_reqheight()
            ruler = self.ruler.winfo_reqheight()
            available = self.master.winfo_height() - ruler - table
            rows = max(1, min(6, len(self.lanes), available // height))
            self.canvas.configure(height=rows * height)
            if self.master.winfo_ismapped():
                root = self.app.root
                rowheight = int(ttk.Style(self).lookup("Treeview", "rowheight"))
                chrome = root.winfo_height() - self.master.winfo_height()
                minimum = max(self.base_min[1], chrome + ruler + height + table - rowheight)
                if root.minsize()[1] != minimum:
                    root.minsize(self.base_min[0], minimum)

    def wheel(self, event):
        if self.scroll.winfo_ismapped():
            if event.num in (4, 5):
                units = -1 if event.num == 4 else 1
            else:
                units = -int(event.delta / 120) or (event.delta < 0) - (event.delta > 0)
            self.canvas.yview_scroll(units, "units")
            return "break"

    def lane_label(self, label):
        limit = self.gutter - self.px(8)
        if self.font.measure(label) <= limit:
            return label

        def shorten(count):
            return label[:(count + 1) // 2] + "…" + label[len(label) - count // 2:]

        low, high = 0, len(label)
        while high - low > 1:
            mid = (low + high) // 2
            if self.font.measure(shorten(mid)) <= limit:
                low = mid
            else:
                high = mid
        return shorten(low)

    def folder_label(self, key):
        info = self.app.clips[key]
        label = self.app.tree.set(key, "Folder")
        if info["group"] in self.mixed_groups:
            label += " (video)" if info.get("has_video") else " (audio)"
        return label

    def refresh(self):
        self.cancel_redraw()
        self.leave()
        self.bars.clear()
        self.groups.clear()
        self.lanes.clear()
        self.canvas.delete("all")
        results = self.app.results or ()
        if not any(r["start"] is not None for r in results):
            self.pack_forget()
            self.app.root.minsize(*self.base_min)
            return
        lanes, components = {}, {}
        self.unsynced, self.chips = [], []
        for result in results:
            key = os.path.normcase(os.path.abspath(result["path"]))
            info = self.app.clips[key]
            lane = (result["group"], bool(info.get("has_video")))
            duration = info.get("duration") or 0
            start = result["start"]
            if start is None:
                if duration > 0 and not (result.get("error") or info.get("error")):
                    self.unsynced.append((key, duration))
                else:
                    self.chips.append(key)
                continue
            end = start + duration
            component = result.get("component")
            if component is not None:
                first, last, _ = components.get(component, (start, end, False))
                components[component] = min(first, start), max(last, end), result.get("clock", False)
            color = "#2f6fde"
            if result.get("reference"):
                color = "#1b3f8f"
            elif self.app.tree.tag_has("weak", key):
                color = "#d9a300"
            lanes.setdefault(lane, []).append((key, start, end, color))
        self.origin = min(start for clips in lanes.values() for _, start, _, _ in clips)
        self.duration = max(end for clips in lanes.values() for _, _, end, _ in clips) - self.origin
        self.mixed_groups = {group for group, video in lanes if video and (group, False) in lanes}
        for _, clips in sorted(lanes.items(), key=lambda item: item[0][1]):
            self.groups.append((self.folder_label(clips[0][0]), sorted(clips, key=lambda bar: bar[1])))
        self.components = sorted((start, end, n, clock) for n, (start, end, clock) in components.items())
        height = self.row_height
        self.ruler.configure(height=height * (1 + (len(components) > 1)))
        self.pack(side="bottom", fill="x", before=self.table)
        self.draw()

    def positioned_rows(self, x):
        for label, clips in self.groups:
            tracks = []
            for key, start, end, color in clips:
                left = round(x(start))
                right = max(left + 2, round(x(end)))
                for track in tracks:
                    last_end, _, last_left, last_right, _ = track[-1]
                    if last_end < start + 1 and last_left < left and last_right < right:
                        break
                else:
                    track = []
                    tracks.append(track)
                track.append((end, key, left, right, color))
            for i, track in enumerate(tracks):
                yield label if i == 0 else "", [bar[1:] for bar in track]

    def unsynced_rows(self, span, scale):
        chip = self.px(10)
        bars = []
        cursor = 0
        for offset in range(0, len(self.unsynced), span):
            if bars:
                yield bars
            clips = self.unsynced[offset:offset + span]
            space = span - len(self.chips) * chip
            if space < len(clips):
                space = span
            own_scale = min(scale, space / sum(duration for _, duration in clips))
            bars, cursor, elapsed = [], 0, 0
            for i, (key, duration) in enumerate(clips, 1):
                elapsed += duration
                right = max(cursor + 1, min(elapsed * own_scale, space - (len(clips) - i)))
                bars.append((key, self.gutter + cursor, self.gutter + right, "#b8b8b8"))
                cursor = right
        for key in self.chips:
            if cursor + chip > span:
                yield bars
                bars, cursor = [], 0
            bars.append((key, self.gutter + cursor, self.gutter + cursor + chip, "#b00020"))
            cursor += chip
        if bars:
            yield bars

    def draw(self):
        self.pending = None
        if not self.groups:
            return
        c = self.canvas
        width, pad = c.winfo_width(), self.px(4)
        span = width - self.gutter - pad
        if span < self.px(10):
            return
        scale = span / max(self.duration, 0.001)

        def x(seconds):
            return self.gutter + (seconds - self.origin) * scale

        self.lanes = list(self.positioned_rows(x))
        self.lanes.extend(("Not synced" if i == 0 else "", bars)
                          for i, bars in enumerate(self.unsynced_rows(span, scale)))
        height = self.row_height
        c.configure(scrollregion=(0, 0, 0, height * len(self.lanes)))
        self.fit_height()
        if c.winfo_height() < len(self.lanes) * height:
            self.scroll.place(in_=c, relx=1, relheight=1)
        else:
            self.scroll.place_forget()
        self.leave()
        self.bars.clear()
        c.delete("all")
        ruler = self.ruler
        ruler.delete("all")
        step = ruler_step(self.px(80) / scale)
        for t in range(ceil(self.origin / step) * step, floor(self.origin + self.duration) + 1, step):
            clock = timecode(abs(t))
            label = ("-" if t < 0 else "") + (clock if abs(t) >= 3600 else clock[2:])
            ruler.create_line(x(t), height - pad, x(t), height, fill="#727984")
            if x(t) + self.font.measure(label) + pad <= width:
                ruler.create_text(x(t), 0, text=label, anchor="nw", font=self.font)
        if len(self.components) > 1:
            previous = None
            label_end = 0
            for start, end, number, clock in self.components:
                label = f"group {number + 1}" + (" (clock)" if clock else "")
                label_width = self.font.measure(label)
                left = min(x(start), width - label_width - pad)
                if left >= label_end:
                    ruler.create_text(left, height, text=label, anchor="nw", font=self.font)
                    label_end = left + label_width + pad
                if previous is not None:
                    middle = x((previous + start) / 2)
                    c.create_line(middle, 0, middle, height * len(self.lanes),
                                  dash=(3, 3), fill="#727984", tags="separator")
                previous = end
        for row, (label, clips) in enumerate(self.lanes):
            top = row * height
            if label:
                c.create_text(pad, top + height / 2, text=self.lane_label(label), anchor="w",
                              font=self.font, tags="lane")
            for key, left, right, color in clips:
                self.bars[key] = c.create_rectangle(
                    left, top + 1, right, top + height - 2, fill=color,
                    outline="", width=0, tags=("clip", key, "bar"))
                name = self.app.tree.set(key, "Name")
                if self.font.measure(name) + 2 * pad <= right - left:
                    c.create_text(left + pad, top + height / 2, text=name, fill="white",
                                  anchor="w", font=self.font, tags=("clip", key))
        self.select(self.app.tree.selection())

    def select(self, selection):
        self.canvas.itemconfigure("bar", outline="", width=0)
        for key in selection:
            if key in self.bars:
                self.canvas.itemconfigure(self.bars[key], outline="#ff7a00", width=2)
                if len(selection) == 1:
                    top = self.canvas.coords(self.bars[key])[1] - 1
                    first = self.canvas.canvasy(0)
                    visible = self.canvas.winfo_height()
                    target = min(top, max(first, top + self.row_height - visible))
                    if first != target:
                        self.canvas.yview_moveto(target / (self.row_height * len(self.lanes)))

    def click(self, event):
        key = self.canvas.gettags("current")[1]
        tree = self.app.tree
        tree.selection_set(key)
        tree.see(key)
        tree.focus(key)
        tree.focus_set()

    def enter(self, event):
        self.hovered = key = self.canvas.gettags("current")[1]
        tree = self.app.tree
        start = tree.set(key, "Start") or "Not synced"
        self.app.detail.set(f"{tree.set(key, 'Name')}  |  {self.folder_label(key)}  |  "
                            f"{start}  |  {tree.set(key, 'Status')}")

    def leave(self, event=None):
        if self.hovered is not None:
            self.hovered = None
            self.app.show_selected_path()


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
        self.logos = {size: make_logo(root, size) for size in (64, 48, 32, 16)}
        root.iconphoto(True, *self.logos.values())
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
        buttons_width = sum(b.winfo_reqwidth() + px(6) for b in toolbar.winfo_children())
        logo = self.logos[min(self.logos, key=lambda size: abs(size - px(24)))]
        brand = ttk.Label(toolbar, text="Synco", image=logo, compound="left", font=("Segoe UI", 13, "bold"))
        brand.pack(side="right")
        full_width = buttons_width + brand.winfo_reqwidth()
        toolbar.bind("<Configure>", lambda e: brand.configure(text="Synco" if e.width >= full_width else ""))

        workspace = ttk.Frame(panel)
        table = ttk.Frame(workspace)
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
        workspace.pack(fill="both", expand=True)
        table.pack(fill="both", expand=True)
        self.timeline = Timeline(table, self)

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

    def show_selected_path(self):
        selection = self.tree.selection()
        self.detail.set(self.clips[selection[0]]["path"] if selection else "")

    def selection_changed(self, event):
        if self.timeline.hovered is None:
            self.show_selected_path()
        self.timeline.select(self.tree.selection())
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
            self.timeline.refresh()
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
        self.timeline.refresh()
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
        self.timeline.refresh()
        self.update_auto_fps()
        self.progress.configure(maximum=1, value=1)
        count = sum(r["start"] is not None for r in results)
        groups = {r["component"] for r in results if r.get("component") is not None}
        status = f"Synced {count} of {len(results)} clips"
        if len(groups) > 1:
            chained = {r["component"] for r in results if "clock" in r}
            chains = len({r["component"] for r in results if r.get("clock") is False})
            if not chained:
                status += f" in {len(groups)} separate groups (groups are laid end to end, not in sync with each other)"
            elif chained == groups:
                status += f" in {len(groups)} groups placed by the recorder clock (real time gaps)"
            else:
                status += (f" in {len(groups)} groups: {len(chained)} placed by the recorder clock (real time gaps), "
                           f"{len(groups - chained)} laid end to end (not in sync)")
            if chains > 1:
                status += f". The {chains} recorder blocks are laid end to end."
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
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Synco.App")
    except Exception:
        pass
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

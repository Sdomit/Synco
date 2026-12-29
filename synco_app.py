# SPDX-License-Identifier: GPL-3.0-or-later
import json
import os
import re
import subprocess
import sys
import threading
import time
import tempfile
import logging
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from html import escape
from math import ceil, floor
from pathlib import Path

import numpy as np
from PySide6.QtCore import (QAbstractTableModel, QEvent, QEventLoop, QModelIndex, QObject, QPointF, QRectF,
                            QSettings, QSize, QSortFilterProxyModel, Qt, QTimer, QUrl, Signal)
from PySide6.QtGui import (QActionGroup, QColor, QDesktopServices, QFont, QFontDatabase, QIcon, QKeySequence, QPainter, QPainterPath, QPalette,
                           QPen, QPixmap, QPixmapCache, QPolygonF, QShortcut, QUndoCommand, QUndoStack, QWindow)
from PySide6.QtWidgets import (QAbstractItemView, QAbstractScrollArea, QApplication, QCheckBox, QComboBox,
                               QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QGridLayout,
                               QFileDialog, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QInputDialog, QPlainTextEdit, QMainWindow, QMenu, QMessageBox, QProgressBar, QPushButton, QSizePolicy,
                               QSlider, QSplitter, QTableView, QTableWidget, QTableWidgetItem, QToolBar,
                               QToolTip, QVBoxLayout, QWidget)

import synco_core
import synco_cache
import synco_project
import synco_tools as tools
import synco_update
from synco_playback import AudioTransport, CameraGrid, CameraTile, frame_timecode
from synco_theme import DARK, LIGHT, QSS, THEME

THEME_MODES = ("system", "light", "dark")
ASSETS = Path(__file__).resolve().with_name("assets")
ISSUES_URL = synco_update.REPO + "/issues"
SUPPORT_URL = "https://ko-fi.com/sarmaddomit"
IDLE_HINT = "Drop media files or a folder to detect cameras and audio recorders."
NO_POSITION = "Nothing to export - no clip has a sync position"
FPS_CHOICES = ("23.976", "24", "25", "29.97", "30", "50", "59.94", "60")
COLUMNS = ("Name", "Device", "Type", "Duration", "Start", "Confidence", "Group", "Status", "Drift")


class Cancelled(Exception):
    pass


def key_for(path):
    return os.path.normcase(os.path.abspath(path))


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


def make_logo(size):
    pix = QPixmap(size, size)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(THEME["logo_bg"]))
    p.drawRoundedRect(QRectF(0, 0, size, size), size / 5, size / 5)
    half = min(5, 2 + size // 16)
    pitch = size * .78 / (2 * half)
    for i in range(2 * half):
        h = (2, 5, 3, 4, 2)[min(i, 2 * half - 1 - i)] * size / 20
        top = size / 3 - h / 2
        for y, color in ((top, THEME["blue"]), (size - top - h, THEME["amber"])):
            p.fillRect(QRectF(size * .11 + (i + .15) * pitch, y, pitch * .7, h), QColor(color))
    p.end()
    return pix


class LogoLabel(QLabel):
    def __init__(self, size):
        super().__init__()
        self.logo_size = size
        self.refresh_theme()

    def refresh_theme(self):
        self.setPixmap(make_logo(self.logo_size))


class AboutDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("About Synco")
        self.setAttribute(Qt.WA_DeleteOnClose)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(10)
        header = QHBoxLayout()
        logo = LogoLabel(56)
        header.addWidget(logo)
        title = QVBoxLayout()
        title.addWidget(QLabel(f"Synco {synco_core.__version__}", objectName="wordmark"))
        title.addWidget(QLabel("by Sarmad Domit"))
        header.addLayout(title, 1)
        layout.addLayout(header)
        layout.addWidget(QLabel("Technical Operations & Workflow Automation Specialist"))
        layout.addWidget(QLabel("Synchronizes camera and recorder clips by audio.", objectName="secondary"))

        def link_row(links):
            label = QLabel(" &nbsp;·&nbsp; ".join(
                f'<a href="{escape(url)}">{escape(name)}</a>' for name, url in links))
            label.setTextInteractionFlags(Qt.TextBrowserInteraction)
            layout.addWidget(label)
            return label

        profiles = (("Website", "https://www.sarmaddomit.com/"), ("GitHub", "https://github.com/Sdomit"),
                    ("LinkedIn", "https://linkedin.com/in/sarmad-domit"),
                    ("ArtStation", "https://sarmaddomit.artstation.com/"),
                    ("Instagram", "https://instagram.com/call.me.sarmad"))
        contact = (("Ko-fi", SUPPORT_URL), ("Report an issue", ISSUES_URL))
        for row in (profiles, contact):
            link_row(row).setOpenExternalLinks(True)
        documents = (("GPL-3.0-or-later", "LICENSE"), ("Third-party notices", "THIRD_PARTY_NOTICES.txt"))
        files = [(name, QUrl.fromLocalFile(str(Path(__file__).resolve().with_name(file))).toString())
                 for name, file in documents]
        link_row(files).linkActivated.connect(self.show_document)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def show_document(self, url):
        path = Path(QUrl(url).toLocalFile())
        dialog = QDialog(self)
        dialog.setWindowTitle(path.name)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        layout = QVBoxLayout(dialog)
        reader = QPlainTextEdit(readOnly=True)
        try:
            reader.setPlainText(path.read_text(encoding="utf-8"))
        except OSError as error:
            QMessageBox.warning(self, path.name, str(error))
            return
        layout.addWidget(reader)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.resize(680, 480)
        dialog.exec()


def icon(name, role="muted", width=20):
    return _draw_icon(name, THEME[role], width)


@lru_cache(maxsize=128)
def _draw_icon(name, color, width):
    pix = QPixmap(2 * width, 40)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.scale(2, 2)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor(color), 1.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    strokes = {
        "files": [[(5,2),(12,2),(16,6),(16,17),(5,17),(5,2)], [(11,2),(11,7),(16,7)],
                  [(8,11),(13,11)], [(10.5,8.5),(10.5,13.5)]],
        "folder": [[(2,5),(8,5),(10,7),(18,7),(18,16),(2,16),(2,5)]],
        "remove": [[(5,10),(15,10)]], "clear": [[(4,5),(16,5)],[(8,3),(12,3)],
                  [(6,5),(7,17),(13,17),(14,5)]],
        "sync": [[(2,10),(5,10),(7,5),(10,16),(13,3),(15,10),(18,10)]],
        "export": [[(10,12),(10,2)],[(6,6),(10,2),(14,6)],[(3,11),(3,17),(17,17),(17,11)]],
        "video": [[(3,5),(13,5),(13,15),(3,15),(3,5)],[(13,9),(18,6),(18,14),(13,11)]],
        "audio": [[(5,10),(5,12),(7,15),(10,16),(13,15),(15,12),(15,10)],[(10,16),(10,18)]],
        "search": [[(12,12),(17,17)]], "missing": [[(10,4),(10,11)],[(10,14),(10,15)]],
        "cross": [[(6,6),(14,14)],[(14,6),(6,14)]],
        "play": [[(6,3),(16,10),(6,17),(6,3)]], "pause": [[(7,4),(7,16)],[(13,4),(13,16)]],
        "stop": [[(4,4),(16,4),(16,16),(4,16),(4,4)]],
        "start": [[(4,4),(4,16)],[(15,4),(7,10),(15,16),(15,4)]],
        "end": [[(16,4),(16,16)],[(5,4),(13,10),(5,16),(5,4)]],
    }
    for line in strokes.get(name, []):
        p.drawPolyline(QPolygonF([QPointF(x, y) for x, y in line]))
    if name == "sun":
        p.drawEllipse(QRectF(6.5, 6.5, 7, 7))
        for ray in range(8):
            p.save()
            p.translate(10, 10)
            p.rotate(ray * 45)
            p.drawLine(QPointF(0, -6), QPointF(0, -8))
            p.restore()
    if name == "moon":
        crescent = QPainterPath(QPointF(13, 3))
        crescent.cubicTo(1, 1, 1, 19, 13, 17)
        crescent.quadTo(16.5, 16.3, 18, 13)
        crescent.cubicTo(11, 14.5, 7.5, 7, 13, 3)
        p.drawPath(crescent)
    if name == "audio":
        p.drawRoundedRect(QRectF(7, 2, 6, 11), 3, 3)
    if name == "search":
        p.drawEllipse(QRectF(3, 3, 10, 10))
    if name == "dot":
        p.setBrush(QColor(color))
        p.drawEllipse(QRectF(6, 6, 8, 8))
    if name == "ring":
        p.drawEllipse(QRectF(6, 6, 8, 8))
    if name == "square":
        p.setBrush(QColor(color))
        p.drawRect(QRectF(6, 6, 8, 8))
    if name in ("triangle", "diamond"):
        p.setBrush(QColor(color))
        p.drawPolygon(QPolygonF([QPointF(x, y) for x, y in {"triangle": ((10, 5), (15, 14), (5, 14)),
                                                          "diamond": ((10, 5), (15, 10), (10, 15), (5, 10))}[name]]))
    p.end()
    pix.setDevicePixelRatio(2)
    return QIcon(pix)


def configure(app, settings=None):
    app.setStyle("Fusion")
    if os.name == "nt" and app.platformName() == "offscreen" and "Segoe UI" not in QFontDatabase.families():
        for face in ("SegUIVar.ttf", "segoeui.ttf", "seguisb.ttf", "segoeuib.ttf"):
            QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"], "Fonts", face)))
    font = QFont(["Segoe UI Variable Text", "Segoe UI Variable", "Segoe UI"])
    font.setPointSizeF(9)
    font.setFeature(QFont.Tag("tnum"), 1)
    app.setFont(font)
    if settings is None:
        settings = QSettings("Synco", "Synco")
    apply_theme(app, settings.value("theme", "system"))


def apply_theme(app, mode):
    mode = mode if mode in THEME_MODES else "system"
    hints = app.styleHints()
    if not hasattr(app, "theme_mode"):
        hints.colorSchemeChanged.connect(_system_scheme_changed)
    # Changing the override can itself emit colorSchemeChanged.
    app.theme_mode = None
    if mode == "system":
        hints.unsetColorScheme()
        scheme = hints.colorScheme()
    else:
        scheme = Qt.ColorScheme.Light if mode == "light" else Qt.ColorScheme.Dark
        hints.setColorScheme(scheme)
    app.theme_mode = mode
    _render_theme(app, scheme)


def _system_scheme_changed(scheme):
    app = QApplication.instance()
    if app.theme_mode == "system":
        _render_theme(app, scheme)


def _render_theme(app, scheme):
    app.resolved_theme = "light" if scheme == Qt.ColorScheme.Light else "dark"
    THEME.update(LIGHT if app.resolved_theme == "light" else DARK)
    palette = app.style().standardPalette()
    for role, key in ((QPalette.Window, "panel"), (QPalette.Base, "bg"), (QPalette.Button, "raised"),
                      (QPalette.WindowText, "text"), (QPalette.Text, "text"), (QPalette.ButtonText, "text"),
                      (QPalette.Highlight, "navy"), (QPalette.HighlightedText, "on_selection"),
                      (QPalette.Link, "link"), (QPalette.LinkVisited, "link"), (QPalette.Accent, "blue"),
                      (QPalette.ToolTipBase, "raised"), (QPalette.ToolTipText, "text"),
                      (QPalette.PlaceholderText, "muted"), (QPalette.Light, "border"), (QPalette.Mid, "gray")):
        palette.setColor(role, QColor(THEME[key]))
    app.setPalette(palette)
    # QSS loads SVGs by filename. Give each palette its own paths for Qt's image cache.
    if not hasattr(app, "theme_assets"):
        app.theme_assets = tempfile.TemporaryDirectory(prefix="synco-theme-")
    assets = Path(app.theme_assets.name) / app.resolved_theme
    if not assets.exists():
        assets.mkdir()
        for filename, key in (("up.svg", "muted"), ("down.svg", "muted"), ("check.svg", "on_blue")):
            svg = (ASSETS / filename).read_text(encoding="utf-8")
            (assets / filename).write_text(svg.replace("currentColor", THEME[key]), encoding="utf-8")
    app.setStyleSheet(QSS % dict(THEME, assets=assets.as_posix()))
    logo = QIcon()
    for size in (16, 24, 32, 48, 64, 256):
        logo.addPixmap(make_logo(size))
    app.setWindowIcon(logo)
    for widget in app.allWidgets():
        if refresh := getattr(widget, "refresh_theme", None):
            refresh()
    for window in app.topLevelWidgets():
        window.style().unpolish(window)
        window.style().polish(window)
        window.update()


def feedback(info, result):
    start, score = result.get("start"), result.get("confidence")
    if start is not None:
        if result.get("manual"):
            return "placed manually", "manual", "blue"
        if result.get("placement") in ("timestamp", "clock", "order"):
            return synco_core.placement_status(result), "", "amber"
        if result.get("reference"):
            return "synced", "reference", "navy"
        if score is None:
            return "synced", "", "blue"
        weak = score < 2 * synco_core._CONFIDENCE_FLOOR
        number = f"{score:.1f}".removesuffix(".0")
        return "synced", f"{'weak' if weak else 'good'} {number}", "amber" if weak else "blue"
    if "error" in result or "error" in info:
        return "unreadable: " + last_error(result.get("error") or info.get("error") or "Unknown error"), "", "red"
    if info.get("has_audio") is False:
        return "no audio track", "", "red"
    if result.get("ambiguous"):
        return "matches more than one place", "", "red"
    return ("no match found", "", "red") if result else ("not synced", "", "muted")


@dataclass
class ClipRow:
    key: str
    values: tuple
    sort: tuple
    color: str
    info: dict
    result: dict


class ClipModel(QAbstractTableModel):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.positions = {}

    def refresh(self, clips, results, fps=25):
        indexed = {key_for(r["path"]): r for r in results or ()}
        labels = synco_core.device_labels(i["group"] for i in clips.values())
        rows = []
        for key, info in clips.items():
            r = indexed.get(key, {})
            status, confidence, color = feedback(info, r)
            frames = round(r.get("nudge", 0) * fps)
            if status == "synced" and frames:
                status += f" (nudged {frames:+d}f)"
            drift = r.get("drift_ppm")
            start, group = r.get("start"), r.get("component")
            folder = labels[info["group"]]
            kind = "Video" if info.get("has_video") else "Audio" if info.get("has_audio") else ""
            name, duration = Path(info["path"]).name, info.get("duration")
            values = (name, folder, kind, timecode(duration) if duration is not None else "",
                      timecode(start, True) if start is not None else "", confidence,
                      str(group + 1) if group is not None else "", status,
                      f"{drift:+.0f} ppm" if drift is not None and abs(drift) >= 5 else "-")
            sort = (name.casefold(), folder.casefold(), kind, duration, start, r.get("confidence"), group, status, drift)
            rows.append(ClipRow(key, values, sort, color, info, r))
        self.beginResetModel()
        rows.sort(key=lambda row: synco_core.record_order(row.result if row.result.get("record_start") is not None else row.info))
        self.rows = rows
        self.positions = {row.key: i for i, row in enumerate(rows)}
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return COLUMNS[section]

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        row, col = self.rows[index.row()], index.column()
        if role == Qt.DisplayRole:
            return row.values[col]
        if role == Qt.ToolTipRole:
            if reason := synco_core.failure_line(row.result):
                return row.info["path"] + "\n" + reason
            return row.info["path"] if col == 0 else row.values[col]
        if role == Qt.ForegroundRole:
            key = row.color if row.color in ("red", "amber") else "text" if col in (0, 7) else "table_text"
            return QColor(THEME[key])
        if role == Qt.DecorationRole:
            if col == 7:
                shape = "square" if row.values[5] == "manual" else {
                    "navy": "diamond", "amber": "triangle", "red": "cross", "muted": "ring"}.get(row.color, "dot")
                return icon(shape, "blue" if row.color == "navy" else row.color)
            if col == 0:
                return icon({"Video": "video", "Audio": "audio"}.get(row.values[2], "files"))


class ClipProxy(QSortFilterProxyModel):
    query = ""

    def set_query(self, text):
        self.beginFilterChange()
        self.query = text.casefold().strip()
        self.endFilterChange(QSortFilterProxyModel.Direction.Rows)

    def filterAcceptsRow(self, row, parent):
        values = self.sourceModel().rows[row].values
        return not self.query or any(self.query in v.casefold() for v in values[:2])

    def lessThan(self, left, right):
        rows, col = self.sourceModel().rows, left.column()
        a, b = rows[left.row()].sort[col], rows[right.row()].sort[col]
        if a is None or b is None:
            return b is None and a is not None
        return a < b


class RateBox(QComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor(THEME["muted"]), 1.5))
        x, y = self.width() - 12, self.height() / 2
        p.drawPolyline(QPolygonF([QPointF(x - 3, y - 1), QPointF(x, y + 2), QPointF(x + 3, y - 1)]))
        p.end()


@dataclass
class Bar:
    row: ClipRow
    lane: int
    left: float
    width: float
    color: str


class TrackName(QLineEdit):
    chosen = Signal()
    committed = Signal(str)

    def __init__(self, name):
        super().__init__(name)
        self.setReadOnly(True)
        self.setMinimumWidth(1)
        self.setToolTip(name)
        self.editingFinished.connect(self.finish)

    def edit(self):
        self.original = self.text()
        self.setReadOnly(False)
        self.setFocus()
        self.selectAll()

    def finish(self):
        if not self.isReadOnly():
            self.setReadOnly(True)
            self.committed.emit(self.text().strip())
            self.deselect()

    def event(self, event):
        if event.type() == QEvent.ShortcutOverride:
            if not self.isReadOnly():
                event.accept()
                return True
            if event.key() in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Home, Qt.Key_End, Qt.Key_Space):
                event.ignore()
                return False
        return super().event(event)

    def mousePressEvent(self, event):
        self.chosen.emit()
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        self.edit()
        event.accept()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_F2:
            self.edit()
        elif event.key() == Qt.Key_Escape and not self.isReadOnly():
            self.setText(self.original)
            self.setReadOnly(True)
            self.deselect()
        else:
            super().keyPressEvent(event)


class TrackHeader(QFrame):
    def __init__(self, track, timeline):
        super().__init__(timeline.header_area)
        self.setObjectName("track")
        self.track = track
        tid = track["id"]
        self.choose = lambda: timeline.trackPicked.emit(tid)
        layout = QGridLayout(self)
        layout.setContentsMargins(8, 5, 5, 5)
        layout.setSpacing(3)
        self.glyph = QLabel()
        self.refresh_theme()
        layout.addWidget(self.glyph, 0, 0)
        self.name = TrackName(timeline.names.get(tid, track["name"]))
        self.name.chosen.connect(self.choose)
        self.name.committed.connect(lambda name: timeline.renamed.emit(tid, name))
        layout.addWidget(self.name, 0, 1)
        layout.setColumnStretch(1, 1)
        for i, (label, state) in enumerate((("Mute", timeline.muted), ("Solo", timeline.solo))):
            toggle = QPushButton(label[0])
            toggle.setObjectName(label.lower())
            toggle.setToolTip(label)
            toggle.setAccessibleName(f"{label} {track['name']}")
            toggle.setFixedWidth(24)
            toggle.setCheckable(True)
            toggle.setChecked(tid in state)
            toggle.toggled.connect(lambda checked, s=state: self.toggle(timeline, s, checked))
            layout.addWidget(toggle, 0, i + 2)
        self.meter = None
        if track["kind"] == "audio":
            self.meter = QProgressBar()
            self.meter.setTextVisible(False)
            self.meter.setRange(0, 100)
            self.meter.setValue(0)
            self.meter.setFixedHeight(3)
            layout.addWidget(self.meter, 1, 1, 1, 3)
        self.show()

    def refresh_theme(self):
        self.glyph.setPixmap(icon(self.track["kind"]).pixmap(16, 16))

    def toggle(self, timeline, state, checked):
        (state.add if checked else state.discard)(self.track["id"])
        timeline.stateChanged.emit(self.track["kind"])

    def mousePressEvent(self, event):
        self.choose()
        self.name.setFocus()
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        self.name.edit()


class Timeline(QAbstractScrollArea):
    moveRequested = Signal(str, float)
    zoomChanged = Signal(int)
    picked = Signal(str)
    menuRequested = Signal(str, object)
    trackPicked = Signal(str)
    renamed = Signal(str, str)
    stateChanged = Signal(str)
    seekRequested = Signal(float)
    scrubStarted = Signal()
    scrubFinished = Signal()
    gutter, ruler, lane_height = 190, 48, 44

    def __init__(self):
        super().__init__()
        self.setFrameShape(QFrame.NoFrame)
        self.viewport().setMouseTracking(True)
        self.lanes, self.bars, self.components = [], {}, []
        self.waves, self.tiles, self.selected = {}, {}, set()
        self.origin, self.duration, self.zoom = 0, 1, 0
        self.pps = 1
        self.positioned, self.unplaced = [], []
        self.cut = []
        self.lane_titles = []
        self.headers, self.names, self.muted, self.solo = {}, {}, set(), set()
        self.track_bars = []
        self.playhead, self.scrubbing = 0, False
        self.clicked_bar = None
        self.drag = self.drop_mark = None
        self.header_area = QWidget(self.viewport())

    def refresh_theme(self):
        self.tiles.clear()
        self.viewport().update()

    def refresh(self, rows, tracks, fps):
        self.drag = self.drop_mark = None
        self.fps = fps
        tracks = list(tracks)
        ready = {(t["group"], t["kind"]) for t in tracks}
        parts = {}
        by_key = {row.key: row for row in rows}
        for header in self.headers.values():
            header.hide()
            header.deleteLater()
        self.headers.clear()
        self.positioned, self.unplaced, self.lane_titles = [], [], []
        for row in rows:
            r = row.result
            start = r.get("start")
            if start is None:
                if r:
                    self.unplaced.append(row)
                    group = row.info["group"]
                    video = row.info.get("has_video")
                    kind = "video" if video else "audio"
                    if (group, kind) not in ready and self.placeable(row):
                        channel, code = (0, "V") if video else (1, "A")
                        tracks.append(dict(id=f"{group}|{code}|0|{channel}", group=group, kind=kind,
                                           name=Path(group).name or group, clips=[]))
                        ready.add((group, kind))
                continue
            end = start + (row.info.get("duration") or 0)
            n = r.get("component")
            if n is not None:
                lo, hi, clock = parts.get(n, (start, end, False))
                parts[n] = min(lo, start), max(hi, end), clock or bool(r.get("clock"))
        for lane, track in enumerate(tracks):
            self.headers[track["id"]] = TrackHeader(track, self)
            self.lane_titles.append((self.names.get(track["id"], track["name"]), track["kind"]))
            for clip in track["clips"]:
                row = by_key[key_for(clip["result"]["path"])]
                self.positioned.append((row, lane, clip["start"] / fps, clip["end"] / fps))
        self.components = sorted((lo, hi, n, clock) for n, (lo, hi, clock) in parts.items())
        self.origin = 0
        self.duration = max((end for _, _, _, end in self.positioned),
                            default=max((r.info.get("duration", 0) for r in self.unplaced), default=1)) or 1
        self.fit()

    def fit(self):
        self.zoom = 0
        self.horizontalScrollBar().setValue(0)
        self.zoomChanged.emit(0)
        self.layout_bars()

    def set_zoom(self, level, anchor=None):
        level = max(0, min(96, level))
        if self.zoom == level:
            return
        offset = max(0, (anchor if anchor is not None else (self.viewport().width() + self.gutter) / 2) - self.gutter)
        scroll = self.horizontalScrollBar()
        time = (scroll.value() + offset) / self.pps
        self.zoom = level
        self.layout_bars()
        scroll.setValue(round(time * self.pps - offset))
        self.zoomChanged.emit(level)

    def layout_bars(self):
        self.waves.clear()
        self.tiles.clear()
        span = max(1, self.viewport().width() - self.gutter - 8)
        stretch = 2 ** (self.zoom / 12)
        self.pps = span * stretch / max(.001, self.duration)
        self.lanes = list(self.lane_titles)
        self.track_bars = [Bar(row, lane, start * self.pps, max(2, (end - start) * self.pps - 1), row.color)
                           for row, lane, start, end in self.positioned]
        self.bars = {}
        for bar in self.track_bars:
            self.bars.setdefault(bar.row.key, bar)
        normal, chips = [], []
        for row in self.unplaced:
            (normal if row.info.get("duration") and not row.result.get("error")
             and not row.info.get("error") else chips).append(row)
        length = sum(row.info["duration"] for row in normal)
        scale = min(self.pps, max(1, span - 24 * len(chips) - 4 * len(normal)) / max(1, length))
        cursor = 0
        for row in normal + chips:
            chip = not row.info.get("duration") or row.values[7].startswith("unreadable:")
            width = min(span, 20 if chip else max(4, row.info["duration"] * scale))
            if cursor + width > span + .01:
                cursor = 0
            if cursor == 0:
                self.lanes.append(("Not synced" if len(self.lanes) == len(self.lane_titles) else "", "missing"))
            self.bars[row.key] = Bar(row, len(self.lanes) - 1, cursor, width, "red" if chip else "gray")
            self.track_bars.append(self.bars[row.key])
            cursor += width + 4
        horizontal, vertical = self.horizontalScrollBar(), self.verticalScrollBar()
        horizontal.setPageStep(span)
        horizontal.setRange(0, ceil(span * (stretch - 1)))
        height = max(1, self.viewport().height() - self.ruler)
        vertical.setPageStep(height)
        vertical.setSingleStep(self.lane_height)
        vertical.setRange(0, max(0, len(self.lanes) * self.lane_height - height))
        self.layout_headers()
        self.viewport().update()

    def layout_headers(self):
        top = self.verticalScrollBar().value()
        height = max(0, min(self.viewport().height() - self.ruler, len(self.headers) * self.lane_height - top))
        self.header_area.setGeometry(0, self.ruler, self.gutter - 1, height)
        for i, header in enumerate(self.headers.values()):
            header.setGeometry(0, i * self.lane_height - top, self.gutter - 1, self.lane_height - 1)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.layout_bars()

    def scrollContentsBy(self, dx, dy):
        if dy:
            self.layout_headers()
        self.viewport().update()

    def bar_rect(self, bar):
        return QRectF(self.gutter + bar.left - self.horizontalScrollBar().value(),
                      self.ruler + bar.lane * self.lane_height + 4 - self.verticalScrollBar().value(),
                      bar.width, self.lane_height - 8)

    def bar_at(self, pos):
        if pos.x() >= self.gutter and pos.y() >= self.ruler:
            return next((b for b in self.track_bars if self.bar_rect(b).contains(pos)), None)

    def placeable(self, row):
        return row.info.get("duration") and (row.info.get("has_video") or row.info.get("has_audio"))

    def drop_position(self, pos):
        bar, _, grab = self.drag
        if pos.x() < self.gutter or pos.y() < self.ruler:
            return
        x = (pos.x() - self.gutter + self.horizontalScrollBar().value()) / self.pps
        if bar.row.result.get("start") is None:
            lane = int((pos.y() - self.ruler + self.verticalScrollBar().value()) // self.lane_height)
            headers = list(self.headers.values())
            if lane >= len(headers):
                return
            track = headers[lane].track
            kind = "video" if bar.row.info.get("has_video") else "audio"
            if track["group"] != bar.row.info["group"] or track["kind"] != kind:
                return
        return max(0, round((x - grab) * self.fps) / self.fps)

    def select(self, keys):
        self.selected = set(keys)
        if not self.drag and len(keys) == 1 and (bar := self.clicked_bar or self.bars.get(next(iter(keys)))):
            rect = self.bar_rect(bar)
            for scroll, lo, hi, start, end in (
                (self.verticalScrollBar(), self.ruler, self.viewport().height(), rect.top(), rect.bottom()),
                (self.horizontalScrollBar(), self.gutter, self.viewport().width(), rect.left(), rect.right()),
            ):
                delta = start - lo if start < lo else max(0, min(start - lo, end - hi))
                scroll.setValue(scroll.value() + round(delta))
        self.viewport().update()

    def mousePressEvent(self, event):
        pos = event.position()
        if self.headers and pos.x() >= self.gutter and pos.y() < self.ruler and event.button() == Qt.LeftButton:
            self.scrubbing = True
            self.scrubStarted.emit()
            self.scrub(pos)
            return
        bar = self.bar_at(event.position())
        if bar and event.button() == Qt.LeftButton:
            if self.placeable(bar.row) and (bar.row.result.get("start") is None or event.modifiers() & Qt.AltModifier):
                pixels = pos.x() - self.bar_rect(bar).left()
                grab = pixels / self.pps if bar.row.result.get("start") is not None else (
                    pixels / bar.width * bar.row.info["duration"])
                self.drag = bar, pos, grab
            self.clicked_bar = bar
            self.picked.emit(bar.row.key)
            self.clicked_bar = None
        else:
            super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        self.mousePressEvent(event)

    def scrub(self, pos):
        self.seekRequested.emit((pos.x() - self.gutter + self.horizontalScrollBar().value()) / self.pps)

    def mouseMoveEvent(self, event):
        if self.scrubbing:
            self.scrub(event.position())
        elif self.drag:
            pos = event.position()
            scroll = self.verticalScrollBar()
            if pos.y() < self.ruler + 8 or pos.y() > self.viewport().height() - 8:
                scroll.setValue(scroll.value() + (-1 if pos.y() < self.ruler + 8 else 1) * self.lane_height)
            self.drop_mark = self.drop_position(pos)
            self.viewport().update()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.drag and event.button() == Qt.LeftButton:
            bar, press, _ = self.drag
            pos = event.position()
            start = self.drop_position(pos)
            self.drag = self.drop_mark = None
            self.viewport().update()
            if start is not None and (pos - press).manhattanLength() >= QApplication.startDragDistance():
                self.moveRequested.emit(bar.row.key, start)
        elif self.scrubbing:
            self.scrubbing = False
            self.scrub(event.position())
            self.scrubFinished.emit()
        else:
            super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event):
        if bar := self.bar_at(event.pos()):
            self.menuRequested.emit(bar.row.key, event.globalPos())

    def viewportEvent(self, event):
        if event.type() == QEvent.ToolTip:
            if bar := self.bar_at(event.pos()):
                name, folder, _, duration, start, confidence, _, status, _ = bar.row.values
                QToolTip.showText(event.globalPos(), f"{name}\n{folder}\nStart   {start or '—'}\n"
                                  f"Duration   {duration or '—'}\n{status}   {confidence}", self.viewport())
            else:
                QToolTip.hideText()
            return True
        return super().viewportEvent(event)

    def wheelEvent(self, event):
        delta = event.angleDelta().y() or event.angleDelta().x()
        if event.modifiers() & Qt.ControlModifier:
            self.set_zoom(self.zoom + round(delta / 20), event.position().x())
        else:
            scroll = self.horizontalScrollBar()
            if not scroll.maximum() and not event.modifiers() & Qt.ShiftModifier:
                scroll = self.verticalScrollBar()
            pixels = event.pixelDelta()
            scroll.setValue(scroll.value() - (pixels.x() or pixels.y() or round(delta * .6)))
        event.accept()

    def clip_tile(self, bar, tile, ratio):
        key = (bar.row.key, tile, ratio)
        handle = self.tiles.get(key)
        if handle is not None and (cached := QPixmapCache.find(handle)) is not None:
            return cached
        offset = tile * 512
        width = min(512, ceil(bar.width) - offset)
        height = self.lane_height - 8
        pix = QPixmap(ceil(width * ratio), ceil(height * ratio))
        pix.setDevicePixelRatio(ratio)
        pix.fill(Qt.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        fill, wave, ink = THEME["clips"][bar.color]
        p.setBrush(QColor(fill))
        left, right = max(-8, -offset), min(width + 8, bar.width - offset)
        p.drawRoundedRect(QRectF(left, 0, right - left, height), 5, 5)
        samples = bar.row.result.get("envelope")
        if samples is not None and len(samples) and bar.width > 4:
            paths = self.waves.setdefault(bar.row.key, {})
            if tile not in paths:
                scale = (bar.width - 4) / max(1, (bar.row.info.get("duration") or len(samples) / 20) * 20)
                stride = max(1, ceil(1.5 / scale))
                block = min((len(samples) - 1) // stride, floor((offset - 2) / scale / stride) - 1)
                first = max(0, block) * stride
                last = min(len(samples), (ceil((offset + width) / scale / stride) + 1) * stride)
                fragment = samples[first:last]
                peaks = np.maximum.reduceat(fragment, np.arange(0, len(fragment), stride))
                points = [(2 + min(len(samples), first + (i + .5) * stride) * scale - offset,
                           float(v) * 9) for i, v in enumerate(peaks)]
                path, middle = QPainterPath(), height - 11
                path.moveTo(2 + first * scale - offset, middle)
                for x, v in points:
                    path.lineTo(x, middle - v)
                path.lineTo(2 + last * scale - offset, middle)
                for x, v in reversed(points):
                    path.lineTo(x, middle + v)
                path.closeSubpath()
                paths[tile] = path
            p.fillPath(paths[tile], QColor(wave))
        name = bar.row.values[0]
        font = p.font()
        font.setPointSizeF(8.25)
        font.setWeight(QFont.Medium)
        p.setFont(font)
        name_width = p.fontMetrics().horizontalAdvance(name)
        if offset < name_width + 12 and name_width + 12 <= bar.width:
            p.setPen(QColor(ink))
            p.drawText(QRectF(6 - offset, 1, name_width + 4, 15), Qt.AlignLeft | Qt.AlignVCenter, name)
        elif bar.color == "red":
            p.setPen(QColor(ink))
            p.drawText(QRectF(0, 0, width, height), Qt.AlignCenter, "!")
        p.end()
        self.tiles[key] = QPixmapCache.insert(pix)
        return pix

    def paintEvent(self, event):
        p = QPainter(self.viewport())
        w, h = self.viewport().width(), self.viewport().height()
        p.fillRect(event.rect(), QColor(THEME["bg"]))
        text_left = Qt.AlignLeft | Qt.AlignVCenter
        sx, sy = self.horizontalScrollBar().value(), self.verticalScrollBar().value()
        first_y = self.ruler - sy
        p.fillRect(0, 0, w, self.ruler, QColor(THEME["panel"]))
        p.fillRect(0, self.ruler, self.gutter, h, QColor(THEME["panel"]))
        p.setPen(QColor(THEME["muted"]))
        p.drawText(12, 0, self.gutter - 16, self.ruler, text_left, "Tracks")
        fm = p.fontMetrics()
        p.save()
        p.setClipRect(0, self.ruler, w, h)
        for i in range(sy // self.lane_height, min(len(self.lanes), ceil((h - first_y) / self.lane_height))):
            label, glyph = self.lanes[i]
            y = first_y + self.lane_height * i
            if i % 2 == 0:
                p.fillRect(self.gutter, y, w, self.lane_height, QColor(THEME["lane"]))
            p.setPen(QColor(THEME["border"]))
            p.drawLine(0, y + self.lane_height - 1, w, y + self.lane_height - 1)
            if label and glyph == "missing":
                p.drawPixmap(12, y + (self.lane_height - 16) // 2, icon(glyph).pixmap(16, 16))
                p.setPen(QColor(THEME["text"]))
                p.drawText(36, y, self.gutter - 44, self.lane_height, text_left,
                           fm.elidedText(label, Qt.ElideMiddle, self.gutter - 44))
        p.restore()
        p.setClipRect(self.gutter, 0, max(0, w - self.gutter), h)
        left = self.origin + sx / self.pps
        interval = 88 / self.pps
        decade = 10 ** floor(np.log10(max(.001, interval)))
        step = next(n * decade for n in (1, 2, 5, 10) if n * decade >= interval or n == 10)
        for tick in range(ceil(left / step), ceil((left + (w - self.gutter) / self.pps) / step) + 1):
            t = tick * step
            x = round(self.gutter + (t - left) * self.pps)
            p.setPen(QColor(THEME["grid"]))
            p.drawLine(x, 22, x, h)
            p.setPen(QColor(THEME["muted"]))
            p.drawText(x + 4, 2, 110, 20, text_left, timecode(t, step < 1))
        if len(self.components) > 1:
            last_x, previous = -1, None
            for start, end, n, clock in self.components:
                x = max(self.gutter, round(self.gutter + (start - left) * self.pps))
                label = f"group {n + 1}" + (" (clock)" if clock else "")
                if x >= last_x and end >= left:
                    p.setPen(QColor(THEME["group_text"]))
                    p.drawText(x + 4, 23, 150, 20, text_left, label)
                    last_x = x + fm.horizontalAdvance(label) + 12
                if previous is not None:
                    middle = round(self.gutter + ((previous + start) / 2 - left) * self.pps)
                    p.setPen(QPen(QColor(THEME["group_line"]), 1, Qt.DashLine))
                    p.drawLine(middle, 24, middle, h)
                previous = end
        if self.cut:
            colors = THEME["cut"]
            groups = {}
            for clip in self.cut:
                group = clip["result"]["group"]
                color = colors[groups.setdefault(group, len(groups)) % len(colors)]
                x = self.gutter + clip["start"] / self.fps * self.pps - sx
                width = (clip["end"] - clip["start"]) / self.fps * self.pps
                p.fillRect(QRectF(x, self.ruler - 7, max(1, width - 1), 6), QColor(color))
        p.setClipRect(self.gutter, self.ruler, max(0, w - self.gutter), max(0, h - self.ruler))
        p.setRenderHint(QPainter.Antialiasing)
        visible = QRectF(self.gutter, self.ruler, w - self.gutter, h - self.ruler)
        for bar in self.track_bars:
            rect = self.bar_rect(bar)
            if not rect.intersects(visible):
                continue
            first = max(0, floor((self.gutter - rect.left()) / 512))
            stop = ceil(min(rect.width(), w - rect.left()) / 512)
            for tile in range(first, stop):
                pix = self.clip_tile(bar, tile, self.devicePixelRatioF())
                p.drawPixmap(QPointF(rect.left() + 512 * tile, rect.top()), pix)
            if bar.row.key in self.selected:
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(QColor(THEME["bg"]), 4))
                p.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 5, 5)
                p.setPen(QPen(QColor(THEME["playhead"]), 2))
                p.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 5, 5)
        p.setClipping(False)
        if self.drop_mark is not None:
            x = self.gutter + round(self.drop_mark * self.pps) - sx
            p.setPen(QPen(QColor(THEME["amber"]), 2))
            p.drawLine(x, self.ruler, x, h)
        p.setPen(QColor(THEME["border"]))
        p.drawLine(self.gutter - 1, 0, self.gutter - 1, h)
        p.drawLine(0, self.ruler - 1, w, self.ruler - 1)
        x = self.gutter + round(self.playhead * self.pps) - sx
        if self.headers and x >= self.gutter:
            p.setPen(QPen(QColor(THEME["playhead_halo"]), 4))
            p.drawLine(x, self.ruler, x, h)
            p.setPen(QPen(QColor(THEME["playhead"]), 1.5))
            p.drawLine(x, 0, x, h)
            p.setBrush(QColor(THEME["playhead"]))
            p.drawPolygon(QPolygonF([QPointF(x-5, 0), QPointF(x+5, 0), QPointF(x, 8)]))
        p.end()


class GlyphButton(QPushButton):
    def __init__(self, text, glyph, name):
        super().__init__(text, objectName=name)
        self.glyph = glyph
        self.icon_role = "on_blue" if name == "primary" else "button_icon"
        self.refresh_theme()

    def refresh_theme(self):
        width = 24 if self.text() else 20  # The wider pixmap adds a gap before the text.
        art = QIcon(icon(self.glyph, self.icon_role, width))
        art.addPixmap(icon(self.glyph, "disabled_text", width).pixmap(width, 20), QIcon.Disabled)
        self.setIcon(art)
        self.setIconSize(QSize(width * 4 // 5, 16))

    def set_glyph(self, glyph, role):
        self.glyph, self.icon_role = glyph, role
        self.refresh_theme()


def button(text, callback, glyph=None, name=""):
    widget = GlyphButton(text, glyph, name) if glyph else QPushButton(text, objectName=name)
    widget.clicked.connect(callback)
    return widget


def section(title):
    frame = QFrame()
    frame.setObjectName("section")
    layout = QHBoxLayout(frame)
    layout.setContentsMargins(12, 6, 12, 6)
    layout.setSpacing(8)
    name = QLabel(title)
    name.setObjectName("heading")
    layout.addWidget(name)
    layout.addStretch()
    return frame, layout


class StatusLabel(QLabel):
    # A wrapping QLabel hints two or three lines for long text that fits on one, so the status bar changed height during a sync.
    def sizeHint(self):
        width = self.width() if self.isVisible() else 10000
        return QSize(0, self.fontMetrics().boundingRect(0, 0, width, 10000, Qt.TextWordWrap, self.text()).height())

    minimumSizeHint = sizeHint

    def hasHeightForWidth(self):
        return False

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.updateGeometry()


class WorkerSignals(QObject):
    locate = Signal(object, object)
    release = Signal(object, str, bool, bool)
    download_progress = Signal(int)
    downloaded = Signal(object, str)
    progress = Signal(float, float, str)
    finished = Signal(object, str)
    job = Signal(str, str)


class MoveDevice(QUndoCommand):
    def __init__(self, window, keys, group):
        super().__init__("Move to device")
        self.window = window
        self.original = {k: (window.clips[k]["group"], window.clips[k].get("auto_device", False)) for k in keys}
        self.group = group

    def apply(self, undo):
        for key, old in self.original.items():
            group, automatic = old if undo else (self.group, False)
            self.window.clips[key].update(group=group, auto_device=automatic)
        self.window.refresh()

    def undo(self):
        self.apply(True)

    def redo(self):
        self.apply(False)


class MoveClip(QUndoCommand):
    def __init__(self, window, result, start):
        placed = result["start"] is None
        super().__init__("Place clip" if placed else "Nudge clip")
        self.window, self.result = window, result
        self.before = {k: result[k] for k in ("start", "nudge", "manual") if k in result}
        self.after = dict(start=start, manual=placed or result.get("manual", False),
                          nudge=0.0 if placed else result.get("nudge", 0) + (start - result["start"]))

    def apply(self, state):
        for key in self.after:
            self.result.pop(key, None)
        self.result.update(state)
        window = self.window
        view = window.timeline_view()
        window.loading = True
        try:
            window.refresh()
            window.select_key(key_for(self.result["path"]))
            window.restore_view(view)
        finally:
            window.loading = False
        window.exported = False

    def redo(self):
        self.apply(self.after)

    def undo(self):
        self.apply(self.before)


class ExportDialog(QDialog):
    descriptions = {
        ".xml": "Linked picture and audio tracks for Premiere Pro and Resolve.",
        ".fcpxml": "Connected clips with camera and audio roles.",
        ".edl": "One decision list per camera and recorder mix.",
        ".otio": "An editable timeline with external media references.",
        ".aaf": "Linked picture and sound for editorial interchange.",
    }

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.setWindowTitle("Export sequence")
        self.resize(720, 640)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(8)

        def group(title, note=""):
            if layout.count():
                layout.addSpacing(12)
            row = QHBoxLayout()
            row.addWidget(QLabel(title, objectName="heading"))
            row.addWidget(QLabel(note, objectName="secondary"), 1)
            layout.addLayout(row)

        group("Formats")
        formats = QGridLayout()
        formats.setHorizontalSpacing(20)
        formats.setColumnStretch(1, 1)
        self.formats = {}
        for row, (title, (ext, _)) in enumerate(synco_core.EXPORTERS.items()):
            check = QCheckBox(title)
            check.setChecked(row == 0)
            self.formats[title] = check
            formats.addWidget(check, row, 0)
            detail = QLabel(self.descriptions.get(ext, ext))
            detail.setObjectName("secondary")
            formats.addWidget(detail, row, 1)
        layout.addLayout(formats)
        group("Sequence")
        form = QFormLayout()
        form.setHorizontalSpacing(20)
        form.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.sequence = QLineEdit(window.sequence.text())
        self.project = QLineEdit(window.project_name)
        self.project.setPlaceholderText(self.sequence.text())
        self.sequence.textChanged.connect(self.project.setPlaceholderText)
        form.addRow("Project", self.project)
        self.fps = RateBox()
        self.fps.addItems([window.fps.itemText(i) for i in range(window.fps.count())])
        self.fps.setCurrentIndex(window.fps.currentIndex())
        self.fps.setMaximumWidth(140)
        form.addRow("Sequence name", self.sequence)
        form.addRow("Frame rate", self.fps)
        self.path = QLineEdit()
        self.folder = Path(window.settings.value("exportFolder", str(Path.home() / "Documents")))
        self.custom_path = False
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(self.path)
        row.addWidget(button("Folder…", self.choose_folder))
        row.addWidget(button("Custom name…", self.browse))
        form.addRow("Output path", row)
        for i in range(form.rowCount()):
            form.itemAt(i, QFormLayout.LabelRole).widget().setMinimumHeight(30)
        layout.addLayout(form)
        group("Options")
        options = QHBoxLayout()
        options.setSpacing(20)
        self.skip = QCheckBox("Leave out muted tracks")
        options.addWidget(self.skip)
        self.drift_fix = QCheckBox("Correct clock drift")
        self.drift_fix.setChecked(True)
        self.drift_fix.setToolTip("AAF exports use the recorded speed.")
        options.addWidget(self.drift_fix)
        self.rough = QCheckBox("Also export auto rough cut")
        options.addWidget(self.rough)
        options.addStretch()
        layout.addLayout(options)
        group("Tracks", "Double-click a name to rename it")
        self.preview = QTableWidget(0, 3)
        self.preview.setHorizontalHeaderLabels(("Track name", "Kind", "Clips"))
        self.preview.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.preview.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.preview.verticalHeader().hide()
        self.preview.setShowGrid(False)
        self.preview.setSelectionBehavior(QAbstractItemView.SelectRows)
        layout.addWidget(self.preview)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.save = self.buttons.button(QDialogButtonBox.Save)
        self.save.setText("Export")
        self.save.setObjectName("primary")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.path.textEdited.connect(self.path_edited)
        self.path.textChanged.connect(self.validate)
        self.sequence.textChanged.connect(self.suggest_path)
        self.project.textChanged.connect(self.suggest_path)
        self.fps.currentIndexChanged.connect(self.show_tracks)
        self.skip.toggled.connect(self.show_tracks)
        self.drift_fix.toggled.connect(self.show_tracks)
        self.preview.itemChanged.connect(self.rename)
        for check in self.formats.values():
            check.toggled.connect(self.format_changed)
        self.suggest_path()
        self.show_tracks()

    def selected_formats(self):
        return [title for title, check in self.formats.items() if check.isChecked()]

    def extension(self):
        selected = self.selected_formats()
        return synco_core.EXPORTERS[selected[0]][0] if selected else ".xml"

    def path_edited(self):
        self.custom_path = True

    def suggest_path(self):
        if not self.custom_path:
            filename = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", self.sequence.text().strip())[:220].rstrip(". ")
            filename = filename or "Synco Multicam"
            if Path(filename).is_reserved():
                filename = "_" + filename
            self.legacy_path = self.folder / (filename + self.extension())
            self.suggested = self.legacy_path
            if tools.preferences(self.window.settings)["versioned"]:
                sequence = self.sequence.text() or tools.DEFAULT_SEQUENCE
                version = 1
                while True:
                    self.suggested = tools.output_name(self.folder, self.project.text() or sequence,
                                                       "sync", sequence, self.extension(), version)
                    try:
                        if not self.suggested.exists():
                            break
                    except PermissionError:
                        break  # accept() reports the folder error when Export is clicked.
                    version += 1
            self.path.setText(str(self.suggested))

    def format_changed(self):
        if self.custom_path and self.path.text().strip() and self.selected_formats():
            path = Path(self.path.text().strip())
            if path.name and path.suffix in {ext for ext, _ in synco_core.EXPORTERS.values()}:
                self.path.setText(str(path.with_suffix(self.extension())))
        else:
            self.suggest_path()
        self.validate()

    def choose_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Export folder", str(self.folder))
        if folder:
            self.folder = Path(folder)
            self.custom_path = False
            self.suggest_path()

    def browse(self):
        ext = self.extension()
        path, _ = QFileDialog.getSaveFileName(self, "Custom timeline filename",
                                              self.path.text() if self.custom_path else str(self.legacy_path),
                                              f"Timeline (*{ext})", options=QFileDialog.DontConfirmOverwrite)
        if path:
            self.custom_path = True
            self.path.setText(path)

    def show_tracks(self):
        tracks = synco_core.build_tracks(self.window.results, self.window.sequence_fps(self.fps),
                                         drift_fix=self.drift_fix.isChecked())
        self.preview.blockSignals(True)
        self.preview.setRowCount(0)
        for track in tracks:
            if self.skip.isChecked() and track["id"] in self.window.timeline.muted:
                continue
            row = self.preview.rowCount()
            self.preview.insertRow(row)
            for col, value in enumerate((self.window.timeline.names.get(track["id"], track["name"]),
                                         track["kind"].title(), str(len(track["clips"])))):
                item = QTableWidgetItem(value)
                if col:
                    item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                else:
                    item.setData(Qt.UserRole, (track["id"], track["name"]))
                self.preview.setItem(row, col, item)
        self.preview.blockSignals(False)
        self.validate()

    def rename(self, item):
        tid, default = item.data(Qt.UserRole)
        name = item.text().strip() or default
        self.window.rename_track(tid, name)
        if name != item.text():
            item.setText(name)

    def validate(self):
        self.save.setEnabled(bool(self.selected_formats() and self.path.text().strip() and self.preview.rowCount()))

    def accept(self):
        directory = Path(self.path.text().strip()).expanduser().absolute().parent
        try:
            synco_core.check_output_directory(directory)
        except OSError as exc:
            QMessageBox.warning(self, "Export", str(exc))
            return
        super().accept()


def present_screen(screens, current, wanted):
    if wanted:
        for screen in screens:
            if screen.name() == wanted:
                return screen
    others = [screen for screen in screens if screen != current]
    return next((s for s in others if s.size().width() >= s.size().height()), others[0] if others else current)


class PresentationWindow(QFrame):
    closed = Signal()

    def __init__(self, screen):
        super().__init__(None, Qt.Window | Qt.FramelessWindowHint)
        self.setObjectName("presentation")
        self.setAttribute(Qt.WA_DeleteOnClose)
        QVBoxLayout(self).setContentsMargins(0, 0, 0, 0)
        self.cursor_timer = QTimer(self, interval=2000, singleShot=True)
        self.cursor_timer.timeout.connect(lambda: self.set_cursor_hidden(True))
        self.cursor_timer.start()
        QApplication.instance().installEventFilter(self)
        QApplication.instance().screenRemoved.connect(self.screen_removed)

    def set_cursor_hidden(self, hidden):
        for surface in [self, *self.windowHandle().findChildren(QWindow)]:
            if hidden:
                surface.setCursor(Qt.BlankCursor)
            else:
                surface.unsetCursor()

    def eventFilter(self, obj, event):
        kind = event.type()
        if not isinstance(obj, QWindow) or kind not in (QEvent.MouseMove, QEvent.MouseButtonPress, QEvent.Show):
            return False
        handle = self.windowHandle()
        if not handle or (obj != handle and not handle.isAncestorOf(obj)):
            return False
        if kind == QEvent.MouseMove:
            if self.cursor().shape() == Qt.BlankCursor:
                self.set_cursor_hidden(False)
            self.cursor_timer.start()
        elif kind == QEvent.Show and self.cursor().shape() == Qt.BlankCursor:
            obj.setCursor(Qt.BlankCursor)
        elif kind == QEvent.MouseButtonPress and obj != handle and event.button() == Qt.LeftButton:
            # The video surface receives native window events before the tile's widgets.
            widget = self.childAt(self.mapFromGlobal(event.globalPosition().toPoint()))
            while widget and not isinstance(widget, CameraTile):
                widget = widget.parentWidget()
            if widget:
                widget.picked.emit(widget.track["id"])
                return True
        return False

    def screen_removed(self, screen):
        if screen == self.screen():
            self.close()

    def closeEvent(self, event):
        QApplication.instance().screenRemoved.disconnect(self.screen_removed)
        QApplication.instance().removeEventFilter(self)
        self.cursor_timer.stop()
        self.set_cursor_hidden(False)
        self.closed.emit()
        super().closeEvent(event)


def keep_display_awake(on):
    if sys.platform == "win32":
        import ctypes
        # ES_CONTINUOUS with ES_SYSTEM_REQUIRED and ES_DISPLAY_REQUIRED during presentation.
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000003 if on else 0x80000000)


class SyncoApp(QMainWindow):
    def __init__(self, settings=None, restore=True):
        super().__init__()
        self.settings = settings if settings is not None else QSettings("Synco", "Synco")
        self.clips, self.results, self.dropped = {}, None, []
        self.project_path = None
        self.project_name = ""
        self.export_formats = []
        self.active_autosave = None
        self.undo_stack = QUndoStack(self)
        self.dirty, self.loading = False, True
        self.busy = self.exported = self.closing = False
        self.cancel_event = threading.Event()
        self.tracks, self.frame, self.end_frame = [], 0, 0
        self.rate = synco_core.DEFAULT_FPS
        self.playing = self.resume_scrub = False
        self.presentation = None
        self.selected_header = None
        self.audio = AudioTransport(self)
        self.audio.advanced.connect(self.advance)
        self.audio.failed.connect(self.audio_failed)
        self.progress_lock = threading.Lock()
        self.progress_timer = QTimer(self, interval=50)
        self.progress_timer.timeout.connect(self.flush_progress)
        self.signals = WorkerSignals(self)
        self.signals.locate.connect(self.answer_locate)
        self.checking_release = False
        self.manual_update_check = False
        self.update_banner = self.download_cancel = self.update_tray = None
        self.signals.release.connect(self.checked_release)
        self.signals.download_progress.connect(self.download_progress_changed)
        self.signals.downloaded.connect(self.download_finished)
        self.signals.progress.connect(self.on_progress)
        self.signals.finished.connect(self.worker_finished)
        self.setWindowTitle("Synco")
        self.setMinimumSize(1000, 640)
        self.resize(1280, 800)
        self.setAcceptDrops(True)
        self.make_toolbar()
        self.splitter = QSplitter(Qt.Vertical)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(4)
        self.setCentralWidget(self.splitter)
        self.top = QSplitter(Qt.Horizontal)
        self.top.setChildrenCollapsible(False)
        self.splitter.addWidget(self.top)
        self.make_table()
        self.make_viewer()
        self.top.setSizes([844, 436])
        self.make_timeline()
        self.splitter.setSizes([448, 276])
        self.make_status()
        self.fps.currentIndexChanged.connect(self.refresh)
        self.fps.currentIndexChanged.connect(self.mark_dirty)
        self.sequence.textChanged.connect(self.mark_dirty)
        self.undo_stack.cleanChanged.connect(self.update_title)
        self.make_menus()
        self.refresh_theme()
        self.drop_border = QFrame(self)
        self.drop_border.setObjectName("drop")
        self.drop_border.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.drop_border.hide()
        if restore:
            if geometry := self.settings.value("geometry"):
                self.restoreGeometry(geometry)
            if state := self.settings.value("splitter"):
                self.splitter.restoreState(state)
        self.refresh()
        self.setFocus()
        self.loading = False
        self.update_title()
        self.autosave_timer = QTimer(self, interval=120000)
        self.autosave_timer.timeout.connect(self.autosave)
        self.autosave_timer.start()
        # check_updates skips the network until a day has passed since the last check.
        self.update_timer = QTimer(self, interval=3600000)
        self.update_timer.timeout.connect(self.check_updates)
        self.update_timer.start()
        if restore:
            QTimer.singleShot(0, self, self.offer_recovery)

    def make_menus(self):
        bar = self.menuBar()
        menu = bar.addMenu("&File")

        def action(menu, title, callback, key=None):
            item = menu.addAction(title)
            item.triggered.connect(lambda: callback())
            if key:
                item.setShortcut(QKeySequence(key))
            return item

        self.file_actions = [action(menu, title, callback, key) for title, callback, key in (
            ("New", self.new_project, "Ctrl+N"), ("Open...", self.open_project, "Ctrl+O"),
            ("Save", self.save_project, "Ctrl+S"), ("Save As...", self.save_as, "Ctrl+Shift+S"))]
        self.recent_menu = menu.addMenu("Recent")
        self.populate_recent()
        self.file_actions.append(self.recent_menu.menuAction())
        self.menu_export = action(menu, "Export...", self.export_button.click, "Ctrl+E")
        self.menu_merge = action(menu, "Export Merged Clips...", self.export_merged)
        self.menu_report = action(menu, "Export Report...", self.export_report)
        self.file_actions.append(action(menu, "Batch...", self.batch))
        action(menu, "Quit", self.close, "Ctrl+Q")
        edit = bar.addMenu("&Edit")
        self.undo_actions = []
        for make, key in ((self.undo_stack.createUndoAction, "Ctrl+Z"),
                          (self.undo_stack.createRedoAction, "Ctrl+Shift+Z")):
            item = make(self)
            item.setShortcut(QKeySequence(key))
            edit.addAction(item)
            self.undo_actions.append(item)
        action(edit, "Select All", self.table.selectAll, "Ctrl+A")
        self.place_unmatched = edit.addAction("Place unmatched clips by recording time")
        self.place_unmatched.setCheckable(True)
        self.place_unmatched.setChecked(self.settings.value("placeUnmatched", True, type=bool))
        self.place_unmatched.toggled.connect(lambda on: self.settings.setValue("placeUnmatched", on))
        self.menu_remove = action(edit, "Remove", self.remove_button.click, "Delete")
        edit.addSeparator()
        self.preferences_action = action(edit, "Preferences...", self.preferences)
        view = bar.addMenu("&View")
        action(view, "Single viewer", lambda: self.set_mode(False))
        action(view, "Multicam viewer", lambda: self.set_mode(True))
        self.present_action = action(view, "Present", self.toggle_presentation)
        self.present_action.setShortcuts([QKeySequence("F5"), QKeySequence("F11")])
        self.screen_menu = view.addMenu("Present on")
        self.screen_group = QActionGroup(self.screen_menu)
        self.screen_menu.aboutToShow.connect(self.populate_screens)
        action(view, "Zoom to fit", self.timeline.fit)
        self.show_cut = view.addAction("Show rough cut")
        self.show_cut.setCheckable(True)
        self.show_cut.toggled.connect(self.refresh_cut)
        theme_menu = view.addMenu("Theme")
        theme_group = QActionGroup(theme_menu)
        self.theme_actions = {}
        for mode in THEME_MODES:
            item = theme_menu.addAction(mode.title())
            item.setCheckable(True)
            theme_group.addAction(item)
            item.triggered.connect(lambda checked=False, m=mode: self.set_theme(m))
            self.theme_actions[mode] = item
        plugins = bar.addMenu("&Plugins")
        def editor_plugins():
            from synco_plugin_dialog import PluginDialog
            PluginDialog(self).exec()
        self.plugins_action = action(plugins, "Install editor plugins...", editor_plugins)
        help_menu = bar.addMenu("&Help")
        action(help_menu, "Check for updates now", lambda: self.check_updates(manual=True))
        action(help_menu, "About Synco", lambda: AboutDialog(self).exec())
        action(help_menu, "Open logs folder", self.open_logs_folder)
        action(help_menu, "Report an issue...", lambda: QDesktopServices.openUrl(QUrl(ISSUES_URL)))
        action(help_menu, "Support Synco on Ko-fi...", lambda: QDesktopServices.openUrl(QUrl(SUPPORT_URL)))
        action(help_menu, "Keyboard shortcuts", lambda: QMessageBox.information(
            self, "Keyboard shortcuts", "Ctrl+N / O / S / Shift+S    New / Open / Save / Save As\n"
            "Ctrl+I / Ctrl+Shift+O    Add files / folder\nCtrl+Enter / Ctrl+E    Sync / Export\n"
            "Alt+Left / Right    Nudge one frame (Shift for ten)\nAlt+drag    Move a clip\n"
            "Ctrl+Z / Ctrl+Shift+Z    Undo / Redo\nSpace    Play or pause\n"
            "Left / Right    Step one frame (Shift for one second)\nHome / End    Start / end\n"
            "F5 / F11    Toggle presentation\nEsc    Exit presentation\nM    Switch camera mode in presentation\n"
            "Ctrl+A / Delete    Select all / Remove\nF2    Rename track"))
        self.timeline.zoomChanged.connect(self.view_changed)
        for scroll in (self.timeline.horizontalScrollBar(), self.timeline.verticalScrollBar()):
            scroll.valueChanged.connect(self.view_changed)

    def move_clip(self, key, start):
        if not self.busy and key in self.model.positions:
            r = self.model.rows[self.model.positions[key]].result
            if r and r.get("start") != start:
                self.undo_stack.push(MoveClip(self, r, start))

    def nudge(self, frames):
        keys = self.selected_keys()
        if len(keys) == 1:
            key, = keys
            start = self.model.rows[self.model.positions[key]].result.get("start")
            if start is not None:
                self.move_clip(key, max(0.0, start + frames / self.rate))

    def update_title(self):
        self.modified = self.dirty or not self.undo_stack.isClean()
        name = self.project_path.stem if self.project_path else "Untitled"
        self.setWindowTitle(f"Synco - {name}" + ("*" if self.modified else ""))

    def mark_dirty(self):
        if not self.loading and not self.dirty:
            self.dirty = True
            self.update_title()

    def view_changed(self):
        if self.clips:
            self.mark_dirty()

    def timeline_view(self):
        t = self.timeline
        return [t.zoom, t.horizontalScrollBar().value(), t.verticalScrollBar().value()]

    def restore_view(self, view):
        zoom, horizontal, vertical = view
        self.timeline.set_zoom(zoom)
        self.timeline.horizontalScrollBar().setValue(horizontal)
        self.timeline.verticalScrollBar().setValue(vertical)

    def recent(self):
        return self.settings.value("recentProjects", [], type=list)

    def populate_recent(self):
        self.recent_menu.clear()
        for path in self.recent():
            self.recent_menu.addAction(path).triggered.connect(lambda checked=False, p=path: self.open_project(p))

    def remember(self):
        path = str(self.project_path)
        self.settings.setValue("recentProjects", [path, *(p for p in self.recent() if key_for(p) != key_for(path))][:5])
        self.populate_recent()

    def project_data(self):
        return dict(format="synco-project", version=1,
                    names=self.timeline.names, muted=sorted(self.timeline.muted), solo=sorted(self.timeline.solo),
                    project_name=self.project_name, formats=self.export_formats,
                    sequence=self.sequence.text(), fps=self.fps.currentIndex(), multicam=self.multi.isChecked(),
                    view=self.timeline_view(), playhead=self.frame)

    def save_project(self, path=None):
        if path is None and self.project_path is None:
            return self.save_as()
        path = Path(path or self.project_path).absolute()
        def saved(_):
            self.clear_autosave()
            self.project_path = path
            self.dirty = False
            self.undo_stack.setClean()
            self.update_title()
            self.remember()
        return self.write_project(path, path.parent, self.project_data(), saved)

    def write_project(self, path, base, data, done):
        def work():
            path.parent.mkdir(parents=True, exist_ok=True)
            data["clips"] = synco_project.pack(self.clips, self.results, base, self.report_progress)
            self.report_progress(len(self.clips), len(self.clips)+1, "Writing - " + path.name)
            synco_project.write(path, data, self.report_progress)
        return self.wait_for_worker("Saving project…", work, done)

    def save_as(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save project", str(self.project_path or "Untitled.synco"),
                                               "Synco projects (*.synco)")
        return bool(path) and self.save_project(path)

    def maybe_save(self):
        if not self.modified:
            return True
        answer = QMessageBox.question(self, "Save project", "Save changes to this project?",
                                      QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel, QMessageBox.Save)
        return answer == QMessageBox.Discard or (answer == QMessageBox.Save and self.save_project())

    def locate_missing(self, paths):
        names = "\n".join(str(p) for p in paths)
        box = QMessageBox(QMessageBox.Warning, "Missing media", names, QMessageBox.Ok, self)
        locate = box.addButton("Locate folder...", QMessageBox.ActionRole)
        box.exec()
        if box.clickedButton() == locate:
            return QFileDialog.getExistingDirectory(self, "Locate missing media")

    def answer_locate(self, missing, reply):
        try:
            reply.append(self.locate_missing(missing))
        finally:
            reply[0].set()

    def unpack_project(self, data, base):
        def locate(missing):
            reply = [threading.Event()]
            self.signals.locate.emit(missing, reply)
            while not reply[0].wait(.1):
                if self.cancel_event.is_set():
                    raise Cancelled()
            return reply[-1]
        def progress(n, total, item):
            self.report_progress(1 + n / max(1, total), 2, f"{item} ({n} of {total})")
        return synco_project.unpack(data["clips"], base, locate, progress)

    def apply_project(self, path, data, base, recovered=False, unpacked=None):
        clips, results, groups, relinked = unpacked or synco_project.unpack(data["clips"], base, self.locate_missing)

        def track_id(tid):
            group, *rest = tid.rsplit("|", 3)
            return "|".join([groups.get(group, group), *rest])

        names = {track_id(k): v for k, v in data.get("names", {}).items()}
        muted, solo = ({track_id(k) for k in data.get(field, [])} for field in ("muted", "solo"))
        zoom, horizontal, vertical = map(int, data.get("view", [0, 0, 0]))
        fps, playhead = int(data.get("fps", 0)), int(data.get("playhead", 0))
        self.loading = True
        try:
            self.pause()
            self.undo_stack.clear()
            self.project_path, self.clips, self.results = path, clips, results
            self.timeline.names, self.timeline.muted, self.timeline.solo = names, muted, solo
            self.selected_header = self.viewer.selected = None
            self.project_name = data.get("project_name", "")
            self.export_formats = list(data.get("formats", []))
            self.sequence.setText(data.get("sequence", "Synco Multicam"))
            self.search.clear()
            self.fps.blockSignals(True)
            self.fps.setCurrentIndex(fps)
            self.fps.blockSignals(False)
            self.multi.setChecked(bool(data.get("multicam")))
            self.single.setChecked(not self.multi.isChecked())
            self.exported = False
            self.refresh()
            self.restore_view((zoom, horizontal, vertical))
            self.seek(playhead / self.rate)
            self.dirty = recovered or relinked
            self.status.setText(f"Opened {path.name}" if path else IDLE_HINT)
            self.update_title()
        finally:
            self.loading = False

    def new_project(self):
        if not self.busy and self.maybe_save():
            self.clear_autosave()
            self.apply_project(None, {"clips": []}, Path.cwd())

    def open_project(self, path=None):
        if self.busy:
            return False
        if path is None:
            path, _ = QFileDialog.getOpenFileName(self, "Open project", "", "Synco projects (*.synco)")
        if not path or not self.maybe_save():
            return False
        path = Path(path).absolute()
        def read():
            self.report_progress(0, 1, "Reading project - " + path.name)
            def reading(n, total, item):
                self.report_progress(n / max(total, 1), 2, f"{item} ({n} of {total} bytes)")
            data = synco_project.read(path, reading)
            return data, self.unpack_project(data, path.parent)

        def opened(result):
            data, unpacked = result
            self.apply_project(path, data, path.parent, unpacked=unpacked)
            self.clear_autosave()
            self.remember()

        return self.wait_for_worker("Opening project…", read, opened)

    def autosave_path(self):
        folder = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Synco" / "autosave"
        name = self.project_path.name if self.project_path else "Untitled.synco"
        return folder / (name + ".autosave")

    def clear_autosave(self, path=None):
        path = path or self.active_autosave
        if path is None:
            return
        try:
            path.unlink(missing_ok=True)
            if path == self.active_autosave:
                self.active_autosave = None
        except OSError as exc:
            self.status.setText(str(exc))

    def autosave(self):
        if self.busy or not self.modified or self.loading:
            return
        path = self.autosave_path()
        base = self.project_path.parent if self.project_path else path.parent
        data = self.project_data()
        data["project"] = str(self.project_path) if self.project_path else None
        self.write_project(path, base, data, lambda _: setattr(self, "active_autosave", path))

    def offer_recovery(self):
        folder = self.autosave_path().parent
        def candidates():
            files = sorted(folder.glob("*.synco.autosave"), key=lambda p: p.stat().st_mtime, reverse=True)
            found = []
            for n, path in enumerate(files):
                self.report_progress(n, len(files), "Checking recovery - " + path.name)
                try:
                    data = synco_project.read(path)
                    project = Path(data["project"]) if data.get("project") else None
                    if not project or not project.exists() or project.stat().st_mtime_ns < path.stat().st_mtime_ns:
                        found.append((path, project, data))
                except (OSError, KeyError, TypeError, ValueError) as exc:
                    logging.warning("Recovery failed for %s: %s", path, exc)
            self.report_progress(len(files), len(files), "Checked recovery files")
            return found

        found = []
        if not self.wait_for_worker("Checking recovery files…", candidates, found.extend):
            return
        if not found:
            self.status.setText(IDLE_HINT)
        for path, project, data in found:
            try:
                name = project.name if project else "Untitled"
                answer = QMessageBox.question(self, "Recover project", f"Recover autosaved changes to {name}?",
                                              QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
                if answer == QMessageBox.Yes:
                    base = project.parent if project else path.parent
                    if not self.wait_for_worker("Opening recovery…", lambda: self.unpack_project(data, base),
                            lambda unpacked: self.apply_project(project, data, base, True, unpacked)):
                        break
                    self.active_autosave = path
                    if project:
                        self.remember()
                    break
                self.clear_autosave(path)
            except (OSError, KeyError, ValueError, TypeError) as exc:
                self.status.setText(f"Recovery failed: {exc}")

    def make_toolbar(self):
        toolbar = QToolBar("Media and sequence")
        toolbar.setMovable(False)
        toolbar.setFloatable(False)
        self.addToolBar(toolbar)
        mark = LogoLabel(28)
        toolbar.addWidget(mark)
        brand = QLabel("Synco")
        brand.setObjectName("wordmark")
        toolbar.addWidget(brand)
        toolbar.addSeparator()

        def action(title, glyph, slot, shortcut="", name=""):
            widget = button(title, slot, glyph, name)
            widget.setToolTip(f"{title} ({shortcut})" if shortcut else title)
            if shortcut:
                QShortcut(QKeySequence(shortcut), self, activated=widget.click)
            toolbar.addWidget(widget)
            return widget

        self.add_files_button = action("Add Files", "files", self.add_files, "Ctrl+I")
        self.add_folder_button = action("Add Folder", "folder", self.add_folder, "Ctrl+Shift+O")
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        toolbar.addWidget(spacer)
        self.sequence_label = QLabel("Sequence name")
        self.sequence_label.setObjectName("secondary")
        self.sequence_label_action = toolbar.addWidget(self.sequence_label)
        self.sequence = QLineEdit("Synco Multicam")
        self.sequence.setAcceptDrops(False)
        self.sequence.setFixedWidth(144)
        self.sequence.setAccessibleName("Sequence name")
        self.sequence.setToolTip("Sequence name")
        toolbar.addWidget(self.sequence)
        fps_label = QLabel("  FPS")
        fps_label.setObjectName("secondary")
        toolbar.addWidget(fps_label)
        self.fps = RateBox()
        self.fps.setAccessibleName("Sequence frame rate")
        self.fps.addItems(("Auto", *FPS_CHOICES))
        self.fps.setFixedWidth(136)
        toolbar.addWidget(self.fps)
        toolbar.addSeparator()
        self.theme_button = action("", "sun", self.toggle_theme, name="ghost")
        self.sync_button = action("Sync", "sync", self.sync, "Ctrl+Enter", "primary")
        self.export_button = action("Export…", "export", self.export)
        self.export_button.setToolTip("Export (Ctrl+E)")
        for shortcut in ("Return", "Enter", "Ctrl+Return"):
            QShortcut(QKeySequence(shortcut), self, activated=self.sync_button.click)

    def set_theme(self, mode):
        self.settings.setValue("theme", mode)
        apply_theme(QApplication.instance(), mode)

    def toggle_theme(self):
        self.set_theme("dark" if QApplication.instance().resolved_theme == "light" else "light")

    def refresh_theme(self):
        app = QApplication.instance()
        self.theme_actions[app.theme_mode].setChecked(True)
        light = app.resolved_theme == "light"
        tip = "Switch to dark mode" if light else "Switch to light mode"
        self.theme_button.setToolTip(tip)
        self.theme_button.setAccessibleName(tip)
        self.theme_button.set_glyph("moon" if light else "sun", "button_icon")
        self.search_action.setIcon(icon("search"))
        self.table.viewport().update()

    def make_table(self):
        panel = QFrame()
        panel.setObjectName("panel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        header, tools = section("Media pool")
        self.search = QLineEdit()
        self.search.setAcceptDrops(False)
        self.search.setAccessibleName("Search media")
        self.search.setPlaceholderText("Search name or device")
        self.search.setClearButtonEnabled(True)
        self.search.setFixedWidth(200)
        self.search_action = self.search.addAction(icon("search"), QLineEdit.LeadingPosition)
        tools.addWidget(self.search)
        self.remove_button = button("Remove", self.remove_selected, "remove", "ghost")
        self.remove_button.setToolTip("Remove selected clips (Del)")
        self.clear_button = button("Clear", self.clear, "clear", "ghost")
        self.clear_button.setToolTip("Clear")
        tools.addWidget(self.remove_button)
        tools.addWidget(self.clear_button)
        layout.addWidget(header)
        self.table = QTableView()
        self.model, self.proxy = ClipModel(), ClipProxy()
        self.proxy.setSourceModel(self.model)
        self.table.setModel(self.proxy)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(-1, Qt.AscendingOrder)
        self.table.setFont(QApplication.font())  # Windows gives tables their own font, without tabular figures.
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(28)
        self.table.verticalHeader().setMinimumSectionSize(22)
        self.table.setIconSize(QSize(16, 16))
        head = self.table.horizontalHeader()
        head.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        head.setMinimumSectionSize(44)
        for visual, (column, width) in enumerate(((0, 184), (7, 132), (5, 84), (1, 84), (4, 98), (3, 72),
                                                  (2, 62), (6, 54), (8, 56))):
            head.moveSection(head.visualIndex(column), visual)
            self.table.setColumnWidth(column, width)
        head.setStretchLastSection(True)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.table_menu)
        self.table.selectionModel().selectionChanged.connect(self.selection_changed)
        self.search.textChanged.connect(self.proxy.set_query)
        layout.addWidget(self.table)
        self.placeholder = QFrame(self.table.viewport())
        self.placeholder.setObjectName("card")
        box = QVBoxLayout(self.placeholder)
        box.setContentsMargins(24, 16, 24, 16)
        box.setSpacing(8)
        logo = LogoLabel(40)
        box.addWidget(logo, 0, Qt.AlignCenter)
        title = QLabel("Drop camera folders and the recorder audio here")
        title.setObjectName("heading")
        box.addWidget(title, 0, Qt.AlignCenter)
        rule = QLabel("Drop a folder with your camera and recorder files.")
        rule.setObjectName("secondary")
        box.addWidget(rule, 0, Qt.AlignCenter)
        actions = QHBoxLayout()
        actions.addStretch()
        self.card_folder = button("Add Folder", self.add_folder, "folder", "primary")
        self.card_files = button("Add Files", self.add_files, "files")
        actions.addWidget(self.card_folder)
        actions.addWidget(self.card_files)
        actions.addStretch()
        box.addLayout(actions)
        center = QVBoxLayout(self.table.viewport())
        center.addWidget(self.placeholder, 0, Qt.AlignCenter)
        self.top.addWidget(panel)

    def make_viewer(self):
        panel = QFrame()
        panel.setMinimumWidth(280)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        header, tools = section("Viewer")
        self.extra_cameras = QLabel()
        tools.addWidget(self.extra_cameras)
        self.single = button("Single", lambda: self.set_mode(False), name="segmentLeft")
        self.multi = button("Multicam", lambda: self.set_mode(True), name="segmentRight")
        modes = QHBoxLayout()
        modes.setSpacing(0)
        for widget in (self.single, self.multi):
            widget.setCheckable(True)
            modes.addWidget(widget)
        tools.addLayout(modes)
        self.present_button = button("Present", self.toggle_presentation)
        self.present_button.setToolTip("Present the viewer fullscreen (F5 or F11)")
        tools.addWidget(self.present_button)
        self.single.setChecked(True)
        layout.addWidget(header)
        self.viewer = CameraGrid()
        self.viewer.picked.connect(self.pick_tile)
        layout.addWidget(self.viewer)
        self.present_placeholder = QLabel(panel, alignment=Qt.AlignCenter, wordWrap=True)
        self.present_placeholder.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.present_placeholder.hide()
        self.top.addWidget(panel)

    def populate_screens(self):
        self.screen_menu.clear()
        wanted = self.settings.value("presentScreen", "")
        choices = [("Automatic", "")]
        for i, screen in enumerate(QApplication.screens(), 1):
            size = screen.size() * screen.devicePixelRatio()
            here = " (this screen)" if screen == self.screen() else ""
            choices.append((f"{i}. {screen.name()} ({size.width()}x{size.height()}){here}", screen.name()))
        selected = 0
        for i, (label, name) in enumerate(choices):
            item = self.screen_menu.addAction(label)
            item.setCheckable(True)
            self.screen_group.addAction(item)
            if name and name == wanted:
                selected = i
            item.triggered.connect(lambda checked, n=name: self.settings.setValue("presentScreen", n))
        self.screen_menu.actions()[selected].setChecked(True)

    def toggle_presentation(self):
        if self.presentation:
            self.presentation.close()
        elif self.end_frame:
            current = self.screen()
            target = present_screen(QApplication.screens(), current, self.settings.value("presentScreen", ""))
            window = self.presentation = PresentationWindow(target)
            window.closed.connect(self.restore_viewer)
            self.bind_playback_keys(window)
            for key in ("Esc", "F5", "F11"):
                QShortcut(QKeySequence(key), window, activated=window.close)
            QShortcut(QKeySequence("M"), window, activated=lambda: self.set_mode(not self.multi.isChecked()))
            label = self.present_placeholder
            label.setText(f"Presenting on {target.name() or 'this screen'}. Press Esc to exit.")
            label.parentWidget().layout().replaceWidget(self.viewer, label)
            label.show()
            window.layout().addWidget(self.viewer)
            self.viewer.set_presentation(True, self.multi.isChecked())
            self.viewer.show()
            # The video surface creates the native window on the old screen. Show it at the target first,
            # otherwise Windows goes fullscreen on the screen it came from.
            window.setScreen(target)
            window.setGeometry(target.geometry())
            window.setAttribute(Qt.WA_ShowWithoutActivating, target != current)
            window.show()
            window.showFullScreen()
            (self if target != current else window).activateWindow()
            keep_display_awake(True)

    def restore_viewer(self):
        label = self.present_placeholder
        label.parentWidget().layout().replaceWidget(label, self.viewer)
        label.hide()
        self.viewer.set_presentation(False, self.multi.isChecked())
        self.viewer.show()
        self.presentation = None
        keep_display_awake(False)
        self.activateWindow()

    def keyPressEvent(self, event):
        if self.presentation and event.key() == Qt.Key_Escape:
            self.presentation.close()
        else:
            super().keyPressEvent(event)

    def set_mode(self, multi):
        if self.multi.isChecked() != multi or self.single.isChecked() == multi:
            self.mark_dirty()
        self.multi.setChecked(multi)
        self.single.setChecked(not multi)
        self.update_viewer()

    def pick_tile(self, tid):
        self.selected_header = tid
        self.viewer.selected = tid
        self.set_mode(False)

    def pick_track(self, tid):
        self.selected_header = tid
        if self.timeline.headers[tid].track["kind"] == "video":
            self.viewer.selected = tid
            self.update_viewer()

    def edit_track(self):
        focus = QApplication.focusWidget()
        if isinstance(focus, TrackName) and not self.busy:
            focus.edit()
            return
        tid = self.selected_header or self.viewer.selected
        if not self.busy and tid in self.timeline.headers:
            self.timeline.headers[tid].name.edit()

    def update_viewer(self):
        extra = self.viewer.arrange(self.tracks, self.timeline.muted, self.timeline.solo, self.multi.isChecked(),
                                    self.frame, self.rate)
        self.extra_cameras.setText(f"+{extra}" if extra else "")
        for tid, header in self.timeline.headers.items():
            selected = tid == self.viewer.selected
            if header.property("selected") != selected:
                header.setProperty("selected", selected)
                header.style().unpolish(header)
                header.style().polish(header)
        self.show_frame()

    def rename_track(self, tid, text):
        header = self.timeline.headers.get(tid)
        if header:
            text = text.strip() or header.track["name"]
            header.name.setText(text)
            header.name.setToolTip(text)
        self.timeline.names[tid] = text
        self.mark_dirty()
        self.exported = False
        self.show_frame()

    def track_state_changed(self, kind):
        self.mark_dirty()
        if kind == "audio" and self.audio.mixer:
            self.audio.mixer.set_state(self.timeline.muted, self.timeline.solo)
        self.update_viewer()

    def sequence_fps(self, combo=None):
        choice = (combo or self.fps).currentText()
        if choice.startswith("Auto"):
            rates = self.video_rates()
            return rates.most_common(1)[0][0] if rates else synco_core.DEFAULT_FPS
        return float(choice)

    def refresh_plan(self):
        self.pause()
        seconds = self.frame / self.rate
        self.rate = synco_core._snap_rate(self.sequence_fps()).fps
        self.tracks = synco_core.build_tracks(self.results or (), self.rate)
        self.end_frame = max((c["end"] for t in self.tracks for c in t["clips"]), default=0)
        if self.presentation and not self.end_frame:
            self.presentation.close()
        self.frame = min(round(seconds * self.rate), self.end_frame)
        self.timeline.refresh(self.model.rows, self.tracks, self.rate)
        self.refresh_cut()
        if self.selected_header not in self.timeline.headers:
            self.selected_header = None
        self.update_viewer()
        for control in (self.transport, self.present_button, self.present_action):
            control.setEnabled(bool(self.end_frame))

    def show_frame(self):
        self.timeline.playhead = self.frame / self.rate
        self.timeline.viewport().update()
        self.clock.setText(f"{frame_timecode(self.frame, self.rate)}  /  {frame_timecode(self.end_frame, self.rate)}")
        running = self.playing and self.audio.seconds() > self.audio.origin
        if self.single.isChecked():
            target = self.viewer.single_target(self.frame, self.rate)
            if target and target["id"] not in self.viewer.tiles:
                return self.update_viewer()
        for tid, tile in self.viewer.tiles.items():
            tile.display(self.timeline.names.get(tid, tile.track["name"]), self.frame,
                         self.rate, running, self.single.isChecked())

    def play(self):
        if self.playing or not self.end_frame:
            return
        if self.frame >= self.end_frame:
            self.frame = 0
        self.playing = self.audio.start(self.tracks, self.rate, self.frame / self.rate,
                                        self.timeline.muted, self.timeline.solo)
        self.play_button.set_glyph("pause" if self.playing else "play", "text")
        self.show_frame()

    def pause(self):
        if self.playing:
            self.frame = min(self.end_frame, round(self.audio.seconds() * self.rate))
            self.audio.stop()
            self.playing = False
            self.play_button.set_glyph("play", "text")
            self.meters({})
            self.show_frame()

    def audio_failed(self, message):
        self.pause()
        self.status.setText(message)

    def seek(self, seconds):
        resume = self.playing
        self.pause()
        frame = max(0, min(self.end_frame, round(seconds * self.rate)))
        if frame != self.frame:
            self.mark_dirty()
        self.frame = frame
        self.show_frame()
        if resume and self.frame < self.end_frame:
            self.play()

    def stop(self):
        self.pause()
        self.seek(0)

    def scrub_start(self):
        self.resume_scrub = self.playing
        self.pause()

    def scrub_finish(self):
        if self.resume_scrub and self.frame < self.end_frame:
            self.play()
        self.resume_scrub = False

    def meters(self, levels):
        for tid, header in self.timeline.headers.items():
            if header.meter:
                header.meter.setValue(min(100, round(100 * levels.get(tid, 0))))

    def advance(self, seconds, levels):
        frame = min(self.end_frame, floor(seconds * self.rate))
        if frame != self.frame:
            self.mark_dirty()
            self.frame = frame
            self.show_frame()
            scroll = self.timeline.horizontalScrollBar()
            x = self.frame / self.rate * self.timeline.pps
            if not scroll.value() <= x < scroll.value() + scroll.pageStep():
                scroll.setValue(int(x))
        self.meters(levels)
        if frame >= self.end_frame:
            self.pause()
            if self.loop.isChecked():
                self.play()

    def toggle_play(self):
        self.pause() if self.playing else self.play()

    def make_timeline(self):
        panel = QFrame()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        header, tools = section("Timeline")
        self.timeline = Timeline()
        self.timeline.moveRequested.connect(self.move_clip)
        for key, step in (("Left", -1), ("Right", 1)):
            for prefix, frames in (("Alt+", step), ("Alt+Shift+", 10 * step)):
                QShortcut(QKeySequence(prefix + key), self, activated=lambda n=frames: self.nudge(n))
        self.timeline.trackPicked.connect(self.pick_track)
        self.timeline.renamed.connect(self.rename_track)
        self.timeline.stateChanged.connect(self.track_state_changed)
        self.timeline.seekRequested.connect(self.seek)
        self.timeline.scrubStarted.connect(self.scrub_start)
        self.timeline.scrubFinished.connect(self.scrub_finish)
        QShortcut(QKeySequence("F2"), self, activated=self.edit_track)
        tools.insertSpacing(1, 12)
        self.transport = QWidget()
        controls = QHBoxLayout(self.transport)
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(3)
        for glyph, tip, callback in (("start", "Go to start (Home)", lambda: self.seek(0)),
                                     ("play", "Play / pause (Space)", self.toggle_play),
                                     ("stop", "Stop", self.stop),
                                     ("end", "Go to end (End)", lambda: self.seek(self.end_frame / self.rate)),
                                     (None, "Loop playback", lambda: None)):
            control = button("" if glyph else "Loop", callback, glyph, "ghost")
            control.setToolTip(tip)
            control.setAccessibleName(tip)
            controls.addWidget(control)
            if glyph == "play":
                self.play_button = control
            if not glyph:
                self.loop = control
                control.setCheckable(True)
        self.clock = QLabel(objectName="clock")
        controls.addSpacing(8)
        controls.addWidget(self.clock)
        tools.insertWidget(2, self.transport)
        self.bind_playback_keys(self)
        zoom = QLabel("Zoom")
        zoom.setObjectName("secondary")
        tools.addWidget(zoom)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, 96)
        self.slider.setFixedWidth(108)
        self.slider.setAccessibleName("Timeline zoom")
        tools.addWidget(self.slider)
        tools.addWidget(button("Fit", self.timeline.fit, name="ghost"))
        self.slider.valueChanged.connect(self.timeline.set_zoom)
        self.timeline.zoomChanged.connect(self.slider.setValue)
        self.timeline.picked.connect(self.select_key)
        self.timeline.menuRequested.connect(self.context_menu)
        layout.addWidget(header)
        layout.addWidget(self.timeline)
        self.splitter.addWidget(panel)

    def bind_playback_keys(self, window):
        for key, action in (("Space", self.toggle_play), ("Home", lambda: self.seek(0)),
                            ("End", lambda: self.seek(self.end_frame / self.rate)),
                            ("K", self.pause), ("L", self.play)):
            QShortcut(QKeySequence(key), window, activated=action)
        for key, value, frames in (("Left", -1, True), ("Right", 1, True), ("Shift+Left", -1, False),
                                   ("Shift+Right", 1, False), ("J", -5, False)):
            QShortcut(QKeySequence(key), window, activated=lambda v=value, f=frames:
                      self.seek(self.frame / self.rate + (v / self.rate if f else v)))

    def make_status(self):
        bar = self.statusBar()
        bar.setSizeGripEnabled(False)
        bar.setContentsMargins(12, 2, 12, 2)
        self.status = StatusLabel(IDLE_HINT)
        self.status.setWordWrap(True)
        bar.addWidget(self.status, 1)
        self.progress = QProgressBar()
        self.progress.setFixedSize(220, 8)
        self.progress.setTextVisible(False)
        bar.addPermanentWidget(self.progress)
        self.cancel_button = button("Cancel", self.cancel_event.set)
        bar.addPermanentWidget(self.cancel_button)
        self.counts = QLabel()
        self.counts.setObjectName("secondary")
        bar.addPermanentWidget(self.counts)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "sequence_label_action"):
            self.sequence_label_action.setVisible(self.width() >= 1100)
        if hasattr(self, "drop_border"):
            self.drop_border.setGeometry(self.rect())

    def dragEnterEvent(self, event):
        if any(url.isLocalFile() for url in event.mimeData().urls()):
            self.drop_border.setGeometry(self.rect())
            self.drop_border.raise_()
            self.drop_border.show()
            event.acceptProposedAction()

    def dragLeaveEvent(self, event):
        self.drop_border.hide()
        event.accept()

    def dropEvent(self, event):
        self.drop_border.hide()
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths:
            event.acceptProposedAction()
            if self.busy:
                self.dropped.extend(paths)
            else:
                self.add_media(paths)

    def selected_keys(self):
        return {self.model.rows[self.proxy.mapToSource(index).row()].key
                for index in self.table.selectionModel().selectedRows()}

    def selection_changed(self):
        keys = self.selected_keys()
        self.timeline.select(keys)
        self.remove_button.setEnabled(bool(keys) and not self.busy)
        if hasattr(self, "menu_remove"):
            self.menu_remove.setEnabled(self.remove_button.isEnabled())

    def select_key(self, key):
        index = self.model.index(self.model.positions[key], 0)
        visible = self.proxy.mapFromSource(index)
        if not visible.isValid():
            self.search.clear()
            visible = self.proxy.mapFromSource(index)
        self.table.selectRow(visible.row())
        self.table.scrollTo(visible)
        self.table.setFocus()

    def table_menu(self, pos):
        index = self.table.indexAt(pos)
        if index.isValid():
            key = self.model.rows[self.proxy.mapToSource(index).row()].key
            self.context_menu(key, self.table.viewport().mapToGlobal(pos))

    def context_menu(self, key, pos):
        if key not in self.selected_keys():
            self.select_key(key)
        menu = QMenu(self)
        remove = menu.addAction("Remove")
        remove.setEnabled(not self.busy)
        device = menu.addMenu("Move to device")
        device.setObjectName("moveDevice")
        device.setEnabled(not self.busy and not self.results)
        for group, label in synco_core.device_labels(i["group"] for i in self.clips.values()).items():
            device.addAction(label, lambda checked=False, g=group: self.move_to_device(self.selected_keys(), g))
        device.addSeparator()
        def new_device():
            name, ok = QInputDialog.getText(self, "New device", "Device name")
            if ok and name.strip():
                self.move_to_device(self.selected_keys(), name.strip())
        device.addAction("New device…", new_device)
        reveal = menu.addAction("Reveal in Explorer")
        copy = menu.addAction("Copy path")
        action = menu.exec(pos)
        path = self.clips.get(key, {}).get("path")
        if action == remove:
            self.remove_selected()
        elif action == reveal and path:
            self.reveal(path)
        elif action == copy and path:
            QApplication.clipboard().setText(path)
        menu.deleteLater()

    def move_to_device(self, keys, group):
        if isinstance(keys, str):
            keys = [keys]
        if keys and not self.results and not self.busy:
            self.undo_stack.push(MoveDevice(self, keys, group))
            self.update_controls()

    def reveal(self, path):
        subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])

    def refresh(self):
        self.model.refresh(self.clips, self.results, synco_core._snap_rate(self.sequence_fps()).fps)
        self.placeholder.setVisible(not self.clips)
        self.update_auto_fps()
        self.refresh_plan()
        synced = sum(r["start"] is not None and (r.get("placement") != "timestamp" or r.get("reference") or r.get("confidence") is not None) for r in self.results or ())
        groups = len({r["component"] for r in self.results or () if r.get("component") is not None})
        n = len(self.clips)
        weak = sum(row.values[5].startswith("weak") for row in self.model.rows)
        failed = sum(row.color == "red" for row in self.model.rows)
        self.counts.setText("   ·   ".join(filter(None, (
            f"{n} clip{'s' if n != 1 else ''}", f"{synced} synced" + (f" ({weak} weak)" if weak else ""),
            f"{failed} need{'s' if failed == 1 else ''} attention" if failed else "",
            f"{groups} group{'s' if groups != 1 else ''}"))))
        self.update_controls()

    def startup_updates(self):
        settings = self.settings
        if not settings.contains("updateNotice") and settings.value("checkUpdates", True, type=bool):
            self.statusBar().showMessage("Synco contacts github.com only to read the latest release version.", 15000)
            settings.setValue("updateNotice", True)
        previous = settings.value("lastAppVersion")
        if previous != synco_core.__version__ and os.name == "nt":
            import synco_plugins as plugins
            try:
                states = [plugins.status(k) for k in plugins.LABELS]
                changed = plugins.record().get("updatedBy") == synco_core.__version__
                if any(state.startswith("Update available") for state in states):
                    message = "Editor plugins need updating"
                elif changed or (previous and any(state.startswith("Installed") for state in states)):
                    message = "Editor plugins were updated. Restart open editors."
                else:
                    message = ""
                if message:
                    banner = self.top_banner("Editor plugins")
                    banner.addWidget(QLabel(message))
                    banner.addWidget(button("Plugins", self.plugins_action.trigger))
                    banner.addWidget(button("Dismiss", banner.deleteLater))
                settings.setValue("lastAppVersion", synco_core.__version__)
            except (OSError, ValueError) as exc:
                logging.warning("Could not inspect editor plugins: %s", exc)
        self.check_updates()

    def top_banner(self, title):
        bar = QToolBar(title, self)
        bar.setMovable(False)
        self.addToolBarBreak(Qt.TopToolBarArea)
        self.addToolBar(Qt.TopToolBarArea, bar)
        return bar

    def check_updates(self, manual=False):
        settings = self.settings
        if self.download_cancel is not None:
            return
        if self.checking_release:
            self.manual_update_check |= manual
            if manual:
                self.statusBar().showMessage("Checking GitHub for updates...")
            return
        if not manual and not settings.value("checkUpdates", True, type=bool):
            return
        previews = settings.value("includePre", False, type=bool)
        cache = "updatePreview/" if previews else "updateStable/"
        now = int(time.time())
        last = settings.value(cache + "time", 0, type=int)
        if not manual and 0 <= now - last < synco_update.DAY:
            try:
                self.show_update(json.loads(settings.value(cache + "result", "null")))
            except (ValueError, KeyError, TypeError):
                logging.warning("Invalid cached update metadata")
            return
        self.checking_release = True
        settings.setValue(cache + "time", now)
        if manual:
            self.statusBar().showMessage("Checking GitHub for updates...")
        def fetch():
            release, error = None, ""
            try:
                release = synco_update.check_update(synco_core.__version__, previews)
            except Exception as exc:
                error = str(exc)
            try:
                self.signals.release.emit(release, error, previews, manual)
            except RuntimeError:
                pass  # Window closed while the request was in flight.
        threading.Thread(target=fetch, name="Synco update check", daemon=True).start()

    def checked_release(self, release, error, previews, manual):
        self.checking_release = False
        manual = manual or self.manual_update_check
        self.manual_update_check = False
        channel_changed = previews != self.settings.value("includePre", False, type=bool)
        if error:
            if channel_changed:
                self.check_updates(manual)
            elif manual:
                self.statusBar().showMessage("Update check failed: " + error, 10000)
            else:
                logging.info("Automatic update check failed: %s", error)
            return
        cache = "updatePreview/" if previews else "updateStable/"
        self.settings.setValue(cache + "result", json.dumps({"tag": release["tag"]} if release else None))
        if channel_changed:
            self.check_updates(manual)
            return
        if manual or self.settings.value("checkUpdates", True, type=bool):
            self.show_update(release, manual)
        if manual:
            self.statusBar().showMessage("Update check complete." if release else "Synco is up to date.", 8000)

    def dismiss_update(self):
        if self.update_banner:
            self.removeToolBar(self.update_banner)
            self.update_banner.deleteLater()
            self.update_banner = None
        if self.update_tray:
            self.update_tray.hide()

    def bring_to_front(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def notify_update(self, version):
        from PySide6.QtWidgets import QSystemTrayIcon
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        if self.update_tray is None:
            self.update_tray = QSystemTrayIcon(self.windowIcon(), self)
            self.update_tray.messageClicked.connect(self.bring_to_front)
            self.update_tray.activated.connect(self.bring_to_front)
        self.update_tray.setToolTip(f"Synco {version} is available")
        self.update_tray.show()
        self.update_tray.showMessage("Synco update available", f"Synco {version} is ready to install. Click to open Synco.",
                                     self.windowIcon(), 15000)

    def show_update(self, release, manual=False):
        self.dismiss_update()
        if not release:
            return
        tag = release["tag"]
        if not isinstance(tag, str):
            raise ValueError("Invalid release tag")
        version = tag.removeprefix("v")
        if (synco_update.version_number(tag) <= synco_update.version_number(synco_core.__version__)
                or not manual and version == self.settings.value("skipVersion")):
            return
        banner = self.update_banner = self.top_banner("Update available")
        banner.setObjectName("updateBanner")
        banner.addWidget(QLabel(f"Synco {version} is available"))
        banner.addWidget(button("Release notes", lambda: QDesktopServices.openUrl(QUrl(f"{synco_update.REPO}/releases/tag/{tag}"))))
        install = button("Download and install", lambda: self.download_update(release))
        install.setObjectName("updateInstall")
        banner.addWidget(install)
        banner.addWidget(button("Later", self.dismiss_update))
        def skip():
            self.settings.setValue("skipVersion", version)
            self.dismiss_update()
        banner.addWidget(button("Skip this version", skip))
        if not manual and self.settings.value("notifiedVersion") != version:
            self.settings.setValue("notifiedVersion", version)
            self.notify_update(version)

    def download_update(self, release):
        if self.download_cancel is not None:
            return
        from PySide6.QtWidgets import QProgressDialog
        previews = self.settings.value("includePre", False, type=bool)
        cancel = self.download_cancel = threading.Event()
        self.download_dialog = QProgressDialog("Downloading Synco installer...", "Cancel", 0, 100, self)
        self.download_dialog.setObjectName("updateDialog")
        bar = QProgressBar()
        bar.setTextVisible(False)
        bar.setFixedHeight(8)
        self.download_dialog.setBar(bar)
        self.download_dialog.setMinimumWidth(380)
        self.download_dialog.setWindowTitle("Synco update")
        self.download_dialog.setAutoClose(False)
        self.download_dialog.setAutoReset(False)
        self.download_dialog.canceled.connect(cancel.set)
        self.download_dialog.show()
        def work():
            result, error = None, ""
            try:
                folder = Path(os.environ["LOCALAPPDATA"]) / "Synco/updates"
                # Fetch authoritative asset metadata even when the banner came from settings.
                current = synco_update.release_by_tag(release["tag"], synco_core.__version__, previews)
                result = synco_update.download(current, folder, cancel, self.signals.download_progress.emit)
            except Exception as exc:
                error = str(exc)
            try:
                self.signals.downloaded.emit(result, error)
            except RuntimeError:
                pass
        threading.Thread(target=work, name="Synco installer download", daemon=False).start()

    def download_progress_changed(self, percent):
        if self.download_cancel is not None:
            self.download_dialog.setValue(percent)
            self.download_dialog.setLabelText(f"Downloading Synco installer...  {percent}%")

    def download_finished(self, result, error):
        cancelled = self.download_cancel.is_set()
        self.download_dialog.deleteLater()
        self.download_cancel = None
        if error or cancelled:
            self.statusBar().showMessage("Download cancelled." if cancelled else error, 15000)
            return
        if QMessageBox.question(self, "Synco update", "Close Synco and open the verified installer?") != QMessageBox.Yes:
            return
        if self.busy:
            self.statusBar().showMessage("Finish the current operation before installing the update.", 10000)
            return
        try:
            with synco_update.verified_installer(*result) as installer:
                if self.close():
                    os.startfile(installer)
        except (OSError, ValueError) as exc:
            self.show()
            QMessageBox.warning(self, "Synco update", str(exc))

    def preferences(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Preferences")
        layout = QFormLayout(dialog)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setHorizontalSpacing(20)
        layout.setVerticalSpacing(10)
        layout.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        appearance = RateBox()
        for mode in THEME_MODES:
            appearance.addItem(mode.title(), mode)
        appearance.setCurrentIndex(appearance.findData(QApplication.instance().theme_mode))
        layout.addRow("Appearance", appearance)
        options = synco_cache.preferences(self.settings)
        folder = QLineEdit(str(synco_cache.directory(options["cache_dir"])))
        folder.setMinimumWidth(320)
        browse = QPushButton("Browse…")
        row = QHBoxLayout()
        row.addWidget(folder)
        row.addWidget(browse)
        layout.addRow("Cache folder", row)
        if os.environ.get("SYNCO_CACHE_DIR"):
            folder.setReadOnly(True)
            folder.setToolTip("Set by SYNCO_CACHE_DIR")
            browse.setEnabled(False)
        limit = QDoubleSpinBox()
        limit.setRange(0, 100000)
        limit.setSuffix(" GB")
        limit.setValue(options["cache_limit"] / 1e9)
        layout.addRow("Maximum size", limit)
        clear = QPushButton()
        layout.addRow(clear)

        def selected():
            return synco_cache.directory(folder.text().strip())

        def refresh_size():
            cache_size(None)

        def cache_size(limit):
            directory = selected()
            def finished(size):
                clear.setText(f"Clear cache ({size / 1e6:,.2f} MB)")
                clear.setEnabled(size > 0)
            self.wait_for_worker("Cache maintenance…", lambda: synco_cache.trim(
                directory, limit, self.report_progress), finished)

        def choose():
            chosen = QFileDialog.getExistingDirectory(dialog, "Cache folder", str(selected()))
            if chosen:
                folder.setText(chosen)
                refresh_size()

        def empty():
            cache_size(0)

        browse.clicked.connect(choose)
        clear.clicked.connect(empty)
        folder.editingFinished.connect(refresh_size)
        refresh_size()
        prefs = tools.preferences(self.settings)
        quick = QCheckBox("Quick match for long clips")
        quick.setChecked(prefs["quick_match"])
        layout.addRow(quick)
        naming = QCheckBox("Use versioned export names")
        naming.setChecked(prefs["versioned"])
        layout.addRow(naming)
        minimum, maximum = QDoubleSpinBox(), QDoubleSpinBox()
        for box, label, value in ((minimum, "Minimum shot", prefs["min_shot"]),
                                  (maximum, "Maximum shot", prefs["max_shot"])):
            box.setRange(.1, 600)
            box.setValue(value)
            box.setSuffix(" s")
            layout.addRow(label, box)
        minimum.valueChanged.connect(lambda v: maximum.setMinimum(v))
        maximum.setMinimum(minimum.value())
        updates = QCheckBox("Check for updates automatically")
        updates.setChecked(self.settings.value("checkUpdates", True, type=bool))
        previews = QCheckBox("Include pre-releases")
        previews.setChecked(self.settings.value("includePre", False, type=bool))
        layout.addRow(updates)
        layout.addRow(previews)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setObjectName("primary")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addRow(buttons)
        if dialog.exec() == QDialog.Accepted:
            self.set_theme(appearance.currentData())
            channel_changed = previews.isChecked() != self.settings.value("includePre", False, type=bool)
            enabled_now = updates.isChecked() and not self.settings.value("checkUpdates", True, type=bool)
            if channel_changed or not updates.isChecked():
                self.dismiss_update()
            self.settings.setValue("checkUpdates", updates.isChecked())
            self.settings.setValue("includePre", previews.isChecked())
            if enabled_now or (channel_changed and updates.isChecked()):
                self.check_updates()
            if not folder.isReadOnly():
                self.settings.setValue("cacheFolder", str(selected()))
            self.settings.setValue("cacheGB", limit.value())
            self.settings.setValue("quickMatch", quick.isChecked())
            self.settings.setValue("versionedNames", naming.isChecked())
            self.settings.setValue("minShot", minimum.value())
            self.settings.setValue("maxShot", maximum.value())
            self.refresh_cut()
            cache_size(round(limit.value() * 1e9))

    def update_controls(self):
        for widget in (self.add_files_button, self.add_folder_button, self.card_files,
                       self.card_folder, self.sequence, self.fps):
            widget.setEnabled(not self.busy)
        for widget in (self.clear_button, self.sync_button):
            widget.setEnabled(bool(self.clips) and not self.busy)
        self.remove_button.setEnabled(bool(self.selected_keys()) and not self.busy)
        self.export_button.setEnabled(not self.busy and any(r["start"] is not None for r in self.results or ()))
        self.timeline.header_area.setEnabled(not self.busy)
        for item in self.file_actions:
            item.setEnabled(not self.busy)
        self.menu_export.setEnabled(self.export_button.isEnabled())
        self.menu_merge.setEnabled(not self.busy and any(r.get("start") is not None and r["info"].get("has_video")
                                                        for r in self.results or ()))
        self.menu_report.setEnabled(not self.busy and bool(self.results))
        self.menu_remove.setEnabled(self.remove_button.isEnabled())
        self.preferences_action.setEnabled(not self.busy)
        for item, enabled in zip(self.undo_actions, (self.undo_stack.canUndo(), self.undo_stack.canRedo())):
            item.setEnabled(enabled and not self.busy)
        self.progress.setVisible(self.busy)
        self.cancel_button.setVisible(self.busy)
        self.cancel_button.setEnabled(self.busy and self.cancellable)

    def wait_for_worker(self, label, work, apply):
        if self.busy:
            return False
        loop = QEventLoop(self)
        complete = False
        def finished(result):
            nonlocal complete
            apply(result)
            complete = True
        self.signals.finished.connect(loop.quit)
        try:
            self.start_worker(label, work, finished, True)
            loop.exec()
        finally:
            self.signals.finished.disconnect(loop.quit)
            loop.deleteLater()
        return complete

    def start_worker(self, label, work, done, cancellable=False):
        if self.busy:
            return
        self.pause()
        self.busy, self.cancellable, self.on_success = True, cancellable, done
        self.cancel_event.clear()
        self.status.setText(label)
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        self.op_started = time.monotonic()
        self.progress_snapshot = (0, 1, label)
        self.progress_lines = []
        self.log_progress = label.startswith(("Export", "Merging", "Rendering", "Syncing"))
        self.last_line = None
        self.progress_timer.start()
        self.progress_dialog = None
        if label.startswith(("Export", "Merging", "Rendering", "Cache", "Opening", "Saving", "Syncing")):
            dialog = self.progress_dialog = QDialog(QApplication.activeModalWidget() or self)
            dialog.setWindowTitle(label.rstrip("…"))
            layout = QVBoxLayout(dialog)
            self.op_bar = QProgressBar()
            self.op_lines = QPlainTextEdit()
            self.op_lines.setReadOnly(True)
            self.op_status = QLabel(label)
            layout.addWidget(self.op_status)
            layout.addWidget(self.op_bar)
            layout.addWidget(self.op_lines)
            layout.addWidget(button("Cancel", self.cancel_event.set))
            dialog.rejected.connect(self.cancel_event.set)
            dialog.resize(510, 240)
            dialog.show()
        self.update_controls()

        def run():
            try:
                result = work()
            except Cancelled:
                self.signals.finished.emit(None, "")
            except Exception as exc:
                self.signals.finished.emit(exc, str(exc) or type(exc).__name__)
            else:
                self.signals.finished.emit(result, "")

        threading.Thread(target=run, daemon=True).start()

    def report_progress(self, done, total, message):
        if self.cancel_event.is_set():
            raise Cancelled()
        with self.progress_lock:
            self.progress_snapshot = done, total, message
            line = message.split(" - decoded ")[0]
            if self.log_progress and line != self.last_line:
                self.progress_lines.append(line)
                self.last_line = line

    def flush_progress(self):
        with self.progress_lock:
            snapshot = self.progress_snapshot
            lines, self.progress_lines = self.progress_lines, []
        self.signals.progress.emit(*snapshot)
        if lines and self.progress_dialog:
            self.op_lines.appendPlainText("\n".join(lines))

    def on_progress(self, done, total, message):
        value = round(10000 * done / total) if total else 10000
        self.progress.setRange(0, 10000)
        self.progress.setValue(value)
        elapsed = time.monotonic() - self.op_started
        eta = f"{elapsed * (total - done) / done:.0f}s" if done else "calculating"
        counter = "" if re.search(r"\(\d+ of \d+\)", message) else f" ({done:g} of {total:g})"
        self.status.setText(f"{message}{counter}  ·  Elapsed {elapsed:.0f}s  ·  ETA {eta}")
        if self.progress_dialog:
            self.op_bar.setRange(0, 10000)
            self.op_bar.setValue(value)
            self.op_status.setText(self.status.text())

    def worker_finished(self, result, error):
        self.progress_timer.stop()
        self.flush_progress()
        self.busy = False
        if self.progress_dialog:
            self.progress_dialog.hide()
            self.progress_dialog.deleteLater()
            self.progress_dialog = None
        if self.closing:
            self.close()
            return
        try:
            if self.cancel_event.is_set():
                self.status.setText("Sync cancelled" if self.on_success == self.sync_finished else
                                    "Import cancelled" if self.on_success == self.media_added else "Export cancelled")
            elif error and self.on_success == self.sync_finished:
                self.status.setText("Sync failed.")
                self.show_sync_errors(" ".join(synco_core.friendly_error(result or error, {})),
                                      getattr(result, "log_path", None), error)
            elif error:
                raise RuntimeError(error)
            else:
                self.on_success(result)
        except Exception as exc:
            self.status.setText("Operation failed.")
            QMessageBox.critical(self, "Synco", str(exc))
        self.update_controls()
        if self.dropped:
            paths, self.dropped = self.dropped, []
            self.add_media(paths)

    def add_files(self):
        patterns = " ".join(f"*{ext}" for ext in sorted(synco_core.MEDIA_EXTS))
        paths, _ = QFileDialog.getOpenFileNames(self, "Add media files", "", f"Media files ({patterns})")
        if paths:
            self.add_media(paths)

    def add_folder(self):
        if folder := QFileDialog.getExistingDirectory(self, "Add media folder"):
            self.add_media([folder])

    def add_media(self, paths, folder=None):
        inputs = [folder] if folder is not None else list(paths)
        existing = list(self.clips.values())
        def work():
            added, failures = tools.read_media(map(os.path.abspath, inputs), existing, self.report_progress)
            return [(key_for(i["path"]), i) for i in added], failures
        self.start_worker("Scanning files…", work, self.media_added, True)

    def media_added(self, outcome):
        added, failures = outcome
        if added:
            if not self.confirm_discard():
                self.status.setText("No new media added.")
                return
            self.results, self.exported = None, False
            self.undo_stack.clear()
            self.mark_dirty()
            self.clips.update(added)
            self.refresh()
        summary = f"Added {len(added)} clip(s)." if added else "No new media added."
        if added:
            devices = {i["group"] for i in self.clips.values() if "error" not in i}
            cameras = len({i["group"] for i in self.clips.values() if i.get("has_video")})
            summary += f" Detected {cameras} cameras and {len(devices) - cameras} audio devices."
        if failures:
            error = failures[0]
            if len(failures) > 1:
                error += f" ... and {len(failures) - 1} more"
            summary = summary + " " + error if any("error" not in i for _, i in added) else error
        self.status.setText(summary)

    def confirm_discard(self, closing=False):
        lines = ["An operation is in progress. Close Synco?"] if closing and self.busy else []
        if self.results and not self.exported:
            lines.append(f"This discards the current sync of {len(self.results)} clips.")
        return not lines or QMessageBox.question(self, "Synco", "\n".join(lines),
                                                 QMessageBox.Ok | QMessageBox.Cancel,
                                                 QMessageBox.Cancel) == QMessageBox.Ok

    def closeEvent(self, event):
        if not self.closing and ((self.busy and QMessageBox.question(
                self, "Synco", "An operation is in progress. Close Synco?", QMessageBox.Ok | QMessageBox.Cancel,
                QMessageBox.Cancel) != QMessageBox.Ok) or not self.maybe_save()):
            event.ignore()
            return
        self.pause()
        if self.busy:
            self.closing = True
            self.cancel_event.set()
            self.status.setText("Closing after the current operation…")
            self.setEnabled(False)
            event.ignore()
            return
        if self.download_cancel is not None:
            self.download_cancel.set()
        if self.presentation:
            self.presentation.close()
        self.settings.setValue("geometry", self.saveGeometry())
        self.settings.setValue("splitter", self.splitter.saveState())
        self.clear_autosave()
        event.accept()

    def remove_selected(self):
        removed = self.selected_keys()
        if self.busy or not removed:
            return
        if self.results is not None:
            if any(r["start"] is not None and key_for(r["path"]) in removed for r in self.results):
                self.exported = False
            self.results = [r for r in self.results if key_for(r["path"]) not in removed] or None
        for key in removed:
            del self.clips[key]
        self.undo_stack.clear()
        self.mark_dirty()
        self.refresh()
        self.status.setText(f"Removed {len(removed)} clip(s)." if self.clips else IDLE_HINT)
        if self.results and not self.export_button.isEnabled():
            self.status.setText(NO_POSITION)

    def clear(self):
        if self.confirm_discard():
            self.undo_stack.clear()
            self.mark_dirty()
            self.clips.clear()
            self.results, self.exported = None, False
            self.refresh()
            self.status.setText(IDLE_HINT)

    def sync(self):
        groups = {info["path"]: info["group"] for info in sorted(self.clips.values(), key=synco_core.record_order)}
        options = synco_cache.preferences(self.settings)
        options["quick_match"] = self.settings.value("quickMatch", True, type=bool)
        options["place_unmatched"] = self.place_unmatched.isChecked()
        options["detailed_progress"] = True
        self.start_worker("Syncing clips…", lambda: synco_core.sync(groups, progress=self.report_progress,
                                                                    groups=groups, **options),
                          self.sync_finished, cancellable=True)

    def open_logs_folder(self, path=None):
        folder = Path(path).parent if path else synco_core.logs_directory()
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def show_sync_errors(self, summary, log_path, raw=""):
        details = raw
        if log_path:
            try:
                details = Path(log_path).read_text(encoding="utf-8")
            except OSError as exc:
                details += f"\n{log_path}\n{exc}"
        box = QMessageBox(QMessageBox.Warning, "Sync details", summary, QMessageBox.Ok, self)
        box.setTextFormat(Qt.PlainText)
        box.setDetailedText(details)
        open_folder = box.addButton("Open log folder", QMessageBox.ActionRole)
        copy = box.addButton("Copy details", QMessageBox.ActionRole)
        open_folder.clicked.connect(lambda: self.open_logs_folder(log_path))
        copy.clicked.connect(lambda: QApplication.clipboard().setText(details))
        box.setAttribute(Qt.WA_DeleteOnClose)
        box.open()

    def sync_finished(self, results):
        self.undo_stack.clear()
        self.mark_dirty()
        self.pause()
        self.frame = 0
        self.results, self.exported = results, False
        self.export_formats = []
        for r in results:
            key = key_for(r["path"])
            self.clips[key] = {**self.clips.get(key, {}), **r.get("info", {}), "path": r["path"], "group": r["group"]}
        self.refresh()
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
        if any(r.get("placement") in ("order", "timestamp") for r in results):
            audio = sum(r.get("reference", False) or r.get("confidence") is not None for r in results)
            status = f"Synced {audio} of {len(results)} clips. {count} placed on the timeline."
        if not count:
            status = NO_POSITION
        self.status.setText(status)
        failed = [r for r in results if r.get("friendly")]
        if failed:
            summary = "\n".join(f"{Path(r['path']).name} - {r['friendly']} - {r['hint']}" for r in failed)
            self.show_sync_errors(summary, failed[0].get("log_path"), "\n".join(r.get("error", "") for r in failed))

    def video_rates(self):
        return Counter(round(r["info"]["fps"], 3) for r in self.results or ()
                       if r["start"] is not None and r["info"].get("has_video") and r["info"].get("fps"))

    def update_auto_fps(self):
        rates = self.video_rates()
        fps = rates.most_common(1)[0][0] if rates else synco_core.DEFAULT_FPS
        label = f"Auto ({rate_text(synco_core._snap_rate(fps).fps)})" if self.results else "Auto"
        self.fps.setItemText(0, label)

    def refresh_cut(self):
        self.timeline.cut = []
        if self.show_cut.isChecked() and self.results and not self.busy:
            options = tools.preferences(self.settings)
            self.wait_for_worker("Planning rough cut…", lambda: tools.rough_cut(
                self.results, self.rate, options["min_shot"], options["max_shot"], progress=self.report_progress),
                lambda shots: setattr(self.timeline, "cut", shots))
        self.timeline.viewport().update()

    def deliverable_options(self, title, option):
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        layout = QFormLayout(dialog)
        project = QLineEdit(self.project_name)
        project.setPlaceholderText(self.sequence.text() or tools.DEFAULT_SEQUENCE)
        layout.addRow("Project", project)
        check = QCheckBox(option)
        layout.addRow(check)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addRow(buttons)
        if dialog.exec() != QDialog.Accepted:
            return None
        if project.text().strip() != self.project_name:
            self.project_name = project.text().strip()
            self.mark_dirty()
        return check.isChecked()

    def export_merged(self):
        directory = QFileDialog.getExistingDirectory(self, "Export merged clips")
        if not directory:
            return
        keep = self.deliverable_options("Export merged clips", "Keep camera audio as a second track")
        if keep is None:
            return
        opts = dict(keep_camera=keep, versioned=tools.preferences(self.settings)["versioned"],
                    project=self.project_name or self.sequence.text() or tools.DEFAULT_SEQUENCE)
        self.start_worker("Merging clips…", lambda: tools.merge_clips(self.results, directory, **opts,
                          progress=self.report_progress, cancel=self.cancel_event),
                          lambda paths: self.status.setText(f"Exported {len(paths)} merged clips to {directory}"), True)

    def export_report(self):
        directory = QFileDialog.getExistingDirectory(self, "Export sync report")
        if not directory:
            return
        pdf = self.deliverable_options("Export sync report", "Include a PDF copy")
        if pdf is None:
            return
        sequence = self.sequence.text() or tools.DEFAULT_SEQUENCE
        opts = dict(sequence=sequence, pdf=pdf, versioned=tools.preferences(self.settings)["versioned"],
                    progress=self.report_progress)
        project, fps = self.project_name or sequence, self.sequence_fps()
        self.start_worker("Rendering report…", lambda: tools.export_report(
            self.results, directory, project, fps, self.export_formats, **opts),
            lambda paths: self.status.setText("Exported " + ", ".join(map(str, paths))), True)

    def batch(self):
        source = QFileDialog.getExistingDirectory(self, "Choose the folder containing job folders")
        if not source:
            return
        output = QFileDialog.getExistingDirectory(self, "Choose the export folder")
        if not output:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Batch jobs")
        layout = QVBoxLayout(dialog)
        checks = {}
        for title, (ext, _) in synco_core.EXPORTERS.items():
            check = checks[ext[1:]] = QCheckBox(title)
            check.setChecked(ext == ".xml")
            layout.addWidget(check)
        table = QTableWidget(0, 2)
        table.setHorizontalHeaderLabels(("Job", "Status"))
        table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        layout.addWidget(table)
        rows = {}
        def update(name, state):
            if name not in rows:
                rows[name] = table.rowCount()
                table.insertRow(rows[name])
                table.setItem(rows[name], 0, QTableWidgetItem(name))
            table.setItem(rows[name], 1, QTableWidgetItem(state))
        def start():
            formats = [fmt for fmt, check in checks.items() if check.isChecked()]
            if not formats:
                return
            launch.setEnabled(False)
            for check in checks.values():
                check.setEnabled(False)
            options = tools.preferences(self.settings)
            options["place_unmatched"] = self.place_unmatched.isChecked()
            def work():
                return tools.run_jobs(source, output, formats, options=options, stop=self.cancel_event,
                                      progress=self.report_progress, status=self.signals.job.emit)
            def done(states):
                self.status.setText("Batch finished with failed jobs" if "Failed" in states.values() else "Batch finished")
            self.start_worker("Processing batch…", work, done, True)
        launch = button("Run batch", start, name="primary")
        layout.addWidget(launch)
        layout.addWidget(button("Cancel", self.cancel_event.set))
        self.signals.job.connect(update)
        dialog.exec()
        self.signals.job.disconnect(update)
        dialog.deleteLater()

    def export(self):
        results = self.results or []
        unsynced = [r for r in results if r["start"] is None]
        count = len(results) - len(unsynced)
        if not count:
            self.status.setText(NO_POSITION)
            return
        self.pause()
        dialog = ExportDialog(self)
        if dialog.exec() != QDialog.Accepted:
            dialog.deleteLater()
            return
        formats = dialog.selected_formats()
        path = Path(dialog.path.text().strip()).expanduser().absolute()
        sequence = dialog.sequence.text().strip() or "Synco Multicam"
        skip = set(self.timeline.muted) if dialog.skip.isChecked() else set()
        drift_fix = dialog.drift_fix.isChecked()
        project = dialog.project.text().strip()
        if self.project_name != project:
            self.project_name = project
            self.mark_dirty()
        options = tools.preferences(self.settings)
        automatic = options["versioned"] and not dialog.custom_path and path == dialog.suggested.absolute()
        rough = dialog.rough.isChecked()
        self.sequence.setText(sequence)
        self.fps.setCurrentIndex(dialog.fps.currentIndex())
        fps = self.sequence_fps()
        dialog.deleteLater()
        rates = self.video_rates()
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
        if lines and QMessageBox.warning(self, "Unsynced clips" if unsynced else "Sequence frame rate",
                                         "\n".join(lines), QMessageBox.Ok | QMessageBox.Cancel,
                                         QMessageBox.Cancel) != QMessageBox.Ok:
            return
        names = self.timeline.names.copy()
        plan = synco_core._export_tracks(results, fps, names, skip, drift_fix)
        count = len({id(c["result"]) for t in plan for c in t["clips"]})
        videos = sum(t["kind"] == "video" for t in plan)
        jobs, targets = [], []
        for title in formats:
            ext, exporter = synco_core.EXPORTERS[title]
            if not path.name or path.is_dir() or not path.parent.is_dir():
                QMessageBox.warning(self, "Export", "Choose a file in an existing folder.")
                return
            target = path.with_suffix(ext)
            outputs = [p for _, p in synco_core._edl_outputs(plan, target)] if ext == ".edl" else [target]
            if not outputs:
                QMessageBox.warning(self, "Export", "EDL needs a video track or recorder channel 1.")
                return
            jobs.append((exporter, target))
            targets.extend(outputs)
        existing = [] if automatic else [p for p in targets if p.exists()]
        if existing and QMessageBox.question(self, "Replace existing files?", "\n".join(map(str, existing)),
                                              QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return

        def work():
            with synco_core.export_staging(path.parent) as temp:
                extensions = [synco_core.EXPORTERS[t][0][1:] for t in formats]
                if automatic or rough:
                    entries = tools.sequence_entries(results, temp, sequence, fps, extensions, rough=rough,
                                names=names, skip=skip, drift_fix=drift_fix, progress=self.report_progress,
                                min_shot=options["min_shot"], max_shot=options["max_shot"])
                    if automatic:
                        return tools.publish(path.parent, entries, project or sequence, True)
                    dest = [path.with_name(path.stem + legacy[len(tools.legacy_name(sequence)):])
                            for _, _, _, legacy in entries]
                    synco_core._publish_files([e[0] for e in entries], path.parent, set(existing), targets=dest)
                    return dest
                files = []
                for n, (exporter, target) in enumerate(jobs):
                    self.report_progress(n, len(jobs), f"Exporting - {target.name}")
                    output = Path(temp) / target.name
                    def step(k, total, item):
                        self.report_progress(n + k / max(total, 1), len(jobs), f"{item} ({k} of {total})")
                    files.extend(exporter(results, output, fps, seq_name=sequence, names=names,
                                          skip=skip, drift_fix=drift_fix, progress=step) or [output])
                self.report_progress(len(jobs), len(jobs), f"Exported - {target.name}")
                synco_core._publish_files(files, path.parent, set(existing))
                return [path.parent / p.name for p in files]

        def finished(files):
            self.exported = True
            self.export_formats = [synco_core.EXPORTERS[t][0][1:] for t in formats]
            self.settings.setValue("exportFolder", str(path.parent))
            summary = (f"Exported {count} clips on {videos} video tracks at {sequence_rate} fps, "
                       f"{len(results) - count} skipped")
            self.status.setText(summary)
            details = "\n".join(str(p) for p in files)
            box = QMessageBox(QMessageBox.Information, "Export sequence",
                              f"{summary}\n\nPremiere: File > Import\nResolve: File > Import > Timeline", QMessageBox.Ok, self)
            box.setDetailedText(details)
            if len(files) <= 9:
                box.setInformativeText("\n".join(p.name for p in files))
            show = box.addButton("Show in Explorer", QMessageBox.ActionRole)
            box.exec()
            if box.clickedButton() == show:
                self.reveal(str(files[0]))

        self.start_worker("Exporting sequence…", work, finished, True)


def report_image(results, fps, heartbeat=None):
    if threading.current_thread() is not threading.main_thread():
        # QWidget rendering belongs to the Qt main thread in the renderer process.
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            clips = {r["path"]: dict(r["info"], path=r["path"], group=r.get("group", "")) for r in results}
            data = dict(format="synco-project", version=1, fps=fps,
                        clips=synco_project.pack(clips, results, root))
            synco_project.write(root / "report.json", data)
            cmd = [sys.executable]
            if not getattr(sys, "frozen", False):
                cmd.append(__file__)
            with tempfile.TemporaryFile() as errors, subprocess.Popen(
                    [*cmd, "--render-report-image", str(root)], stderr=errors,
                    env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
                try:
                    while proc.poll() is None:
                        if heartbeat:
                            heartbeat()
                        try:
                            proc.wait(.15)
                        except subprocess.TimeoutExpired:
                            pass
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait()
                if proc.returncode:
                    errors.seek(0)
                    raise RuntimeError(errors.read().decode(errors="replace") or "Report renderer failed")
            return (root / "timeline.png").read_bytes()
    from PySide6.QtCore import QBuffer, QIODevice
    app = QApplication.instance()
    if app is None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication([])
        configure(app)
    clips = {key_for(r["path"]): dict(r["info"], path=r["path"], group=r.get("group", "")) for r in results}
    rate = synco_core._snap_rate(fps).fps
    model = ClipModel()
    model.refresh(clips, results, rate)
    timeline = Timeline()
    tracks = synco_core.build_tracks(results, rate)
    timeline.setAttribute(Qt.WA_DontShowOnScreen)
    timeline.resize(960, min(1400, 94 + (len(tracks) + 1) * timeline.lane_height))
    timeline.refresh(model.rows, tracks, rate)
    timeline.show()
    timeline.fit()
    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    try:
        if not timeline.grab().save(buffer, "PNG"):
            raise OSError("Timeline rendering failed")
        return bytes(buffer.data())
    finally:
        timeline.close()
        timeline.deleteLater()


def wedding_demo():
    rng = np.random.default_rng(114)
    results = []
    shots = (("Recorder", "ZOOM0001.WAV", 0, 140, None), ("Recorder", "ZOOM0002.WAV", 164, 108, None),
             ("CamA", "A001_Arrival.mov", 4, 36, 68), ("CamA", "A002_Processional.mov", 44, 42, 57),
             ("CamA", "A003_Vows.mov", 90, 48, 81), ("CamA", "A004_Toast.mov", 168, 46, 62),
             ("CamA", "A005_First_dance.mov", 220, 50, 74), ("CamB", "B001_Details.mov", 8, 54, 48),
             ("CamB", "B002_Rings.mov", 80, 54, 9.2), ("CamB", "B003_Speeches.mov", 170, 43, 65),
             ("CamB", "B004_Reception.mov", 218, 44, 52), ("CamA", "A006_Room_tone.mov", None, 44, None),
             ("CamB", "B005_Card_end.mov", None, 0, None))
    for folder, name, start, duration, confidence in shots:
        group = os.path.abspath(os.path.join("Wedding", folder))
        video = folder != "Recorder"
        info = dict(path=os.path.join(group, name), group=group, has_video=video, has_audio=True,
                    duration=duration, channels=2, sample_rate=48000, fps=25 if video else None)
        r = dict(info=info, path=info["path"], group=group, start=start, confidence=confidence,
                 reference=not video)
        if start is not None:
            r.update(component=int(start >= 164), clock=start >= 164)
        if duration:
            t = np.arange(duration * 20) / 20
            shape = .08 + np.abs(np.sin(.48 * t + rng.random()) * np.cos(.11 * t))
            r["envelope"] = (shape * rng.uniform(.15, .96, t.size)).clip(0, 1).astype(np.float16)
        else:
            r["info"] = {}
            r["error"] = "Invalid media data"
        results.append(r)
    return results


def main():
    args = sys.argv[1:]
    if len(args) == 2 and args[0] == "--render-report-image":
        root = Path(args[1])
        data = synco_project.read(root / "report.json")
        _, results, _, _ = synco_project.unpack(data["clips"], root, lambda _: None)
        (root / "timeline.png").write_bytes(report_image(results or [], data["fps"]))
        return 0
    demo = args[:1] == ["--demo-screenshot"]
    if demo:
        if len(args) != 2:
            raise SystemExit("Usage: synco_app.py --demo-screenshot OUT.png")
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        os.environ["QT_SCALE_FACTOR"] = "1"
    if os.name == "nt":
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Synco.App")
    app = QApplication([sys.argv[0]])
    configure(app)
    if not demo:
        try:
            synco_core.require_ffmpeg()
        except RuntimeError as exc:
            QMessageBox.critical(None, "Synco", f"{exc}\n\nInstall FFmpeg with:\nwinget install Gyan.FFmpeg")
            return 1
    window = SyncoApp(restore=not demo)
    window.show()
    if not demo:
        window.startup_updates()
    if args and not demo:
        app.processEvents()  # Finish startup recovery before opening command-line inputs.
    if demo:
        results = wedding_demo()
        window.sequence.setText("Wedding Multicam")
        window.sync_finished(results)
        window.resize(1440, 920)
        window.splitter.setSizes([334, 506])
        window.set_mode(True)
        window.rename_track(window.tracks[0]["id"], "Bride cam")
        audio = [window.timeline.headers[t["id"]] for t in window.tracks if t["kind"] == "audio"]
        audio[0].findChild(QPushButton, "solo").click()
        audio[1].findChild(QPushButton, "mute").click()
        window.seek(.4 * window.end_frame / window.rate)
        window.select_key(key_for(results[3]["path"]))
        app.processEvents()
        shot = window.grab()
        if not shot.save(args[1], "PNG"):
            raise SystemExit(f"Could not save screenshot to {args[1]}")
        return 0
    if len(args) == 1 and Path(args[0]).suffix.lower() == ".synco":
        window.open_project(args[0])
    elif args:
        window.add_media(args)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())

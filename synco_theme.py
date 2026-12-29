# SPDX-License-Identifier: GPL-3.0-or-later
"""Synco interface palettes and shared widget styles."""

DARK = dict(
    bg="#121317", panel="#1c1e23", raised="#2a2d34", border="#2e3139", text="#eceef2",
    muted="#a4a8b4", blue="#4f8dff", amber="#ffb020", red="#ff5c5c", navy="#2a4f9e", gray="#50535d",
    green="#2fbf71", green_bg="#12301f", hover="#353942", pressed="#22252b", disabled_bg="#202227",
    disabled_text="#717684", on_blue="#0b1430", blue_hover="#76a5ff", blue_pressed="#4a82ee",
    segment="#3a3f4a", on_segment="#ffffff", on_amber="#201a10", focus="#8fb3ff",
    field_border="#383b44", field_hover="#555a67", track_selection="#243357", card="#23262c",
    outline="#434752", selection="#243f78", on_selection="#ffffff", table_focus="#4168b5",
    splitter="#0b0c0e", scroll="#4d515d", banner_text="#c4f5d8", on_green="#04140b",
    green_hover="#45d486", logo_bg="#16233f", link="#97baff", table_text="#bcc0ca",
    button_icon="#d3d6de", lane="#17191d", grid="#282b32", group_text="#b4c6e7",
    group_line="#858997", playhead="#ffffff", playhead_halo="#8c000000", viewer_bg="#0b0c0e",
    viewer_text="#a4a8b4", on_table_selection="#ffffff", placeholder="rgba(236, 238, 242, 128)",
    cut=("#5cb4c7", "#cf8968", "#b492ce", "#9cb86a", "#dbad53"),
    clips={
        "blue": ("#2f5fb8", "#b7ceff", "#ffffff"),
        "amber": ("#e39a12", "#5c3700", "#1f1500"),
        "navy": ("#24386c", "#8ba3dd", "#ffffff"),
        "red": ("#ff5c5c", "#ff5c5c", "#2a0808"),
        "gray": ("#3a3d47", "#9a9eab", "#ffffff"),
    },
)

LIGHT = dict(
    bg="#f5f7fa", panel="#ffffff", raised="#e8ecf1", border="#ccd3dd", text="#182332",
    muted="#49596b", blue="#245ab4", amber="#865400", red="#b12c37", navy="#284f93", gray="#687482",
    green="#176a40", green_bg="#e2f3e8", hover="#dce3eb", pressed="#ced7e2", disabled_bg="#edeff2",
    disabled_text="#5b6776", on_blue="#ffffff", blue_hover="#1e4f9e", blue_pressed="#173e81",
    segment="#d4dfef", on_segment="#203c60", on_amber="#ffffff", focus="#245ab4",
    field_border="#bbc5d1", field_hover="#78879b", track_selection="#e1ebfa", card="#f9fafc",
    outline="#c3ccd7", selection="#d5e5fb", on_selection="#ffffff", table_focus="#486da7",
    splitter="#d3d9e1", scroll="#a2adbb", banner_text="#184d30", on_green="#ffffff",
    green_hover="#105833", logo_bg="#e4ecfb", link="#2357ab", table_text="#465568",
    button_icon="#37495e", lane="#eef2f6", grid="#d5dde6", group_text="#395777",
    group_line="#67798d", playhead="#15273e", playhead_halo="#b3ffffff", viewer_bg="#14181e",
    viewer_text="#bdc6d2", on_table_selection="#152b48", placeholder="#49596b",
    cut=("#287487", "#a05c3f", "#81579d", "#607a34", "#956817"),
    clips={
        "blue": ("#c7dcff", "#4c77b4", "#132e55"),
        "amber": ("#f5d599", "#966723", "#46300c"),
        "navy": ("#b8c9e6", "#546e99", "#1c2c48"),
        "red": ("#f5bfc4", "#ab5660", "#551723"),
        "gray": ("#d5dce4", "#78879a", "#263447"),
    },
)

THEME = DARK.copy()

QSS = """
QWidget { color: %(text)s; font-family: "Segoe UI Variable Text", "Segoe UI Variable", "Segoe UI"; }
QMainWindow, QAbstractScrollArea, QStatusBar { background: %(bg)s; }
QToolBar, QFrame#panel, QFrame#section, QMessageBox, QMenuBar, QStatusBar { background: %(panel)s; }
QToolBar { border: 0; border-bottom: 1px solid %(border)s; spacing: 6px; padding: 8px 12px; }
QToolBar::separator { background: transparent; width: 12px; }
QFrame#section { border-bottom: 1px solid %(border)s; }
QLabel#wordmark { font-size: 14pt; font-weight: 600; }
QLabel#heading { font-size: 10pt; font-weight: 600; }
QLabel#clock { font-size: 10.5pt; font-weight: 500; }
QLabel#secondary { color: %(muted)s; }

QPushButton { background: %(raised)s; border: 2px solid transparent; border-radius: 6px;
    padding: 2px 10px; min-height: 22px; font-weight: 500; }
QPushButton:hover { background: %(hover)s; }
QPushButton:pressed { background: %(pressed)s; }
QPushButton:checked { background: %(navy)s; color: %(on_selection)s; }
QPushButton:disabled { background: %(disabled_bg)s; color: %(disabled_text)s; }
QPushButton#primary { background: %(blue)s; color: %(on_blue)s; font-weight: 600; padding: 2px 14px; }
QPushButton#primary:hover { background: %(blue_hover)s; }
QPushButton#primary:pressed { background: %(blue_pressed)s; }
QPushButton#primary:disabled { background: %(disabled_bg)s; color: %(disabled_text)s; }
QPushButton#ghost { background: transparent; }
QPushButton#ghost:hover { background: %(raised)s; }
QPushButton#ghost:pressed { background: %(pressed)s; }
QPushButton#ghost:checked { background: %(navy)s; }
QPushButton#segmentLeft, QPushButton#segmentRight { background: %(bg)s; color: %(muted)s; }
QPushButton#segmentLeft { border-top-right-radius: 0; border-bottom-right-radius: 0; }
QPushButton#segmentRight { border-top-left-radius: 0; border-bottom-left-radius: 0; }
QPushButton#segmentLeft:hover, QPushButton#segmentRight:hover { color: %(text)s; }
QPushButton#segmentLeft:checked, QPushButton#segmentRight:checked { background: %(segment)s; color: %(on_segment)s; }
QPushButton#mute:checked { background: %(amber)s; color: %(on_amber)s; }
QPushButton#solo:checked { background: %(blue)s; color: %(on_blue)s; }
QPushButton:focus { border-color: %(focus)s; }
QPushButton#primary:focus { border-color: %(text)s; }

QLineEdit, QComboBox, QDoubleSpinBox { background: %(bg)s; border: 1px solid %(field_border)s; border-radius: 6px;
    padding: 3px 8px; min-height: 22px; selection-background-color: %(navy)s; selection-color: %(on_selection)s; }
QLineEdit { placeholder-text-color: %(placeholder)s; }
QLineEdit:hover, QComboBox:hover, QDoubleSpinBox:hover { border-color: %(field_hover)s; }
QLineEdit:focus, QComboBox:focus, QDoubleSpinBox:focus { border-color: %(blue)s; }
QLineEdit:disabled, QComboBox:disabled { color: %(disabled_text)s; }
QDoubleSpinBox::up-button, QDoubleSpinBox::down-button { width: 20px; border: 0; background: transparent; }
QDoubleSpinBox::up-arrow { image: url("%(assets)s/up.svg"); width: 12px; height: 12px; }
QDoubleSpinBox::down-arrow { image: url("%(assets)s/down.svg"); width: 12px; height: 12px; }
QComboBox { padding-right: 20px; }
QComboBox::drop-down { width: 20px; border: 0; }
QComboBox::down-arrow { image: none; }
QCheckBox { spacing: 8px; }
QCheckBox::indicator { width: 14px; height: 14px; border: 1px solid %(disabled_text)s; border-radius: 4px; background: %(bg)s; }
QCheckBox::indicator:hover, QCheckBox::indicator:focus { border-color: %(focus)s; }
QCheckBox::indicator:checked { background: %(blue)s; border-color: %(blue)s; image: url("%(assets)s/check.svg"); }
QCheckBox::indicator:checked:focus { border-color: %(text)s; }
QCheckBox::indicator:disabled { background: %(disabled_bg)s; border-color: %(field_border)s; }

QFrame#track QPushButton { padding: 0; min-height: 20px; border-radius: 4px; }
QFrame#track QLineEdit { padding: 2px; min-height: 18px; }
QFrame#track QLineEdit:read-only { border: none; background: transparent; }
QFrame#track[selected="true"] { background: %(track_selection)s; }

QMenuBar::item { padding: 5px 9px; border-radius: 4px; background: transparent; }
QMenuBar::item:selected { background: %(raised)s; }
QMenu, QComboBox QAbstractItemView { background: %(card)s; border: 1px solid %(outline)s; padding: 4px;
    selection-background-color: %(navy)s; selection-color: %(on_selection)s; }
QMenu::item { padding: 6px 20px; border-radius: 4px; }
QMenu::item:selected { background: %(navy)s; color: %(on_selection)s; }
QMenu::item:disabled { color: %(disabled_text)s; }
QMenu::separator { height: 1px; background: %(field_border)s; margin: 4px 8px; }
QToolTip { background: %(raised)s; color: %(text)s; border: 1px solid %(outline)s; padding: 4px 6px; }

QTableView { background: %(panel)s; border: 1px solid transparent; selection-background-color: %(selection)s;
    selection-color: %(on_table_selection)s; outline: 0; }
QTableView:focus { border-color: %(table_focus)s; }
QTableView::item { padding: 0 6px; border: none; }
QHeaderView, QTableCornerButton::section { background: %(panel)s; border: 0; }
QHeaderView::section { background: %(panel)s; color: %(muted)s; border: 0;
    border-bottom: 1px solid %(border)s; padding: 7px 8px; font-size: 8.5pt; font-weight: 500; }
QFrame#card { background: %(card)s; border: 1px solid %(field_border)s; border-radius: 10px; }

QSplitter::handle { background: %(splitter)s; }
QSplitter::handle:hover { background: %(blue)s; }
QScrollBar { background: transparent; border: none; }
QScrollBar:vertical { width: 12px; } QScrollBar:horizontal { height: 12px; }
QScrollBar::handle { background: %(scroll)s; border-radius: 4px; margin: 2px; }
QScrollBar::handle:hover { background: %(disabled_text)s; }
QScrollBar::handle:vertical { min-height: 24px; } QScrollBar::handle:horizontal { min-width: 24px; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; width: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QSlider::groove:horizontal { height: 4px; background: %(field_border)s; border-radius: 2px; }
QSlider::sub-page:horizontal { background: %(blue)s; border-radius: 2px; }
QSlider::handle:horizontal { width: 14px; margin: -5px 0; border-radius: 7px; background: %(text)s; }
QSlider::handle:horizontal:hover, QSlider::handle:horizontal:focus { background: %(focus)s; }
QProgressBar { border: none; background: %(field_border)s; border-radius: 3px; }
QFrame#track QProgressBar, QFrame#track QProgressBar::chunk { border-radius: 1px; }
QProgressBar::chunk { background: %(blue)s; border-radius: 3px; }
QStatusBar { border-top: 1px solid %(border)s; }
QStatusBar::item { border: none; }
QFrame#drop { background: transparent; border: 3px solid %(blue)s; }
QToolBar#updateBanner { background: %(green_bg)s; border-bottom: 1px solid %(green)s; }
QToolBar#updateBanner QLabel { color: %(banner_text)s; font-weight: 600; }
QPushButton#updateInstall { background: %(green)s; border-color: %(green)s; color: %(on_green)s; font-weight: 600; }
QPushButton#updateInstall:hover { background: %(green_hover)s; }
QProgressDialog#updateDialog QProgressBar::chunk { background: %(green)s; }
CameraTile { background: %(viewer_bg)s; border: 1px solid %(border)s; }
QLabel#viewerBlank { background: %(viewer_bg)s; color: %(viewer_text)s; }
QFrame#presentation, #presentation CameraTile, #presentation QLabel#viewerBlank { background: black; border: none; }
QLabel#viewerCaption { padding: 5px 8px; background: %(panel)s; }
"""

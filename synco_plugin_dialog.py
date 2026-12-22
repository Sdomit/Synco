"""Editor plugin management for the Synco desktop app."""
import threading

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QDialog, QGridLayout, QLabel, QMessageBox,
                               QProgressBar, QPushButton, QVBoxLayout)

import synco_plugins as plugins


class PluginDialog(QDialog):
    finished_action = Signal(str, str, object, bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Editor plugins")
        self.setMinimumWidth(560)
        self.busy = False
        self.rows = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(12)
        note = QLabel("Restart the editor after changes. Resolve Free uses the Utility script. "
                      "The Workflow Integrations panel requires Studio. Windows may request "
                      "administrator approval for its ProgramData folder.")
        note.setWordWrap(True)
        note.setObjectName("secondary")
        layout.addWidget(note)
        self.editors = plugins.detect()
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(12)
        grid.setColumnStretch(0, 1)
        layout.addLayout(grid)
        for row, (key, name) in enumerate(plugins.LABELS.items()):
            version = self.editors[key]
            label = QLabel(name + "\n" + ("Detected " + (version or "installation") if version is not None else "Editor not detected"))
            state = QLabel()
            install = QPushButton()
            remove = QPushButton("Uninstall")
            install.clicked.connect(lambda checked=False, k=key: self.start(k, "update" if k in self.outdated() else "install"))
            remove.clicked.connect(lambda checked=False, k=key: self.start(k, "uninstall"))
            for column, widget in enumerate((label, state, install, remove)):
                grid.addWidget(widget, row, column)
            self.rows[key] = state, install, remove
        self.queue = []
        self.errors = []
        self.update_all = QPushButton("Update all")
        self.update_all.clicked.connect(self.start_all)
        layout.addWidget(self.update_all)
        self.progress = QProgressBar()
        self.progress.hide()
        layout.addWidget(self.progress)
        self.message = QLabel()
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self.finished_action.connect(self.completed)
        self.refresh()

    def refresh(self):
        for key, (label, install, remove) in self.rows.items():
            state = plugins.status(key)
            installed = state != "Not installed"
            label.setText(state)
            install.setText("Update" if installed else "Install")
            version = self.editors[key]
            install.setEnabled(not self.busy and (installed or plugins.supported(key, version)) and not state.startswith("Installed"))
            remove.setEnabled(not self.busy and installed)
        self.update_all.setEnabled(not self.busy and bool(self.outdated()))

    def outdated(self):
        return [key for key, (label, _, _) in self.rows.items() if label.text().startswith("Update available")]

    def start_all(self):
        self.errors.clear()
        self.queue = self.outdated()
        if self.queue:
            self.start(self.queue.pop(0), "update")

    def start(self, key, action, elevated=False):
        self.busy = True
        self.progress.setRange(0, 0)
        self.progress.show()
        self.message.setText("Updating " + plugins.LABELS[key] + "…")
        self.refresh()
        def work():
            error = None
            try:
                plugins.apply(key, action, elevated)
            except Exception as exc:
                error = exc
            self.finished_action.emit(key, action, error, elevated)
        threading.Thread(target=work, daemon=True).start()

    def completed(self, key, action, error, elevated):
        self.busy = False
        self.progress.hide()
        if isinstance(error, plugins.PanelFolderPermission) and not elevated:
            answer = QMessageBox.question(self, "Resolve Studio panel",
                "Windows denied access to the Resolve panel folder in ProgramData. "
                "Allow a separate administrator helper to change only the Synco Studio panel?")
            if answer == QMessageBox.StandardButton.Yes:
                self.start(key, action, True)
                return
        if error:
            self.errors.append(f"{plugins.LABELS[key]}: {error}")
        if self.queue:
            self.start(self.queue.pop(0), "update")
            return
        self.message.setText("\n".join(self.errors) or "Done. Restart the editor to apply the change.")
        self.errors.clear()
        self.refresh()

    def reject(self):
        if not self.busy:
            super().reject()

    def closeEvent(self, event):
        if self.busy:
            event.ignore()
        else:
            super().closeEvent(event)

# SPDX-License-Identifier: GPL-3.0-or-later
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["QT_SCALE_FACTOR"] = "1"
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QRectF, QSettings, Qt
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QApplication

from synco_app import ExportDialog, SyncoApp, configure, key_for, make_logo, wedding_demo

DEMO = Path("D:/Shoots/DemoWedding")
TAGLINE = "Sync multicam footage to field recorder audio and export edit-ready timelines."


def save(image, path):
    if not image.save(str(path), "PNG"):
        raise OSError(f"Could not write {path}")


def font(size, weight=QFont.Normal):
    face = QFont("Segoe UI")
    face.setPixelSize(size)
    face.setWeight(weight)
    return face


def demo_results():
    results = wedding_demo()
    for result in results:
        group = DEMO / Path(result["group"]).name
        path = group / Path(result["path"]).name
        result.update(path=path.as_posix(), group=group.as_posix())
        if result["info"]:
            result["info"].update(path=path.as_posix(), group=group.as_posix())
    return results


def demo_frame(size, first_angle):
    frame = QPixmap(size)
    painter = QPainter(frame)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.scale(size.width() / 320, size.height() / 220)
    gradient = QLinearGradient(0, 0, 320, 220)
    colours = ("#212d45", "#372b45") if first_angle else ("#3f2d32", "#201e2d")
    gradient.setColorAt(0, QColor(colours[0]))
    gradient.setColorAt(1, QColor(colours[1]))
    painter.fillRect(QRectF(0, 0, 320, 220), gradient)
    painter.setPen(QPen(QColor("#ead2a9"), 1.6))
    if first_angle:
        arch = QPainterPath()
        arch.moveTo(106, 156)
        arch.lineTo(106, 91)
        arch.cubicTo(106, 24, 214, 24, 214, 91)
        arch.lineTo(214, 156)
        painter.drawPath(arch)
        painter.drawLine(92, 156, 228, 156)
        for x in (140, 180):
            painter.drawEllipse(QRectF(x - 7, 87, 14, 14))
            painter.drawRoundedRect(QRectF(x - 9, 106, 18, 36), 8, 8)
    else:
        painter.drawEllipse(QRectF(113, 66, 64, 64))
        painter.drawEllipse(QRectF(147, 89, 64, 64))
        painter.drawEllipse(QRectF(120, 73, 50, 50))
        painter.drawEllipse(QRectF(154, 96, 50, 50))
    painter.setFont(font(11, QFont.DemiBold))
    painter.setPen(QColor("#f4e9e4"))
    painter.drawText(QRectF(0, 170, 320, 30), Qt.AlignCenter,
                     "DEMO FRAME  /  VOWS" if first_angle else "DEMO FRAME  /  RINGS")
    painter.end()
    return frame


def capture(app, output, settings):
    results = demo_results()
    settings.setValue("exportFolder", str(DEMO / "Exports"))
    window = SyncoApp(settings=settings, restore=False)
    window.sequence.setText("Wedding Multicam")
    window.project_name = "Demo Wedding"
    window.sync_finished(results)
    window.resize(1440, 900)
    window.show()
    window.top.setSizes([800, 640])
    window.splitter.setSizes([370, 470])
    window.set_mode(True)
    cameras = [track for track in window.tracks if track["kind"] == "video"]
    for track, name in zip(cameras, ("Ceremony cam", "Detail cam")):
        window.rename_track(track["id"], name)
    window.seek(109)
    window.select_key(key_for(results[4]["path"]))
    app.processEvents()
    # The bundled wedding dataset has no footage. Illustrate the two paused demo tiles.
    for index, tile in enumerate(window.viewer.tiles.values()):
        tile.blank.setPixmap(demo_frame(tile.blank.size(), index == 0))
    app.processEvents()
    hero = window.grab()
    if (hero.width(), hero.height()) != (1440, 900):
        raise RuntimeError(f"Unexpected hero dimensions {hero.width()}x{hero.height()}")
    save(hero, output / "hero.png")

    timeline = window.splitter.widget(1).grab()
    save(timeline, output / "timeline.png")

    dialog = ExportDialog(window)
    for check in dialog.formats.values():
        check.setChecked(True)
    dialog.resize(820, 690)
    dialog.show()
    dialog.path.setCursorPosition(0)
    app.processEvents()
    save(dialog.grab(), output / "export.png")
    dialog.close()
    window.dirty = False
    window.update_title()
    window.close()
    return timeline


def social_preview(logo, timeline):
    image = QPixmap(1280, 640)
    painter = QPainter(image)
    painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
    gradient = QLinearGradient(0, 0, 1280, 640)
    gradient.setColorAt(0, QColor("#172139"))
    gradient.setColorAt(0.64, QColor("#111722"))
    gradient.setColorAt(1, QColor("#101318"))
    painter.fillRect(image.rect(), gradient)
    painter.drawPixmap(QRectF(92, 88, 144, 144), logo, QRectF(logo.rect()))
    painter.setFont(font(86, QFont.Bold))
    painter.setPen(QColor("#f3f6ff"))
    painter.drawText(QRectF(266, 80, 912, 104), Qt.AlignVCenter, "Synco")
    painter.setFont(font(25))
    painter.setPen(QColor("#c8d2e3"))
    painter.drawText(QRectF(270, 170, 920, 64), Qt.AlignVCenter | Qt.TextWordWrap, TAGLINE)

    strip = QRectF(92, 302, 1096, 201)
    outline = QPainterPath()
    outline.addRoundedRect(strip, 12, 12)
    painter.setClipPath(outline)
    scale = strip.width() / timeline.width()
    painter.drawPixmap(strip, timeline, QRectF(0, 0, timeline.width(), strip.height() / scale))
    painter.setClipping(False)
    painter.setPen(QPen(QColor("#475572"), 2))
    painter.drawPath(outline)
    painter.end()
    return image


def main():
    output = ROOT / "docs/images"
    output.mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    configure(app)
    with TemporaryDirectory(prefix="synco-docs-") as temp:
        settings = QSettings(str(Path(temp) / "settings.ini"), QSettings.IniFormat)
        timeline = capture(app, output, settings)
        settings.sync()
    logo = make_logo(256)
    save(logo, output / "logo.png")
    save(social_preview(logo, timeline), output / "social-preview.png")


if __name__ == "__main__":
    main()

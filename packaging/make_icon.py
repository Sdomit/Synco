# SPDX-License-Identifier: GPL-3.0-or-later
import os
import struct
import sys
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtWidgets import QApplication
from synco_app import make_logo


def write_icon(path):
    app = QApplication.instance() or QApplication([])
    sizes = (16, 24, 32, 48, 64, 128, 256)
    header = bytearray(struct.pack("<HHH", 0, 1, len(sizes)))
    images = bytearray()
    for size in sizes:
        buf = QBuffer()
        buf.open(QIODevice.WriteOnly)
        if not make_logo(size).save(buf, "PNG"):
            raise OSError("Could not render application icon")
        png = bytes(buf.data())
        offset = 6 + 16 * len(sizes) + len(images)
        header.extend(struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(png), offset))
        images.extend(png)
    path.write_bytes(header + images)


if __name__ == "__main__":
    if sys.argv[1:] == ["--panels"]:
        app = QApplication.instance() or QApplication([])
        plugins = Path(__file__).resolve().parents[1] / "plugins"
        resolve = plugins / "resolve/com.synco.resolve"
        premiere = plugins / "premiere/com.synco.premiere"
        write_icon(resolve / "Synco.ico")
        for target, size in ((resolve / "Synco.png", 256), (premiere / "Synco.png", 23),
                             (premiere / "Synco@2X.png", 46)):
            if not make_logo(size).save(str(target), "PNG"):
                raise OSError(f"Could not render {target}")
    else:
        write_icon(Path(sys.argv[1]))

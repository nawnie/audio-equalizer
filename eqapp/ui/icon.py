"""
The application icon, drawn in code.

Keeping the icon as drawing instructions rather than a binary asset means the
whole app is source files, and the .ico the desktop shortcut needs can be
regenerated at any time by running this module.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap

from . import theme

ICON_PATH = Path(__file__).resolve().parent.parent.parent / "assets" / "audioeq.ico"


def draw_icon(size: int) -> QPixmap:
    """Three EQ faders at different heights, on a rounded dark tile.

    Fader positions are proportional so the shape survives being scaled down to
    the 16px the taskbar uses."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)

    unit = size / 64.0
    painter.setPen(Qt.NoPen)
    painter.setBrush(theme.PANEL_RAISED)
    painter.drawRoundedRect(2 * unit, 2 * unit, 60 * unit, 60 * unit, 13 * unit, 13 * unit)

    painter.setBrush(theme.CURVE)
    for x, top, height in ((14, 34, 18), (28, 15, 37), (42, 26, 26)):
        painter.drawRoundedRect(x * unit, top * unit, 8 * unit, height * unit,
                                4 * unit, 4 * unit)
    painter.end()
    return pixmap


def app_icon() -> QIcon:
    """The same .ico the desktop shortcut uses, so the taskbar and tray match
    the .lnk. Fall back to drawing if the file is missing."""
    if ICON_PATH.is_file():
        icon = QIcon(str(ICON_PATH))
        if not icon.isNull():
            return icon
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(draw_icon(size))
    return icon


def write_ico(path: Path = ICON_PATH) -> Path:
    """Write the .ico file the desktop shortcut points at."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # Windows shortcuts read a single image from the .ico and scale it, so one
    # large frame is enough and avoids Qt's limited multi-frame ICO support.
    if not draw_icon(256).save(str(path), "ICO"):
        raise RuntimeError(f"Qt could not write {path}")
    return path


if __name__ == "__main__":
    # Regenerate the icon: .venv\Scripts\python.exe -m eqapp.ui.icon
    from PySide6.QtWidgets import QApplication

    QApplication([])
    print("wrote", write_ico())

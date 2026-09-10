"""
Audio Equalizer -- entry point.

Run with the project's virtual environment:
    .venv\\Scripts\\pythonw.exe main.py       (no console window)
    .venv\\Scripts\\python.exe  main.py       (console visible, for debugging)
"""

import sys
from pathlib import Path

# Allow running from any working directory, which matters because the desktop
# shortcut launches with its own.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

from eqapp.ui.icon import app_icon
from eqapp.ui.main_window import MainWindow


def main() -> int:
    # Keep Qt's logical coordinates stable on mixed-DPI Windows desktops. The
    # default rounding can jump a 125% display to the next scale bucket, making
    # the dense routing row wider than the available window.
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setApplicationName("Audio Equalizer")
    app.setApplicationDisplayName("Audio Equalizer")

    # Fusion rather than the native Windows style. The native style ignores
    # large parts of a stylesheet and draws its own control chrome over the top,
    # which leaves the dark theme half-applied; Fusion honours it consistently.
    app.setStyle("Fusion")

    # Qt picks up the system font at whatever DPI the display reports; forcing a
    # base size keeps the layout consistent across monitors with different
    # scaling, which this machine has.
    # Arial is present on both Windows and macOS; unlike Segoe UI it does not
    # disappear when a project is moved between platforms or into a clean VM.
    app.setFont(QFont("Arial", 9))
    app.setWindowIcon(app_icon())

    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())

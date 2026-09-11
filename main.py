"""
Audio Equalizer -- entry point.

Run with the project's virtual environment:
    .venv\\Scripts\\pythonw.exe main.py       (no console window)
    .venv\\Scripts\\python.exe  main.py       (console visible, for debugging)
"""

import ctypes
import sys
from pathlib import Path

# Allow running from any working directory, which matters because the desktop
# shortcut launches with its own.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication

from eqapp.ui.icon import app_icon
from eqapp.ui.main_window import MainWindow

# Name of the local socket used to detect an instance that is already running.
SINGLE_INSTANCE_KEY = "AudioEqualizer.Shawn.SingleInstance"


def _hand_off_to_running_instance() -> bool:
    """Return True if another copy is already running and has been raised.

    Two copies of this app must never run at once. Both would try to take over
    the Windows default output, and whichever quit last would restore a default
    the other had already replaced -- leaving the machine pointing at a silent
    device with no app running to explain it. Rather than refuse to start, poke
    the existing window to the front, which is what the user wanted anyway."""
    probe = QLocalSocket()
    probe.connectToServer(SINGLE_INSTANCE_KEY)
    if probe.waitForConnected(300):
        probe.write(b"raise")
        probe.waitForBytesWritten(300)
        probe.disconnectFromServer()
        return True

    # Nothing answered. A server socket can also be left behind by a process
    # that was killed rather than closed, so clear any stale one before we
    # claim the name.
    QLocalServer.removeServer(SINGLE_INSTANCE_KEY)
    return False


def _listen_for_other_instances(window) -> QLocalServer:
    """Accept the 'raise' poke from a second copy and bring this window up."""
    server = QLocalServer()
    server.listen(SINGLE_INSTANCE_KEY)

    def on_connection():
        connection = server.nextPendingConnection()
        if connection is None:
            return
        connection.readyRead.connect(connection.deleteLater)
        window.restore_from_tray()

    server.newConnection.connect(on_connection)
    return server


def main() -> int:
    # Keep Qt's logical coordinates stable on mixed-DPI Windows desktops. The
    # default rounding can jump a 125% display to the next scale bucket, making
    # the dense routing row wider than the available window.
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    # Without this, Windows groups the running app under pythonw.exe and uses
    # the Python icon on the taskbar instead of the .lnk's audioeq.ico.
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "Shawn.AudioEqualizer")
    except (AttributeError, OSError):
        pass
    app = QApplication(sys.argv)
    app.setApplicationName("Audio Equalizer")
    app.setApplicationDisplayName("Audio Equalizer")
    # Minimize hides the window; without this, Qt would quit the EQ with it.
    app.setQuitOnLastWindowClosed(False)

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

    # Done after QApplication exists because QLocalSocket needs an event loop,
    # but before the window is built so a duplicate launch costs nothing.
    if _hand_off_to_running_instance():
        return 0

    window = MainWindow()
    _server = _listen_for_other_instances(window)   # kept alive by this scope
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())

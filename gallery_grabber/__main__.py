"""
GalleryGrabber - Application Entry Point.
"""

import sys
import os
from PySide6 import QtWidgets, QtCore, QtGui
from gallery_grabber.ui.theme import apply_theme
from gallery_grabber.ui.main_window import MainWindow
from gallery_grabber.core.config import AppConfig


def _configure_qt_environment() -> None:
    """Ensure PySide6 bundled Qt plugins (e.g. QtMultimedia FFmpeg) are found in isolated environments."""
    base = os.path.expanduser("~/.cache/uv/archive-v0")
    if os.path.isdir(base):
        for d in os.listdir(base):
            p = os.path.join(base, d, "PySide6", "Qt", "plugins")
            if os.path.isdir(p):
                QtCore.QCoreApplication.addLibraryPath(p)


def main() -> int:
    os.environ.setdefault(
        "QT_LOGGING_RULES",
        "qt.multimedia.ffmpeg.debug=false;qt.multimedia.ffmpeg.info=false",
    )
    # High DPI scaling
    QtCore.QCoreApplication.setApplicationName("GalleryGrabber")
    QtCore.QCoreApplication.setOrganizationName("GalleryGrabber")
    QtGui.QImageReader.setAllocationLimit(128)

    _configure_qt_environment()

    start_minimized = "--minimized" in sys.argv or "--background" in sys.argv
    app = QtWidgets.QApplication(sys.argv)
    config = AppConfig()
    apply_theme(config.get("theme", "dark"))

    window = MainWindow(config=config)
    tray_ready = window.tray_icon is not None and window.tray_icon.isVisible()
    if tray_ready and config.minimize_to_tray:
        app.setQuitOnLastWindowClosed(False)

    if not (start_minimized and tray_ready):
        window.show()

    return app.exec()


if __name__ == "__main__":
    sys.exit(main())

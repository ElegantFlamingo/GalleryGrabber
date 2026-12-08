"""
GalleryGrabber - Application Entry Point.
"""

from pathlib import Path
import sys
import os


def _ensure_frozen_path() -> None:
    """Prepend bundled executable directory to PATH and configure CA certs for frozen builds."""
    if getattr(sys, "frozen", False):
        exe_dir = str(Path(sys.executable).resolve().parent)
        mount_match = None
        if "/tmp/.mount_" in exe_dir:
            prefix, rest = exe_dir.split("/tmp/.mount_", 1)
            mount_match = f"{prefix}/tmp/.mount_{rest.split('/', 1)[0]}"

        cur_path = os.environ.get("PATH", "")
        parts = [
            p
            for p in (cur_path.split(os.pathsep) if cur_path else [])
            if "/tmp/.mount_" not in p or (mount_match and p.startswith(mount_match))
        ]
        if exe_dir not in parts:
            parts.insert(0, exe_dir)
        os.environ["PATH"] = os.pathsep.join(parts)

        try:
            import certifi

            ca_path = certifi.where()
            if ca_path and Path(ca_path).is_file():
                for env_key in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"):
                    cur = str(os.environ.get(env_key) or "").strip()
                    if (
                        not cur
                        or not Path(cur).is_file()
                        or "/tmp/.mount_" in cur
                        or "_MEI" in cur
                    ):
                        os.environ[env_key] = ca_path
        except Exception:
            pass


def _maybe_run_internal_worker() -> int | None:
    """
    Executes bundled gallery-dl directly without loading the Qt GUI when invoked as a
    frozen subprocess (`--internal-gdl-runner ...` or `-m gallery_dl ...`).
    """
    if len(sys.argv) >= 2 and sys.argv[1] == "--internal-gdl-runner":
        _ensure_frozen_path()
        import gallery_dl
        from gallery_grabber.core.gdl_bootstrap import apply_gallery_dl_patches

        apply_gallery_dl_patches()
        sys.argv = ["gallery-dl", *sys.argv[2:]]
        return int(gallery_dl.main() or 0)

    if len(sys.argv) >= 3 and sys.argv[1] == "-m" and sys.argv[2] == "gallery_dl":
        _ensure_frozen_path()
        import gallery_dl

        sys.argv = ["gallery-dl", *sys.argv[3:]]
        return int(gallery_dl.main() or 0)

    return None


if __name__ == "__main__":
    _worker_rc = _maybe_run_internal_worker()
    if _worker_rc is not None:
        sys.exit(_worker_rc)

from PySide6 import QtWidgets, QtCore, QtGui
from gallery_grabber.ui.theme import apply_theme
from gallery_grabber.ui.main_window import MainWindow
from gallery_grabber.core.config import AppConfig
from gallery_grabber.core.i18n import install_qt_i18n, set_language


def _configure_qt_environment() -> None:
    """Ensure bundled executables and Qt plugins are discoverable at runtime."""
    _ensure_frozen_path()

    base = os.path.expanduser("~/.cache/uv/archive-v0")
    if os.path.isdir(base):
        for d in os.listdir(base):
            p = os.path.join(base, d, "PySide6", "Qt", "plugins")
            if os.path.isdir(p):
                QtCore.QCoreApplication.addLibraryPath(p)


def main() -> int:
    worker_rc = _maybe_run_internal_worker()
    if worker_rc is not None:
        return worker_rc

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
    set_language(config.language)
    install_qt_i18n(app)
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

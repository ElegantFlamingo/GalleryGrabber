"""
OS integration helpers for GalleryGrabber (Etapa 6):
- Cross-platform Auto-Start registration (~/.config/autostart/gallerygrabber.desktop on Linux, HKCU Run on Windows);
- Desktop Notifications via QSystemTrayIcon with notify-send fallback on Linux (shell=False).
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import urllib.parse


DEFAULT_AUTOSTART_FILENAME = "gallerygrabber.desktop"
WINDOWS_RUN_SUBKEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
WINDOWS_RUN_VALUE = "GalleryGrabber"


def no_window_kwargs() -> dict[str, int]:
    """Suppresses transient console windows when spawning helper binaries on Windows."""
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


def open_external_url(url: str) -> bool:
    """Safely opens only external http:// or https:// URLs in the default browser."""
    clean = str(url or "").strip()
    if not clean:
        return False
    parsed = urllib.parse.urlsplit(clean)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return False
    from PySide6 import QtCore, QtGui

    return bool(QtGui.QDesktopServices.openUrl(QtCore.QUrl(clean)))


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent.parent


def get_autostart_desktop_path(autostart_dir: Path | None = None) -> Path:
    base = Path(autostart_dir) if autostart_dir is not None else (Path.home() / ".config" / "autostart")
    return base / DEFAULT_AUTOSTART_FILENAME


def build_autostart_exec_command(
    project_root: Path | None = None,
    start_minimized: bool = True,
) -> str:
    """Builds a safe command line for launching GalleryGrabber at login."""
    flag = " --minimized" if start_minimized else ""
    appimage = os.environ.get("APPIMAGE", "").strip()
    if appimage and Path(appimage).exists():
        return f'"{appimage}"{flag}'
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"{flag}'

    root = Path(project_root).resolve() if project_root is not None else _repo_root()
    run_sh = root / "run.sh"
    if sys.platform != "win32" and run_sh.is_file():
        return f'bash "{run_sh}"{flag}'
    return f'"{sys.executable}" -m gallery_grabber{flag}'


def build_desktop_entry_content(exec_cmd: str, icon_name: str = "folder-pictures") -> str:
    clean_exec = str(exec_cmd or "").replace("\r", "").replace("\n", " ").strip()
    clean_icon = str(icon_name or "folder-pictures").replace("\r", "").replace("\n", " ").strip()
    return "\n".join([
        "[Desktop Entry]",
        "Type=Application",
        "Version=1.0",
        "Name=GalleryGrabber",
        "Comment=Gerenciador de Galerias e Downloads em Segundo Plano",
        f"Exec={clean_exec}",
        f"Icon={clean_icon}",
        "Terminal=false",
        "Categories=Utility;Network;",
        "X-GNOME-Autostart-enabled=true",
        "",
    ])


def is_autostart_enabled(autostart_dir: Path | None = None) -> bool:
    if sys.platform == "win32" and autostart_dir is None:
        try:
            import winreg  # type: ignore[import-not-found]
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WINDOWS_RUN_SUBKEY, 0, winreg.KEY_READ) as key:
                val, _ = winreg.QueryValueEx(key, WINDOWS_RUN_VALUE)
                return bool(str(val or "").strip())
        except OSError:
            return False
    return get_autostart_desktop_path(autostart_dir).is_file()


def set_autostart_enabled(
    enabled: bool,
    autostart_dir: Path | None = None,
    exec_cmd: str | None = None,
    start_minimized: bool = True,
) -> Path | None:
    """Enables or disables OS login autostart and returns the managed .desktop path on POSIX."""
    if sys.platform == "win32" and autostart_dir is None:
        import winreg  # type: ignore[import-not-found]
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WINDOWS_RUN_SUBKEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                cmd = exec_cmd or build_autostart_exec_command(start_minimized=start_minimized)
                winreg.SetValueEx(key, WINDOWS_RUN_VALUE, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, WINDOWS_RUN_VALUE)
                except FileNotFoundError:
                    pass
        return None

    desktop_path = get_autostart_desktop_path(autostart_dir)
    if enabled:
        desktop_path.parent.mkdir(parents=True, exist_ok=True)
        cmd = exec_cmd or build_autostart_exec_command(start_minimized=start_minimized)
        content = build_desktop_entry_content(cmd)
        desktop_path.write_text(content, encoding="utf-8")
        os.chmod(desktop_path, 0o644)
        return desktop_path

    try:
        desktop_path.unlink(missing_ok=True)
    except OSError:
        pass
    return desktop_path


def send_desktop_notification(
    title: str,
    message: str,
    tray_icon=None,
    timeout_ms: int = 4500,
) -> bool:
    """
    Sends a non-blocking desktop notification via QSystemTrayIcon when visible,
    falling back to `notify-send` (shell=False) on Linux desktops.
    """
    from gallery_grabber.core.i18n import tr

    clean_title = tr(str(title or "GalleryGrabber").strip())
    clean_msg = tr(str(message or "").strip())
    if not clean_msg:
        return False

    if tray_icon is not None:
        try:
            supports_msg = True
            if hasattr(tray_icon, "supportsMessages"):
                supports_msg = bool(tray_icon.supportsMessages())
            if tray_icon.isVisible() and supports_msg:
                tray_icon.showMessage(clean_title, clean_msg, msecs=int(timeout_ms))
                return True
        except Exception:
            pass

    if sys.platform.startswith("linux"):
        notify_bin = shutil.which("notify-send")
        if notify_bin:
            try:
                run_kwargs: dict = {"capture_output": True, "timeout": 3, "check": False}
                run_kwargs.update(no_window_kwargs())
                res = subprocess.run(
                    [notify_bin, "-a", "GalleryGrabber", "--", clean_title, clean_msg],
                    **run_kwargs,
                )
                return res.returncode == 0
            except Exception:
                return False

    return False

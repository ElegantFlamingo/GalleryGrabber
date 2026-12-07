"""
Stage 6 tests for GalleryGrabber:
- Linux XDG autostart .desktop entry creation/removal;
- Desktop notifications via QSystemTrayIcon and notify-send fallback (shell=False);
- MainWindow System Tray actions (restore, pause/resume Auto-Sync, minimize-to-tray, force quit);
- SettingsDialog background & system toggles persisted in AppConfig;
- Packaging spec & AppImage build script syntax validation.
"""

import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import ast
from pathlib import Path
import stat
import subprocess
from unittest.mock import MagicMock

import pytest
from PySide6 import QtCore, QtWidgets

from gallery_grabber.core.config import AppConfig
from gallery_grabber.core.folder import create_gallery_folder
from gallery_grabber.core.system_integration import (
    build_autostart_exec_command,
    is_autostart_enabled,
    send_desktop_notification,
    set_autostart_enabled,
)
from gallery_grabber.ui.main_window import MainWindow
from gallery_grabber.ui.settings_dialog import SettingsDialog


@pytest.fixture(scope="session")
def qapp():
    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication([])
    return app


def test_autostart_desktop_entry_create_and_remove(tmp_path):
    autostart_dir = tmp_path / "autostart"
    assert is_autostart_enabled(autostart_dir=autostart_dir) is False

    cmd = build_autostart_exec_command(start_minimized=True)
    assert "--minimized" in cmd

    desktop_path = set_autostart_enabled(True, autostart_dir=autostart_dir, exec_cmd=cmd)
    assert desktop_path is not None and desktop_path.is_file()
    assert is_autostart_enabled(autostart_dir=autostart_dir) is True
    assert stat.S_IMODE(desktop_path.stat().st_mode) == 0o644

    content = desktop_path.read_text(encoding="utf-8")
    assert "[Desktop Entry]" in content
    assert "Name=GalleryGrabber" in content
    assert f"Exec={cmd}" in content
    assert "X-GNOME-Autostart-enabled=true" in content

    set_autostart_enabled(False, autostart_dir=autostart_dir)
    assert not desktop_path.exists()
    assert is_autostart_enabled(autostart_dir=autostart_dir) is False


def test_desktop_notification_tray_and_notify_send_fallback(monkeypatch):
    # 1. Tray icon visible + supportsMessages -> uses QSystemTrayIcon.showMessage
    fake_tray = MagicMock()
    fake_tray.isVisible.return_value = True
    fake_tray.supportsMessages.return_value = True
    assert send_desktop_notification("Título", "Mensagem 1", tray_icon=fake_tray) is True
    fake_tray.showMessage.assert_called_once()

    # 2. Hidden tray -> falls back to notify-send with shell=False (list argv)
    fake_tray.isVisible.return_value = False
    captured = {}

    def _fake_run(argv, **kwargs):
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        res = MagicMock()
        res.returncode = 0
        return res

    monkeypatch.setattr("gallery_grabber.core.system_integration.shutil.which", lambda name: "/usr/bin/notify-send")
    monkeypatch.setattr("gallery_grabber.core.system_integration.subprocess.run", _fake_run)
    monkeypatch.setattr("gallery_grabber.core.system_integration.sys.platform", "linux")

    assert send_desktop_notification("Download", "3 arquivos novos", tray_icon=fake_tray) is True
    assert captured["argv"] == ["/usr/bin/notify-send", "-a", "GalleryGrabber", "--", "Download", "3 arquivos novos"]
    assert captured["kwargs"].get("shell", False) is False


def test_main_window_tray_minimize_autosync_pause_and_quit(qapp, tmp_path, monkeypatch):
    cfg = AppConfig(tmp_path / "tray_cfg" / "settings.json")
    lib = tmp_path / "Lib"
    lib.mkdir()
    cfg.default_folder = lib
    folder = create_gallery_folder(lib, "AutoTray", ["https://example.com/a"], auto_sync=True, cooldown_minutes=1)

    win = MainWindow(config=cfg)
    # Force-create a visible stub or QSystemTrayIcon under offscreen QPA
    if win.tray_icon is None or not win.tray_icon.isVisible():
        stub_tray = MagicMock()
        stub_tray.isVisible.return_value = True
        stub_tray.supportsMessages.return_value = True
        win.tray_icon = stub_tray
        # Also ensure menu actions work as real QActions
        win._setup_system_tray(force_create=True)
        if win.tray_icon is not None:
            win.tray_icon.isVisible = lambda: True

    win.show()
    qapp.processEvents()

    # Closing window while minimize_to_tray=True hides window and keeps auto-sync timer active
    cfg.minimize_to_tray = True
    monkeypatch.setattr(
        "gallery_grabber.ui.main_window.send_desktop_notification",
        lambda *args, **kwargs: True,
    )
    win.close()
    assert win.isVisible() is False
    assert win._auto_sync_timer.isActive() is True

    # Tray restore brings window back
    win.restore_from_tray()
    qapp.processEvents()
    assert win.isVisible() is True

    # Pausing Auto-Sync prevents _check_auto_sync_due from starting downloads
    win.start_folder_download = MagicMock()
    assert win.toggle_auto_sync_paused(True) is True
    assert cfg.auto_sync_paused is True
    win._check_auto_sync_due()
    win.start_folder_download.assert_not_called()

    # Resuming Auto-Sync allows due folder to trigger
    assert win.toggle_auto_sync_paused(False) is False
    assert cfg.auto_sync_paused is False
    win._check_auto_sync_due()
    win.start_folder_download.assert_called_once()

    # Tray notification triggered on background download completion
    notified = []
    monkeypatch.setattr(
        "gallery_grabber.ui.main_window.send_desktop_notification",
        lambda title, msg, **kw: notified.append((title, msg)) or True,
    )
    win.downloader.current_folder = folder
    win.on_download_finished(True, 4)
    assert len(notified) == 1
    assert "4 novo(s)" in notified[0][1]

    # Force quit stops auto-sync timer & closes cleanly (stub app.quit to keep test runner alive)
    monkeypatch.setattr(QtWidgets.QApplication, "quit", lambda *_a: None)
    win.quit_application()
    assert win._force_quit is True
    assert win._auto_sync_timer.isActive() is False


def test_settings_dialog_system_background_toggles(qapp, tmp_path, monkeypatch):
    cfg = AppConfig(tmp_path / "sys_dlg" / "settings.json")
    lib = tmp_path / "Lib"
    lib.mkdir()
    cfg.default_folder = lib

    autostart_dir = tmp_path / "autostart"
    monkeypatch.setattr(
        "gallery_grabber.ui.settings_dialog.is_autostart_enabled",
        lambda: is_autostart_enabled(autostart_dir=autostart_dir),
    )
    monkeypatch.setattr(
        "gallery_grabber.ui.settings_dialog.set_autostart_enabled",
        lambda enabled: set_autostart_enabled(enabled, autostart_dir=autostart_dir),
    )

    dlg = SettingsDialog(cfg, initial_tab=0)
    assert dlg.chk_minimize_to_tray.isChecked() is True
    assert dlg.chk_notifications.isChecked() is True
    assert dlg.chk_autostart.isChecked() is False

    dlg.chk_minimize_to_tray.setChecked(False)
    dlg.chk_notifications.setChecked(False)
    dlg.chk_autostart.setChecked(True)
    assert cfg.minimize_to_tray is False
    assert cfg.notifications_enabled is False
    assert is_autostart_enabled(autostart_dir=autostart_dir) is True

    dlg.chk_autostart.setChecked(False)
    assert is_autostart_enabled(autostart_dir=autostart_dir) is False
    dlg.close()


def test_packaging_artifacts_syntax_and_spec_valid():
    root = Path(__file__).resolve().parent.parent
    spec_file = root / "packaging" / "gallerygrabber.spec"
    appimage_sh = root / "packaging" / "build_appimage.sh"
    svg_icon = root / "packaging" / "gallerygrabber.svg"

    assert spec_file.is_file()
    assert appimage_sh.is_file()
    assert svg_icon.is_file()

    # Validate Python syntax of PyInstaller spec & bash syntax of AppImage builder
    ast.parse(spec_file.read_text(encoding="utf-8"))
    res = subprocess.run(["bash", "-n", str(appimage_sh)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr

"""
Comprehensive regression tests for the full polish & GitHub auto-update pack:
1. Trash-aware removal (`safe_remove_path`) and AppConfig `.env` / `use_trash` / `update_repo`.
2. Disk+SQLite safe rename (`rename_real_subfolder`, `rename_media_item`) & `F2` in FolderExplorerWidget.
3. Thumbnail 128MB allocation guard & `cleanup_orphan_thumbnails`.
4. GitHub updater (`parse_semver`, `validate_github_repo`, `check_for_updates`, `apply_git_update`).
5. Quick file size filter (`combo_filter_size`) in FolderExplorerWidget.
6. Multi-selection & batch actions in secondary views (`_MultiColMediaView`).
7. Next-image background prefetch in `MediaViewerDialog`.
8. `ShortcutsDialog` rendering (`F1` / `?`).
"""

from __future__ import annotations

import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import io
import json
import subprocess
import time
from pathlib import Path

import pytest
from PySide6 import QtCore, QtGui, QtTest, QtWidgets

from gallery_grabber.core.config import AppConfig
from gallery_grabber.core.folder import create_gallery_folder
from gallery_grabber.core.operations import (
    rename_media_item,
    rename_real_subfolder,
    safe_remove_path,
)
from gallery_grabber.core.thumbnails import (
    cleanup_orphan_thumbnails,
    generate_image_thumbnail,
    get_thumb_filename,
)
from gallery_grabber.core.updater import (
    apply_git_update,
    check_for_updates,
    detect_github_repo_from_git,
    parse_semver,
    validate_github_repo,
)
from gallery_grabber.ui.folder_view import FolderExplorerWidget
from gallery_grabber.ui.media_viewer import MediaViewerDialog
from gallery_grabber.ui.settings_dialog import SettingsDialog
from gallery_grabber.ui.shortcuts_dialog import ShortcutsDialog
from gallery_grabber.ui.views import FeedViewWidget


@pytest.fixture(scope="session")
def qapp():
    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication([])
    return app


def _save_png(path: Path, w: int = 32, h: int = 32, color: str = "#3A86FF") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = QtGui.QImage(w, h, QtGui.QImage.Format.Format_RGB32)
    img.fill(QtGui.QColor(color))
    img.save(str(path), "PNG")


def test_trash_removal_and_safe_rename_core(qapp, tmp_path, monkeypatch):
    lib = tmp_path / "OpsLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "Galeria", [])
    sub = folder.path / "SubOrig"
    sub.mkdir()
    media = sub / "photo.png"
    _save_png(media, 64, 64, "#FF006E")
    folder.db.sync_disk_files(folder.path)

    # Create cached thumb for photo.png
    items = [dict(r) for r in folder.db.get_items(status="PRESENT")]
    assert len(items) == 1
    akey = items[0]["archive_key"]
    old_thumb = folder.thumbs_dir / get_thumb_filename(akey, "photo.png")
    _save_png(old_thumb, 32, 32, "#FF006E")

    # 1. Rename media item (updates disk, DB, and cached thumbnail name)
    renamed_item = rename_media_item(folder, items[0], "sunset")
    assert renamed_item["filename"] == "sunset.png"
    assert renamed_item["relative_path"] == "SubOrig/sunset.png"
    assert (sub / "sunset.png").is_file()
    assert not media.exists()
    new_thumb = folder.thumbs_dir / get_thumb_filename(akey, "sunset.png")
    assert new_thumb.is_file()
    db_row = folder.db.get_item_by_key(akey)
    assert db_row["filename"] == "sunset.png"
    assert db_row["relative_path"] == "SubOrig/sunset.png"

    # 2. Rename real subfolder (updates disk & SQLite prefix)
    new_rel_sub = rename_real_subfolder(folder, "SubOrig", "Viagem")
    assert new_rel_sub == "Viagem"
    assert (folder.path / "Viagem" / "sunset.png").is_file()
    assert folder.db.get_item_by_key(akey)["relative_path"] == "Viagem/sunset.png"

    # 3. Trash-aware removal falls back cleanly when moveToTrash returns False
    monkeypatch.setattr(QtCore.QFile, "moveToTrash", staticmethod(lambda _p: (False, "")))
    assert safe_remove_path(folder.path / "Viagem" / "sunset.png", use_trash=True) is True
    assert not (folder.path / "Viagem" / "sunset.png").exists()

    # When moveToTrash succeeds, file disappears via trash path
    another = folder.path / "Viagem" / "trash_me.png"
    _save_png(another, 16, 16, "#8338EC")

    def _fake_trash(p: str) -> tuple[bool, str]:
        Path(p).unlink(missing_ok=True)
        return True, "/tmp/Trash/trash_me.png"

    monkeypatch.setattr(QtCore.QFile, "moveToTrash", staticmethod(_fake_trash))
    assert safe_remove_path(another, use_trash=True) is True
    assert not another.exists()


def test_thumbnail_128mb_guard_and_orphan_cleanup(qapp, tmp_path, monkeypatch):
    lib = tmp_path / "ThumbGuardLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "Cache", [])
    live_file = folder.path / "keep.png"
    big_file = folder.path / "big.png"
    _save_png(live_file, 64, 64, "#06D6A0")
    _save_png(big_file, 600, 600, "#118AB2")
    folder.db.sync_disk_files(folder.path)

    # 1. Allocation guard prevents reading images exceeding allocationLimit when ScaledSize unsupported
    monkeypatch.setattr(QtGui.QImageReader, "allocationLimit", lambda: 1)
    assert generate_image_thumbnail(big_file, folder.thumbs_dir / "should_not_exist.jpg") is False
    assert not (folder.thumbs_dir / "should_not_exist.jpg").exists()
    monkeypatch.undo()

    # 2. Orphan thumbnail cleanup removes stale thumbs while keeping active ones
    row_live = folder.db.get_item_by_filename("keep.png")
    valid_thumb = folder.thumbs_dir / get_thumb_filename(row_live["archive_key"], "keep.png")
    stale_thumb = folder.thumbs_dir / "orphan_old_thumb.jpg"
    _save_png(valid_thumb, 32, 32, "#06D6A0")
    stale_thumb.write_bytes(b"1234567890" * 5)

    removed, reclaimed = cleanup_orphan_thumbnails([folder])
    assert removed == 1
    assert reclaimed == 50
    assert valid_thumb.is_file()
    assert not stale_thumb.exists()


def test_updater_and_env_config(tmp_path, monkeypatch):
    assert parse_semver("v1.2.3") > parse_semver("0.1.0")
    assert parse_semver("0.1.0") == (0, 1, 0)
    assert validate_github_repo("https://github.com/octo-org/GalleryGrabber.git") == "octo-org/GalleryGrabber"
    assert validate_github_repo("git@github.com:octo-org/GalleryGrabber.git") == "octo-org/GalleryGrabber"
    with pytest.raises(ValueError):
        validate_github_repo("https://evil.example.com/foo/bar")

    # Config reads GALLERYGRABBER_UPDATE_REPO from env when not saved in settings.json
    monkeypatch.setenv("GALLERYGRABBER_UPDATE_REPO", "example-user/GalleryGrabber")
    cfg = AppConfig(tmp_path / "cfg.json")
    assert cfg.update_repo == "example-user/GalleryGrabber"
    assert cfg.use_trash is True
    assert cfg.auto_check_updates is True

    # Git origin detection & AppConfig fallback when env/.env are empty
    fake_git_root = tmp_path / "git_origin_repo"
    (fake_git_root / ".git").mkdir(parents=True)
    monkeypatch.delenv("GALLERYGRABBER_UPDATE_REPO", raising=False)
    monkeypatch.setattr("gallery_grabber.core.config._read_dotenv_var", lambda _k: "")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(
            cmd, 0, stdout="https://github.com/octo-org/GalleryGrabber.git\n", stderr=""
        ),
    )
    assert detect_github_repo_from_git(fake_git_root) == "octo-org/GalleryGrabber"
    monkeypatch.setattr(
        "gallery_grabber.core.updater.detect_github_repo_from_git",
        lambda app_root=None: "octo-org/GalleryGrabber",
    )
    assert cfg.update_repo == "octo-org/GalleryGrabber"

    # Mock GitHub Releases API response with newer version
    class _FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda req, timeout=8.0, context=None: _FakeResp(
            json.dumps({
                "tag_name": "v0.9.0",
                "body": "Melhorias gerais",
                "html_url": "https://github.com/example-user/GalleryGrabber/releases/tag/v0.9.0",
                "assets": [
                    {
                        "name": "GalleryGrabber-x86_64.AppImage",
                        "browser_download_url": "https://github.com/example-user/GalleryGrabber/releases/download/v0.9.0/GalleryGrabber-x86_64.AppImage",
                    },
                    {
                        "name": "GalleryGrabber-windows-x86_64.zip",
                        "browser_download_url": "https://github.com/example-user/GalleryGrabber/releases/download/v0.9.0/GalleryGrabber-windows-x86_64.zip",
                    },
                ],
            }).encode("utf-8")
        ),
    )
    import ssl
    from gallery_grabber.core.updater import _build_ssl_context
    ctx = _build_ssl_context()
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    import sys
    monkeypatch.setattr(sys, "platform", "linux")
    info = check_for_updates("example-user/GalleryGrabber", current_version="0.1.0")
    assert info.available is True
    assert info.latest_version == "v0.9.0"
    assert info.error == ""
    assert info.asset_name == "GalleryGrabber-x86_64.AppImage"
    assert info.asset_url.endswith(".AppImage")

    monkeypatch.setattr(sys, "platform", "win32")
    win_info = check_for_updates("example-user/GalleryGrabber", current_version="0.1.0")
    assert win_info.asset_name == "GalleryGrabber-windows-x86_64.zip"
    assert win_info.asset_url.endswith(".zip")

    # AppConfig.update_repo resolves from read_build_meta() when settings/env/.env are empty
    monkeypatch.delenv("GALLERYGRABBER_UPDATE_REPO", raising=False)
    monkeypatch.setattr("gallery_grabber.core.config._read_dotenv_var", lambda _k: "")
    monkeypatch.setattr(
        "gallery_grabber.core.config.read_build_meta",
        lambda: {"update_repo": "meta-user/GalleryGrabber", "version": "0.1.2"},
    )
    cfg_meta = AppConfig(tmp_path / "cfg_meta.json")
    assert cfg_meta.update_repo == "meta-user/GalleryGrabber"

    same_info = check_for_updates("example-user/GalleryGrabber", current_version="0.9.0")
    assert same_info.available is False

    # apply_git_update refuses without .git or with dirty tracked files
    ok_nogit, msg_nogit = apply_git_update(tmp_path)
    assert ok_nogit is False
    assert "git" in msg_nogit.lower()

    fake_repo = tmp_path / "repo"
    (fake_repo / ".git").mkdir(parents=True)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(
            cmd, 0, stdout=("origin\n" if "remote" in cmd else " M gallery_grabber/__init__.py\n"), stderr=""
        ),
    )
    ok_dirty, msg_dirty = apply_git_update(fake_repo)
    assert ok_dirty is False
    assert "modificados" in msg_dirty.lower()


def test_folder_size_filter_and_f2_rename_in_explorer(qapp, tmp_path, monkeypatch):
    lib = tmp_path / "ExplorerFilterLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "Galeria", [])
    small = folder.path / "tiny.png"
    large = folder.path / "heavy.png"
    _save_png(small, 16, 16, "#FF006E")
    large.write_bytes(b"\x89PNG\r\n\x1a\n" + b"x" * (2 * 1024 * 1024))
    folder.db.sync_disk_files(folder.path)

    explorer = FolderExplorerWidget(QtCore.QThreadPool())
    explorer.show()
    explorer.show_folder_contents(folder, sync_disk=False)
    qapp.processEvents()
    assert len(explorer.displayed_items) == 2

    # Filter < 1 MB
    idx_lt = explorer.combo_filter_size.findData("lt1m")
    explorer.combo_filter_size.setCurrentIndex(idx_lt)
    qapp.processEvents()
    assert [it["filename"] for it in explorer.displayed_items] == ["tiny.png"]

    # Filter 1-10 MB
    idx_mid = explorer.combo_filter_size.findData("1_10m")
    explorer.combo_filter_size.setCurrentIndex(idx_mid)
    qapp.processEvents()
    assert [it["filename"] for it in explorer.displayed_items] == ["heavy.png"]

    # Reset size filter and test F2 rename on selected item
    explorer.combo_filter_size.setCurrentIndex(0)
    qapp.processEvents()
    tiny_item = next(it for it in explorer.displayed_items if it["filename"] == "tiny.png")
    explorer.selected_archive_keys = {tiny_item["archive_key"]}
    explorer.setFocus()
    qapp.processEvents()

    monkeypatch.setattr(
        QtWidgets.QInputDialog,
        "getText",
        staticmethod(lambda *a, **kw: ("renamed_tiny", True)),
    )
    QtTest.QTest.keyClick(explorer, QtCore.Qt.Key.Key_F2)
    qapp.processEvents()
    assert any(it["filename"] == "renamed_tiny.png" for it in explorer.displayed_items)
    assert (folder.path / "renamed_tiny.png").is_file()

    explorer.close()


def test_multicol_view_multiselect_delete_viewer_prefetch_and_shortcuts_dialog(qapp, tmp_path, monkeypatch):
    lib = tmp_path / "ViewPrefetchLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "Galeria", [])
    p1 = folder.path / "one.png"
    p2 = folder.path / "two.png"
    _save_png(p1, 48, 48, "#3A86FF")
    _save_png(p2, 48, 48, "#FFBE0B")
    folder.db.sync_disk_files(folder.path)

    # 1. Secondary view multi-selection & Ctrl+A / Escape / Delete batch action
    feed = FeedViewWidget()
    feed.show()
    feed.refresh([folder])
    qapp.processEvents()
    assert len(feed._cards) == 2

    # Plain click opens media; Ctrl+Click selects card
    feed._on_card_selection_clicked(folder, feed._entries[0][1], is_ctrl=True, is_shift=False)
    assert len(feed.selected_keys) == 1
    assert feed._cards[0].is_selected is True

    QtTest.QTest.keyClick(feed, QtCore.Qt.Key.Key_Escape)
    assert len(feed.selected_keys) == 0

    QtTest.QTest.keyClick(feed, QtCore.Qt.Key.Key_A, QtCore.Qt.KeyboardModifier.ControlModifier)
    assert len(feed.selected_keys) == 2

    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        staticmethod(lambda *a, **kw: QtWidgets.QMessageBox.StandardButton.Yes),
    )
    monkeypatch.setattr(QtCore.QFile, "moveToTrash", staticmethod(lambda _p: (False, "")))
    QtTest.QTest.keyClick(feed, QtCore.Qt.Key.Key_Delete)
    qapp.processEvents()
    assert not p1.exists()
    assert not p2.exists()
    feed.close()

    # 2. MediaViewerDialog background prefetch caches the next image
    p3 = folder.path / "three.png"
    p4 = folder.path / "four.png"
    _save_png(p3, 64, 64, "#8338EC")
    _save_png(p4, 64, 64, "#06D6A0")
    folder.db.sync_disk_files(folder.path)
    items = [dict(r) for r in folder.db.get_items(status="PRESENT")]

    viewer = MediaViewerDialog(items, 0, folder.path, folder_db=folder.db)
    viewer.show()
    next_path = str(viewer._resolve_item_path(items[1]))

    deadline = time.monotonic() + 3.0
    while next_path not in viewer._prefetch_cache and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.015)

    assert next_path in viewer._prefetch_cache
    viewer.close()
    viewer._prefetch_pool.waitForDone(500)

    # 3. ShortcutsDialog renders cleanly
    sc_dlg = ShortcutsDialog()
    assert len(sc_dlg.findChildren(QtWidgets.QLabel)) > 10
    sc_dlg.close()

    # 4. SettingsDialog exposes read-only detected repo label instead of editable input
    cfg = AppConfig(tmp_path / "settings_ui.json")
    monkeypatch.setenv("GALLERYGRABBER_UPDATE_REPO", "octo-org/GalleryGrabber")
    sdlg = SettingsDialog(cfg)
    assert not hasattr(sdlg, "edit_update_repo")
    assert hasattr(sdlg, "lbl_update_repo_info")
    assert "octo-org/GalleryGrabber" in sdlg.lbl_update_repo_info.text()

    # In frozen/non-git mode, available update shows unified in-app button & progress/changelog flow
    from gallery_grabber.core.updater import UpdateInfo

    monkeypatch.setattr("gallery_grabber.ui.settings_dialog.is_git_checkout", lambda: False)
    asset_url = "https://github.com/octo-org/GalleryGrabber/releases/download/v0.9.0/GalleryGrabber-x86_64.AppImage"
    sdlg._on_update_check_completed(
        UpdateInfo(
            available=True,
            current_version="0.1.0",
            latest_version="v0.9.0",
            release_notes="- Novo auto-update integrado",
            release_url="https://github.com/octo-org/GalleryGrabber/releases/tag/v0.9.0",
            asset_url=asset_url,
            asset_name="GalleryGrabber-x86_64.AppImage",
        )
    )
    assert sdlg.btn_apply_update.isHidden() is False
    assert sdlg.btn_apply_update.text() == "Atualizar Agora"
    assert hasattr(sdlg, "update_progress_bar")
    assert hasattr(sdlg, "btn_cancel_update")

    sdlg._on_update_install_progress(5 * 1024 * 1024, 10 * 1024 * 1024, "Baixando...")
    assert sdlg.update_progress_bar.value() == 50

    restarted_with = []
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        staticmethod(lambda *a, **kw: QtWidgets.QMessageBox.StandardButton.Yes),
    )
    monkeypatch.setattr(
        "gallery_grabber.ui.settings_dialog.trigger_app_restart",
        lambda info: restarted_with.append(info) or True,
    )
    monkeypatch.setattr(QtWidgets.QApplication.instance(), "quit", lambda: None)
    sdlg._on_update_install_completed(True, "Atualizado!", {"kind": "appimage", "cmd": ["/tmp/app"]})
    assert cfg.pending_changelog["version"] == "v0.9.0"
    assert "auto-update" in cfg.pending_changelog["notes"]
    assert restarted_with == [{"kind": "appimage", "cmd": ["/tmp/app"]}]
    sdlg.close()


def test_windows_no_window_clipboard_sync_and_batch_delete(qapp, tmp_path, monkeypatch):
    import sys
    import gallery_grabber.core.thumbnails as thumb_mod
    from gallery_grabber.core.operations import ClipboardManager, delete_media_items

    # 1. _no_window_kwargs adds CREATE_NO_WINDOW only on win32
    monkeypatch.setattr(sys, "platform", "linux")
    assert thumb_mod._no_window_kwargs() == {}
    monkeypatch.setattr(sys, "platform", "win32")
    kw = thumb_mod._no_window_kwargs()
    assert "creationflags" in kw and kw["creationflags"] != 0
    monkeypatch.undo()

    # 2. ClipboardManager.set_copy writes local file URLs to OS clipboard (for Discord/Explorer paste)
    lib = tmp_path / "ClipDeleteLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "Galeria", [])
    f1 = folder.path / "a.png"
    f2 = folder.path / "b.png"
    _save_png(f1, 24, 24, "#3A86FF")
    _save_png(f2, 24, 24, "#FF006E")
    folder.db.sync_disk_files(folder.path)
    items = [dict(r) for r in folder.db.get_items(status="PRESENT")]

    cm = ClipboardManager.get_instance()
    cm.clear()
    cm.set_copy([items[0]], folder)
    cb = QtGui.QGuiApplication.clipboard()
    assert cb is not None
    expected_copied = (folder.path / items[0]["relative_path"]).resolve()
    urls = cb.mimeData().urls()
    assert any(Path(u.toLocalFile()).resolve() == expected_copied for u in urls)
    cb.clear()
    cm.clear()

    # 3. delete_media_items removes all files and marks all archive_keys in DB
    monkeypatch.setattr(QtCore.QFile, "moveToTrash", staticmethod(lambda _p: (False, "")))
    delete_media_items(folder, items, use_trash=True)
    assert not f1.exists()
    assert not f2.exists()
    for it in items:
        row = folder.db.get_item_by_key(it["archive_key"])
        assert row["status"] == "IGNORED_OR_DELETED"


def test_self_update_download_zip_appimage_and_changelog(qapp, tmp_path, monkeypatch):
    import zipfile
    from gallery_grabber.core.updater import (
        UpdateInfo,
        _safe_extract_zip,
        download_release_asset,
        install_update,
    )
    from gallery_grabber.ui.changelog_dialog import ChangelogDialog

    # 1. Rejects non-GitHub asset URLs
    with pytest.raises(ValueError):
        download_release_asset("https://evil.example.com/payload.zip", tmp_path / "x.zip")

    # 2. Streaming download with progress + atomic replace of AppImage
    payload_bytes = b"NEW_APPIMAGE_BINARY_DATA" * 100

    class _StreamResp(io.BytesIO):
        def __init__(self, data: bytes):
            super().__init__(data)
            self.headers = {"Content-Length": str(len(data))}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda req, timeout=30.0, context=None: _StreamResp(payload_bytes),
    )

    progress_events = []
    fake_appimage = tmp_path / "GalleryGrabber-x86_64.AppImage"
    fake_appimage.write_bytes(b"OLD_BINARY")
    monkeypatch.setattr("gallery_grabber.core.updater.is_git_checkout", lambda _r=None: False)
    monkeypatch.setenv("APPIMAGE", str(fake_appimage))

    ok, msg, restart_info = install_update(
        UpdateInfo(
            available=True,
            current_version="0.1.0",
            latest_version="v0.1.2",
            release_notes="- Nova atualização",
            release_url="https://github.com/example-user/GalleryGrabber/releases/tag/v0.1.2",
            asset_url="https://github.com/example-user/GalleryGrabber/releases/download/v0.1.2/GalleryGrabber-x86_64.AppImage",
            asset_name="GalleryGrabber-x86_64.AppImage",
        ),
        on_progress=lambda d, t, s: progress_events.append((d, t, s)),
    )
    assert ok is True
    assert fake_appimage.read_bytes() == payload_bytes
    assert restart_info == {"kind": "appimage", "cmd": [str(fake_appimage)]}
    assert any(d == len(payload_bytes) for d, _t, _s in progress_events)

    # 3. _safe_extract_zip blocks zip-slip and extracts valid Windows bundle
    evil_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("../escape.txt", "bad")
    with pytest.raises(PermissionError):
        _safe_extract_zip(evil_zip, tmp_path / "evil_out")

    good_zip = tmp_path / "win.zip"
    with zipfile.ZipFile(good_zip, "w") as zf:
        zf.writestr("GalleryGrabber/GalleryGrabber.exe", "MZ_FAKE")
    extracted_dir = _safe_extract_zip(good_zip, tmp_path / "win_out")
    assert (extracted_dir / "GalleryGrabber.exe").is_file()

    # 4. AppConfig.pending_changelog persistence & ChangelogDialog rendering
    cfg = AppConfig(tmp_path / "cl_cfg.json")
    cfg.pending_changelog = {
        "version": "v0.1.2",
        "notes": "### Changes\n- Self-update in app",
        "release_url": "https://github.com/example-user/GalleryGrabber/releases/tag/v0.1.2",
    }
    reloaded = AppConfig(tmp_path / "cl_cfg.json")
    assert reloaded.pending_changelog["version"] == "v0.1.2"

    cl_dlg = ChangelogDialog(
        version=reloaded.pending_changelog["version"],
        notes=reloaded.pending_changelog["notes"],
        release_url=reloaded.pending_changelog["release_url"],
    )
    assert "Self-update in app" in cl_dlg.notes_browser.toPlainText()
    assert hasattr(cl_dlg, "btn_open_release")
    cl_dlg.close()
    reloaded.pending_changelog = None
    assert reloaded.pending_changelog is None

    # 5. API HTTP 403 falls back transparently to github.com/.../releases/latest web redirect
    import sys
    import urllib.error

    class _WebRedirectResp(io.BytesIO):
        def geturl(self):
            return "https://github.com/example-user/GalleryGrabber/releases/tag/v0.9.5"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

    def _fake_urlopen_403(req, timeout=8.0, context=None):
        if "api.github.com" in req.full_url:
            raise urllib.error.HTTPError(req.full_url, 403, "rate limit exceeded", {}, None)
        return _WebRedirectResp(b"<html></html>")

    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen_403)
    monkeypatch.setattr(sys, "platform", "linux")
    fb_info = check_for_updates("example-user/GalleryGrabber", current_version="0.1.3")
    assert fb_info.error == ""
    assert fb_info.available is True
    assert fb_info.latest_version == "v0.9.5"
    assert fb_info.asset_url == "https://github.com/example-user/GalleryGrabber/releases/download/v0.9.5/GalleryGrabber-x86_64.AppImage"


def test_windows_update_ps1_script_and_changelog_version_guard(qapp, tmp_path, monkeypatch):
    from gallery_grabber import __version__
    from gallery_grabber.core.updater import _write_windows_update_script, trigger_app_restart
    from gallery_grabber.ui.main_window import MainWindow

    staging = tmp_path / "staging O'Reilly"
    staging.mkdir()
    src_dir = staging / "extracted"
    install_dir = tmp_path / "install dir"
    exe_path = install_dir / "GalleryGrabber.exe"

    script_path = _write_windows_update_script(
        source_dir=src_dir,
        install_dir=install_dir,
        exe_path=exe_path,
        pid=4321,
        staging_root=staging,
    )
    assert script_path.name == "apply_update.ps1"
    raw_bytes = script_path.read_bytes()
    assert raw_bytes.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM for PowerShell 5.1
    text = script_path.read_text(encoding="utf-8-sig")
    assert "Wait-Process -Id $parentPid -Timeout 30" in text
    assert "robocopy" in text
    assert "Start-Process -FilePath $exePath" in text
    assert "staging O''Reilly" in text

    popen_calls = []

    class _DummyProc:
        pass

    def _fake_popen(cmd, **kwargs):
        popen_calls.append((cmd, kwargs))
        return _DummyProc()

    monkeypatch.setattr("gallery_grabber.core.updater.subprocess.Popen", _fake_popen)
    assert trigger_app_restart({"kind": "windows_script", "script": str(script_path)}) is True
    assert len(popen_calls) == 1
    cmd, kwargs = popen_calls[0]
    assert cmd[0] == "powershell.exe"
    assert "-File" in cmd and str(script_path) in cmd
    detached_flag = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
    assert (kwargs["creationflags"] & detached_flag) == 0

    # Pending changelog is ignored if the installed version is still older than target
    cfg = AppConfig(tmp_path / "cl_guard.json")
    cfg.default_folder = tmp_path / "lib"
    cfg.default_folder.mkdir(parents=True, exist_ok=True)
    cfg.minimize_to_tray = False
    cfg.pending_changelog = {
        "version": "v99.0.0",
        "notes": "Should not open on un-updated build",
        "release_url": "https://github.com/example-user/GalleryGrabber/releases/tag/v99.0.0",
    }
    win = MainWindow(config=cfg)
    shown_versions = []

    class _FakeChangelogDlg:
        def __init__(self, version, notes, release_url, parent=None):
            shown_versions.append(version)

        def exec(self):
            return 1

    monkeypatch.setattr("gallery_grabber.ui.main_window.ChangelogDialog", _FakeChangelogDlg)
    assert win._show_pending_changelog_if_any() is False
    assert cfg.pending_changelog is None
    assert shown_versions == []

    # Same or older target version shows the changelog
    cfg.pending_changelog = {
        "version": f"v{__version__}",
        "notes": "Applied changelog",
        "release_url": "https://github.com/example-user/GalleryGrabber/releases",
    }
    assert win._show_pending_changelog_if_any() is True
    assert shown_versions == [f"v{__version__}"]
    win.close()


def test_release_notes_extraction_and_fallbacks(qapp, tmp_path, monkeypatch):
    import urllib.error
    from gallery_grabber.core.updater import (
        _check_git_upstream_updates,
        _extract_release_notes_from_html,
        fetch_release_notes,
    )
    from gallery_grabber.ui.changelog_dialog import ChangelogDialog, _DEFAULT_FALLBACK_NOTES

    # 1. HTML -> Markdown extraction ignores chrome/scripts and keeps formatting
    sample_html = """
    <html>
      <head><script>var ignored = "<h3>Not a heading</h3>";</script></head>
      <body>
        <nav>Skip header navigation</nav>
        <div class="Box-body">
          <div data-pjax="true" class="markdown-body my-3">
            <h3>Novidades da v0.9.5</h3>
            <p>Correção no <strong>modal</strong> e em <code>updater.py</code>.</p>
            <ul>
              <li>Busca real no GitHub</li>
              <li>Veja <a href="https://example.com/changelog">detalhes</a></li>
            </ul>
          </div>
        </div>
        <footer>Footer text</footer>
      </body>
    </html>
    """
    extracted = _extract_release_notes_from_html(sample_html)
    assert "### Novidades da v0.9.5" in extracted
    assert "**modal**" in extracted
    assert "`updater.py`" in extracted
    assert "- Busca real no GitHub" in extracted
    assert "[detalhes](https://example.com/changelog)" in extracted
    assert "Not a heading" not in extracted
    assert "Skip header navigation" not in extracted
    assert "Footer text" not in extracted

    class _FakeWebResp(io.BytesIO):
        def __init__(self, body: bytes, final_url: str = ""):
            super().__init__(body)
            self._final_url = final_url

        def geturl(self):
            return self._final_url

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

    # 2. HTTP 403 on REST API falls back to HTML release page notes
    def _urlopen_403_html(req, timeout=8.0, context=None):
        if "api.github.com" in req.full_url:
            raise urllib.error.HTTPError(req.full_url, 403, "rate limit", {}, None)
        return _FakeWebResp(
            sample_html.encode("utf-8"),
            final_url="https://github.com/example-user/GalleryGrabber/releases/tag/v0.9.5",
        )

    monkeypatch.setattr("urllib.request.urlopen", _urlopen_403_html)
    fb_html = check_for_updates("example-user/GalleryGrabber", current_version="0.1.3")
    assert fb_html.latest_version == "v0.9.5"
    assert "Novidades da v0.9.5" in fb_html.release_notes
    assert "Busca real no GitHub" in fb_html.release_notes

    # 3. HTTP 403 when HTML lacks markdown-body falls back to releases.atom XML
    atom_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <id>tag:github.com,2008:Repository/1/v0.9.6</id>
        <link rel="alternate" type="text/html" href="https://github.com/example-user/GalleryGrabber/releases/tag/v0.9.6"/>
        <content type="html">&lt;h3&gt;Release v0.9.6&lt;/h3&gt;&lt;ul&gt;&lt;li&gt;Correção via Atom feed&lt;/li&gt;&lt;/ul&gt;</content>
      </entry>
    </feed>
    """.encode("utf-8")

    def _urlopen_403_atom(req, timeout=8.0, context=None):
        if "api.github.com" in req.full_url:
            raise urllib.error.HTTPError(req.full_url, 403, "rate limit", {}, None)
        if req.full_url.endswith("/releases.atom"):
            return _FakeWebResp(atom_xml, final_url=req.full_url)
        return _FakeWebResp(
            b"<html><body>No body container</body></html>",
            final_url="https://github.com/example-user/GalleryGrabber/releases/tag/v0.9.6",
        )

    monkeypatch.setattr("urllib.request.urlopen", _urlopen_403_atom)
    fb_atom = check_for_updates("example-user/GalleryGrabber", current_version="0.1.3")
    assert fb_atom.latest_version == "v0.9.6"
    assert "Release v0.9.6" in fb_atom.release_notes
    assert "Correção via Atom feed" in fb_atom.release_notes

    # 4. fetch_release_notes falls back API 403 -> HTML error -> Atom XML
    def _urlopen_fetch_chain(req, timeout=8.0, context=None):
        if "api.github.com" in req.full_url:
            raise urllib.error.HTTPError(req.full_url, 403, "rate limit", {}, None)
        if req.full_url.endswith("/releases.atom"):
            return _FakeWebResp(atom_xml, final_url=req.full_url)
        raise urllib.error.URLError("temporary html failure")

    monkeypatch.setattr("urllib.request.urlopen", _urlopen_fetch_chain)
    fetched = fetch_release_notes("example-user/GalleryGrabber", "v0.9.6")
    assert "Correção via Atom feed" in fetched

    # 5. Git upstream fallback includes incoming commit subjects
    fake_git = tmp_path / "git_upstream"
    (fake_git / ".git").mkdir(parents=True)

    def _fake_git_run(cmd, **_kwargs):
        if "rev-list" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="2\n", stderr="")
        if "log" in cmd:
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout="- feat: adiciona cache de capa\n- fix: corrige modal de update\n",
                stderr="",
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_git_run)
    git_info = _check_git_upstream_updates(fake_git, "0.1.3", "example-user/GalleryGrabber")
    assert git_info is not None
    assert git_info.available is True
    assert "corrige modal de update" in git_info.release_notes

    # 6. ChangelogDialog updates browser on _on_notes_loaded and falls back when empty
    dlg = ChangelogDialog(
        version="v0.9.6",
        notes="",
        release_url="https://github.com/example-user/GalleryGrabber/releases/tag/v0.9.6",
    )
    assert dlg._resolve_repo_and_token()[0] == "example-user/GalleryGrabber"
    dlg._on_notes_loaded("### O que mudou\n- Item novo")
    assert "Item novo" in dlg.notes_browser.toPlainText()
    dlg._on_notes_loaded("")
    assert _DEFAULT_FALLBACK_NOTES in dlg.notes_browser.toPlainText()
    dlg.close()


def test_dialog_embeds_as_in_window_overlay_without_second_toplevel(qapp, tmp_path):
    from gallery_grabber.ui.changelog_dialog import ChangelogDialog
    from gallery_grabber.ui.dialog_chrome import _DialogOverlayBackdrop
    from gallery_grabber.ui.main_window import MainWindow
    from gallery_grabber.ui.scan_progress_dialog import ScanProgressDialog

    cfg = AppConfig(tmp_path / "overlay_cfg.json")
    cfg.default_folder = tmp_path / "OverlayLib"
    cfg.default_folder.mkdir(parents=True, exist_ok=True)
    cfg.minimize_to_tray = False

    win = MainWindow(config=cfg)
    win.setGeometry(0, 0, 1280, 820)
    win.show()
    qapp.processEvents()

    def _visible_windows():
        return [w for w in qapp.topLevelWidgets() if w.isVisible() and w.isWindow()]

    assert _visible_windows() == [win]

    # 1. ChangelogDialog with visible MainWindow embeds inside _DialogOverlayBackdrop (no 2nd OS window)
    dlg = ChangelogDialog("v0.1.7", notes="- Feature", parent=win)
    observed = {}

    def _inspect_and_click_backdrop():
        observed["is_window"] = dlg.isWindow()
        observed["window"] = dlg.window()
        observed["top_levels"] = _visible_windows()
        backdrop = dlg.parentWidget()
        observed["is_backdrop"] = isinstance(backdrop, _DialogOverlayBackdrop)
        if backdrop is not None:
            # Click outside dialog bounds on the dimmed backdrop -> dismisses dlg
            QtTest.QTest.mouseClick(
                backdrop,
                QtCore.Qt.MouseButton.LeftButton,
                QtCore.Qt.KeyboardModifier.NoModifier,
                QtCore.QPoint(4, 4),
            )

    QtCore.QTimer.singleShot(25, _inspect_and_click_backdrop)
    res = dlg.exec()
    qapp.processEvents()

    assert res == int(QtWidgets.QDialog.DialogCode.Rejected)
    assert observed["is_window"] is False
    assert observed["window"] is win
    assert observed["is_backdrop"] is True
    assert observed["top_levels"] == [win]

    # 2. ScanProgressDialog embeds cleanly and ignores outside clicks (dismiss_outside=False)
    scan_dlg = ScanProgressDialog("Escaneando...", parent=win)
    scan_obs = {}

    def _test_scan_outside_click():
        scan_obs["is_window"] = scan_dlg.isWindow()
        scan_obs["top_levels"] = _visible_windows()
        backdrop = scan_dlg.parentWidget()
        if backdrop is not None:
            QtTest.QTest.mouseClick(
                backdrop,
                QtCore.Qt.MouseButton.LeftButton,
                QtCore.Qt.KeyboardModifier.NoModifier,
                QtCore.QPoint(4, 4),
            )
        qapp.processEvents()
        scan_obs["still_visible_after_outside_click"] = scan_dlg.isVisible()
        scan_dlg.accept()

    QtCore.QTimer.singleShot(25, _test_scan_outside_click)
    scan_res = scan_dlg.exec()
    qapp.processEvents()

    assert scan_res == int(QtWidgets.QDialog.DialogCode.Accepted)
    assert scan_obs["is_window"] is False
    assert scan_obs["top_levels"] == [win]
    assert scan_obs["still_visible_after_outside_click"] is True

    # 3. Nested overlay: child dialog from an embedded parent dialog stays inside MainWindow
    parent_dlg = ChangelogDialog("v0.1.7", notes="- Parent", parent=win)
    nested_obs = {}

    def _open_nested():
        child_dlg = ChangelogDialog("v0.1.7", notes="- Child", parent=parent_dlg)

        def _close_child():
            nested_obs["child_is_window"] = child_dlg.isWindow()
            nested_obs["child_window"] = child_dlg.window()
            nested_obs["top_levels"] = _visible_windows()
            child_dlg.accept()

        QtCore.QTimer.singleShot(25, _close_child)
        child_dlg.exec()
        qapp.processEvents()
        nested_obs["parent_visible_after_child"] = parent_dlg.isVisible()
        parent_dlg.accept()

    QtCore.QTimer.singleShot(25, _open_nested)
    parent_dlg.exec()
    qapp.processEvents()

    assert nested_obs["child_is_window"] is False
    assert nested_obs["child_window"] is win
    assert nested_obs["top_levels"] == [win]
    assert nested_obs["parent_visible_after_child"] is True

    # 4. Standalone dialog (parent=None) falls back to top-level window
    standalone = ChangelogDialog("v0.1.7", notes="- Standalone", parent=None)
    standalone_obs = {}

    def _close_standalone():
        standalone_obs["is_window"] = standalone.isWindow()
        standalone.accept()

    QtCore.QTimer.singleShot(25, _close_standalone)
    standalone.exec()
    assert standalone_obs["is_window"] is True

    win.close()


def test_frozen_ca_env_overwrites_stale_mount_and_clean_restart_env(tmp_path, monkeypatch):
    import sys
    import certifi
    from gallery_grabber.__main__ import _ensure_frozen_path
    from gallery_grabber.core.updater import _build_clean_restart_env, trigger_app_restart

    real_ca = certifi.where()
    assert Path(real_ca).is_file()

    # Create a simulated current mount exe directory and an external custom CA
    cur_mount = tmp_path / "tmp" / ".mount_gallerNEW123" / "usr" / "bin"
    cur_mount.mkdir(parents=True)
    fake_exe = cur_mount / "GalleryGrabber"
    fake_exe.write_text("", encoding="utf-8")

    # Even if an old mount CA file still exists during unmount race, /tmp/.mount_ MUST be overwritten
    old_mount_ca = tmp_path / "tmp" / ".mount_gallerOLD999" / "usr" / "bin" / "_internal" / "certifi" / "cacert.pem"
    old_mount_ca.parent.mkdir(parents=True)
    old_mount_ca.write_text("OLD", encoding="utf-8")

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(fake_exe))
    monkeypatch.setenv("SSL_CERT_FILE", "/tmp/.mount_gallerOLD999/usr/bin/_internal/certifi/cacert.pem")
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(tmp_path / "nonexistent" / "cacert.pem"))
    monkeypatch.setenv(
        "PATH",
        f"/tmp/.mount_gallerOLD999/usr/bin{os.pathsep}/usr/bin",
    )

    _ensure_frozen_path()
    assert os.environ["SSL_CERT_FILE"] == real_ca
    assert os.environ["REQUESTS_CA_BUNDLE"] == real_ca
    assert "/tmp/.mount_gallerOLD999/usr/bin" not in os.environ["PATH"].split(os.pathsep)
    assert str(cur_mount) in os.environ["PATH"].split(os.pathsep)
    assert "/usr/bin" in os.environ["PATH"].split(os.pathsep)

    # A valid external custom CA bundle (not inside /tmp/.mount_ or _MEI) is respected
    custom_ca = tmp_path / "custom-corp-ca.pem"
    custom_ca.write_text("CUSTOM_CA", encoding="utf-8")
    monkeypatch.setenv("SSL_CERT_FILE", str(custom_ca))
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(custom_ca))
    _ensure_frozen_path()
    assert os.environ["SSL_CERT_FILE"] == str(custom_ca)
    assert os.environ["REQUESTS_CA_BUNDLE"] == str(custom_ca)

    # _build_clean_restart_env & trigger_app_restart scrub transient bundle/mount env vars
    monkeypatch.setenv("APPDIR", "/tmp/.mount_gallerOLD999/usr")
    monkeypatch.setenv("APPIMAGE", "/home/user/GalleryGrabber.AppImage")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/.mount_gallerOLD999/usr/lib")
    monkeypatch.setenv("SSL_CERT_FILE", "/tmp/.mount_gallerOLD999/usr/bin/_internal/certifi/cacert.pem")
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", "/tmp/.mount_gallerOLD999/usr/bin/_internal/certifi/cacert.pem")
    monkeypatch.setenv("PATH", f"/tmp/.mount_gallerOLD999/usr/bin{os.pathsep}/usr/bin")

    linux_env = _build_clean_restart_env(for_windows_script=False)
    for k in ("APPDIR", "APPIMAGE", "LD_LIBRARY_PATH", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"):
        assert k not in linux_env
    assert "/tmp/.mount_gallerOLD999/usr/bin" not in linux_env["PATH"].split(os.pathsep)
    assert "/usr/bin" in linux_env["PATH"].split(os.pathsep)

    win_env = _build_clean_restart_env(for_windows_script=True)
    for k in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "PYTHONHOME", "_MEIPASS2"):
        assert k not in win_env

    popen_envs = []

    def _fake_popen(_cmd, **kwargs):
        popen_envs.append(kwargs.get("env"))
        return object()

    monkeypatch.setattr("gallery_grabber.core.updater.subprocess.Popen", _fake_popen)
    assert trigger_app_restart({"kind": "appimage", "cmd": ["/home/user/GalleryGrabber.AppImage"]}) is True
    assert trigger_app_restart({"kind": "windows_script", "script": "C:/temp/apply_update.ps1"}) is True
    assert len(popen_envs) == 2
    assert "SSL_CERT_FILE" not in popen_envs[0]
    assert "APPDIR" not in popen_envs[0]
    assert "SSL_CERT_FILE" not in popen_envs[1]


def test_pixiv_ugoira_mp4_postprocessor_and_zip_rename_guard(qapp, tmp_path, monkeypatch):
    import shutil
    import sys
    from gallery_grabber.core.downloader import (
        GalleryDLDownloader,
        _sanitize_qprocess_ld_library_path,
        build_pixiv_ugoira_args,
    )

    monkeypatch.setattr(shutil, "which", lambda _bin: "/usr/bin/ffmpeg")
    args = build_pixiv_ugoira_args()
    assert args[0:2] == ["-o", "extractor.pixiv.ugoira=true"]
    assert args[2] == "-o"
    assert args[3].startswith("extractor.pixiv.postprocessors=")
    pp = json.loads(args[3].split("=", 1)[1])
    assert pp == [
        {
            "name": "ugoira",
            "extension": "mp4",
            "ffmpeg-location": "/usr/bin/ffmpeg",
            "ffmpeg-args": ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart"],
            "libx264-prevent-odd": True,
            "keep-files": False,
        }
    ]

    # When frozen, prefer bundled static ffmpeg alongside executable
    frozen_dir = tmp_path / "frozen_app"
    frozen_dir.mkdir()
    frozen_exe = frozen_dir / "GalleryGrabber"
    frozen_exe.write_text("", encoding="utf-8")
    bundled_ffmpeg = frozen_dir / ("ffmpeg.exe" if sys.platform == "win32" else "ffmpeg")
    bundled_ffmpeg.write_text("", encoding="utf-8")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(frozen_exe))
    frozen_args = build_pixiv_ugoira_args()
    frozen_pp = json.loads(frozen_args[3].split("=", 1)[1])
    assert frozen_pp[0]["ffmpeg-location"] == str(bundled_ffmpeg)
    monkeypatch.undo()

    # LD_LIBRARY_PATH sanitization removes PySide6/shiboken6 while keeping other libs
    q_env = QtCore.QProcessEnvironment()
    q_env.insert(
        "LD_LIBRARY_PATH",
        os.pathsep.join(["/opt/venv/PySide6/Qt/lib", "/usr/local/lib", "/opt/venv/shiboken6"]),
    )
    _sanitize_qprocess_ld_library_path(q_env)
    assert q_env.value("LD_LIBRARY_PATH", "") == "/usr/local/lib"

    q_env_only_qt = QtCore.QProcessEnvironment()
    q_env_only_qt.insert("LD_LIBRARY_PATH", "/opt/venv/PySide6/Qt/lib")
    _sanitize_qprocess_ld_library_path(q_env_only_qt)
    assert q_env_only_qt.contains("LD_LIBRARY_PATH") is False

    monkeypatch.setattr(shutil, "which", lambda _bin: None)
    assert build_pixiv_ugoira_args() == []

    # Selection batch metadata with a .zip target name must not clobber a converted .mp4
    lib = tmp_path / "UgoiraLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "Pixiv", ["https://www.pixiv.net/en/users/1"])
    converted_mp4 = folder.path / "pixiv_999.mp4"
    converted_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42")

    dl = GalleryDLDownloader()
    dl.current_folder = folder
    dl.current_url = "https://www.pixiv.net/en/artworks/999"
    dl.pending_selected_items = [
        {
            "url": "https://www.pixiv.net/en/artworks/999",
            "filename": "pixiv_999_ugoira.zip",
        }
    ]
    dl._stdout_buffer = f"{converted_mp4}\n"
    dl._on_stdout(flush=True)

    expected_mp4 = folder.path / "pixiv_999_ugoira.mp4"
    assert expected_mp4.is_file()
    assert not (folder.path / "pixiv_999_ugoira.zip").exists()
    row = folder.db.get_item_by_filename("pixiv_999_ugoira.mp4")
    assert row is not None
    assert row["media_type"] == "video"

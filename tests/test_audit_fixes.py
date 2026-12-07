"""
Regression tests for codebase audit bug fixes, security hardening, and performance optimizations.
"""

import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import stat
from pathlib import Path

import pytest
from PySide6 import QtCore, QtGui, QtWidgets

from gallery_grabber.core.database import GIF_EXTS, IMAGE_EXTS, VIDEO_EXTS
from gallery_grabber.core.downloader import GalleryDLDownloader
from gallery_grabber.core.folder import create_gallery_folder
from gallery_grabber.core.operations import copy_media_items, move_media_items
from gallery_grabber.core.queue_manager import DownloadQueueManager, _is_rate_limit_message
from gallery_grabber.core.thumbnails import IMAGE_EXTENSIONS, VIDEO_EXTENSIONS
from gallery_grabber.ui.views import FavoritesViewWidget, FeedViewWidget


@pytest.fixture(scope="session")
def qapp():
    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication([])
    return app


def _save_tiny_png(path: Path, color: str = "blue") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = QtGui.QImage(32, 32, QtGui.QImage.Format.Format_RGB32)
    img.fill(QtGui.QColor(color))
    img.save(str(path), "PNG")


def test_queue_manager_does_not_false_positive_429_on_filename_or_url(qapp, tmp_path):
    lib = tmp_path / "Lib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "PixivTest", ["https://www.pixiv.net/users/105429812"])

    dl = GalleryDLDownloader()
    qm = DownloadQueueManager(dl)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(dl, "start_download", lambda *args, **kwargs: None)
        qm.enqueue(folder, urls=["https://www.pixiv.net/users/105429812"])

        # Post ID / path containing "429" must NOT trigger rate limit cooldown
        dl.log_received.emit("/tmp/105429812_p0.jpg")
        dl.log_received.emit("[CMD] Downloading https://www.pixiv.net/artworks/942912")
        assert _is_rate_limit_message("/tmp/artwork_429.jpg") is False
        assert "pixiv.net" not in qm._domain_cooldowns

        # Genuine HTTP 429 error DOES trigger domain rate-limit cooldown
        dl.log_received.emit("[CMD] [pixiv][error] HttpError: '429 Too Many Requests'")
        assert "pixiv.net" in qm._domain_cooldowns


def test_downloader_stdout_buffers_split_chunks_and_batch_file_0600(qapp, tmp_path):
    lib = tmp_path / "LibDL"
    lib.mkdir()
    folder = create_gallery_folder(lib, "BufFolder", ["https://example.com/gallery"])

    media = folder.path / "split_output_test.png"
    _save_tiny_png(media, "green")

    dl = GalleryDLDownloader()
    downloaded_items = []
    dl.file_downloaded.connect(downloaded_items.append)

    # Verify batch_urls.txt gets strict 0600 permissions
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(QtCore.QProcess, "start", lambda self, exe, args: None)
        dl.start_download(folder, urls=["https://example.com/1"], batch_mode=True)
        assert dl.batch_file is not None and dl.batch_file.is_file()
        assert stat.S_IMODE(dl.batch_file.stat().st_mode) == 0o600

        # Simulate split stdout chunks arriving across two readyRead signals
        class _FakeProc:
            def __init__(self):
                self._chunks = [
                    str(media).encode("utf-8")[:12],
                    str(media).encode("utf-8")[12:] + b"\n",
                ]

            def readAllStandardOutput(self):
                chunk = self._chunks.pop(0) if self._chunks else b""
                return QtCore.QByteArray(chunk)

            def state(self):
                return QtCore.QProcess.ProcessState.NotRunning

        dl.process = _FakeProc()
        dl._on_stdout()
        assert len(downloaded_items) == 0  # Half-line held cleanly in buffer
        dl._on_stdout()
        assert len(downloaded_items) == 1
        assert downloaded_items[0]["filename"] == "split_output_test.png"
        dl.finish_all(True)


def test_operations_preserve_posix_paths_favorites_tags_and_distinct_keys(tmp_path):
    lib = tmp_path / "OpsLib"
    lib.mkdir()
    src = create_gallery_folder(lib, "Src", [])
    dst = create_gallery_folder(lib, "Dst", [])

    p = src.path / "art.png"
    _save_tiny_png(p, "purple")
    src.db.add_or_update_item(
        "orig_key",
        "art.png",
        "art.png",
        ".png",
        "image",
        p.stat().st_size,
        hash_partial="abc1234567890123",
    )
    src.db.set_favorite("orig_key", True)
    src.db.set_tags("orig_key", ["anime", "sketch"])

    item = dict(src.db.get_item_by_key("orig_key"))
    copied = copy_media_items(dst, [item], target_rel_dir="Sub1", source_folder=src)
    assert len(copied) == 1
    assert copied[0]["relative_path"] == "Sub1/copy_art.png"
    dst_row = dst.db.get_item_by_key(copied[0]["archive_key"])
    assert dst_row is not None
    assert bool(dst_row["is_favorite"]) is True
    assert dst_row["tags"] == "anime,sketch"

    moved = move_media_items(dst, [item], target_rel_dir="Sub2", source_folder=src)
    assert len(moved) == 1
    assert moved[0]["relative_path"] == "Sub2/art.png"
    assert "\\" not in moved[0]["relative_path"]
    assert moved[0]["archive_key"].endswith("Sub2/art.png")
    moved_row = dst.db.get_item_by_key(moved[0]["archive_key"])
    assert moved_row is not None
    assert bool(moved_row["is_favorite"]) is True
    assert moved_row["tags"] == "anime,sketch"


def test_thumbnails_extension_parity_with_database():
    assert IMAGE_EXTENSIONS == (IMAGE_EXTS | GIF_EXTS)
    assert VIDEO_EXTENSIONS == VIDEO_EXTS
    assert ".heic" in IMAGE_EXTENSIONS
    assert ".wmv" in VIDEO_EXTENSIONS


def test_sync_disk_files_batched_transaction_indexes_and_tracks_moves(tmp_path):
    lib = tmp_path / "SyncLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "BatchSync", [])

    p1 = folder.path / "one.png"
    p2 = folder.path / "two.png"
    _save_tiny_png(p1, "red")
    _save_tiny_png(p2, "yellow")

    res1 = folder.db.sync_disk_files(folder.path)
    assert res1 == {"indexed": 2, "updated": 0}
    assert len(folder.db.get_items(status="PRESENT")) == 2

    # Move two.png into a subfolder and remove one.png
    sub = folder.path / "Sub"
    sub.mkdir()
    moved_p2 = sub / "two.png"
    p2.rename(moved_p2)
    p1.unlink()

    res2 = folder.db.sync_disk_files(folder.path)
    assert res2 == {"indexed": 0, "updated": 1}
    present = folder.db.get_items(status="PRESENT")
    missing = folder.db.get_items(status="MISSING")
    assert len(present) == 1 and present[0]["relative_path"] == "Sub/two.png"
    assert len(missing) == 1 and missing[0]["filename"] == "one.png"


def test_views_slideshow_buttons_and_batch_rendering(qapp, tmp_path):
    lib = tmp_path / "ViewsLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "FavBatch", [])

    for idx in range(75):
        fname = f"item_{idx:03d}.png"
        p = folder.path / fname
        p.write_bytes(b"png_stub")
        folder.db.add_or_update_item(f"k_{idx}", fname, fname, ".png", "image", 8)
        folder.db.set_favorite(f"k_{idx}", True)

    fav_view = FavoritesViewWidget()
    feed_view = FeedViewWidget()
    assert fav_view.btn_slideshow.isEnabled() is False

    emitted = []
    fav_view.slideshow_requested.connect(lambda items, order: emitted.append((items, order)))

    fav_view.refresh([folder])
    assert fav_view.btn_slideshow.isEnabled() is True
    assert fav_view.btn_slideshow_shuffle.isEnabled() is True
    # Batch rendering limits initial card widget creation to FEED_BATCH_SIZE (60)
    assert len(fav_view._cards) == 60
    assert len(fav_view._entries) == 75
    assert fav_view._render_next_batch() == 15
    assert len(fav_view._cards) == 75

    fav_view.btn_slideshow_shuffle.click()
    assert len(emitted) == 1
    items, order = emitted[0]
    assert order == "random"
    assert len(items) == 75
    assert items[0].get("_folder_root") == folder.path.resolve()

    feed_view.refresh([folder])
    assert feed_view.btn_slideshow.isEnabled() is True
    fav_view.close()
    feed_view.close()


def test_config_0600_atomic_writes_and_notifications_label(qapp, tmp_path):
    from gallery_grabber.core.config import AppConfig
    from gallery_grabber.ui.settings_dialog import SettingsDialog

    cfg_path = tmp_path / "sec" / "settings.json"
    cfg = AppConfig(cfg_path)
    cfg.set("theme", "dark")
    cfg.set_pixiv_refresh_token("secret_rt_value")

    assert stat.S_IMODE(cfg_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(cfg.managed_pixiv_auth_path.stat().st_mode) == 0o600

    lib = tmp_path / "Lib"
    lib.mkdir()
    cfg.default_folder = lib
    dlg = SettingsDialog(cfg, initial_tab=0)
    assert dlg.chk_notifications.text() == "Ativar notificações desktop"
    assert "segundo plano" in dlg.chk_notifications.toolTip().lower()
    dlg.close()


def test_duplicates_dhash_sqlite_cache_buckets_and_search_debounce(qapp, tmp_path, monkeypatch):
    from PySide6 import QtGui
    from gallery_grabber.core import duplicates as dup_mod
    from gallery_grabber.ui.views import GlobalSearchViewWidget

    lib = tmp_path / "DupLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "DupCache", [])

    # Create two visually similar images (same gradient band, slightly different bottom row -> dhash distance <= 5)
    for fname, tweak in (("img_a.png", 10), ("img_b.png", 11)):
        img = QtGui.QImage(32, 32, QtGui.QImage.Format.Format_RGB32)
        for y in range(32):
            for x in range(32):
                img.setPixelColor(x, y, QtGui.QColor(x * 7, y * 7, tweak if y == 31 and x == 31 else 100))
        img.save(str(folder.path / fname), "PNG")

    folder.db.sync_disk_files(folder.path)

    groups1 = dup_mod.find_duplicates([folder], max_hamming=5, include_visual=True)
    assert len(groups1) == 1
    assert groups1[0]["reason"] == "visual"

    rows = folder.db.get_items(status="PRESENT")
    assert all(len(str(r["dhash"])) == 16 and r["img_width"] == 32 for r in rows)

    # Second pass must reuse SQLite cached dhash without calling compute_image_dhash
    monkeypatch.setattr(
        dup_mod,
        "compute_image_dhash",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("dHash should be loaded from cache!")),
    )
    groups2 = dup_mod.find_duplicates([folder], max_hamming=5, include_visual=True)
    assert len(groups2) == 1 and len(groups2[0]["items"]) == 2

    # GlobalSearchViewWidget has 180ms debounce timer while programmatic setText updates immediately
    gs = GlobalSearchViewWidget()
    assert gs._search_debounce_timer.interval() == 180
    gs.search([folder], "")
    assert len(gs._entries) == 2
    gs.search_edit.setText("img_a")
    assert len(gs._entries) == 1
    gs.close()


def test_thumbnail_throttling_and_viewport_lazy_loading(qapp, tmp_path, monkeypatch):
    import subprocess
    from gallery_grabber.core import thumbnails as thumb_mod
    from gallery_grabber.ui.folder_view import FolderExplorerWidget

    pool = thumb_mod.create_thumbnail_thread_pool()
    assert pool.maxThreadCount() == thumb_mod.MAX_THUMB_THREADS <= 4

    captured_cmds = []

    def _fake_ffmpeg_run(cmd, **_kw):
        captured_cmds.append(list(cmd))
        Path(cmd[-1]).write_bytes(b"fake_jpg")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(thumb_mod.shutil, "which", lambda _name: "/usr/bin/ffmpeg")
    monkeypatch.setattr(thumb_mod.subprocess, "run", _fake_ffmpeg_run)

    vid = tmp_path / "clip.mp4"
    vid.write_bytes(b"mp4data")
    out_thumb = tmp_path / "clip_thumb.jpg"
    assert thumb_mod.generate_video_thumbnail(vid, out_thumb) is True
    assert out_thumb.is_file()
    assert "-threads" in captured_cmds[0]
    t_idx = captured_cmds[0].index("-threads")
    assert captured_cmds[0][t_idx + 1] == "1"

    lib = tmp_path / "ThumbViewportLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "ManyFiles", [])
    for idx in range(130):
        fname = f"pic_{idx:03d}.png"
        folder.db.add_or_update_item(f"vk_{idx:03d}", fname, fname, ".png", "image", 512)

    explorer = FolderExplorerWidget(pool)
    explorer.resize(820, 260)
    explorer.show()
    qapp.processEvents()

    # Track calls without running real disk generation threads
    monkeypatch.setattr(pool, "start", lambda _w: None)
    explorer.show_folder_contents(folder)

    initial_queued = len(explorer.pending_thumbnails)
    assert 0 < initial_queued < 60

    explorer.scroll.verticalScrollBar().setValue(1200)
    explorer._request_visible_thumbnails()
    assert len(explorer.pending_thumbnails) > initial_queued
    explorer.close()

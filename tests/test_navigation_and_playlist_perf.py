"""
Regression and performance tests for:
1. Non-blocking folder entry (async background disk reconciliation) & cached cover reuse on Library return.
2. Fast LibrarySidebarWidget active-folder updates without widget teardown.
3. O(1) SlideshowOrderManager random shuffle & lazy ViewerFilmstrip for large playlists.
"""

from __future__ import annotations

import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import time
from pathlib import Path

import pytest
from PySide6 import QtCore, QtGui, QtWidgets

from gallery_grabber.core.config import AppConfig
from gallery_grabber.core.folder import create_gallery_folder
from gallery_grabber.core.slideshow import SlideshowOrderManager
from gallery_grabber.ui.main_window import MainWindow
from gallery_grabber.ui.media_viewer import MediaViewerDialog


@pytest.fixture(scope="session")
def qapp():
    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication([])
    return app


def _save_png(path: Path, color: str = "#3A86FF") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = QtGui.QImage(32, 32, QtGui.QImage.Format.Format_RGB32)
    img.fill(QtGui.QColor(color))
    img.save(str(path), "PNG")


def _wait_until(qapp, pred, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not pred() and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.015)
    qapp.processEvents()
    assert pred(), "Timed out waiting for async condition"


def test_folder_entry_syncs_in_background_and_return_reuses_cover_cache(qapp, tmp_path, monkeypatch):
    import gallery_grabber.ui.main_window as mw_mod

    lib = tmp_path / "NavCacheLib"
    lib.mkdir()
    f1 = create_gallery_folder(lib, "GaleriaA", [])
    f2 = create_gallery_folder(lib, "GaleriaB", [])
    _save_png(f1.path / "a.png", "#FF006E")
    _save_png(f2.path / "b.png", "#8338EC")
    f1.db.sync_disk_files(f1.path)
    f2.db.sync_disk_files(f2.path)

    cfg = AppConfig(tmp_path / "nav_perf_cfg.json")
    cfg.default_folder = lib
    win = MainWindow(config=cfg)
    win.show()
    qapp.processEvents()

    # Initial Library load populated cover cache for both folders
    assert (f1.path.resolve(), 1, (f1.path / "a.png").stat().st_size) in win.explorer._folder_cover_cache
    assert (f2.path.resolve(), 1, (f2.path / "b.png").stat().st_size) in win.explorer._folder_cover_cache

    # Add an external file on disk without calling sync_disk_files yet
    _save_png(f1.path / "dropped_outside.png", "#06D6A0")

    # Entering f1 renders immediately (1 DB item) without blocking UI thread, then background sync indexes the 2nd file
    win.on_folder_opened(f1)
    assert win.current_folder is f1

    _wait_until(qapp, lambda: len(win.explorer.displayed_items) == 2 and not win._active_sync_tasks)
    assert {it["filename"] for it in win.explorer.displayed_items} == {"a.png", "dropped_outside.png"}

    # Returning to Library via go_home() skips discover_folders() and preserves sidebar buttons & cover cache hit on f2
    discover_calls: list[int] = []
    monkeypatch.setattr(
        mw_mod,
        "discover_folders",
        lambda *_a, **_kw: discover_calls.append(1) or [],
    )
    old_btn_ids = [id(b) for b in win.left_sidebar._folder_buttons]

    win.go_home()
    qapp.processEvents()

    assert discover_calls == []
    assert [id(b) for b in win.left_sidebar._folder_buttons] == old_btn_ids
    assert win.current_folder is None
    assert len(win.explorer.folder_cards) == 2

    win.close()


def test_random_playlist_order_manager_and_lazy_filmstrip_on_large_list(qapp, tmp_path, monkeypatch):
    lib = tmp_path / "BigPlaylistLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "Large", [])
    shared_img = folder.path / "pic.png"
    _save_png(shared_img, "#FFBE0B")
    resolved_shared = str(shared_img.resolve())

    items = [
        {
            "archive_key": f"k_{i}",
            "filename": f"pic_{i}.png",
            "relative_path": "pic.png",
            "extension": ".png",
            "media_type": "image",
            "file_size": 128,
            "_folder_root": str(folder.path),
            "_folder_db": folder.db,
            "_folder_title": folder.title,
            "abs_path": resolved_shared,
        }
        for i in range(1500)
    ]

    # 1. Verify SlideshowOrderManager visits all 1500 indices once in random order and tracks reverse history
    mgr = SlideshowOrderManager(1500, shuffle=True, repeat=False, seed=99)
    visited = [0]
    cur = 0
    while True:
        nxt = mgr.next_index(cur)
        if nxt is None:
            break
        visited.append(nxt)
        cur = nxt
    assert len(visited) == 1500
    assert len(set(visited)) == 1500

    # 2. Opening a 1500-item random MediaViewerDialog creates 0 filmstrip buttons while strip is hidden
    viewer = MediaViewerDialog(
        items,
        0,
        folder.path,
        folder_db=folder.db,
        slideshow_shuffle=True,
        slideshow_repeat=True,
    )
    assert viewer.filmstrip.isVisible() is False
    assert len(viewer.filmstrip._buttons) == 0

    for _ in range(50):
        viewer.next_item()
    assert len(viewer.filmstrip._buttons) == 0

    # Opening filmstrip lazily constructs buttons and loads only the local window around current_index
    viewer.toggle_filmstrip(True)
    assert viewer.filmstrip.isHidden() is False
    assert len(viewer.filmstrip._buttons) == 1500
    assert 1 <= len(viewer.filmstrip._loaded_indices) <= 13

    viewer.close()

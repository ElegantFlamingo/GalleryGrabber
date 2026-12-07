"""
Tests for non-blocking folder linking & external file drag-and-drop import with progress banner.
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
from gallery_grabber.core.import_worker import (
    ExternalFilesImportWorker,
    FolderLinkImportWorker,
)
from gallery_grabber.ui.main_window import MainWindow


@pytest.fixture(scope="session")
def qapp():
    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication([])
    return app


def _write_dummy_png(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = QtGui.QImage(24, 24, QtGui.QImage.Format.Format_RGB32)
    img.fill(QtGui.QColor("#3A86FF"))
    img.save(str(path), "PNG")


def _wait_until(qapp, pred, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not pred() and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
    qapp.processEvents()
    assert pred(), "Timed out waiting for background worker"


def test_sync_disk_files_progress_and_cancel(tmp_path):
    lib = tmp_path / "SyncLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "HugeDir", [])
    for idx in range(25):
        _write_dummy_png(folder.path / f"img_{idx:03d}.png")

    events: list[tuple[int, int, str]] = []
    res = folder.db.sync_disk_files(
        folder.path,
        progress_callback=lambda d, t, m: events.append((d, t, m)),
    )
    assert res.get("cancelled", False) is False
    assert res["indexed"] == 25
    assert any(d == 25 and t == 25 for d, t, _m in events)

    # Cancelling immediately leaves items unindexed and does not mark existing items missing
    _write_dummy_png(folder.path / "extra_new.png")
    res_cancel = folder.db.sync_disk_files(
        folder.path,
        cancel_check=lambda: True,
    )
    assert res_cancel["cancelled"] is True
    assert folder.db.get_item_by_filename("extra_new.png") is None
    assert len(folder.db.get_items(status="PRESENT")) == 25


def test_folder_link_and_external_files_workers(qapp, tmp_path):
    lib = tmp_path / "WorkersLib"
    lib.mkdir()
    target_gallery = create_gallery_folder(lib, "Inbox", [])

    # 1. FolderLinkImportWorker links an external folder off the UI thread
    ext_dir = tmp_path / "ExternalDrop"
    for i in range(6):
        _write_dummy_png(ext_dir / f"ext_{i}.png")

    link_progress: list[tuple[int, int, str]] = []
    link_done: list[tuple] = []
    link_worker = FolderLinkImportWorker([ext_dir])
    link_worker.progress_updated.connect(lambda d, t, m: link_progress.append((d, t, m)))
    link_worker.finished_all.connect(lambda l, e, c: link_done.append((l, e, c)))
    link_worker.start()

    _wait_until(qapp, lambda: len(link_done) == 1)
    linked_folders, errors, cancelled = link_done[0]
    assert cancelled is False
    assert errors == []
    assert len(linked_folders) == 1
    assert linked_folders[0].db.get_stats()["total_files"] == 6
    assert len(link_progress) >= 2
    link_worker.wait(1000)

    # 2. ExternalFilesImportWorker expands nested folders, skips non-media/symlinks, avoids filename collisions
    drop_src = tmp_path / "DroppedFiles"
    drop_src.mkdir()
    _write_dummy_png(drop_src / "photo.png")
    _write_dummy_png(drop_src / "nested" / "sub_pic.png")
    (drop_src / "ignore.txt").write_text("not media")
    # Pre-create collision file in target gallery
    _write_dummy_png(target_gallery.path / "photo.png")
    target_gallery.db.sync_disk_files(target_gallery.path)

    file_progress: list[tuple[int, int, str]] = []
    file_done: list[tuple] = []
    file_worker = ExternalFilesImportWorker(
        target_gallery,
        "",
        [drop_src / "photo.png", drop_src / "nested", drop_src / "ignore.txt"],
    )
    file_worker.progress_updated.connect(lambda d, t, m: file_progress.append((d, t, m)))
    file_worker.finished_all.connect(lambda cnt, errs, canc: file_done.append((cnt, errs, canc)))
    file_worker.start()

    _wait_until(qapp, lambda: len(file_done) == 1)
    imported_cnt, f_errs, f_cancelled = file_done[0]
    assert f_cancelled is False
    assert f_errs == []
    assert imported_cnt == 2
    assert (target_gallery.path / "photo.png").is_file()
    assert (target_gallery.path / "photo_1.png").is_file()
    assert (target_gallery.path / "sub_pic.png").is_file()
    assert target_gallery.db.get_stats()["total_files"] == 3
    assert any(d == 2 and t == 2 for d, t, _m in file_progress)
    file_worker.wait(1000)


def test_main_window_async_drop_banner_and_explorer_file_drop(qapp, tmp_path):
    lib = tmp_path / "MWAsyncLib"
    lib.mkdir()
    main_gallery = create_gallery_folder(lib, "Destino", [])

    ext_dir = tmp_path / "DraggedDir"
    for i in range(4):
        _write_dummy_png(ext_dir / f"d_{i}.png")

    cfg = AppConfig(tmp_path / "async_cfg.json")
    cfg.default_folder = lib
    win = MainWindow(config=cfg)
    win.show()
    qapp.processEvents()

    assert win.import_banner.isVisible() is False

    # 1. Dropping a folder on Library Home runs FolderLinkImportWorker and shows banner while running
    win.link_dropped_folders_async([ext_dir])
    assert win.import_banner.isVisible() is True
    assert win.btn_cancel_import.isEnabled() is True

    _wait_until(qapp, lambda: win._import_worker is None)
    assert win.import_banner.isVisible() is False
    assert ext_dir.resolve() in cfg.linked_folders
    assert any(f.path == ext_dir.resolve() for f in win.folders)

    # 2. Opening Destino and dropping external files triggers FolderExplorerWidget.external_files_dropped -> async import
    src_drop_dir = tmp_path / "BatchFiles"
    dropped_urls = []
    for i in range(5):
        fp = src_drop_dir / f"batch_{i}.png"
        _write_dummy_png(fp)
        dropped_urls.append(QtCore.QUrl.fromLocalFile(str(fp)))

    win.on_folder_opened(main_gallery)
    qapp.processEvents()

    mime = QtCore.QMimeData()
    mime.setUrls(dropped_urls)
    ev = QtGui.QDropEvent(
        QtCore.QPointF(40, 40),
        QtCore.Qt.DropAction.CopyAction,
        mime,
        QtCore.Qt.MouseButton.LeftButton,
        QtCore.Qt.KeyboardModifier.NoModifier,
    )
    win.explorer.dropEvent(ev)
    assert ev.isAccepted() is True
    assert win.import_banner.isVisible() is True

    _wait_until(qapp, lambda: win._import_worker is None)
    assert win.import_banner.isVisible() is False
    assert main_gallery.db.get_stats()["total_files"] == 5
    assert len(win.explorer.displayed_items) == 5

    win.close()

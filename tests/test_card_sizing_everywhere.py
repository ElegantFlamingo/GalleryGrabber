"""
Regression tests for adjustable card sizing across all grid areas:
- Biblioteca folder grid (P/M/G bar, context menu, Ctrl+Scroll)
- Secondary workspace views: Novidades (FeedViewWidget), Favoritos (FavoritesViewWidget), Tags (GlobalSearchViewWidget)
- AppConfig persistence & cross-view synchronization via MainWindow
"""

from __future__ import annotations

import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from pathlib import Path

import pytest
from PySide6 import QtCore, QtGui, QtWidgets

from gallery_grabber.core.config import AppConfig
from gallery_grabber.core.folder import create_gallery_folder
from gallery_grabber.ui.main_window import MainWindow


@pytest.fixture(scope="session")
def qapp():
    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication([])
    return app


def _save_png(path: Path, color: str = "#3A86FF") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = QtGui.QImage(24, 24, QtGui.QImage.Format.Format_RGB32)
    img.fill(QtGui.QColor(color))
    img.save(str(path), "PNG")


def _send_ctrl_wheel(target: QtWidgets.QWidget, delta_y: int) -> None:
    pos = QtCore.QPointF(target.rect().center())
    gpos = QtCore.QPointF(target.mapToGlobal(target.rect().center()))
    ev = QtGui.QWheelEvent(
        pos,
        gpos,
        QtCore.QPoint(0, 0),
        QtCore.QPoint(0, delta_y),
        QtCore.Qt.MouseButton.NoButton,
        QtCore.Qt.KeyboardModifier.ControlModifier,
        QtCore.Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QtWidgets.QApplication.sendEvent(target, ev)


def test_library_folder_cards_resize_via_presets_and_ctrl_scroll(qapp, tmp_path):
    lib = tmp_path / "FolderSizeLib"
    lib.mkdir()
    f1 = create_gallery_folder(lib, "Alpha", [])
    f2 = create_gallery_folder(lib, "Beta", [])
    _save_png(f1.path / "a.png", "#FF006E")
    _save_png(f2.path / "b.png", "#8338EC")
    f1.db.sync_disk_files(f1.path)
    f2.db.sync_disk_files(f2.path)

    cfg = AppConfig(tmp_path / "cfg.json")
    cfg.set("default_folder", str(lib))
    cfg.add_linked_folder(f1.path)
    cfg.add_linked_folder(f2.path)

    win = MainWindow(config=cfg)
    win.resize(1100, 760)
    win.show()
    qapp.processEvents()

    assert win.explorer.library_size_bar.isVisible() is True
    assert len(win.explorer.folder_cards) == 2

    # 1. Small preset shrinks FolderCard & SkeletonFolderCard cleanly
    win.explorer.set_folder_size_preset("small")
    qapp.processEvents()
    small_w = win.explorer.folder_cards[0].width()
    assert win.explorer.add_folder_card.width() == small_w
    assert cfg.folder_card_width == 175

    # 2. Large preset enlarges FolderCard & SkeletonFolderCard cleanly
    win.explorer.set_folder_size_preset("large")
    qapp.processEvents()
    large_w = win.explorer.folder_cards[0].width()
    assert large_w > small_w
    assert win.explorer.add_folder_card.width() == large_w
    assert cfg.folder_card_width == 320

    # 3. Ctrl+Scroll zooms folder cards out in Biblioteca
    before_wheel = win.explorer.target_folder_card_width
    _send_ctrl_wheel(win.explorer.scroll.viewport(), -120)
    qapp.processEvents()
    assert win.explorer.target_folder_card_width == before_wheel - 20
    assert cfg.folder_card_width == before_wheel - 20

    # Entering a folder hides library_size_bar and shows controls_bar
    win.on_folder_opened(f1)
    qapp.processEvents()
    assert win.explorer.library_size_bar.isVisible() is False
    assert win.explorer.controls_bar.isVisible() is True

    win._folder_sync_cancel.set()
    win.thread_pool.waitForDone(500)
    win.close()


def test_secondary_views_card_sizing_ctrl_scroll_and_persistence(qapp, tmp_path):
    lib = tmp_path / "SecondarySizeLib"
    lib.mkdir()
    f1 = create_gallery_folder(lib, "Galeria", [])
    _save_png(f1.path / "fav.png", "#06D6A0")
    f1.db.sync_disk_files(f1.path)
    row = f1.db.get_items(status="PRESENT")[0]
    f1.db.toggle_favorite(row["archive_key"])
    f1.db.set_tags(row["archive_key"], "portrait")

    cfg_path = tmp_path / "persist_cfg.json"
    cfg = AppConfig(cfg_path)
    cfg.set("default_folder", str(lib))
    cfg.add_linked_folder(f1.path)

    win = MainWindow(config=cfg)
    win.resize(1180, 780)
    win.show()
    qapp.processEvents()

    # Load all three secondary views
    for sec in ("feed", "favorites", "tags"):
        win.switch_workspace_view(sec)
        qapp.processEvents()

    assert len(win.feed_view._cards) == 1
    assert len(win.favorites_view._cards) == 1
    assert len(win.global_search_view._cards) == 1

    # Resize in Tags/Search via Large preset -> syncs across all views and persists in config
    win.global_search_view.set_size_preset("large")
    qapp.processEvents()
    assert cfg.media_card_width == 256
    assert win.feed_view.target_card_width == 256
    assert win.favorites_view.target_card_width == 256
    assert win.explorer.target_card_width == 256
    assert win.global_search_view._cards[0].width() >= 230

    # Resize in Novidades via Ctrl+Wheel -> decreases size cleanly
    _send_ctrl_wheel(win.feed_view.scroll.viewport(), -120)
    qapp.processEvents()
    assert cfg.media_card_width == 256 - 18

    # Set explicit folder + media preset and verify persistence after reloading AppConfig & MainWindow
    win.explorer.set_folder_size_preset("small")
    win.favorites_view.set_size_preset("small")
    qapp.processEvents()
    win._folder_sync_cancel.set()
    win.thread_pool.waitForDone(500)
    win.close()

    reloaded_cfg = AppConfig(cfg_path)
    assert reloaded_cfg.folder_card_width == 175
    assert reloaded_cfg.media_card_width == 144

    win2 = MainWindow(config=reloaded_cfg)
    assert win2.explorer.target_folder_card_width == 175
    assert win2.explorer.target_card_width == 144
    assert win2.feed_view.target_card_width == 144
    assert win2.favorites_view.target_card_width == 144
    assert win2.global_search_view.target_card_width == 144
    win2._folder_sync_cancel.set()
    win2.thread_pool.waitForDone(500)
    win2.close()

"""
Tests for:
1. Async ThumbnailWorker generation in Tags/Novidades/Favoritos (_MultiColMediaView) for videos & images.
2. Instant return to Biblioteca (skipping redundant folder grid rebuild when unchanged).
3. Full-width responsive FolderCard / SkeletonFolderCard sizing across Library viewport.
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
from gallery_grabber.core.thumbnails import THUMB_SIZE, get_thumb_filename
from gallery_grabber.ui.main_window import MainWindow
from gallery_grabber.ui.views import GlobalSearchViewWidget


@pytest.fixture(scope="session")
def qapp():
    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication([])
    return app


def _make_png(path: Path, color: str = "#FF006E") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = QtGui.QImage(64, 64, QtGui.QImage.Format.Format_RGB32)
    img.fill(QtGui.QColor(color))
    img.save(str(path), "PNG")


def _wait_until(qapp, pred, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not pred() and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.015)
    qapp.processEvents()
    assert pred(), "Timed out waiting for async condition"


def test_tags_view_generates_video_and_image_thumbnails_async(qapp, tmp_path, monkeypatch):
    import gallery_grabber.core.thumbnails as thumb_mod

    lib = tmp_path / "TagsThumbLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "VideosAndPics", [])

    pic_path = folder.path / "photo.png"
    vid_path = folder.path / "clip.mp4"
    _make_png(pic_path, "#3A86FF")
    vid_path.write_bytes(b"fake_mp4_content")

    folder.db.sync_disk_files(folder.path)
    pic_row = folder.db.get_item_by_filename("photo.png")
    vid_row = folder.db.get_item_by_filename("clip.mp4")
    folder.db.set_tags(pic_row["archive_key"], "anime")
    folder.db.set_tags(vid_row["archive_key"], "anime")

    def _fake_video_thumb(_src: Path, out: Path) -> bool:
        out.parent.mkdir(parents=True, exist_ok=True)
        img = QtGui.QImage(THUMB_SIZE, QtGui.QImage.Format.Format_RGB32)
        img.fill(QtGui.QColor("#06D6A0"))
        return img.save(str(out), "JPG", 85)

    monkeypatch.setattr(thumb_mod, "generate_video_thumbnail", _fake_video_thumb)

    view = GlobalSearchViewWidget()
    view.resize(900, 600)
    view.show()
    view.refresh([folder])
    assert len(view._cards) == 2

    # Both cards start without synchronous source decode, then receive async thumbnails
    _wait_until(qapp, lambda: all(not c.needs_thumbnail() for c in view._cards))
    for c in view._cards:
        pix = c.thumb_lbl.pixmap()
        assert pix is not None and not pix.isNull()
        assert c.thumb_lbl.text() == ""

    vid_thumb_file = folder.thumbs_dir / get_thumb_filename(vid_row["archive_key"], "clip.mp4")
    assert vid_thumb_file.is_file()
    view.close()


def test_switching_from_tags_to_library_skips_rebuild_and_cards_fill_width(qapp, tmp_path, monkeypatch):
    lib = tmp_path / "NavPerfLib"
    lib.mkdir()
    for idx in range(5):
        f = create_gallery_folder(lib, f"Gal_{idx}", [])
        _make_png(f.path / "p.png")
        f.db.sync_disk_files(f.path)

    cfg = AppConfig(tmp_path / "nav_cfg.json")
    cfg.default_folder = lib
    win = MainWindow(config=cfg)
    win.resize(1360, 820)
    win.show()
    qapp.processEvents()

    # Wait for layout + showEvent realign_grid
    _wait_until(qapp, lambda: win.explorer.scroll.viewport().width() > 900)
    win.explorer.realign_grid()
    qapp.processEvents()

    # Folder cards should span nearly the full viewport width across their row
    vp_w = win.explorer.scroll.viewport().width()
    cols, fitted_w = win.explorer._compute_folder_grid_metrics()
    spacing = win.explorer._grid_horizontal_spacing()
    used_w = cols * fitted_w + (cols - 1) * spacing
    assert vp_w - used_w <= cols + 36
    assert win.explorer.add_folder_card.width() == win.explorer.folder_cards[0].width() == fitted_w

    # Switch to Tags and back to Library -> show_folders MUST NOT be called when folder list is unchanged
    rebuild_calls: list[int] = []
    orig_show_folders = win.explorer.show_folders

    def _spy_show_folders(folders):
        rebuild_calls.append(len(folders))
        return orig_show_folders(folders)

    monkeypatch.setattr(win.explorer, "show_folders", _spy_show_folders)

    win.switch_workspace_view("tags")
    qapp.processEvents()
    win.switch_workspace_view("library")
    qapp.processEvents()

    assert rebuild_calls == []
    assert win.workspace_stack.currentIndex() == 0

    win.close()


def test_context_menus_in_tags_feed_favorites_and_sidebar_folders(qapp, tmp_path, monkeypatch):
    import gallery_grabber.ui.sidebar as sidebar_mod
    import gallery_grabber.ui.views as views_mod
    from gallery_grabber.ui.theme import create_styled_menu as _orig_menu

    lib = tmp_path / "CtxMenusLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "PastaCtx", [])
    pic1 = folder.path / "img1.png"
    pic2 = folder.path / "img2.png"
    _make_png(pic1, "#8338EC")
    _make_png(pic2, "#FB5607")
    folder.db.sync_disk_files(folder.path)
    row1 = folder.db.get_item_by_filename("img1.png")
    folder.db.set_favorite(row1["archive_key"], True)

    cfg = AppConfig(tmp_path / "ctx_menus.json")
    cfg.default_folder = lib
    win = MainWindow(config=cfg)
    win.show()
    qapp.processEvents()

    chosen_action_text: dict[str, str] = {"views": "", "sidebar": ""}
    seen_view_actions: list[list[str]] = []
    seen_sidebar_actions: list[list[str]] = []

    def _mock_views_menu(parent=None):
        menu = _orig_menu(parent)

        def _exec(_pos=None):
            acts = menu.actions()
            seen_view_actions.append([a.text() for a in acts if not a.isSeparator()])
            target = chosen_action_text["views"]
            return next((a for a in acts if a.text() == target), None)

        menu.exec = _exec
        return menu

    def _mock_sidebar_menu(parent=None):
        menu = _orig_menu(parent)

        def _exec(_pos=None):
            acts = menu.actions()
            seen_sidebar_actions.append([a.text() for a in acts if not a.isSeparator()])
            target = chosen_action_text["sidebar"]
            return next((a for a in acts if a.text() == target), None)

        menu.exec = _exec
        return menu

    monkeypatch.setattr(views_mod, "create_styled_menu", _mock_views_menu)
    monkeypatch.setattr(sidebar_mod, "create_styled_menu", _mock_sidebar_menu)

    ctx_ev = QtGui.QContextMenuEvent(
        QtGui.QContextMenuEvent.Reason.Mouse,
        QtCore.QPoint(10, 10),
        QtCore.QPoint(10, 10),
    )

    # 1. Tags view: Favorite -> Edit Tags -> Open Folder -> Delete
    win.switch_workspace_view("tags")
    assert len(win.global_search_view._cards) == 2

    chosen_action_text["views"] = "Favoritar"
    card2 = next(c for c in win.global_search_view._cards if c._item["filename"] == "img2.png")
    card2.contextMenuEvent(ctx_ev)
    assert "Editar Tags..." in seen_view_actions[-1]
    assert "Abrir Pasta na Biblioteca" in seen_view_actions[-1]
    assert bool(folder.db.get_item_by_filename("img2.png")["is_favorite"]) is True

    chosen_action_text["views"] = "Editar Tags..."
    monkeypatch.setattr(
        QtWidgets.QInputDialog,
        "getText",
        staticmethod(lambda *_a, **_kw: ("anime, landscape", True)),
    )
    card2 = next(c for c in win.global_search_view._cards if c._item["filename"] == "img2.png")
    card2.contextMenuEvent(ctx_ev)
    assert folder.db.get_item_by_filename("img2.png")["tags"] == "anime,landscape"

    # 2. Novidades (Feed) & Favoritos also open context menu cleanly
    win.switch_workspace_view("feed")
    chosen_action_text["views"] = "Abrir Pasta na Biblioteca"
    win.feed_view._cards[0].contextMenuEvent(ctx_ev)
    assert win.workspace_stack.currentIndex() == 0
    assert win.current_folder is not None and win.current_folder.path == folder.path

    win.switch_workspace_view("favorites")
    assert len(win.favorites_view._cards) == 2
    chosen_action_text["views"] = "Excluir"
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        staticmethod(lambda *_a: QtWidgets.QMessageBox.StandardButton.Yes),
    )
    fav_card = next(c for c in win.favorites_view._cards if c._item["filename"] == "img2.png")
    fav_card.contextMenuEvent(ctx_ev)
    assert not pic2.exists()
    assert folder.db.get_stats()["total_files"] == 1

    # 3. Left sidebar folder button context menu opens & fires wired actions
    dup_targets: list[object] = []
    monkeypatch.setattr(win, "open_duplicates_dialog", lambda target=None: dup_targets.append(target))
    win.left_sidebar.folder_duplicates_requested.disconnect()
    win.left_sidebar.folder_duplicates_requested.connect(win.open_duplicates_dialog)

    chosen_action_text["sidebar"] = "Detectar Duplicatas nesta Pasta"
    sb_btn = win.left_sidebar._folder_buttons[0]
    sb_btn.customContextMenuRequested.emit(QtCore.QPoint(5, 5))
    assert "Remover da Biblioteca" in seen_sidebar_actions[-1]
    assert "Excluir Pasta do Disco" in seen_sidebar_actions[-1]
    assert len(dup_targets) == 1 and dup_targets[0].path == folder.path

    # 4. Size preset buttons (P / M / G) across all views use dedicated unclipped sizePresetBtn style
    for w_group in (
        win.explorer._folder_size_preset_buttons,
        win.explorer._size_preset_buttons,
        win.feed_view._size_preset_buttons,
        win.favorites_view._size_preset_buttons,
        win.global_search_view._size_preset_buttons,
    ):
        assert [w_group[k].text() for k in ("small", "medium", "large")] == ["P", "M", "G"]
        for btn in w_group.values():
            assert btn.objectName() == "sizePresetBtn"
            assert btn.width() >= 30

    win.close()

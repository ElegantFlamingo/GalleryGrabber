"""
Tests for dynamic ephemeral playlists and mixed-media slideshow playback.
"""

import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from pathlib import Path
import time

import pytest
from PySide6 import QtCore, QtGui, QtMultimedia, QtWidgets

from gallery_grabber.core.config import AppConfig
from gallery_grabber.core.folder import create_gallery_folder
from gallery_grabber.core.slideshow import SlideshowOrderManager, collect_slideshow_items
from gallery_grabber.ui.folder_view import FolderExplorerWidget
from gallery_grabber.ui.media_viewer import MediaViewerDialog


@pytest.fixture(scope="session")
def qapp():
    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication([])
    return app


def _save_tiny_png(path: Path, color: str = "red") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = QtGui.QImage(64, 64, QtGui.QImage.Format.Format_RGB32)
    img.fill(QtGui.QColor(color))
    img.save(str(path), "PNG")


def test_collect_slideshow_items_mixed_folders_subfolders_order_and_dedup(tmp_path):
    lib = tmp_path / "Biblioteca"
    lib.mkdir(parents=True)
    f1 = create_gallery_folder(lib, "Alpha", [])
    f2 = create_gallery_folder(lib, "Beta", [])

    p_b = f1.path / "img10.png"
    p_a = f1.path / "img2.png"
    p_sub = f1.path / "SubA" / "sub_01.png"
    p_f2 = f2.path / "beta_01.png"
    for p in (p_b, p_a, p_sub, p_f2):
        _save_tiny_png(p)

    # Set distinct mtimes so newest/oldest sort deterministically
    base_t = time.time() - 100
    os.utime(p_a, (base_t + 1, base_t + 1))
    os.utime(p_b, (base_t + 2, base_t + 2))
    os.utime(p_sub, (base_t + 3, base_t + 3))
    os.utime(p_f2, (base_t + 4, base_t + 4))

    f1.db.add_or_update_item("k_10", "img10.png", "img10.png", ".png", "image", p_b.stat().st_size)
    f1.db.add_or_update_item("k_2", "img2.png", "img2.png", ".png", "image", p_a.stat().st_size)
    f1.db.add_or_update_item("k_sub", "sub_01.png", "SubA/sub_01.png", ".png", "image", p_sub.stat().st_size)
    f2.db.add_or_update_item("k_beta", "beta_01.png", "beta_01.png", ".png", "image", p_f2.stat().st_size)

    # 1. Folders + duplicate explicit item deduplicates by abs_path
    dup_row = dict(f1.db.get_item_by_key("k_2"))
    collected = collect_slideshow_items(folders=[f1, f2], items=[dup_row], order="current")
    assert len(collected) == 4
    assert [it["filename"] for it in collected] == ["img10.png", "img2.png", "sub_01.png", "beta_01.png"]
    assert all(it.get("abs_path") and it.get("_folder_root") and it.get("_folder_db") for it in collected)

    # 2. Subfolder expansion inside f1
    sub_only = collect_slideshow_items(folder=f1, subfolders=["SubA"], order="current")
    assert [it["filename"] for it in sub_only] == ["sub_01.png"]

    # 3. Natural A-Z & Z-A sorting (img2 before img10)
    asc = collect_slideshow_items(folders=[f1, f2], order="name_asc")
    assert [it["filename"] for it in asc] == ["beta_01.png", "img2.png", "img10.png", "sub_01.png"]
    desc = collect_slideshow_items(folders=[f1, f2], order="name_desc")
    assert [it["filename"] for it in desc] == ["sub_01.png", "img10.png", "img2.png", "beta_01.png"]

    # 4. Random order (seeded deterministically) & newest/oldest
    rand_a = collect_slideshow_items(folders=[f1, f2], order="random", seed=42)
    rand_b = collect_slideshow_items(folders=[f1, f2], order="random", seed=42)
    assert [it["abs_path"] for it in rand_a] == [it["abs_path"] for it in rand_b]
    assert {it["filename"] for it in rand_a} == {"img10.png", "img2.png", "sub_01.png", "beta_01.png"}

    newest = collect_slideshow_items(folders=[f1, f2], order="newest")
    oldest = collect_slideshow_items(folders=[f1, f2], order="oldest")
    assert newest[0]["abs_path"] == str(p_f2.resolve())
    assert oldest[0]["abs_path"] == str(p_a.resolve())


def test_slideshow_order_manager_shuffle_history_and_repeat():
    # Non-repeating shuffle cycle across 5 items
    mgr = SlideshowOrderManager(5, shuffle=True, repeat=False, seed=7)
    visited = [0]
    cur = 0
    for _ in range(4):
        nxt = mgr.next_index(cur)
        assert nxt is not None
        visited.append(nxt)
        cur = nxt
    assert len(visited) == 5
    assert set(visited) == {0, 1, 2, 3, 4}
    # When repeat=False, cycle finishes cleanly
    assert mgr.next_index(cur) is None

    # Back navigation returns exact visited sequence in reverse
    back_seq = [cur]
    while mgr.can_go_prev(cur):
        prev = mgr.prev_index(cur)
        assert prev is not None
        back_seq.append(prev)
        cur = prev
    assert back_seq == list(reversed(visited))

    # When repeat=True, shuffle refills pool automatically after cycle completes
    mgr_rep = SlideshowOrderManager(4, shuffle=True, repeat=True, seed=11)
    cur = 0
    seen = set()
    for _ in range(10):
        nxt = mgr_rep.next_index(cur)
        assert nxt is not None
        seen.add(nxt)
        cur = nxt
    assert seen == {0, 1, 2, 3}


def test_media_viewer_mixed_media_slideshow_and_cross_folder(qapp, tmp_path):
    cfg = AppConfig(tmp_path / "cfg" / "settings.json")
    lib = tmp_path / "Gal"
    lib.mkdir()
    fa = create_gallery_folder(lib, "PastaA", [])
    fb = create_gallery_folder(lib, "PastaB", [])

    p_img = fa.path / "one.png"
    p_gif = fb.path / "two.gif"
    p_vid = fb.path / "three.mp4"
    _save_tiny_png(p_img, "green")
    # Valid minimal 1x1 GIF89a header+frame
    p_gif.write_bytes(
        b"GIF89a\x01\x00\x01\x00\x80\x00\x00\xff\x00\x00\x00\x00\x00!\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;"
    )
    p_vid.write_bytes(b"fake_mp4")

    fa.db.add_or_update_item("ka", "one.png", "one.png", ".png", "image", p_img.stat().st_size)
    fb.db.add_or_update_item("kb", "two.gif", "two.gif", ".gif", "gif", p_gif.stat().st_size)
    fb.db.add_or_update_item("kc", "three.mp4", "three.mp4", ".mp4", "video", p_vid.stat().st_size)

    items = collect_slideshow_items(folders=[fa, fb], order="current")
    assert len(items) == 3

    viewer = MediaViewerDialog(
        items,
        0,
        fa.path,
        folder_db=fa.db,
        config=cfg,
        autoplay_slideshow=True,
        slideshow_shuffle=False,
        slideshow_repeat=True,
        slideshow_interval_sec=3,
    )
    assert viewer._has_multiple_folders is True
    assert viewer._slideshow_active is True
    assert viewer._slideshow_timer.isActive() is True
    assert viewer.btn_top_slideshow.isChecked() is True
    assert viewer.btn_slideshow_interval.text() == "3s"
    assert "PastaA" in viewer._full_title_text

    # Interval persistence in AppConfig
    viewer.set_slideshow_interval(8)
    assert cfg.slideshow_interval_sec == 8
    assert viewer.btn_slideshow_interval.text() == "8s"

    # Toggle shuffle & repeat
    viewer.toggle_shuffle(True)
    assert viewer._order_mgr.shuffle is True
    assert viewer.btn_shuffle.isChecked() is True
    viewer.toggle_shuffle(False)
    assert viewer._order_mgr.shuffle is False

    # Cross-folder favorite updates PastaB's own DB
    viewer.current_index = 1
    viewer.load_current_item()
    assert viewer._current_file_path == p_gif.resolve()
    viewer.toggle_current_favorite()
    assert bool(fb.db.get_item_by_key("kb")["is_favorite"]) is True

    # Video EndOfMedia advances slideshow to next item
    viewer.current_index = 2
    viewer.load_current_item()
    assert viewer.stack.currentIndex() == 2
    viewer._on_video_media_status_changed(QtMultimedia.QMediaPlayer.MediaStatus.EndOfMedia)
    assert viewer.current_index == 0  # Wrapped via repeat=True

    viewer.close()


def test_folder_explorer_multi_select_floating_bar_and_ephemeral_basket(qapp, tmp_path):
    cfg_dir = tmp_path / "cfg_e"
    cfg_dir.mkdir()
    lib = tmp_path / "Bib"
    lib.mkdir()
    f1 = create_gallery_folder(lib, "FolderOne", [])
    f2 = create_gallery_folder(lib, "FolderTwo", [])
    f3 = create_gallery_folder(lib, "FolderThree", [])

    p1 = f1.path / "a.png"
    p2 = f2.path / "b.png"
    p3 = f3.path / "c.png"
    _save_tiny_png(p1, "red")
    _save_tiny_png(p2, "blue")
    _save_tiny_png(p3, "yellow")

    f1.db.add_or_update_item("a1", "a.png", "a.png", ".png", "image", p1.stat().st_size)
    f2.db.add_or_update_item("b1", "b.png", "b.png", ".png", "image", p2.stat().st_size)
    f3.db.add_or_update_item("c1", "c.png", "c.png", ".png", "image", p3.stat().st_size)

    pool = QtCore.QThreadPool.globalInstance()
    explorer = FolderExplorerWidget(pool)
    explorer.show_folders([f1, f2, f3])
    explorer.show()
    qapp.processEvents()

    assert explorer.selection_bar.isVisible() is False

    # Ctrl+Click selects multiple folders & opens floating action bar
    explorer._on_folder_card_clicked(f1, is_ctrl=False, is_shift=False)
    explorer._on_folder_card_clicked(f2, is_ctrl=True, is_shift=False)
    assert len(explorer.get_selected_folders()) == 2
    assert explorer.selection_bar.isVisible() is True
    assert "2 pastas selecionadas" in explorer.lbl_selection_summary.text()

    # Add FolderOne + FolderTwo into ephemeral basket
    added = explorer.add_current_selection_to_basket()
    assert added == 2
    assert "Fila temporária: 2" in explorer.lbl_selection_summary.text()
    assert explorer.btn_sel_basket_play.isVisible() is True

    # Navigate inside FolderThree, select c.png, and add it to the same basket
    explorer.enter_gallery(f3) if hasattr(explorer, "enter_gallery") else explorer.show_folder_contents(f3)
    item_c = explorer.displayed_items[0]
    explorer.on_media_clicked(item_c, is_ctrl=False, is_shift=False)
    assert explorer.add_current_selection_to_basket() == 1
    assert len(explorer._slideshow_basket) == 3

    # Trigger shuffle slideshow from basket
    emitted = []
    explorer.slideshow_requested.connect(lambda items, order, sec: emitted.append((items, order, sec)))
    explorer.play_basket(order_override="random")
    assert len(emitted) == 1
    played_items, order, _sec = emitted[0]
    assert order == "random"
    assert {it["filename"] for it in played_items} == {"a.png", "b.png", "c.png"}

    # Confirm no playlist file was persisted anywhere under tmp_path
    assert not list(tmp_path.rglob("*playlist*.json"))
    explorer.close()

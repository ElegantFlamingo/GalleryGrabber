"""
Tests for Duplicate Detector upgrades:
- Visual video duplicate detection via cached video thumbnails + max_hamming=8 bucketing + progress_callback
- DuplicatesDialog background QThread scan, scope selector, sensitivity selector, keep rules, and side-by-side compare
- Sidebar, folder toolbar, and FolderCard entry points wired in MainWindow
"""

from __future__ import annotations

import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import time
from pathlib import Path

import pytest
from PySide6 import QtCore, QtGui, QtWidgets

from gallery_grabber.core.config import AppConfig
from gallery_grabber.core.duplicates import find_duplicates, hamming_distance
from gallery_grabber.core.folder import create_gallery_folder
from gallery_grabber.core.thumbnails import get_thumb_filename
from gallery_grabber.ui.duplicates_dialog import DuplicatesDialog, _GroupCompareDialog
from gallery_grabber.ui.main_window import MainWindow


@pytest.fixture(scope="session")
def qapp():
    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication([])
    return app


def _make_patterned_image(w: int, h: int, tweak: int = 0) -> QtGui.QImage:
    img = QtGui.QImage(w, h, QtGui.QImage.Format.Format_RGB32)
    painter = QtGui.QPainter(img)
    painter.fillRect(0, 0, w // 2, h, QtGui.QColor(20, 40, 80))
    painter.fillRect(w // 2, 0, w - w // 2, h // 2, QtGui.QColor(220, 200, 170))
    painter.fillRect(w // 2, h // 2, w - w // 2, h - h // 2, QtGui.QColor(60 + tweak, 140, 210))
    painter.end()
    return img


def test_find_duplicates_video_visual_max_hamming8_and_progress(qapp, tmp_path):
    lib = tmp_path / "VideoDupLib"
    lib.mkdir()
    f1 = create_gallery_folder(lib, "VideosA", [])
    f2 = create_gallery_folder(lib, "VideosB", [])

    # Distinct mp4 payloads (not exact duplicates) + cached JPG thumbnails with identical visual content
    v1 = f1.path / "clip_high.mp4"
    v2 = f2.path / "clip_low.mp4"
    v1.write_bytes(b"video_payload_high_quality_" + b"x" * 2048)
    v2.write_bytes(b"video_payload_reencode_" + b"y" * 512)

    f1.db.sync_disk_files(f1.path)
    f2.db.sync_disk_files(f2.path)

    r1 = f1.db.get_item_by_filename("clip_high.mp4")
    r2 = f2.db.get_item_by_filename("clip_low.mp4")
    thumb1 = f1.thumbs_dir / get_thumb_filename(r1["archive_key"], "clip_high.mp4")
    thumb2 = f2.thumbs_dir / get_thumb_filename(r2["archive_key"], "clip_low.mp4")
    thumb1.parent.mkdir(parents=True, exist_ok=True)
    thumb2.parent.mkdir(parents=True, exist_ok=True)
    _make_patterned_image(128, 72, tweak=0).save(str(thumb1), "JPG")
    _make_patterned_image(128, 72, tweak=4).save(str(thumb2), "JPG")

    progress_events: list[tuple[int, int, str]] = []
    groups = find_duplicates(
        [f1, f2],
        max_hamming=8,
        include_visual=True,
        include_video_visual=True,
        progress_callback=lambda d, t, m: progress_events.append((d, t, m)),
    )

    assert len(progress_events) >= 2
    assert len(groups) == 1
    assert groups[0]["reason"] == "visual_video"
    items = groups[0]["items"]
    assert len(items) == 2
    assert items[0]["item"]["filename"] == "clip_high.mp4"
    assert items[0]["keep_recommended"] is True
    assert items[1]["keep_recommended"] is False

    # Verify dHash was cached in SQLite for the video rows too
    assert len(str(f1.db.get_item_by_filename("clip_high.mp4")["dhash"])) == 16


def test_duplicates_dialog_scope_sensitivity_keep_rules_compare_and_worker(qapp, tmp_path):
    lib = tmp_path / "DlgLib"
    lib.mkdir()
    alpha = create_gallery_folder(lib, "Alpha", [])
    beta = create_gallery_folder(lib, "Beta", [])

    p_old_small = alpha.path / "old_small.png"
    p_new_big = alpha.path / "new_big.png"
    p_beta_dup = beta.path / "beta_copy.png"

    _make_patterned_image(64, 64, tweak=0).save(str(p_old_small), "PNG")
    _make_patterned_image(160, 160, tweak=0).save(str(p_new_big), "PNG")
    # Distinct image inside Beta duplicated with itself in Beta
    _make_patterned_image(96, 96, tweak=120).save(str(p_beta_dup), "PNG")
    p_beta_dup2 = beta.path / "beta_copy_2.png"
    p_beta_dup2.write_bytes(p_beta_dup.read_bytes())

    now = time.time()
    os.utime(p_old_small, (now - 1000, now - 1000))
    os.utime(p_new_big, (now, now))

    alpha.db.sync_disk_files(alpha.path)
    beta.db.sync_disk_files(beta.path)

    # Opening scoped to Beta only finds Beta's duplicate group via background QThread scan
    dlg = DuplicatesDialog([alpha, beta], target_folder=beta)
    assert dlg.combo_scope.currentData() is beta
    assert dlg._folders == [beta]

    deadline = time.monotonic() + 5.0
    while (not dlg._scan_completed or dlg._scanning) and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.02)

    assert dlg._scan_completed is True
    assert len(dlg._groups) == 1
    assert dlg._groups[0]["items"][0]["folder"].title == "Beta"

    # Sensitivity combo disables when "Apenas Exatas" is chosen
    dlg.combo_mode.setCurrentIndex(1)
    assert dlg.combo_sensitivity.isEnabled() is False
    dlg.combo_mode.setCurrentIndex(0)
    assert dlg.combo_sensitivity.isEnabled() is True

    # Switch scope to Alpha and run sync scan_now to test keep rules & Compare dialog
    alpha_idx = dlg.combo_scope.findData(alpha)
    assert alpha_idx > 0
    dlg.combo_scope.setCurrentIndex(alpha_idx)
    groups = dlg.scan_now()
    assert len(groups) == 1

    # Default ("best"): keeps higher-res p_new_big, checks old_small for deletion
    by_name = {item["filename"]: chk for chk, _f, item in dlg._checkboxes}
    assert by_name["new_big.png"].isChecked() is False
    assert by_name["old_small.png"].isChecked() is True

    # Rule "oldest": keeps old_small.png, marks new_big.png
    idx_oldest = dlg.combo_keep_rule.findData("oldest")
    dlg.combo_keep_rule.setCurrentIndex(idx_oldest)
    assert by_name["old_small.png"].isChecked() is False
    assert by_name["new_big.png"].isChecked() is True

    # Rule "newest": keeps new_big.png, marks old_small.png
    idx_newest = dlg.combo_keep_rule.findData("newest")
    dlg.combo_keep_rule.setCurrentIndex(idx_newest)
    assert by_name["new_big.png"].isChecked() is False
    assert by_name["old_small.png"].isChecked() is True

    # Compare dialog syncs checkboxes back to main dialog
    cmp_dlg = _GroupCompareDialog(dlg._groups[0], dlg._checkbox_map, parent=dlg)
    cmp_checks = cmp_dlg.findChildren(QtWidgets.QCheckBox)
    assert len(cmp_checks) == 2
    for c in cmp_checks:
        c.setChecked(True)
    assert by_name["new_big.png"].isChecked() is True
    assert by_name["old_small.png"].isChecked() is True
    cmp_dlg.close()

    # Uncheck all resets delete button count to 0
    dlg.uncheck_all()
    assert dlg.btn_delete_selected.isEnabled() is False
    assert "0" in dlg.btn_delete_selected.text()
    dlg.close()


def test_main_window_duplicate_entry_points_and_folder_scope(qapp, tmp_path, monkeypatch):
    lib = tmp_path / "WinDupLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "MyGallery", [])
    cfg = AppConfig(tmp_path / "dup_cfg.json")
    cfg.default_folder = lib

    win = MainWindow(config=cfg)
    win.show()
    qapp.processEvents()

    created_args: list[tuple] = []

    class _DummyDlg:
        def __init__(self, folders, parent=None, target_folder=None):
            created_args.append((list(folders), parent, target_folder))
            self.duplicates_deleted = QtCore.Signal if False else type("S", (), {"connect": lambda *_a: None})()

        def exec(self):
            return 0

    import gallery_grabber.ui.main_window as mw_mod
    monkeypatch.setattr(mw_mod, "DuplicatesDialog", _DummyDlg)

    win.left_sidebar.btn_duplicates.click()
    assert len(created_args) == 1
    assert created_args[-1][2] is None

    assert len(win.explorer.folder_cards) == 1
    win.explorer.folder_cards[0].duplicates_requested.emit(folder)
    assert len(created_args) == 2
    assert created_args[-1][2] is folder

    win.on_folder_opened(folder)
    win.explorer.btn_folder_duplicates.click()
    assert len(created_args) == 3
    assert created_args[-1][2] is folder

    win.close()


def test_duplicates_open_and_play_video_in_media_viewer(qapp, tmp_path, monkeypatch):
    import gallery_grabber.ui.duplicates_dialog as dd_mod
    from gallery_grabber.ui.duplicates_dialog import _ClickableThumbLabel
    from gallery_grabber.ui.media_viewer import MediaViewerDialog

    lib = tmp_path / "ViewerDupLib"
    lib.mkdir()
    f1 = create_gallery_folder(lib, "Videos1", [])
    f2 = create_gallery_folder(lib, "Videos2", [])

    v1 = f1.path / "dup_video_1.mp4"
    v2 = f2.path / "dup_video_2.mp4"
    payload = b"same_video_payload_" + b"0" * 4096
    v1.write_bytes(payload)
    v2.write_bytes(payload)

    f1.db.sync_disk_files(f1.path)
    f2.db.sync_disk_files(f2.path)

    dlg = DuplicatesDialog([f1, f2])
    dlg.scan_now()
    assert len(dlg._groups) == 1

    # Smoke-test instantiating a real MediaViewerDialog on top of DuplicatesDialog (no exec block)
    from gallery_grabber.ui.duplicates_dialog import _build_group_viewer_items
    enriched = _build_group_viewer_items(dlg._groups[0])
    assert len(enriched) == 2
    assert {str(Path(it["_folder_root"]).resolve()) for it in enriched} == {
        str(f1.path.resolve()),
        str(f2.path.resolve()),
    }
    real_viewer = MediaViewerDialog(
        enriched,
        0,
        f1.path,
        parent=dlg,
        folder_db=f1.db,
    )
    assert real_viewer.current_index == 0
    assert len(real_viewer.items) == 2
    real_viewer.close()

    opened_calls: list[tuple] = []

    class _SpyViewer:
        def __init__(self, items, current_index, folder_root, parent=None, folder_db=None, config=None):
            opened_calls.append((list(items), current_index, Path(folder_root), parent, folder_db))

        def exec(self):
            return 0

    monkeypatch.setattr(dd_mod, "MediaViewerDialog", _SpyViewer)

    # Row "Reproduzir" buttons open MediaViewerDialog at that duplicate's index
    play_btns = [
        b for b in dlg.findChildren(QtWidgets.QPushButton)
        if b.text() == "Reproduzir"
    ]
    assert len(play_btns) == 2
    play_btns[1].click()
    assert len(opened_calls) == 1
    assert opened_calls[-1][1] == 1
    assert len(opened_calls[-1][0]) == 2
    assert opened_calls[-1][3] is dlg

    # Clicking row thumbnail also opens MediaViewerDialog at index 0
    row_thumbs = [
        lbl for lbl in dlg._list_container.findChildren(_ClickableThumbLabel)
    ]
    assert len(row_thumbs) == 2
    ev = QtGui.QMouseEvent(
        QtCore.QEvent.Type.MouseButtonPress,
        QtCore.QPointF(10, 10),
        QtCore.QPointF(10, 10),
        QtCore.Qt.MouseButton.LeftButton,
        QtCore.Qt.MouseButton.LeftButton,
        QtCore.Qt.KeyboardModifier.NoModifier,
    )
    row_thumbs[0].mousePressEvent(ev)
    assert len(opened_calls) == 2
    assert opened_calls[-1][1] == 0

    # Compare dialog has "Reproduzir Vídeo" buttons + clickable previews wired to MediaViewerDialog
    cmp_dlg = _GroupCompareDialog(
        dlg._groups[0],
        dlg._checkbox_map,
        parent=dlg,
        open_media_callback=lambda g, i, p: dd_mod._open_group_media_viewer(g, i, parent=p),
    )
    cmp_play_btns = [
        b for b in cmp_dlg.findChildren(QtWidgets.QPushButton)
        if b.text() == "Reproduzir Vídeo"
    ]
    assert len(cmp_play_btns) == 2
    cmp_play_btns[1].click()
    assert len(opened_calls) == 3
    assert opened_calls[-1][1] == 1
    assert opened_calls[-1][3] is cmp_dlg

    cmp_thumbs = cmp_dlg.findChildren(_ClickableThumbLabel)
    assert len(cmp_thumbs) == 2
    cmp_thumbs[0].mousePressEvent(ev)
    assert len(opened_calls) == 4
    assert opened_calls[-1][1] == 0

    cmp_dlg.close()
    dlg.close()


def test_outside_click_does_not_dismiss_parent_dialog_when_child_viewer_open(qapp, tmp_path):
    from gallery_grabber.ui.dialog_chrome import _is_owned_by_dialog, run_non_modal_dialog
    from gallery_grabber.ui.duplicates_dialog import _build_group_viewer_items
    from gallery_grabber.ui.media_viewer import MediaViewerDialog

    assert "exec" in _GroupCompareDialog.__dict__

    lib = tmp_path / "OutsideClickLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "Imgs", [])
    p1 = folder.path / "a.png"
    p2 = folder.path / "b.png"
    _make_patterned_image(64, 64).save(str(p1), "PNG")
    p2.write_bytes(p1.read_bytes())
    folder.db.sync_disk_files(folder.path)

    cfg = AppConfig(tmp_path / "oc_cfg.json")
    cfg.default_folder = lib
    win = MainWindow(config=cfg)
    win.setGeometry(0, 0, 1400, 900)
    win.show()
    qapp.processEvents()

    dlg = DuplicatesDialog([folder], parent=win)
    dlg.setGeometry(100, 100, 500, 420)
    dlg.scan_now()
    dlg.show()
    qapp.processEvents()
    assert dlg.isVisible() is True

    items = _build_group_viewer_items(dlg._groups[0])
    viewer = MediaViewerDialog(items, 0, folder.path, parent=dlg, folder_db=folder.db, config=cfg)
    # Place viewer completely outside DuplicatesDialog bounds (simulates clicking viewer close button)
    viewer.setGeometry(800, 100, 480, 400)
    viewer.show()
    qapp.processEvents()
    assert _is_owned_by_dialog(dlg, viewer) is True

    # Click inside MediaViewerDialog (outside DuplicatesDialog) must NOT dismiss DuplicatesDialog
    press_viewer = QtGui.QMouseEvent(
        QtCore.QEvent.Type.MouseButtonPress,
        QtCore.QPointF(20, 20),
        QtCore.QPointF(820, 120),
        QtCore.Qt.MouseButton.LeftButton,
        QtCore.Qt.MouseButton.LeftButton,
        QtCore.Qt.KeyboardModifier.NoModifier,
    )
    qapp.sendEvent(viewer, press_viewer)
    qapp.processEvents()
    assert dlg.isVisible() is True

    # Closing MediaViewerDialog leaves DuplicatesDialog open and visible
    viewer.close()
    viewer.deleteLater()
    qapp.processEvents()
    assert viewer.isVisible() is False
    assert dlg.isVisible() is True

    # Now clicking outside on MainWindow DOES dismiss DuplicatesDialog cleanly
    press_main = QtGui.QMouseEvent(
        QtCore.QEvent.Type.MouseButtonPress,
        QtCore.QPointF(20, 20),
        QtCore.QPointF(20, 20),
        QtCore.Qt.MouseButton.LeftButton,
        QtCore.Qt.MouseButton.LeftButton,
        QtCore.Qt.KeyboardModifier.NoModifier,
    )
    qapp.sendEvent(win, press_main)
    qapp.processEvents()
    assert dlg.isVisible() is False

    win.close()


def test_duplicates_file_type_filter_and_large_visual_cards(qapp, tmp_path):
    from gallery_grabber.ui.duplicates_dialog import _ClickableThumbLabel

    lib = tmp_path / "TypeFilterCardLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "Mixed", [])

    # Duplicate PNG pair
    img1 = folder.path / "img1.png"
    img2 = folder.path / "img2.png"
    _make_patterned_image(128, 96, tweak=0).save(str(img1), "PNG")
    img2.write_bytes(img1.read_bytes())

    # Duplicate MP4 pair
    vid1 = folder.path / "vid1.mp4"
    vid2 = folder.path / "vid2.mp4"
    vid_payload = b"\x00\x00\x00\x18ftypmp42" + b"v" * 2048
    vid1.write_bytes(vid_payload)
    vid2.write_bytes(vid_payload)

    folder.db.sync_disk_files(folder.path)

    # 1. Core find_duplicates respects media_type_filter
    only_imgs = find_duplicates([folder], media_type_filter="image")
    assert len(only_imgs) == 1
    assert {e["item"]["filename"] for e in only_imgs[0]["items"]} == {"img1.png", "img2.png"}

    only_vids = find_duplicates([folder], media_type_filter="video")
    assert len(only_vids) == 1
    assert {e["item"]["filename"] for e in only_vids[0]["items"]} == {"vid1.mp4", "vid2.mp4"}

    # 2. Dialog renders large visual cards and filters scanned groups in memory via combo_media_type
    dlg = DuplicatesDialog([folder], target_folder=folder)
    dlg.scan_now()
    qapp.processEvents()
    assert len(dlg._groups) == 2

    # Check visual cards have large preview labels (>= 160x120)
    thumb_labels = dlg.findChildren(_ClickableThumbLabel)
    assert len(thumb_labels) == 4
    for tl in thumb_labels:
        assert tl.width() >= 160
        assert tl.height() >= 120

    # Switch filter to Videos -> shows only the video group without rescanning
    vid_idx = dlg.combo_media_type.findData("video")
    assert vid_idx > 0
    dlg.combo_media_type.setCurrentIndex(vid_idx)
    qapp.processEvents()
    assert len(dlg._groups) == 1
    assert dlg._groups[0]["items"][0]["item"]["media_type"] == "video"

    # Switch filter to Images -> shows only the image group
    img_idx = dlg.combo_media_type.findData("image")
    dlg.combo_media_type.setCurrentIndex(img_idx)
    qapp.processEvents()
    assert len(dlg._groups) == 1
    assert dlg._groups[0]["items"][0]["item"]["media_type"] == "image"

    # Switch back to Todos -> restores all 2 groups
    all_idx = dlg.combo_media_type.findData("all")
    dlg.combo_media_type.setCurrentIndex(all_idx)
    qapp.processEvents()
    assert len(dlg._groups) == 2

    dlg.close()


def test_duplicates_dialog_generates_missing_video_thumbnails_async(qapp, tmp_path, monkeypatch):
    import gallery_grabber.core.thumbnails as thumb_mod
    from gallery_grabber.ui.duplicates_dialog import _ClickableThumbLabel

    lib = tmp_path / "AsyncVideoThumbDupLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "Videos", [])

    vid1 = folder.path / "clip1.mp4"
    vid2 = folder.path / "clip2.mp4"
    payload = b"\x00\x00\x00\x18ftypmp42" + b"z" * 2048
    vid1.write_bytes(payload)
    vid2.write_bytes(payload)
    folder.db.sync_disk_files(folder.path)

    # Confirm no cached thumbnails exist initially
    assert not list(folder.thumbs_dir.glob("*")) if folder.thumbs_dir.exists() else True

    def _fake_generate_video_thumb(_file_path: Path, output_path: Path) -> bool:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        return _make_patterned_image(160, 120, tweak=10).save(str(output_path), "JPG")

    monkeypatch.setattr(thumb_mod, "generate_video_thumbnail", _fake_generate_video_thumb)

    dlg = DuplicatesDialog([folder], target_folder=folder)
    dlg.scan_now()
    qapp.processEvents()

    thumb_labels = dlg.findChildren(_ClickableThumbLabel)
    assert len(thumb_labels) == 2

    deadline = time.monotonic() + 4.0
    while time.monotonic() < deadline:
        qapp.processEvents()
        if all((not lbl.pixmap().isNull()) and lbl.text() == "" for lbl in thumb_labels):
            break
        time.sleep(0.02)

    for lbl in thumb_labels:
        assert not lbl.pixmap().isNull()
        assert lbl.pixmap().size() == QtCore.QSize(192, 156)
        assert lbl.text() == ""

    dlg.close()
    dlg._thumb_loader._pool.waitForDone(1000)


def test_toggling_delete_checkboxes_moves_manter_badge_to_kept_card(qapp, tmp_path):
    lib = tmp_path / "ManterToggleLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "Imgs", [])

    p0 = folder.path / "p0_keep.png"
    p1 = folder.path / "p1_del.png"
    _make_patterned_image(128, 128, tweak=0).save(str(p0), "PNG")
    _make_patterned_image(64, 64, tweak=0).save(str(p1), "PNG")
    folder.db.sync_disk_files(folder.path)

    dlg = DuplicatesDialog([folder], target_folder=folder)
    dlg.scan_now()
    qapp.processEvents()

    assert len(dlg._entry_rows) == 2
    by_name = {entry["item"]["filename"]: (entry, chk, badge) for entry, chk, badge in dlg._entry_rows}
    e0, chk0, badge0 = by_name["p0_keep.png"]
    e1, chk1, badge1 = by_name["p1_del.png"]

    # Initially p0 is kept and p1 is marked for deletion
    assert chk0.isChecked() is False
    assert chk1.isChecked() is True
    assert badge0.isHidden() is False
    assert badge1.isHidden() is True

    # Swap user selection: uncheck p1 and check p0
    chk1.setChecked(False)
    chk0.setChecked(True)
    qapp.processEvents()

    assert badge0.isHidden() is True
    assert badge1.isHidden() is False
    assert e0["keep_recommended"] is False
    assert e1["keep_recommended"] is True

    # Uncheck all: neither should show Manter
    dlg.uncheck_all()
    qapp.processEvents()
    assert badge0.isHidden() is True
    assert badge1.isHidden() is True

    dlg.close()


def test_scope_change_auto_rescans_and_syncs_unindexed_folder(qapp, tmp_path):
    lib = tmp_path / "ScopeAutoRescanLib"
    lib.mkdir()
    empty_folder = create_gallery_folder(lib, "Vazia", [])
    dup_folder = create_gallery_folder(lib, "RecemBaixada", [])

    # Put duplicate files on disk WITHOUT calling sync_disk_files beforehand
    p1 = dup_folder.path / "art_a.png"
    p2 = dup_folder.path / "art_b.png"
    _make_patterned_image(96, 96, tweak=0).save(str(p1), "PNG")
    p2.write_bytes(p1.read_bytes())

    dlg = DuplicatesDialog([empty_folder, dup_folder], target_folder=None)
    # Sidebar open (target_folder=None) must NOT auto-start a scan
    qapp.processEvents()
    assert dlg.combo_scope.isEnabled() is True
    assert dlg._scanning is False
    assert dlg._scan_completed is False
    assert "escanear" in dlg.lbl_status.text().lower()

    # Select dup_folder and click Escanear -> syncs unindexed files & finds duplicate group
    dup_idx = dlg.combo_scope.findData(dup_folder)
    assert dup_idx > 0
    dlg.combo_scope.setCurrentIndex(dup_idx)
    assert dlg._scanning is False
    dlg.btn_scan.click()

    deadline = time.monotonic() + 5.0
    while (not dlg._scan_completed or dlg._scanning) and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.02)

    assert dlg._scan_completed is True
    assert dlg._folders == [dup_folder]
    assert len(dlg._groups) == 1
    assert {e["item"]["filename"] for e in dlg._groups[0]["items"]} == {"art_a.png", "art_b.png"}

    # Switch scope to empty_folder after completed scan -> auto-rescans -> 0 groups
    empty_idx = dlg.combo_scope.findData(empty_folder)
    assert empty_idx > 0
    dlg.combo_scope.setCurrentIndex(empty_idx)

    deadline = time.monotonic() + 5.0
    while (not dlg._scan_completed or dlg._scanning) and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.02)

    assert dlg._folders == [empty_folder]
    assert len(dlg._groups) == 0

    # Switch scope back to dup_folder -> auto-rescans & finds group again
    dlg.combo_scope.setCurrentIndex(dup_idx)

    deadline = time.monotonic() + 5.0
    while (not dlg._scan_completed or dlg._scanning) and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.02)

    assert dlg._folders == [dup_folder]
    assert len(dlg._groups) == 1
    assert {e["item"]["filename"] for e in dlg._groups[0]["items"]} == {"art_a.png", "art_b.png"}
    dlg.close()


def test_duplicate_deletion_mark_ignored_option_and_downloader_skip(qapp, tmp_path, monkeypatch):
    from types import SimpleNamespace
    import gallery_dl.job as gdl_job
    from gallery_grabber.core.gdl_bootstrap import _patch_downloadjob

    lib = tmp_path / "DupIgnoreLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "DupIgnore", ["https://example.org/artist"])

    # Create two identical pairs: pair1 will be deleted with mark_ignored=True, pair2 with mark_ignored=False
    p1 = folder.path / "danbooru_100_p1.png"
    p1_dup = folder.path / "danbooru_101_p1_dup.png"
    _make_patterned_image(96, 96, tweak=0).save(str(p1), "PNG")
    p1_dup.write_bytes(p1.read_bytes())

    p2 = folder.path / "danbooru_200_p2.png"
    p2_dup = folder.path / "danbooru_201_p2_dup.png"
    img2 = QtGui.QImage(96, 96, QtGui.QImage.Format.Format_RGB32)
    pt2 = QtGui.QPainter(img2)
    for x in range(0, 96, 12):
        pt2.fillRect(x, 0, 12, 96, QtGui.QColor(245, 245, 245) if (x // 12) % 2 == 0 else QtGui.QColor(15, 15, 15))
    pt2.end()
    img2.save(str(p2), "PNG")
    p2_dup.write_bytes(p2.read_bytes())

    folder.db.sync_disk_files(folder.path)

    # 1. Dialog confirmation box includes "Marcar para não baixar novamente" checked by default
    dlg = DuplicatesDialog([folder], target_folder=folder, use_trash=False)
    dlg.scan_now()
    assert len(dlg._groups) == 2

    msg, chk_ignore = dlg._build_delete_confirm_box(2)
    assert chk_ignore.isChecked() is True
    assert "não baixar novamente" in chk_ignore.text().lower()
    msg.close()

    # Check only p1_dup and delete via _confirm_and_delete_checked (mark_ignored=True)
    dlg.uncheck_all()
    for chk, _f, it in dlg._checkboxes:
        if it["filename"] == "danbooru_101_p1_dup.png":
            chk.setChecked(True)

    called_actions: list[bool] = []
    monkeypatch.setattr(QtWidgets.QMessageBox, "exec", lambda self: QtWidgets.QMessageBox.StandardButton.Yes)
    orig_del = dlg.delete_checked_duplicates
    monkeypatch.setattr(
        dlg,
        "delete_checked_duplicates",
        lambda mark_ignored=True: called_actions.append(mark_ignored) or orig_del(mark_ignored=mark_ignored),
    )
    removed1 = dlg._confirm_and_delete_checked()
    assert removed1 == 1
    assert called_actions == [True]
    row1 = folder.db.get_item_by_filename("danbooru_101_p1_dup.png")
    assert row1 is not None
    assert row1["status"] == "IGNORED_OR_DELETED"
    assert not p1_dup.exists()

    # 2. Delete p2_dup with mark_ignored=False -> marked MISSING (eligible for redownload)
    dlg.uncheck_all()
    for chk, _f, it in dlg._checkboxes:
        if it["filename"] == "danbooru_201_p2_dup.png":
            chk.setChecked(True)
    removed2 = orig_del(mark_ignored=False)
    assert removed2 == 1
    row2 = folder.db.get_item_by_filename("danbooru_201_p2_dup.png")
    assert row2 is not None
    assert row2["status"] == "MISSING"
    assert not p2_dup.exists()
    dlg.close()

    # 3. Downloader DownloadJob patch skips IGNORED_OR_DELETED when GG_FOLDER_DB_PATH is set,
    #    allows non-ignored/MISSING items, and allows explicit batch re-download when GG_FOLDER_DB_PATH is unset.
    orig_handle = gdl_job.DownloadJob.handle_url
    was_patched = getattr(gdl_job.DownloadJob, "_gg_tags_patched", False)
    downloaded_calls: list[str] = []
    skips: list[int] = []

    class _DummyPathFmt:
        def __init__(self):
            self.filename = ""
            self.path = ""

        def set_filename(self, kwdict):
            self.filename = str(kwdict.get("filename") or "")

    try:
        gdl_job.DownloadJob._gg_tags_patched = False

        def _fake_orig(self, url, kwdict):
            self.pathfmt.set_filename(kwdict)
            downloaded_calls.append(self.pathfmt.filename)

        gdl_job.DownloadJob.handle_url = _fake_orig
        _patch_downloadjob()

        monkeypatch.setenv("GG_FOLDER_DB_PATH", str(folder.db_path))
        monkeypatch.delenv("GG_EXCLUDED_TAGS", raising=False)
        monkeypatch.delenv("GG_REQUIRED_TAGS", raising=False)

        job = SimpleNamespace(pathfmt=_DummyPathFmt(), handle_skip=lambda: skips.append(1))
        gdl_job.DownloadJob.handle_url(job, "https://cdn.example/101", {"filename": "danbooru_101_p1_dup.png"})
        gdl_job.DownloadJob.handle_url(job, "https://cdn.example/201", {"filename": "danbooru_201_p2_dup.png"})
        assert downloaded_calls == ["danbooru_201_p2_dup.png"]
        assert len(skips) == 1

        # Explicit batch re-download (GG_FOLDER_DB_PATH unset) should allow re-downloading ignored item
        monkeypatch.delenv("GG_FOLDER_DB_PATH", raising=False)
        gdl_job.DownloadJob.handle_url(job, "https://cdn.example/101", {"filename": "danbooru_101_p1_dup.png"})
        assert downloaded_calls == ["danbooru_201_p2_dup.png", "danbooru_101_p1_dup.png"]
    finally:
        gdl_job.DownloadJob.handle_url = orig_handle
        gdl_job.DownloadJob._gg_tags_patched = was_patched
    dlg.close()


def test_pixiv_ignored_filename_build_filename_and_visual_merge_exact_triple(qapp, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from gallery_dl import formatter, util
    import gallery_dl.job as gdl_job
    from gallery_grabber.core.gdl_bootstrap import FILENAME_FORMAT_STRING, _patch_downloadjob

    lib = tmp_path / "PixivExactVisualLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "PixivTriple", ["https://www.pixiv.net/users/12345678"])

    # 1. Pixiv filename stored in DB vs gallery-dl PathFormat (where set_filename resets filename="" and build_filename formats it)
    pixiv_file = folder.path / "pixiv_12345678_12345678_p0.png"
    _make_patterned_image(96, 96, tweak=0).save(str(pixiv_file), "PNG")
    # Also create exact duplicate + visually matching JPEG copy (triple group)
    exact_dup = folder.path / "pixiv_12345678_12345678_p0_copy.png"
    exact_dup.write_bytes(pixiv_file.read_bytes())
    visual_jpg = folder.path / "pixiv_12345678_12345678_p0_reencode.jpg"
    _make_patterned_image(96, 96, tweak=0).save(str(visual_jpg), "JPEG", quality=95)

    folder.db.sync_disk_files(folder.path)

    # All 3 (exact pair + visual match) must merge into ONE group on the first scan
    groups = find_duplicates([folder], max_hamming=5, include_visual=True)
    assert len(groups) == 1
    names_in_grp = {e["item"]["filename"] for e in groups[0]["items"]}
    assert names_in_grp == {pixiv_file.name, exact_dup.name, visual_jpg.name}

    # Mark pixiv_file as IGNORED_OR_DELETED and verify real gallery-dl PathFormat behavior skips it
    folder.db.mark_items_as_ignored([dict(folder.db.get_item_by_filename(pixiv_file.name))])

    orig_handle = gdl_job.DownloadJob.handle_url
    was_patched = getattr(gdl_job.DownloadJob, "_gg_tags_patched", False)
    downloaded_calls: list[str] = []
    skips: list[int] = []
    parsed_fmt = formatter.parse(FILENAME_FORMAT_STRING, util.NONE)

    class _RealLikePathFmt:
        def __init__(self):
            self.filename = ""
            self.extension = ""
            self.path = ""

        def set_filename(self, kwdict):
            # Mimic real gallery_dl.path.PathFormat.set_filename clearing self.filename
            self.filename = ""
            self.extension = str(kwdict.get("extension") or "")

        def build_filename(self, kwdict):
            return parsed_fmt.format_map(kwdict)

    try:
        gdl_job.DownloadJob._gg_tags_patched = False

        def _fake_orig(self, url, kwdict):
            self.pathfmt.set_filename(kwdict)
            downloaded_calls.append(self.pathfmt.build_filename(kwdict))

        gdl_job.DownloadJob.handle_url = _fake_orig
        _patch_downloadjob()

        monkeypatch.setenv("GG_FOLDER_DB_PATH", str(folder.db_path))
        monkeypatch.delenv("GG_EXCLUDED_TAGS", raising=False)
        monkeypatch.delenv("GG_REQUIRED_TAGS", raising=False)

        job = SimpleNamespace(pathfmt=_RealLikePathFmt(), handle_skip=lambda: skips.append(1))
        # Ignored p0 (note raw kwdict["filename"] is just "12345678_p0" without prefix/ext!)
        gdl_job.DownloadJob.handle_url(
            job,
            "https://i.pximg.net/img-original/img/12345678_p0.png",
            {"category": "pixiv", "id": 12345678, "num": 0, "filename": "12345678_p0", "extension": "png"},
        )
        # Allowed p2
        gdl_job.DownloadJob.handle_url(
            job,
            "https://i.pximg.net/img-original/img/12345678_p2.png",
            {"category": "pixiv", "id": 12345678, "num": 2, "filename": "12345678_p2", "extension": "png"},
        )
        assert len(skips) == 1
        assert len(downloaded_calls) == 1
        assert "12345678_p2.png" in downloaded_calls[0]
    finally:
        gdl_job.DownloadJob.handle_url = orig_handle
        gdl_job.DownloadJob._gg_tags_patched = was_patched

    # 2. Batch-rendered DuplicatesDialog (>12 groups) keeps delete controls disabled until rendering finishes
    dlg = DuplicatesDialog([folder], target_folder=None, use_trash=False)
    fake_groups = [
        {"reason": "exact", "items": [{"folder": folder, "item": dict(folder.db.get_item_by_filename(exact_dup.name)), "width": 96, "height": 96, "file_size": 100, "mtime": 1.0, "created_at": "", "keep_recommended": True},
                                      {"folder": folder, "item": dict(folder.db.get_item_by_filename(visual_jpg.name)), "width": 96, "height": 96, "file_size": 90, "mtime": 2.0, "created_at": "", "keep_recommended": False}]}
        for _ in range(15)
    ]
    dlg._groups = fake_groups
    dlg._render_groups(cancelled=False, synchronous=False)
    assert dlg.btn_delete_selected.isEnabled() is False
    assert dlg._selection_tools_bar.isEnabled() is False

    deadline = time.monotonic() + 3.0
    while dlg._pending_render_groups and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
    assert dlg._selection_tools_bar.isEnabled() is True
    assert dlg.btn_delete_selected.isEnabled() is True
    dlg.close()

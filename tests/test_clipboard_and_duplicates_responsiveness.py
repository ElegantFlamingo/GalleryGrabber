"""
Regression tests for:
1. File-explorer style Copy / Cut visual feedback on MediaCard and FolderExplorerWidget banner.
2. Safe scaled image decoding avoiding Qt 128MB QImageReader allocation warnings + cached thumbnail dHash.
3. Non-blocking, immediately cancellable duplicate scan in DuplicatesDialog.
"""

from __future__ import annotations

import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import threading
import time
from pathlib import Path

import pytest
from PySide6 import QtCore, QtGui, QtWidgets

from gallery_grabber.core.duplicates import find_duplicates, safe_read_scaled_qimage
from gallery_grabber.core.folder import create_gallery_folder
from gallery_grabber.core.thumbnails import get_thumb_filename
from gallery_grabber.ui.duplicates_dialog import DuplicatesDialog
from gallery_grabber.ui.folder_view import FolderExplorerWidget


@pytest.fixture(scope="session")
def qapp():
    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication([])
    return app


def _save_png(path: Path, width: int = 32, height: int = 32, color: str = "#3A86FF") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = QtGui.QImage(width, height, QtGui.QImage.Format.Format_RGB32)
    img.fill(QtGui.QColor(color))
    img.save(str(path), "PNG")


def test_copy_and_cut_visual_feedback_on_cards_and_banner(qapp, tmp_path):
    lib = tmp_path / "ClipLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "Galeria", [])
    _save_png(folder.path / "one.png", color="#FF006E")
    _save_png(folder.path / "two.png", color="#8338EC")
    folder.db.sync_disk_files(folder.path)

    pool = QtCore.QThreadPool()
    explorer = FolderExplorerWidget(pool)
    explorer.resize(900, 650)
    explorer.show()
    explorer.show_folder_contents(folder, sync_disk=False)
    qapp.processEvents()

    assert len(explorer.displayed_items) == 2
    assert explorer.clipboard_banner.isVisible() is False

    first_item = explorer.displayed_items[0]
    first_key = first_item["archive_key"]
    explorer.selected_archive_keys = {first_key}

    # 1. Cut highlights card with dimmed opacity + RECORTADO badge + banner
    explorer.action_cut()
    qapp.processEvents()

    card = explorer.media_cards[first_key]
    other_card = explorer.media_cards[explorer.displayed_items[1]["archive_key"]]
    assert card._clipboard_mode == "cut"
    assert card._thumb_opacity_effect.opacity() < 0.6
    assert card.clipboard_badge.isVisible() is True
    assert card.clipboard_badge.text() == "RECORTADO"
    assert other_card._clipboard_mode is None
    assert explorer.clipboard_banner.isVisible() is True
    assert "recortado" in explorer.lbl_clipboard_status.text().lower()

    # 2. Refresh keeps clipboard visual state consistent
    explorer.refresh(sync_disk=False)
    qapp.processEvents()
    refreshed_card = explorer.media_cards[first_key]
    assert refreshed_card._clipboard_mode == "cut"
    assert refreshed_card.clipboard_badge.text() == "RECORTADO"

    # 3. Switching to Copy restores full opacity + COPIADO badge
    explorer.selected_archive_keys = {first_key}
    explorer.action_copy()
    qapp.processEvents()
    assert refreshed_card._clipboard_mode == "copy"
    assert refreshed_card._thumb_opacity_effect.opacity() == pytest.approx(1.0)
    assert refreshed_card.clipboard_badge.text() == "COPIADO"
    assert "copiado" in explorer.lbl_clipboard_status.text().lower()

    # 4. Canceling clipboard clears card state and hides banner
    explorer.action_clear_clipboard()
    qapp.processEvents()
    assert refreshed_card._clipboard_mode is None
    assert refreshed_card.clipboard_badge.isVisible() is False
    assert explorer.clipboard_banner.isVisible() is False

    explorer.close()


def test_safe_image_decode_allocation_guard_and_cached_thumb_dhash(qapp, tmp_path, monkeypatch):
    lib = tmp_path / "SafeDecodeLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "Heavy", [])
    big_png = folder.path / "large.png"
    _save_png(big_png, width=600, height=600, color="#06D6A0")

    # Force a strict 1 MB allocation ceiling so 600x600x4 (~1.44 MB) triggers guard before read()
    monkeypatch.setattr(QtGui.QImageReader, "allocationLimit", lambda: 1)
    img, w, h = safe_read_scaled_qimage(big_png, QtCore.QSize(64, 64), keep_aspect=True)
    assert img is None
    assert (w, h) == (600, 600)

    # Corrupt / empty PNG returns (None, 0, 0) safely
    empty_png = folder.path / "empty.png"
    empty_png.write_bytes(b"")
    img2, w2, h2 = safe_read_scaled_qimage(empty_png, QtCore.QSize(64, 64), keep_aspect=True)
    assert img2 is None
    assert (w2, h2) == (0, 0)

    # Restore high allocation limit and verify find_duplicates uses cached thumbnail when present
    monkeypatch.undo()
    big_png.unlink(missing_ok=True)
    empty_png.unlink(missing_ok=True)
    dup_a = folder.path / "a.png"
    dup_b = folder.path / "b.png"
    _save_png(dup_a, width=64, height=64, color="#118AB2")
    _save_png(dup_b, width=64, height=64, color="#118AB2")
    # Make byte contents differ slightly via EXIF/comment size or dimension so visual dHash triggers
    _save_png(dup_b, width=80, height=80, color="#118AB2")
    folder.db.sync_disk_files(folder.path)

    for row in folder.db.get_items(status="PRESENT"):
        thumb_p = folder.thumbs_dir / get_thumb_filename(row["archive_key"], row["filename"])
        _save_png(thumb_p, width=48, height=48, color="#118AB2")

    calls = [0]
    res = find_duplicates(
        [folder],
        max_hamming=5,
        include_visual=True,
        cancel_check=lambda: False,
        progress_callback=lambda d, t, m: calls.__setitem__(0, calls[0] + 1),
    )
    assert len(res) == 1
    assert res[0]["items"][0]["width"] in (64, 80)
    assert calls[0] >= 1

    # Immediate cancellation aborts early without finishing
    cancel_flag = threading.Event()
    cancel_flag.set()
    cancelled_res = find_duplicates([folder], cancel_check=cancel_flag.is_set)
    assert cancelled_res == []


def test_duplicates_dialog_cancel_is_immediate_and_non_blocking(qapp, tmp_path, monkeypatch):
    import gallery_grabber.ui.duplicates_dialog as dd_mod

    lib = tmp_path / "CancelScanLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "Galeria", [])
    _save_png(folder.path / "sample.png", color="#FFD166")
    folder.db.sync_disk_files(folder.path)

    started = threading.Event()
    released = threading.Event()

    def _slow_find_duplicates(folders, cancel_check=None, progress_callback=None, **_kw):
        started.set()
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if callable(cancel_check) and cancel_check():
                break
            time.sleep(0.02)
        released.set()
        return []

    monkeypatch.setattr(dd_mod, "find_duplicates", _slow_find_duplicates)

    dlg = DuplicatesDialog([folder], target_folder=folder)
    dlg.show()

    deadline = time.monotonic() + 2.0
    while not started.is_set() and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
    assert started.is_set()
    assert dlg.btn_scan.isEnabled() is False
    assert dlg._progress_bar_frame.isVisible() is True

    t0 = time.monotonic()
    dlg.cancel_scan()
    elapsed = time.monotonic() - t0
    qapp.processEvents()

    assert elapsed < 0.25
    assert dlg.btn_scan.isEnabled() is True
    assert dlg._progress_bar_frame.isVisible() is False
    assert "cancelado" in dlg.lbl_status.text().lower()

    # Wait briefly for retired background worker to exit cleanly before tmp cleanup
    deadline_rel = time.monotonic() + 2.0
    while not released.is_set() and time.monotonic() < deadline_rel:
        qapp.processEvents()
        time.sleep(0.01)
    dlg.close()
    qapp.processEvents()

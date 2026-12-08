"""
Regression tests for system file-explorer style keyboard navigation:
- Arrow keys / Home / End select across folders, subfolders, and media items
- Enter opens selected folder / subfolder
- Escape, Backspace, and Alt+Up navigate up (nested subfolder -> gallery root -> Biblioteca)
- Escape in search bar clears search without exiting folder; Backspace in search bar edits text normally
- Alt+Home jumps back to Biblioteca from nested subfolders
"""

from __future__ import annotations

import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from pathlib import Path

import pytest
from PySide6 import QtCore, QtGui, QtTest, QtWidgets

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


def _make_window(tmp_path: Path, qapp) -> tuple[MainWindow, object, object]:
    lib = tmp_path / "HotkeyLib"
    lib.mkdir()
    f1 = create_gallery_folder(lib, "Alpha", [])
    f2 = create_gallery_folder(lib, "Beta", [])
    (f1.path / "SubA").mkdir(parents=True, exist_ok=True)
    _save_png(f1.path / "root_img.png", "#FF006E")
    _save_png(f1.path / "SubA" / "sub_img.png", "#8338EC")
    _save_png(f2.path / "beta_img.png", "#3A86FF")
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
    return win, f1, f2


def test_explorer_arrow_enter_and_escape_navigation(qapp, tmp_path):
    win, f1, f2 = _make_window(tmp_path, qapp)
    try:
        win.explorer.setFocus()
        qapp.processEvents()

        # 1. Arrow Right / End / Home move selection across Biblioteca folders
        QtTest.QTest.keyClick(win.explorer, QtCore.Qt.Key.Key_Right)
        qapp.processEvents()
        first_sel = win.explorer.get_selected_folders()
        assert len(first_sel) == 1

        QtTest.QTest.keyClick(win.explorer, QtCore.Qt.Key.Key_End)
        qapp.processEvents()
        end_sel = win.explorer.get_selected_folders()
        assert len(end_sel) == 1
        assert end_sel[0].path.resolve() == win.explorer.displayed_folders[-1].path.resolve()

        QtTest.QTest.keyClick(win.explorer, QtCore.Qt.Key.Key_Home)
        qapp.processEvents()
        home_sel = win.explorer.get_selected_folders()
        assert len(home_sel) == 1
        assert home_sel[0].path.resolve() == win.explorer.displayed_folders[0].path.resolve()

        # Make sure Alpha is selected and press Enter to open it
        alpha_card_idx = next(
            i for i, gf in enumerate(win.explorer.displayed_folders) if gf.path.resolve() == f1.path.resolve()
        )
        win.explorer._on_folder_card_clicked(win.explorer.displayed_folders[alpha_card_idx])
        qapp.processEvents()

        QtTest.QTest.keyClick(win.explorer, QtCore.Qt.Key.Key_Return)
        qapp.processEvents()
        assert win.current_folder is not None
        assert win.current_folder.path.resolve() == f1.path.resolve()
        assert win.explorer.current_rel_subfolder == ""

        # 2. Inside Alpha: Home selects first item (SubA), Enter opens SubA
        QtTest.QTest.keyClick(win.explorer, QtCore.Qt.Key.Key_Home)
        qapp.processEvents()
        assert "SubA" in win.explorer.selected_subfolders

        QtTest.QTest.keyClick(win.explorer, QtCore.Qt.Key.Key_Return)
        qapp.processEvents()
        assert win.explorer.current_rel_subfolder == "SubA"

        # 3. Escape inside SubA only clears selection and stays inside SubA; Backspace navigates up
        QtTest.QTest.keyClick(win.explorer, QtCore.Qt.Key.Key_Home)
        qapp.processEvents()
        assert win.explorer._has_active_selection()
        QtTest.QTest.keyClick(win.explorer, QtCore.Qt.Key.Key_Escape)
        qapp.processEvents()
        assert not win.explorer._has_active_selection()
        assert win.current_folder is not None
        assert win.current_folder.path.resolve() == f1.path.resolve()
        assert win.explorer.current_rel_subfolder == "SubA"

        # Second Escape with no selection still stays inside SubA
        QtTest.QTest.keyClick(win.explorer, QtCore.Qt.Key.Key_Escape)
        qapp.processEvents()
        assert win.current_folder is not None
        assert win.explorer.current_rel_subfolder == "SubA"

        # Backspace goes SubA -> Alpha root -> Biblioteca
        QtTest.QTest.keyClick(win.explorer, QtCore.Qt.Key.Key_Backspace)
        qapp.processEvents()
        assert win.current_folder is not None
        assert win.current_folder.path.resolve() == f1.path.resolve()
        assert win.explorer.current_rel_subfolder == ""

        QtTest.QTest.keyClick(win.explorer, QtCore.Qt.Key.Key_Backspace)
        qapp.processEvents()
        assert win.current_folder is None

        # 4. Escape in Biblioteca clears active folder selection
        win.explorer._on_folder_card_clicked(f2)
        qapp.processEvents()
        assert win.explorer.get_selected_folders()
        QtTest.QTest.keyClick(win.explorer, QtCore.Qt.Key.Key_Escape)
        qapp.processEvents()
        assert not win.explorer.get_selected_folders()
    finally:
        win._folder_sync_cancel.set()
        win.thread_pool.waitForDone(500)
        win.close()


def test_backspace_alt_up_alt_home_and_search_input_safety(qapp, tmp_path):
    win, f1, _f2 = _make_window(tmp_path, qapp)
    try:
        win.on_folder_opened(f1)
        win.explorer.enter_real_subfolder("SubA")
        qapp.processEvents()
        assert win.explorer.current_rel_subfolder == "SubA"

        # Backspace inside search_input edits text and does NOT leave SubA
        win._focus_search()
        qapp.processEvents()
        win.search_input.setText("abc")
        win.search_input.setFocus()
        qapp.processEvents()
        QtTest.QTest.keyClick(win.search_input, QtCore.Qt.Key.Key_Backspace)
        qapp.processEvents()
        assert win.search_input.text() == "ab"
        assert win.explorer.current_rel_subfolder == "SubA"

        # Escape inside search_input closes search and restores focus to explorer without exiting SubA
        QtTest.QTest.keyClick(win.search_input, QtCore.Qt.Key.Key_Escape)
        qapp.processEvents()
        assert win.search_input.text() == ""
        assert win.explorer.current_rel_subfolder == "SubA"

        # Backspace in explorer navigates up from SubA -> Alpha root -> Biblioteca
        QtTest.QTest.keyClick(win.explorer, QtCore.Qt.Key.Key_Backspace)
        qapp.processEvents()
        assert win.current_folder is not None
        assert win.explorer.current_rel_subfolder == ""

        QtTest.QTest.keyClick(win.explorer, QtCore.Qt.Key.Key_Backspace)
        qapp.processEvents()
        assert win.current_folder is None

        # Alt+Up navigates up and Alt+Home jumps directly to Biblioteca
        win.on_folder_opened(f1)
        win.explorer.enter_real_subfolder("SubA")
        qapp.processEvents()
        win._shortcut_up.activated.emit()
        qapp.processEvents()
        assert win.current_folder is not None
        assert win.explorer.current_rel_subfolder == ""

        win.explorer.enter_real_subfolder("SubA")
        qapp.processEvents()
        win._shortcut_home.activated.emit()
        qapp.processEvents()
        assert win.current_folder is None
    finally:
        win._folder_sync_cancel.set()
        win.thread_pool.waitForDone(500)
        win.close()


def test_back_from_queue_returns_to_previous_folder(qapp, tmp_path):
    win, f1, _f2 = _make_window(tmp_path, qapp)
    try:
        win.on_folder_opened(f1)
        win.explorer.enter_real_subfolder("SubA")
        qapp.processEvents()
        assert win.workspace_stack.currentIndex() == 0
        assert win.current_folder is not None
        assert win.current_folder.path == f1.path
        assert win.explorer.current_rel_subfolder == "SubA"

        # Switch to queue; pressing Back should return to f1/SubA instead of Library
        win.switch_workspace_view("queue")
        qapp.processEvents()
        assert win.workspace_stack.currentWidget() is win.queue_view

        win.navigate_back()
        qapp.processEvents()
        assert win.workspace_stack.currentIndex() == 0
        assert win.current_folder is not None
        assert win.current_folder.path == f1.path
        assert win.explorer.current_rel_subfolder == "SubA"

        # Pressing Forward returns to queue
        win.navigate_forward()
        qapp.processEvents()
        assert win.workspace_stack.currentWidget() is win.queue_view

        # Returning to Library detaches all dynamic breadcrumb widgets immediately
        win.on_navigation_changed([])
        assert win.breadcrumb_layout.count() == 1
    finally:
        win._folder_sync_cancel.set()
        win.thread_pool.waitForDone(500)
        win.close()

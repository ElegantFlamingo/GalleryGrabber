"""
Regression tests ensuring Delete + Enter confirms deletion dialogs instead of cancelling,
while Delete + Escape continues to cancel without deleting files.
"""

from __future__ import annotations

import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from pathlib import Path

import pytest
from PySide6 import QtCore, QtGui, QtTest, QtWidgets

from gallery_grabber.core.folder import create_gallery_folder
from gallery_grabber.ui.folder_view import FolderExplorerWidget
from gallery_grabber.ui.media_viewer import MediaViewerDialog


@pytest.fixture(scope="session")
def qapp():
    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication([])
    return app


def _save_png(path: Path, color: str = "#FF595E") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = QtGui.QImage(24, 24, QtGui.QImage.Format.Format_RGB32)
    img.fill(QtGui.QColor(color))
    img.save(str(path), "PNG")


def _send_key_to_modal_messagebox(
    key: QtCore.Qt.Key,
    observed_defaults: list[QtWidgets.QMessageBox.StandardButton],
    timed_out_flag: list[bool],
    delay_ms: int = 40,
) -> None:
    """Posts the key to the active modal QMessageBox with a cancellable fail-safe timer."""
    failsafe_timer = QtCore.QTimer(QtWidgets.QApplication.instance())
    failsafe_timer.setSingleShot(True)
    attempts = [0]

    def _failsafe() -> None:
        modal = QtWidgets.QApplication.activeModalWidget()
        if isinstance(modal, QtWidgets.QMessageBox):
            timed_out_flag.append(True)
            modal.reject()

    def _dispatch() -> None:
        modal = QtWidgets.QApplication.activeModalWidget()
        if not isinstance(modal, QtWidgets.QMessageBox):
            attempts[0] += 1
            if attempts[0] < 60:
                QtCore.QTimer.singleShot(25, _dispatch)
            else:
                failsafe_timer.stop()
            return
        failsafe_timer.stop()
        default_btn = modal.defaultButton()
        observed_defaults.append(modal.standardButton(default_btn))
        target = modal.focusWidget() or modal
        QtTest.QTest.keyClick(target, key)

    failsafe_timer.timeout.connect(_failsafe)
    failsafe_timer.start(2000)
    QtCore.QTimer.singleShot(delay_ms, _dispatch)


def test_media_viewer_delete_then_enter_deletes_and_escape_cancels(qapp, tmp_path):
    lib = tmp_path / "DeleteEnterLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "Galeria", [])
    f_cancel = folder.path / "keep.png"
    f_delete = folder.path / "erase.png"
    _save_png(f_cancel, "#1982C4")
    _save_png(f_delete, "#FF595E")
    folder.db.sync_disk_files(folder.path)
    items = [dict(r) for r in folder.db.get_items()]
    assert len(items) == 2

    viewer = MediaViewerDialog(items, 0, folder.path, folder_db=folder.db)
    viewer.show()
    qapp.processEvents()

    # 1. Delete + Escape must keep the current item on disk
    first_path = Path(viewer._resolve_item_path(viewer.items[0]))
    seen_defaults_esc: list[QtWidgets.QMessageBox.StandardButton] = []
    timed_out_esc: list[bool] = []
    _send_key_to_modal_messagebox(QtCore.Qt.Key.Key_Escape, seen_defaults_esc, timed_out_esc)
    QtTest.QTest.keyClick(viewer, QtCore.Qt.Key.Key_Delete)
    qapp.processEvents()

    assert not timed_out_esc
    assert seen_defaults_esc == [QtWidgets.QMessageBox.StandardButton.Yes]
    assert first_path.exists()
    assert len(viewer.items) == 2

    # 2. Delete + Enter (Key_Return) must confirm StandardButton.Yes and delete from disk
    seen_defaults_ret: list[QtWidgets.QMessageBox.StandardButton] = []
    timed_out_ret: list[bool] = []
    _send_key_to_modal_messagebox(QtCore.Qt.Key.Key_Return, seen_defaults_ret, timed_out_ret)
    QtTest.QTest.keyClick(viewer, QtCore.Qt.Key.Key_Delete)
    qapp.processEvents()

    assert not timed_out_ret
    assert seen_defaults_ret == [QtWidgets.QMessageBox.StandardButton.Yes]
    assert not first_path.exists()
    assert len(viewer.items) == 1

    viewer.close()


def test_folder_explorer_delete_then_enter_confirms_real_dialog(qapp, tmp_path):
    lib = tmp_path / "ExplorerDeleteEnterLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "Galeria", [])
    target = folder.path / "victim.png"
    _save_png(target, "#8AC926")
    folder.db.sync_disk_files(folder.path)

    pool = QtCore.QThreadPool()
    explorer = FolderExplorerWidget(pool)
    explorer.show()
    explorer.activateWindow()
    explorer.setFocus()
    explorer.show_folder_contents(folder, sync_disk=False)
    qapp.processEvents()
    assert len(explorer.displayed_items) == 1
    key = explorer.displayed_items[0]["archive_key"]
    explorer.selected_archive_keys = {key}

    seen_defaults: list[QtWidgets.QMessageBox.StandardButton] = []
    timed_out: list[bool] = []
    _send_key_to_modal_messagebox(QtCore.Qt.Key.Key_Return, seen_defaults, timed_out)
    QtTest.QTest.keyClick(explorer, QtCore.Qt.Key.Key_Delete)
    qapp.processEvents()

    assert not timed_out
    assert seen_defaults == [QtWidgets.QMessageBox.StandardButton.Yes]
    assert not target.exists()

    explorer.close()

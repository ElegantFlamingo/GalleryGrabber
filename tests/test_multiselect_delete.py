"""
Tests for multi-selected folder and subfolder removal via right-click context menu.
"""

from __future__ import annotations

import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from pathlib import Path

import pytest
from PySide6 import QtCore, QtGui, QtWidgets

from gallery_grabber.core.config import AppConfig
from gallery_grabber.core.folder import create_gallery_folder, link_external_folder
from gallery_grabber.core.operations import create_real_subfolder
from gallery_grabber.ui.main_window import MainWindow


@pytest.fixture(scope="session")
def qapp():
    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication([])
    return app


def _save_png(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = QtGui.QImage(16, 16, QtGui.QImage.Format.Format_RGB32)
    img.fill(QtGui.QColor("#4361EE"))
    img.save(str(path), "PNG")


def test_multiselect_remove_from_library_and_unselected_single_remove(qapp, tmp_path, monkeypatch):
    lib_root = tmp_path / "MainLib"
    lib_root.mkdir()
    ext_root = tmp_path / "ExternalDirs"
    ext_root.mkdir()

    cfg = AppConfig(tmp_path / "ms_cfg.json")
    cfg.default_folder = lib_root

    folders = []
    for name in ("ExtA", "ExtB", "ExtC", "ExtKeep"):
        d = ext_root / name
        _save_png(d / "sample.png")
        f = link_external_folder(d)
        cfg.add_linked_folder(f.path)
        folders.append(f)

    win = MainWindow(config=cfg)
    win.show()
    qapp.processEvents()
    assert len(win.explorer.folder_cards) == 4

    # Select ExtA, ExtB, ExtC (first 3) via Ctrl+click on cards
    cards_by_title = {c.folder.title: c for c in win.explorer.folder_cards}
    win.explorer._on_folder_card_clicked(cards_by_title["ExtA"].folder, is_ctrl=False, is_shift=False)
    win.explorer._on_folder_card_clicked(cards_by_title["ExtB"].folder, is_ctrl=True, is_shift=False)
    win.explorer._on_folder_card_clicked(cards_by_title["ExtC"].folder, is_ctrl=True, is_shift=False)

    assert len(win.explorer.selected_folder_paths) == 3
    assert cards_by_title["ExtA"]._multi_selected_count() == 3
    assert cards_by_title["ExtKeep"]._multi_selected_count() == 0

    prompts: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        staticmethod(lambda _p, title, text, *_a: prompts.append((title, text)) or QtWidgets.QMessageBox.StandardButton.Yes),
    )

    # Right-clicking "Remover 3 Pastas da Biblioteca" on ExtA removes all 3 selected folders in 1 prompt
    win.delete_gallery(cards_by_title["ExtA"].folder, delete_from_disk=False)
    assert len(prompts) == 1
    assert "3 pastas selecionadas" in prompts[0][1]

    remaining_titles = [f.title for f in win.folders]
    assert remaining_titles == ["ExtKeep"]
    # Original user files on disk remain intact
    for name in ("ExtA", "ExtB", "ExtC"):
        assert (ext_root / name / "sample.png").is_file()
        assert not (ext_root / name / ".gallery").exists()

    # Right-clicking an unselected folder when others are selected only removes that single folder
    extra = create_gallery_folder(lib_root, "Extra", [])
    _save_png(extra.path / "e.png")
    win.load_galleries()
    qapp.processEvents()
    cards2 = {c.folder.title: c for c in win.explorer.folder_cards}
    win.explorer._on_folder_card_clicked(cards2["ExtKeep"].folder, is_ctrl=False, is_shift=False)
    win.delete_gallery(cards2["Extra"].folder, delete_from_disk=False)
    assert [f.title for f in win.folders] == ["ExtKeep"]
    assert (extra.path / "e.png").is_file()
    assert not extra.gallery_dir.exists()

    win.close()


def test_multiselect_subfolder_context_menu_deletes_all_selected(qapp, tmp_path, monkeypatch):
    lib_root = tmp_path / "SubLib"
    lib_root.mkdir()
    folder = create_gallery_folder(lib_root, "ParentGallery", [])
    create_real_subfolder(folder, "", "Sub1")
    create_real_subfolder(folder, "", "Sub2")
    create_real_subfolder(folder, "", "Sub3")

    cfg = AppConfig(tmp_path / "sub_cfg.json")
    cfg.default_folder = lib_root
    win = MainWindow(config=cfg)
    win.on_folder_opened(folder)
    qapp.processEvents()

    win.explorer.on_subfolder_clicked("Sub1", is_ctrl=False, is_shift=False)
    win.explorer.on_subfolder_clicked("Sub2", is_ctrl=True, is_shift=False)
    assert win.explorer.selected_subfolders == {"Sub1", "Sub2"}

    import gallery_grabber.ui.folder_view as fv_mod
    from gallery_grabber.ui.theme import create_styled_menu as _orig_create_menu

    captured_labels: list[str] = []

    def _fake_create_styled_menu(parent=None):
        menu = _orig_create_menu(parent)

        def _fake_exec(_pos=None):
            for act in menu.actions():
                captured_labels.append(act.text())
            return next(a for a in menu.actions() if "Excluir" in a.text())

        menu.exec = _fake_exec
        return menu

    monkeypatch.setattr(fv_mod, "create_styled_menu", _fake_create_styled_menu)
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        staticmethod(lambda *_a: QtWidgets.QMessageBox.StandardButton.Yes),
    )

    win.explorer.on_subfolder_context_menu("Sub1", QtCore.QPoint(0, 0))
    assert "Excluir 2 Subpastas (Del)" in captured_labels
    assert not (folder.path / "Sub1").exists()
    assert not (folder.path / "Sub2").exists()
    assert (folder.path / "Sub3").is_dir()

    win.close()

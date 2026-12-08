"""
Tests for US English (`en_US`) and Brazilian Portuguese (`pt_BR`) localization:
1. AppConfig.language persistence and normalization.
2. Core translation lookups, dynamic regex patterns, multi-line strings, and idempotency.
3. Live language selection in FirstBootDialog.
4. Live language switching in SettingsDialog + MainWindow (including sizePresetBtn P/G <-> S/L).
"""

from __future__ import annotations

import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import pytest
from PySide6 import QtWidgets

from gallery_grabber.core.config import AppConfig
from gallery_grabber.core.i18n import (
    get_language,
    install_qt_i18n,
    normalize_language,
    set_language,
    tr,
)
from gallery_grabber.ui.first_boot import FirstBootDialog
from gallery_grabber.ui.folder_view import format_file_count
from gallery_grabber.ui.main_window import MainWindow
from gallery_grabber.ui.settings_dialog import SettingsDialog


@pytest.fixture(scope="session")
def qapp():
    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication([])
    return app


@pytest.fixture(autouse=True)
def _reset_language():
    set_language("pt_BR")
    yield
    set_language("pt_BR")


def test_config_language_and_tr_idempotency(tmp_path):
    cfg = AppConfig(tmp_path / "i18n_cfg.json")
    assert cfg.language == "pt_BR"

    assert normalize_language("en-US") == "en_US"
    assert normalize_language("en") == "en_US"
    assert normalize_language("pt-BR") == "pt_BR"

    cfg.language = "en-us"
    assert cfg.language == "en_US"
    reloaded = AppConfig(tmp_path / "i18n_cfg.json")
    assert reloaded.language == "en_US"

    # Translations in en_US
    set_language("en_US")
    assert tr("Biblioteca") == "Library"
    assert tr("Configurações") == "Settings"
    assert tr("Novidades da versão v0.1.7") == "What's New in v0.1.7"
    assert tr("Nova versão disponível: v0.2.0 (atual: v0.1.7).") == "New version available: v0.2.0 (current: v0.1.7)."
    assert format_file_count(1) == "1 file"
    assert format_file_count(12) == "12 files"
    assert "Valid folder with 3 gallery folder(s) found." == tr("Pasta válida com 3 galeria(s) encontrada(s).")
    assert tr("12 arquivos · 4.5 MB") == "12 files · 4.5 MB"
    assert tr("Encontrada(s) 3 galeria(s) existente(s) nesta pasta. Elas serão importadas automaticamente!") == (
        "Found 3 existing gallery folder(s) here. They will be imported automatically!"
    )
    assert tr("Esta pasta ainda está vazia.\nClique em Configurar para adicionar links e Baixar.") == (
        "This folder is empty.\nClick Configure to add links and Download."
    )

    # User folder/filenames pass through untouched
    assert tr("my_custom_artist_folder") == "my_custom_artist_folder"

    # Idempotency when already translated
    for sample in (
        "Biblioteca",
        "12 arquivos · 4.5 MB",
        "Novidades da versão v0.1.7",
        "Esta pasta ainda está vazia.\nClique em Configurar para adicionar links e Baixar.",
    ):
        once = tr(sample, "en_US")
        twice = tr(once, "en_US")
        assert twice == once

    # pt_BR leaves strings in Portuguese
    set_language("pt_BR")
    assert tr("Biblioteca") == "Biblioteca"
    assert format_file_count(5) == "5 arquivos"


def test_first_boot_language_selector_live_switch(qapp, tmp_path):
    install_qt_i18n(qapp)
    dlg = FirstBootDialog()
    assert dlg.get_selected_language() == "pt_BR"
    assert "Pasta Padrão" in dlg.dialog_header.lbl_title.text()
    assert dlg.confirm_btn.text() == "Confirmar e Abrir"

    # Switch to English (US)
    en_idx = dlg.lang_combo.findData("en_US")
    assert en_idx >= 0
    dlg.lang_combo.setCurrentIndex(en_idx)
    qapp.processEvents()

    assert dlg.get_selected_language() == "en_US"
    assert get_language() == "en_US"
    assert dlg.dialog_header.lbl_title.text() == "Default Collection Folder"
    assert dlg.confirm_btn.text() == "Confirm and Open"
    assert dlg.windowTitle() == "Default Folder Setup — GalleryGrabber"

    # Dynamic path feedback updates in English too
    test_dir = tmp_path / "GalleriesEn"
    test_dir.mkdir()
    dlg.path_input.setText(str(test_dir))
    assert dlg.feedback_label.text() == "Existing valid folder selected."

    # Language combo options themselves must stay intact
    assert dlg.lang_combo.itemText(en_idx) == "English (US)"
    pt_idx = dlg.lang_combo.findData("pt_BR")
    assert dlg.lang_combo.itemText(pt_idx) == "Português (Brasil)"

    # Switch back to Portuguese (Brazil)
    dlg.lang_combo.setCurrentIndex(pt_idx)
    qapp.processEvents()
    assert dlg.get_selected_language() == "pt_BR"
    assert dlg.dialog_header.lbl_title.text() == "Pasta Padrão de Coleção"
    assert dlg.confirm_btn.text() == "Confirmar e Abrir"
    assert dlg.feedback_label.text() == "Pasta existente e válida selecionada."
    dlg.close()


def test_settings_dialog_and_main_window_live_retranslation(qapp, tmp_path):
    install_qt_i18n(qapp)
    cfg = AppConfig(tmp_path / "mw_i18n_cfg.json")
    cfg.default_folder = tmp_path / "Lib"
    cfg.default_folder.mkdir(parents=True, exist_ok=True)
    cfg.minimize_to_tray = False

    win = MainWindow(config=cfg)
    assert win.left_sidebar.btn_favorites.text() == "Favoritos"
    assert win.explorer.btn_folder_size_small.text() == "P"
    assert win.explorer.btn_folder_size_large.text() == "G"

    dlg = SettingsDialog(cfg, parent=win)
    dlg.language_changed.connect(win._on_language_changed)

    emitted = []
    dlg.language_changed.connect(emitted.append)

    en_idx = dlg.language_combo.findData("en_US")
    assert en_idx >= 0
    dlg.language_combo.setCurrentIndex(en_idx)
    qapp.processEvents()

    assert emitted == ["en_US"]
    assert cfg.language == "en_US"
    assert dlg.dialog_header.lbl_title.text() == "Settings"
    assert dlg.tabs.tabText(0) == "General"
    assert dlg.tabs.tabText(1) == "Authentication"
    assert win.left_sidebar.btn_favorites.text() == "Favorites"
    assert win.left_sidebar.btn_feed.text() == "Feed"
    assert win.left_sidebar.btn_duplicates.text() == "Duplicates"
    assert win.explorer.btn_folder_size_small.text() == "S"
    assert win.explorer.btn_folder_size_medium.text() == "M"
    assert win.explorer.btn_folder_size_large.text() == "L"
    assert win.explorer.btn_size_small.text() == "S"
    assert win.explorer.btn_size_large.text() == "L"
    assert "0 folders" in win.lbl_footer_stats.text()

    # Switch back to pt_BR restores Portuguese labels and P/M/G buttons
    pt_idx = dlg.language_combo.findData("pt_BR")
    dlg.language_combo.setCurrentIndex(pt_idx)
    qapp.processEvents()

    assert cfg.language == "pt_BR"
    assert dlg.dialog_header.lbl_title.text() == "Configurações"
    assert win.left_sidebar.btn_favorites.text() == "Favoritos"
    assert win.explorer.btn_folder_size_small.text() == "P"
    assert win.explorer.btn_folder_size_large.text() == "G"
    assert "0 diretórios" in win.lbl_footer_stats.text()

    dlg.close()
    win.close()


def test_site_auth_row_dynamic_height_no_clipping_and_en_us_labels(qapp, tmp_path):
    from PySide6 import QtGui
    from gallery_grabber.ui.settings_dialog import SiteAuthRowWidget

    set_language("en_US")
    long_site = {
        "site_name": "Archive of Our Own / Ultra Long Community Gallery Name",
        "domain": "very-long-gallery-subdomain.archiveofourown.org",
        "cookie_count": 4,
        "auth_cookie_names": ["PHPSESSID", "_session_id", "user_credentials", "remember_token"],
        "earliest_expiry": 1893456000,
        "status": "VALID",
        "status_label": "🟢 Autenticado / Cookie Válido",
    }
    short_site = {
        "site_name": "Pixiv",
        "domain": "pixiv.net",
        "cookie_count": 1,
        "auth_cookie_names": ["PHPSESSID"],
        "earliest_expiry": 0,
        "status": "VALID",
        "status_label": "🟢 Autenticado / Cookie Válido",
    }
    img = QtGui.QImage(32, 32, QtGui.QImage.Format.Format_ARGB32)
    img.fill(0xFF0A84FF)

    long_row = SiteAuthRowWidget(long_site, img)
    short_row = SiteAuthRowWidget(short_site, img)

    assert "Session:" in long_row.lbl_details.text()
    assert "Expires:" in long_row.lbl_details.text()
    assert long_row.lbl_status.text() == "Signed In / Valid Cookie"
    assert long_row.btn_test.text() == "Test Session"

    wrapped_h = long_row.preferred_height_for_width(340)
    short_h = short_row.preferred_height_for_width(600)
    assert wrapped_h > 64
    assert wrapped_h > short_h

    # Verify SettingsDialog._sync_site_row_heights applies dynamic height to QListWidgetItem
    cfg = AppConfig(tmp_path / "auth_row_cfg.json")
    cfg.language = "en_US"
    cookies_file = cfg.config_file.parent / "cookies.txt"
    cookies_file.parent.mkdir(parents=True, exist_ok=True)
    cookies_file.write_text(
        "# Netscape HTTP Cookie File\n"
        ".gelbooru.com\tTRUE\t/\tFALSE\t1893456000\tPHPSESSID\tabc123\n"
        ".gelbooru.com\tTRUE\t/\tFALSE\t1893456000\tuser_id\t42\n"
        ".gelbooru.com\tTRUE\t/\tFALSE\t1893456000\tpass_hash\txyz789\n",
        encoding="utf-8",
    )
    cfg.data["cookies_file"] = str(cookies_file)
    cfg.save()

    dlg = SettingsDialog(cfg, initial_tab=1)
    dlg.resize(780, 560)
    dlg.sites_list.setFixedWidth(300)
    dlg._sync_site_row_heights()
    qapp.processEvents()

    assert dlg.sites_list.count() >= 1
    item0 = dlg.sites_list.item(0)
    assert item0.sizeHint().height() > 64
    dlg.close()

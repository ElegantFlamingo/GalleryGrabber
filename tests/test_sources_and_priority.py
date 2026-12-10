"""
Tests for upgraded Source Links management UI and per-folder Verification/Sync Priority.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import pytest
from PySide6 import QtCore, QtGui, QtWidgets

from gallery_grabber.core.config import AppConfig
from gallery_grabber.core.downloader import GalleryDLDownloader
from gallery_grabber.core.folder import GalleryFolder, create_gallery_folder
from gallery_grabber.core.queue_manager import DownloadQueueManager
from gallery_grabber.core.verifier import GalleryDLVerifier
from gallery_grabber.ui.folder_settings_dialog import FolderSettingsDialog
from gallery_grabber.ui.main_window import MainWindow
from gallery_grabber.ui.source_row_widget import BulkAddSourcesDialog, SourceRowWidget, format_relative_check_time


@pytest.fixture(scope="session")
def qapp():
    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication([])
    return app


def test_folder_sources_bulk_pause_reorder_edit_and_priority(tmp_path):
    lib = tmp_path / "SrcPrioLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "ArtistX", ["https://www.pixiv.net/users/1"])

    assert folder.sync_priority == "normal"
    assert folder.sync_priority_weight == 1
    assert folder.get_active_source_urls() == ["https://www.pixiv.net/users/1"]

    added = folder.add_sources_bulk([
        "https://www.pixiv.net/users/1",  # duplicate skipped
        "https://x.com/artist_x/media",
        "https://danbooru.donmai.us/posts?tags=artist_x",
    ])
    assert added == 2
    assert len(folder.sources) == 3

    # Reorder: move Danbooru up one slot
    assert folder.move_source("https://danbooru.donmai.us/posts?tags=artist_x", -1) is True
    assert [s["url"] for s in folder.sources] == [
        "https://www.pixiv.net/users/1",
        "https://danbooru.donmai.us/posts?tags=artist_x",
        "https://x.com/artist_x/media",
    ]
    assert folder.move_source("https://www.pixiv.net/users/1", -1) is False

    # Pause X/Twitter source
    assert folder.set_source_enabled("https://x.com/artist_x/media", False) is True
    assert folder.get_active_source_urls() == [
        "https://www.pixiv.net/users/1",
        "https://danbooru.donmai.us/posts?tags=artist_x",
    ]

    # Edit source URL in-place keeping paused state
    assert folder.edit_source("https://x.com/artist_x/media", "https://x.com/artist_new/media") is True
    reloaded = GalleryFolder(folder.path)
    assert reloaded.sources[2]["url"] == "https://x.com/artist_new/media"
    assert reloaded.sources[2]["enabled"] is False

    # Sync priority persistence & validation
    reloaded.sync_priority = "high"
    assert GalleryFolder(folder.path).sync_priority == "high"
    assert GalleryFolder(folder.path).sync_priority_weight == 0

    reloaded.sync_priority = "invalid_value"
    assert reloaded.sync_priority == "normal"


def test_downloader_and_verifier_respect_active_sources_only(tmp_path, monkeypatch):
    lib = tmp_path / "ActiveSrcLib"
    lib.mkdir()
    folder = create_gallery_folder(
        lib,
        "MixedSources",
        ["https://www.pixiv.net/users/11", "https://x.com/paused_user/media"],
    )
    folder.set_source_enabled("https://x.com/paused_user/media", False)

    dl = GalleryDLDownloader()
    ver = GalleryDLVerifier()

    started_dl_cmds: list[list[str]] = []
    started_ver_cmds: list[list[str]] = []
    monkeypatch.setattr(QtCore.QProcess, "start", lambda _self, _exe, args: started_dl_cmds.append(list(args)))
    dl.start_download(folder)
    assert len(started_dl_cmds) == 1
    assert any("pixiv.net/users/11" in a for a in started_dl_cmds[0])
    assert dl.queue == []  # paused X source was NOT queued

    monkeypatch.setattr(QtCore.QProcess, "start", lambda _self, _exe, args: started_ver_cmds.append(list(args)))
    ver.start_scan(folder, mode="check_new")
    assert len(started_ver_cmds) == 1
    assert any("pixiv.net/users/11" in a for a in started_ver_cmds[0])
    assert ver.queue == []


def test_queue_manager_dispatches_high_priority_folders_first(tmp_path, monkeypatch):
    lib = tmp_path / "QueuePrioLib"
    lib.mkdir()
    f_low = create_gallery_folder(lib, "LowFolder", ["https://example.org/low"])
    f_low.sync_priority = "low"
    f_norm = create_gallery_folder(lib, "NormalFolder", ["https://example.org/norm"])
    f_norm.sync_priority = "normal"
    f_high = create_gallery_folder(lib, "HighFolder", ["https://example.org/high"])
    f_high.sync_priority = "high"

    dl = GalleryDLDownloader()
    dispatched: list[str] = []
    monkeypatch.setattr(
        dl,
        "start_download",
        lambda folder, **_kw: dispatched.append(folder.title),
    )

    qm = DownloadQueueManager(dl)
    qm.pause_queue()
    qm.enqueue(f_low)
    qm.enqueue(f_norm)
    qm.enqueue(f_high)

    assert [j.folder.title for j in qm.jobs] == ["HighFolder", "NormalFolder", "LowFolder"]

    qm.resume_queue()
    assert dispatched == ["HighFolder"]


def test_auto_sync_due_orders_by_priority_then_oldest_checked(qapp, tmp_path, monkeypatch):
    lib = tmp_path / "AutoSyncPrioLib"
    lib.mkdir()
    cfg = AppConfig(tmp_path / "auto_prio_cfg.json")
    cfg.default_folder = lib
    cfg.minimize_to_tray = False

    now = datetime.now()
    f_normal_old = create_gallery_folder(lib, "ANormalOld", ["https://example.org/1"], auto_sync=True, cooldown_minutes=15)
    f_normal_old.config["last_auto_sync"] = (now - timedelta(hours=5)).isoformat()
    f_normal_old.save_config()

    f_high_recent = create_gallery_folder(lib, "BHighDue", ["https://example.org/2"], auto_sync=True, cooldown_minutes=15)
    f_high_recent.sync_priority = "high"
    f_high_recent.config["last_auto_sync"] = (now - timedelta(hours=1)).isoformat()
    f_high_recent.save_config()

    f_high_paused = create_gallery_folder(lib, "CHighPaused", ["https://example.org/3"], auto_sync=True, cooldown_minutes=15)
    f_high_paused.sync_priority = "high"
    f_high_paused.set_source_enabled("https://example.org/3", False)

    win = MainWindow(config=cfg)
    started_folders: list[str] = []
    monkeypatch.setattr(win, "start_folder_download", lambda folder, **_kw: started_folders.append(folder.title))

    win._check_auto_sync_due()
    assert started_folders == ["BHighDue"]
    win.close()


def test_source_row_widgets_bulk_dialog_and_priority_ui(qapp, qtbot, tmp_path):
    lib = tmp_path / "SrcUiLib"
    lib.mkdir()
    folder = create_gallery_folder(
        lib,
        "RichSources",
        ["https://www.pixiv.net/users/42", "https://x.com/artist42/media"],
    )

    assert format_relative_check_time(None) == "Nunca verificado"
    assert format_relative_check_time((datetime.now() - timedelta(minutes=12)).isoformat()) == "Há 12 min"

    bulk = BulkAddSourcesDialog()
    qtbot.addWidget(bulk)
    bulk.urls_edit.setPlainText("https://danbooru.donmai.us/posts?tags=test\ninvalid_url\nhttps://danbooru.donmai.us/posts?tags=test")
    assert bulk.valid_urls() == ["https://danbooru.donmai.us/posts?tags=test"]
    assert "1 URL(s) válida(s)" in bulk.lbl_summary.text()
    bulk.close()

    dlg = FolderSettingsDialog(folder)
    qtbot.addWidget(dlg)
    assert dlg.sources_list.count() == 2

    row0 = dlg.sources_list.itemWidget(dlg.sources_list.item(0))
    row1 = dlg.sources_list.itemWidget(dlg.sources_list.item(1))
    assert isinstance(row0, SourceRowWidget)
    assert isinstance(row1, SourceRowWidget)
    assert row0.btn_up.isEnabled() is False
    assert row1.btn_down.isEnabled() is False

    # Move row1 up via button click
    row1.btn_up.click()
    assert [s["url"] for s in folder.sources] == [
        "https://x.com/artist42/media",
        "https://www.pixiv.net/users/42",
    ]

    # Pause top source and ensure single download emits cleanly
    row_top = dlg.sources_list.itemWidget(dlg.sources_list.item(0))
    row_top.btn_toggle.click()
    assert folder.sources[0]["enabled"] is False

    single_reqs: list[str] = []
    dlg.single_url_download_requested.connect(lambda _f, u: single_reqs.append(u))
    row_second = dlg.sources_list.itemWidget(dlg.sources_list.item(1))
    row_second.btn_download_one.click()
    assert single_reqs == ["https://www.pixiv.net/users/42"]

    # Priority combo updates folder sync_priority
    high_idx = dlg.combo_priority.findData("high")
    dlg.combo_priority.setCurrentIndex(high_idx)
    assert folder.sync_priority == "high"
    dlg.close()


def test_compact_source_row_error_tooltip_and_benign_exit0_status(qapp, qtbot, tmp_path):
    lib = tmp_path / "CompactSrcLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "KemonoArtist", ["https://kemono.cr/discord/server/123"])

    # 1. Exit code 0 with non-fatal stderr warning stays OK (not false ERROR)
    dl = GalleryDLDownloader()
    dl.current_folder = folder
    dl.current_url = "https://kemono.cr/discord/server/123"
    dl._url_source_map = {dl.current_url: dl.current_url}
    dl.current_url_errors = ["[error] skipped broken attachment"]
    dl.is_cancelling = False
    dl.batch_file = None
    dl.queue = []
    dl._on_process_finished(0, QtCore.QProcess.ExitStatus.NormalExit)
    assert folder.sources[0]["status"] == "OK"
    assert folder.sources[0].get("last_error", "") == ""

    row_ok = SourceRowWidget(folder.sources[0], index=0, total=1)
    qtbot.addWidget(row_ok)
    assert 56 <= row_ok.height() <= 72
    assert row_ok.lbl_status.isHidden() is True
    assert row_ok.btn_toggle.text() == "Pausar"
    assert row_ok.btn_download_one.text() == "Baixar"
    assert row_ok.btn_open.text() == "Abrir"
    assert row_ok.btn_edit.text() == "Editar"
    assert row_ok.btn_remove.text() == "Remover"

    # 2. Non-zero exit code marks ERROR and records last_error shown in tooltip
    dl.current_folder = folder
    dl.current_url = "https://kemono.cr/discord/server/123"
    dl.current_url_errors = ["[error] HTTP 403 Forbidden"]
    dl.is_cancelling = False
    dl._on_process_finished(1, QtCore.QProcess.ExitStatus.NormalExit)
    assert folder.sources[0]["status"] == "ERROR"
    assert "403 Forbidden" in folder.sources[0]["last_error"]

    row_err = SourceRowWidget(folder.sources[0], index=0, total=1)
    qtbot.addWidget(row_err)
    assert row_err.lbl_status.isHidden() is False
    assert row_err.lbl_status.text() == "Erro"
    assert "403 Forbidden" in row_err.lbl_status.toolTip()
    assert "403 Forbidden" in row_err.lbl_url.toolTip()


def test_source_drag_drop_reorder_and_move_animation(qapp, qtbot, tmp_path):
    from gallery_grabber.ui.source_row_widget import SourceListWidget

    lib = tmp_path / "DndSourcesLib"
    lib.mkdir()
    u1 = "https://kemono.cr/discord/server/100/111"
    u2 = "https://kemono.cr/discord/server/100/222"
    u3 = "https://kemono.cr/discord/server/100/333"
    folder = create_gallery_folder(lib, "DndKemono", [u1, u2, u3])

    assert folder.reorder_sources([u3, u1, u2]) is True
    assert [s["url"] for s in GalleryFolder(folder.path).sources] == [u3, u1, u2]
    assert folder.reorder_sources([u3, u1, u2]) is False  # idempotent when unchanged

    dlg = FolderSettingsDialog(folder)
    qtbot.addWidget(dlg)
    dlg.show()
    qapp.processEvents()

    assert isinstance(dlg.sources_list, SourceListWidget)
    assert dlg.sources_list.dragDropMode() == QtWidgets.QAbstractItemView.DragDropMode.InternalMove
    assert dlg.sources_list.showDropIndicator() is False

    first_row = dlg.sources_list.itemWidget(dlg.sources_list.item(0))
    assert isinstance(first_row, SourceRowWidget)
    assert first_row.lbl_grip.isHidden() is False
    # Compact 2-row labeled buttons must fit inside viewport without clipping "Remover"
    assert first_row.minimumSizeHint().width() <= dlg.sources_list.viewport().width()

    # Single deterministic drop slot between card 0 and card 1 across the entire gap band
    r0 = dlg.sources_list.visualItemRect(dlg.sources_list.item(0))
    r1 = dlg.sources_list.visualItemRect(dlg.sources_list.item(1))
    gap_mid = (r0.bottom() + r1.top()) // 2
    assert dlg.sources_list._compute_drop_row(r0.center().y() + 2) == 1
    assert dlg.sources_list._compute_drop_row(gap_mid) == 1
    assert dlg.sources_list._compute_drop_row(r1.center().y() - 2) == 1

    # Move button triggers slide + highlight feedback and updates order
    row2 = dlg.sources_list.itemWidget(dlg.sources_list.item(2))
    row2.btn_up.click()
    qapp.processEvents()
    assert [s["url"] for s in folder.sources] == [u3, u2, u1]

    # Simulating drag-and-drop reorder preserves SourceRowWidgets and persists new order
    dlg.sources_list.order_changed.emit([u1, u3, u2], u1)
    qapp.processEvents()
    assert [s["url"] for s in folder.sources] == [u1, u3, u2]
    rebuilt_0 = dlg.sources_list.itemWidget(dlg.sources_list.item(0))
    assert isinstance(rebuilt_0, SourceRowWidget)
    assert rebuilt_0.url == u1

    class _DragMoveEv(QtGui.QDragMoveEvent):
        def __init__(self, pos: QtCore.QPoint, owner):
            super().__init__(
                pos,
                QtCore.Qt.DropAction.MoveAction,
                QtCore.QMimeData(),
                QtCore.Qt.MouseButton.LeftButton,
                QtCore.Qt.KeyboardModifier.NoModifier,
            )
            self._owner = owner

        def source(self):
            return self._owner

    class _DropEv(QtGui.QDropEvent):
        def __init__(self, pos: QtCore.QPoint, owner):
            super().__init__(
                QtCore.QPointF(pos),
                QtCore.Qt.DropAction.MoveAction,
                QtCore.QMimeData(),
                QtCore.Qt.MouseButton.LeftButton,
                QtCore.Qt.KeyboardModifier.NoModifier,
            )
            self._owner = owner

        def source(self):
            return self._owner

    # Hovering over a no-op position keeps MoveAction accepted (no red forbidden cursor)
    dlg.sources_list.setCurrentRow(0)
    r0_now = dlg.sources_list.visualItemRect(dlg.sources_list.item(0))
    r2_now = dlg.sources_list.visualItemRect(dlg.sources_list.item(2))
    move_ev = _DragMoveEv(r0_now.center(), dlg.sources_list)
    dlg.sources_list.dragMoveEvent(move_ev)
    assert move_ev.isAccepted() is True
    assert dlg.sources_list._drop_insert_row == -1

    # Dropping in a no-op area keeps all 3 cards intact (never vanishes)
    drop_noop = _DropEv(r0_now.center(), dlg.sources_list)
    dlg.sources_list.dropEvent(drop_noop)
    qapp.processEvents()
    assert dlg.sources_list.count() == 3
    assert [s["url"] for s in folder.sources] == [u1, u3, u2]

    # Dropping at a valid slot moves item 0 to the end and preserves count == 3
    dlg.sources_list.setCurrentRow(0)
    drop_end = _DropEv(QtCore.QPoint(r2_now.center().x(), r2_now.bottom() + 2), dlg.sources_list)
    dlg.sources_list.dropEvent(drop_end)
    qapp.processEvents()
    assert dlg.sources_list.count() == 3
    assert [s["url"] for s in folder.sources] == [u3, u2, u1]
    dlg.close()

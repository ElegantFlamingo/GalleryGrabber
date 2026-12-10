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
    assert row_ok.btn_up.objectName() == "sourceCardIconBtn"
    assert row_ok.btn_open.objectName() == "sourceCardBtn"
    assert row_ok.btn_remove.objectName() == "sourceCardDangerBtn"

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
    assert dlg.sources_list.dragEnabled() is False
    assert (
        dlg.sources_list.verticalScrollMode()
        == QtWidgets.QAbstractItemView.ScrollMode.ScrollPerPixel
    )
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

    # Simulating external signal reorder preserves SourceRowWidgets and persists new order
    dlg.sources_list.order_changed.emit([u1, u3, u2], u1)
    qapp.processEvents()
    assert [s["url"] for s in folder.sources] == [u1, u3, u2]
    rebuilt_0 = dlg.sources_list.itemWidget(dlg.sources_list.item(0))
    assert isinstance(rebuilt_0, SourceRowWidget)
    assert rebuilt_0.url == u1

    def _send_vp_mouse(ev_type: QtCore.QEvent.Type, pt: QtCore.QPoint, btn, buttons) -> None:
        vp = dlg.sources_list.viewport()
        ev = QtGui.QMouseEvent(
            ev_type,
            QtCore.QPointF(pt),
            QtCore.QPointF(vp.mapToGlobal(pt)),
            btn,
            buttons,
            QtCore.Qt.KeyboardModifier.NoModifier,
        )
        qapp.sendEvent(vp, ev)

    # Fluid drag starts anchored at exact click point (no snap to left grip)
    r0_now = dlg.sources_list.visualItemRect(dlg.sources_list.item(0))
    r2_now = dlg.sources_list.visualItemRect(dlg.sources_list.item(2))
    press_pt = QtCore.QPoint(r0_now.center().x() + 40, r0_now.center().y())
    drag_delta = max(12, QtWidgets.QApplication.startDragDistance() + 4)

    _send_vp_mouse(
        QtCore.QEvent.Type.MouseButtonPress,
        press_pt,
        QtCore.Qt.MouseButton.LeftButton,
        QtCore.Qt.MouseButton.LeftButton,
    )
    _send_vp_mouse(
        QtCore.QEvent.Type.MouseMove,
        QtCore.QPoint(press_pt.x(), press_pt.y() + drag_delta),
        QtCore.Qt.MouseButton.NoButton,
        QtCore.Qt.MouseButton.LeftButton,
    )
    assert dlg.sources_list._drag_active is True
    assert dlg.sources_list._app_filter_installed is True
    assert dlg.sources_list._drag_overlay is not None
    cur_row0 = dlg.sources_list.itemWidget(dlg.sources_list.item(0))
    assert dlg.sources_list._drag_overlay.height() == cur_row0.height()
    assert dlg.sources_list._grab_offset_y == press_pt.y() - r0_now.top()
    assert dlg.sources_list._drag_overlay.x() == r0_now.left()
    assert cur_row0.isHidden() is False

    # Dragging above top of card 0 clamps overlay_y >= 0 so top is never clipped
    _send_vp_mouse(
        QtCore.QEvent.Type.MouseMove,
        QtCore.QPoint(press_pt.x(), -20),
        QtCore.Qt.MouseButton.NoButton,
        QtCore.Qt.MouseButton.LeftButton,
    )
    assert dlg.sources_list._drag_overlay.y() >= 0

    # Dropping back on the original slot (no-op) keeps all 3 cards intact & visible
    _send_vp_mouse(
        QtCore.QEvent.Type.MouseButtonRelease,
        press_pt,
        QtCore.Qt.MouseButton.LeftButton,
        QtCore.Qt.MouseButton.NoButton,
    )
    qapp.processEvents()
    assert dlg.sources_list._drag_active is False
    assert dlg.sources_list._app_filter_installed is False
    assert dlg.sources_list.count() == 3
    assert [s["url"] for s in folder.sources] == [u1, u3, u2]
    assert dlg.sources_list.itemWidget(dlg.sources_list.item(0)).isHidden() is False
    assert dlg.sources_list.itemWidget(dlg.sources_list.item(0)).graphicsEffect() is None

    # Starting drag near the bottom button strip does not freeze on grab transfer
    bot_press_pt = QtCore.QPoint(r0_now.center().x(), r0_now.bottom() - 8)
    _send_vp_mouse(
        QtCore.QEvent.Type.MouseButtonPress,
        bot_press_pt,
        QtCore.Qt.MouseButton.LeftButton,
        QtCore.Qt.MouseButton.LeftButton,
    )
    _send_vp_mouse(
        QtCore.QEvent.Type.MouseMove,
        QtCore.QPoint(bot_press_pt.x(), bot_press_pt.y() + drag_delta),
        QtCore.Qt.MouseButton.NoButton,
        QtCore.Qt.MouseButton.LeftButton,
    )
    assert dlg.sources_list._drag_active is True
    assert dlg.sources_list._app_filter_installed is True
    _send_vp_mouse(
        QtCore.QEvent.Type.MouseButtonRelease,
        bot_press_pt,
        QtCore.Qt.MouseButton.LeftButton,
        QtCore.Qt.MouseButton.NoButton,
    )
    qapp.processEvents()
    assert dlg.sources_list._drag_active is False
    assert dlg.sources_list._app_filter_installed is False

    # Dragging card 0 to slot 1, waiting for 130ms shift animation to finish, then back & to slot 2
    r0_now = dlg.sources_list.visualItemRect(dlg.sources_list.item(0))
    r1_now = dlg.sources_list.visualItemRect(dlg.sources_list.item(1))
    r2_now = dlg.sources_list.visualItemRect(dlg.sources_list.item(2))
    press_pt2 = QtCore.QPoint(r0_now.center().x() + 20, r0_now.center().y())
    slot1_pt = QtCore.QPoint(r1_now.center().x(), r1_now.center().y())
    target_pt = QtCore.QPoint(r2_now.center().x(), r2_now.center().y() + 8)
    _send_vp_mouse(
        QtCore.QEvent.Type.MouseButtonPress,
        press_pt2,
        QtCore.Qt.MouseButton.LeftButton,
        QtCore.Qt.MouseButton.LeftButton,
    )
    _send_vp_mouse(
        QtCore.QEvent.Type.MouseMove,
        slot1_pt,
        QtCore.Qt.MouseButton.NoButton,
        QtCore.Qt.MouseButton.LeftButton,
    )
    assert dlg.sources_list._drag_target_row == 1
    qtbot.wait(180)  # allow 130ms QPropertyAnimation to finish naturally before re-triggering
    _send_vp_mouse(
        QtCore.QEvent.Type.MouseMove,
        press_pt2,
        QtCore.Qt.MouseButton.NoButton,
        QtCore.Qt.MouseButton.LeftButton,
    )
    assert dlg.sources_list._drag_target_row == 0
    _send_vp_mouse(
        QtCore.QEvent.Type.MouseMove,
        target_pt,
        QtCore.Qt.MouseButton.NoButton,
        QtCore.Qt.MouseButton.LeftButton,
    )
    assert dlg.sources_list._drag_target_row == 2
    _send_vp_mouse(
        QtCore.QEvent.Type.MouseButtonRelease,
        target_pt,
        QtCore.Qt.MouseButton.LeftButton,
        QtCore.Qt.MouseButton.NoButton,
    )
    qapp.processEvents()
    assert dlg.sources_list._drag_active is False
    assert dlg.sources_list._drag_overlay is None
    assert dlg.sources_list._shift_anims == {}
    assert dlg.sources_list.count() == 3
    assert [s["url"] for s in folder.sources] == [u3, u2, u1]
    dlg.close()


def test_source_pause_preserves_scroll_position(qapp, qtbot, tmp_path):
    lib = tmp_path / "ScrollSourcesLib"
    lib.mkdir()
    urls = [f"https://kemono.cr/discord/server/100/{i}" for i in range(10)]
    folder = create_gallery_folder(lib, "ScrollKemono", urls)

    dlg = FolderSettingsDialog(folder)
    qtbot.addWidget(dlg)
    dlg.show()
    qapp.processEvents()

    vbar = dlg.sources_list.verticalScrollBar()
    assert vbar.maximum() > 0
    vbar.setValue(min(180, vbar.maximum()))
    qapp.processEvents()
    before_scroll = vbar.value()
    assert before_scroll > 0

    card6 = dlg.sources_list.itemWidget(dlg.sources_list.item(6))
    assert isinstance(card6, SourceRowWidget)
    card6.btn_toggle.click()
    qapp.processEvents()
    qtbot.wait(30)

    assert folder.sources[6]["enabled"] is False
    assert dlg.sources_list.verticalScrollBar().value() == before_scroll
    dlg.close()


def test_open_external_url_scheme_validation(qapp, monkeypatch):
    from gallery_grabber.core.system_integration import open_external_url

    opened: list[str] = []
    monkeypatch.setattr(
        QtGui.QDesktopServices,
        "openUrl",
        staticmethod(lambda qurl: opened.append(qurl.toString()) or True),
    )

    assert open_external_url("file:///etc/passwd") is False
    assert open_external_url("javascript:alert(1)") is False
    assert open_external_url("   ") is False
    assert opened == []

    assert open_external_url("https://kemono.cr/discord/server/100") is True
    assert opened == ["https://kemono.cr/discord/server/100"]


def test_favicon_mem_cache_and_verifier_domains(qapp, tmp_path):
    from gallery_grabber.core import auth as auth_mod
    from gallery_grabber.core.verifier import resolve_thumbnail_url

    auth_mod._FAVICON_MEM_CACHE.clear()
    fav_dir = tmp_path / "favicons"
    fav_dir.mkdir()
    img_in = QtGui.QImage(32, 32, QtGui.QImage.Format.Format_ARGB32)
    img_in.fill(QtGui.QColor("#0A84FF"))
    png_path = fav_dir / "kemono.cr.png"
    assert img_in.save(str(png_path), "PNG")

    first = auth_mod.get_or_create_site_favicon("kemono.cr", "Kemono", fav_dir, fetch_remote=False)
    assert not first.isNull()
    assert len(auth_mod._FAVICON_MEM_CACHE) == 1
    second = auth_mod.get_or_create_site_favicon("kemono.cr", "Kemono", fav_dir, fetch_remote=False)
    assert second is first

    assert resolve_thumbnail_url(
        "https://kemono.cr/data/ab/cd/file.png",
        {"path": "/ab/cd/file.png", "extension": "png"},
        "https://kemono.cr/fanbox/user/1",
    ) == "https://img.kemono.cr/thumbnail/data/ab/cd/file.png"
    assert resolve_thumbnail_url(
        "https://coomer.st/data/11/22/file.jpg",
        {"path": "/11/22/file.jpg", "extension": "jpg"},
        "https://coomer.st/onlyfans/user/1",
    ) == "https://img.coomer.st/thumbnail/data/11/22/file.jpg"


def test_tag_counts_cache_and_lightweight_source_reorder(qapp, qtbot, tmp_path, monkeypatch):
    from gallery_grabber.core import database as db_mod

    db_mod._TAG_COUNTS_CACHE.clear()
    lib = tmp_path / "PerfSourcesLib"
    lib.mkdir()
    u1 = "https://kemono.cr/discord/server/100/1"
    u2 = "https://kemono.cr/discord/server/100/2"
    folder = create_gallery_folder(lib, "PerfFolder", [u1, u2])

    folder.db.add_or_update_item(
        archive_key="k1",
        filename="a.jpg",
        relative_path="a.jpg",
        extension=".jpg",
        media_type="image",
        file_size=128,
    )
    with folder.db.get_connection() as conn:
        conn.execute(
            "UPDATE media_items SET tags = ? WHERE archive_key = ?",
            ("alpha, beta", "k1"),
        )

    counts1 = folder.db.get_tag_counts()
    assert dict(counts1) == {"alpha": 1, "beta": 1}
    assert len(db_mod._TAG_COUNTS_CACHE) == 1

    # Second read returns cached list immediately without hitting stale data after mutation
    counts2 = folder.db.get_tag_counts()
    assert counts2 == counts1

    with folder.db.get_connection() as conn:
        conn.execute(
            "UPDATE media_items SET tags = ? WHERE archive_key = ?",
            ("alpha, gamma", "k1"),
        )
    counts3 = folder.db.get_tag_counts()
    assert dict(counts3) == {"alpha": 1, "gamma": 1}

    dlg = FolderSettingsDialog(folder)
    qtbot.addWidget(dlg)
    dlg.show()
    qapp.processEvents()

    def _fail_if_called(*_a, **_kw):
        raise AssertionError("get_tag_counts should not run during source list reorder/toggle")

    monkeypatch.setattr(folder.db, "get_tag_counts", _fail_if_called)

    # Reorder & toggle must stay lightweight (no full _load_folder_state / tag query)
    dlg._on_sources_reordered([u2, u1], u2)
    dlg._on_toggle_url_enabled(u2, False)
    qapp.processEvents()
    assert [s["url"] for s in folder.sources] == [u2, u1]
    assert folder.sources[0]["enabled"] is False
    dlg.close()

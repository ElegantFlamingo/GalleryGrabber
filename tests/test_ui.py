"""
UI tests for GalleryGrabber (running with offscreen QPA platform).
"""

import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import pytest
from pathlib import Path
from PySide6 import QtWidgets, QtCore, QtGui

from gallery_grabber.core.config import AppConfig
from gallery_grabber.core.folder import create_gallery_folder
from gallery_grabber.ui.first_boot import FirstBootDialog
from gallery_grabber.ui.new_folder import COOLDOWN_PRESETS, CooldownComboBox, NewFolderDialog
from gallery_grabber.ui.media_viewer import MediaViewerDialog
from gallery_grabber.ui.main_window import MainWindow
from gallery_grabber.ui.settings_dialog import SettingsDialog
from gallery_grabber.ui.theme import apply_theme, is_dark_theme


@pytest.fixture(scope="session")
def qapp():
    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication([])
    return app


def test_first_boot_dialog(qapp, tmp_path):
    dialog = FirstBootDialog(current_folder=tmp_path)
    assert dialog.get_selected_path() == tmp_path
    assert dialog.confirm_btn.isEnabled() is True


def test_new_folder_dialog_validation(qapp):
    from PySide6 import QtTest
    dialog = NewFolderDialog()
    assert isinstance(dialog.cooldown_spin, CooldownComboBox)
    available_values = [dialog.cooldown_spin.itemData(i) for i in range(dialog.cooldown_spin.count())]
    assert available_values == [m for m, _ in COOLDOWN_PRESETS]
    assert dialog.cooldown_spin.value() == 60
    assert dialog.cooldown_spin.currentText() == "1 hora"

    # Pressing Enter when empty must validate instead of closing/rejecting the dialog
    dialog.show()
    dialog.name_input.setFocus()
    qapp.processEvents()
    dialog.name_input.setText("")
    QtTest.QTest.keyClick(dialog.name_input, QtCore.Qt.Key.Key_Return)
    qapp.processEvents()
    assert dialog.isVisible() is True
    assert "informe um título" in dialog.error_label.text()

    # Arbitrary legacy value snaps to nearest controlled preset
    dialog.cooldown_spin.setValue(50)
    assert dialog.cooldown_spin.value() == 60

    # Valid name + pressing Enter must validate and accept cleanly
    dialog.name_input.setText("Minha Nova Galeria")
    dialog.urls_input.setText("https://danbooru.donmai.us/posts\nhttps://x.com/user")
    dialog.auto_sync_check.setChecked(True)
    dialog.cooldown_spin.setValue(30)
    assert dialog.cooldown_spin.currentText() == "30 minutos"

    QtTest.QTest.keyClick(dialog.name_input, QtCore.Qt.Key.Key_Return)
    qapp.processEvents()
    assert dialog.result() == QtWidgets.QDialog.DialogCode.Accepted
    data = dialog.get_data()
    assert data["title"] == "Minha Nova Galeria"
    assert len(data["urls"]) == 2
    assert data["auto_sync"] is True
    assert data["cooldown_minutes"] == 30
    dialog.close()


def test_media_viewer_dialog(qapp, tmp_path):
    # Create sample images
    img1_path = tmp_path / "test1.png"
    img2_path = tmp_path / "test2.png"
    img = QtGui.QImage(1200, 800, QtGui.QImage.Format.Format_RGB32)
    img.fill(QtGui.QColor("blue"))
    img.save(str(img1_path))
    img.save(str(img2_path))

    items = [
        {"filename": "test1.png", "relative_path": "test1.png", "extension": ".png", "media_type": "image", "file_size": img1_path.stat().st_size},
        {"filename": "test2.png", "relative_path": "test2.png", "extension": ".png", "media_type": "image", "file_size": img2_path.stat().st_size}
    ]

    viewer = MediaViewerDialog(items=items, current_index=0, folder_root=tmp_path)
    assert viewer._video_initialized is False
    assert viewer.player is None
    assert viewer.title_label.text() == "test1.png"
    assert "1 de 2" in viewer.counter_label.text()
    assert viewer.btn_prev.isEnabled() is False
    assert viewer.btn_next.isEnabled() is True

    # Test next item
    viewer.next_item()
    assert viewer.current_index == 1
    assert viewer.title_label.text() == "test2.png"
    assert "2 de 2" in viewer.counter_label.text()
    assert viewer.btn_prev.isEnabled() is True
    assert viewer.btn_next.isEnabled() is False

    viewer.show()
    QtWidgets.QApplication.processEvents()
    viewer.fit_zoom()
    assert viewer.image_view.transform().m11() > 0.1
    assert viewer.image_view.pixmap_item.transformationMode() == QtCore.Qt.TransformationMode.SmoothTransformation

    # Wheel zoom in restores full native resolution pixmap cleanly
    wheel_ev = QtGui.QWheelEvent(
        QtCore.QPointF(100, 100),
        QtCore.QPointF(100, 100),
        QtCore.QPoint(0, 0),
        QtCore.QPoint(0, 120),
        QtCore.Qt.MouseButton.NoButton,
        QtCore.Qt.KeyboardModifier.NoModifier,
        QtCore.Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    viewer.image_view.wheelEvent(wheel_ev)
    assert viewer.image_view._using_fit_pixmap is False
    assert viewer.image_view._zoom == 1.25

    # Arrow keys navigate left/right on images even when shown
    from PySide6 import QtTest
    assert viewer.styleSheet() == ""
    assert viewer.top_bar.objectName() == "dialogHeaderBar"
    QtTest.QTest.keyClick(viewer, QtCore.Qt.Key.Key_Left)
    assert viewer.current_index == 0
    QtTest.QTest.keyClick(viewer, QtCore.Qt.Key.Key_Right)
    assert viewer.current_index == 1
    viewer.close()


def test_media_viewer_video_fallback(qapp, tmp_path):
    vid_path = tmp_path / "video.mp4"
    vid_path.write_bytes(b"\x00\x00\x00\x18ftypmp42")

    items = [
        {"filename": "video.mp4", "relative_path": "video.mp4", "extension": ".mp4", "media_type": "video", "file_size": 24}
    ]

    viewer = MediaViewerDialog(items=items, current_index=0, folder_root=tmp_path)
    assert viewer._video_initialized is True
    assert viewer.title_label.text() == "video.mp4"
    assert viewer.stack.currentIndex() == 2

    # Volume up/down controls via keys and methods
    from PySide6 import QtTest
    assert viewer._volume == 1.0
    QtTest.QTest.keyClick(viewer, QtCore.Qt.Key.Key_Down)
    assert viewer._volume == 0.95
    assert viewer.volume_label.text() == "95%"
    QtTest.QTest.keyClick(viewer, QtCore.Qt.Key.Key_Up)
    assert viewer._volume == 1.0
    assert viewer.volume_label.text() == "100%"

    # Seek relative calls safely without crashing
    viewer.seek_relative(5000)
    viewer.seek_relative(-5000)

    # Speed cycling and loop toggle controls
    assert viewer.btn_speed.text() == "1x"
    viewer.cycle_playback_rate()
    assert viewer._playback_rate == 1.25
    assert viewer.btn_speed.text() == "1.25x"
    for _ in range(5):
        viewer.cycle_playback_rate()
    assert viewer._playback_rate == 1.0
    assert viewer.btn_speed.text() == "1x"

    assert viewer._loop_enabled is True
    assert viewer.btn_loop.isChecked() is True
    viewer.btn_loop.setChecked(False)
    assert viewer._loop_enabled is False
    viewer.btn_loop.setChecked(True)
    assert viewer._loop_enabled is True

    # Verify clicking directly on video surface toggles play/pause (Press + Release)
    toggled = []
    viewer.toggle_play_pause = lambda: toggled.append(True)
    if viewer.video_widget is None:
        viewer.video_widget = QtWidgets.QWidget(viewer)
        viewer.video_widget.installEventFilter(viewer)
    QtTest.QTest.mouseClick(viewer.video_widget, QtCore.Qt.MouseButton.LeftButton)
    assert toggled == [True]

    # Verify click-to-seek and pause-while-scrubbing on SeekableVideoSlider
    from PySide6 import QtGui, QtMultimedia
    from gallery_grabber.ui.media_viewer import SeekableVideoSlider
    from gallery_grabber.ui.inspector import MiniMediaPreviewWidget

    assert isinstance(viewer.time_slider, SeekableVideoSlider)
    viewer.time_slider.setRange(0, 10_000)
    viewer.time_slider.resize(200, 20)
    seek_values = []
    viewer.time_slider.seek_requested.connect(seek_values.append)

    center = QtCore.QPoint(viewer.time_slider.width() // 2, viewer.time_slider.height() // 2)
    QtTest.QTest.mouseClick(
        viewer.time_slider,
        QtCore.Qt.MouseButton.LeftButton,
        QtCore.Qt.KeyboardModifier.NoModifier,
        center,
    )
    assert seek_values
    assert 4000 <= seek_values[-1] <= 6000

    class DummyPlayer:
        def __init__(self):
            self.state = QtMultimedia.QMediaPlayer.PlaybackState.PlayingState
            self.calls = []

        def playbackState(self):
            return self.state

        def pause(self):
            self.calls.append(("pause",))
            self.state = QtMultimedia.QMediaPlayer.PlaybackState.PausedState

        def play(self):
            self.calls.append(("play",))
            self.state = QtMultimedia.QMediaPlayer.PlaybackState.PlayingState

        def setPosition(self, pos: int):
            self.calls.append(("setPosition", pos))

        def duration(self) -> int:
            return 10_000

        def position(self) -> int:
            return 0

        def stop(self) -> None:
            self.calls.append(("stop",))
            self.state = QtMultimedia.QMediaPlayer.PlaybackState.StoppedState

    orig_player = viewer.player
    dummy = DummyPlayer()
    viewer.player = dummy
    QtTest.QTest.mousePress(
        viewer.time_slider,
        QtCore.Qt.MouseButton.LeftButton,
        QtCore.Qt.KeyboardModifier.NoModifier,
        QtCore.QPoint(40, 10),
    )
    assert ("pause",) in dummy.calls
    assert viewer.time_slider.isSliderDown()

    move_evt = QtGui.QMouseEvent(
        QtCore.QEvent.Type.MouseMove,
        QtCore.QPointF(160, 10),
        QtCore.QPointF(160, 10),
        QtCore.Qt.MouseButton.NoButton,
        QtCore.Qt.MouseButton.LeftButton,
        QtCore.Qt.KeyboardModifier.NoModifier,
    )
    QtWidgets.QApplication.sendEvent(viewer.time_slider, move_evt)
    positions = [c[1] for c in dummy.calls if c[0] == "setPosition"]
    assert len(positions) >= 2
    assert positions[-1] > positions[0]

    QtTest.QTest.mouseRelease(
        viewer.time_slider,
        QtCore.Qt.MouseButton.LeftButton,
        QtCore.Qt.KeyboardModifier.NoModifier,
        QtCore.QPoint(160, 10),
    )
    assert dummy.calls[-1] == ("play",)
    assert not viewer.time_slider.isSliderDown()
    viewer.player = orig_player

    mini = MiniMediaPreviewWidget()
    assert isinstance(mini.time_slider, SeekableVideoSlider)
    mini_dummy = DummyPlayer()
    mini._player = mini_dummy
    mini.time_slider.setRange(0, 10_000)
    mini.time_slider.resize(200, 20)
    QtTest.QTest.mousePress(
        mini.time_slider,
        QtCore.Qt.MouseButton.LeftButton,
        QtCore.Qt.KeyboardModifier.NoModifier,
        QtCore.QPoint(60, 10),
    )
    assert ("pause",) in mini_dummy.calls
    QtTest.QTest.mouseRelease(
        mini.time_slider,
        QtCore.Qt.MouseButton.LeftButton,
        QtCore.Qt.KeyboardModifier.NoModifier,
        QtCore.QPoint(120, 10),
    )
    assert mini_dummy.calls[-1] == ("play",)
    mini.close()

    # Verify fallback handler is ready and callable without throwing
    viewer.open_current_in_system_player()
    viewer.close()


def test_main_window_flow(qapp, tmp_path):
    cfg_file = tmp_path / "cfg.json"
    default_dir = tmp_path / "collection"
    default_dir.mkdir()

    config = AppConfig(cfg_file)
    config.default_folder = default_dir

    # Create 1 folder
    f1 = create_gallery_folder(default_dir, "Arte Digital")
    (f1.path / "sample.jpg").write_bytes(b"\xff\xd8\xff" + b"X" * 500)

    win = MainWindow(config=config)
    assert win.config.default_folder == default_dir.resolve()
    assert len(win.folders) == 1

    # Select folder
    win.on_folder_selected(win.folders[0])
    assert win.inspector.current_folder == win.folders[0]
    assert isinstance(win.inspector.spin_cooldown, CooldownComboBox)
    assert win.inspector.spin_cooldown.value() == 60
    win.inspector.sync_toggle.setChecked(True)
    idx_120 = win.inspector.spin_cooldown.findData(120)
    assert idx_120 >= 0
    win.inspector.spin_cooldown.setCurrentIndex(idx_120)
    assert win.folders[0].cooldown_minutes == 120
    assert f1.load_config()["cooldown_minutes"] == 120
    assert win.inspector.lbl_created_at.text().startswith("Criada em:")

    # Add source link via inspector
    f1.add_source("https://example.com/gallery1")
    win.inspector.set_folder(f1)
    assert win.inspector.sources_list.count() == 1

    # Remove source link via inspector
    win.inspector.sources_list.setCurrentRow(0)
    assert win.inspector._get_selected_source_url() == "https://example.com/gallery1"
    f1.remove_source("https://example.com/gallery1")
    win.inspector.set_folder(f1)
    assert win.inspector.sources_list.count() == 0

    # Open folder
    win.on_folder_opened(win.folders[0])
    assert win.current_folder == win.folders[0]
    # Check that breadcrumbs layout has home button + separator + folder label
    assert win.breadcrumb_layout.count() >= 3
    last_widget = win.breadcrumb_layout.itemAt(win.breadcrumb_layout.count() - 1).widget()
    assert last_widget.text() == "Arte Digital"

    # Go home
    win.go_home()
    assert win.current_folder is None
    # Dynamic breadcrumbs are removed, only btn_home remains
    assert win.breadcrumb_layout.count() == 1

    # Test gallery renaming
    monkeypatch_title = "Arte Digital Renomeada"
    f1.title = monkeypatch_title
    win.load_galleries()
    assert win.folders[0].title == monkeypatch_title

    win.close()


def test_stitch_main_window_layout_filters_and_theme_toggle(qapp, tmp_path):
    cfg_file = tmp_path / "cfg_stitch.json"
    default_dir = tmp_path / "collection_stitch"
    default_dir.mkdir()

    config = AppConfig(cfg_file)
    config.default_folder = default_dir
    apply_theme("dark")

    f1 = create_gallery_folder(default_dir, "Sync Galeria", auto_sync=True)
    cover_img = QtGui.QImage(20, 20, QtGui.QImage.Format.Format_RGB32)
    cover_img.fill(QtGui.QColor("#7C6BF2"))
    cover_img.save(str(f1.path / "cover.png"))
    f1.db.sync_disk_files(f1.path)

    f2 = create_gallery_folder(default_dir, "Arquivo Local", auto_sync=False)

    win = MainWindow(config=config)
    assert win.nav_rail is not None
    assert win.nav_rail.isHidden() is True
    assert win.explorer.btn_cut.isHidden() is True
    assert win.explorer.btn_copy.isHidden() is True
    assert win.explorer.btn_paste.isHidden() is True
    assert win.inspector.btn_edit_url.isHidden() is True
    assert win.inspector.btn_remove_url.isHidden() is True
    assert win.status_strip.isHidden() is True
    assert win.btn_theme.isHidden() is True
    assert win.btn_filter_all.text() == "Todas  2"
    assert win.btn_filter_autosync.text() == "Auto-Sync  1"
    assert "2 diretórios" in win.lbl_footer_stats.text()
    assert "1 arquivo" in win.lbl_footer_stats.text()
    assert "1 arquivos" not in win.lbl_footer_stats.text()
    assert not win.lbl_free_space_icon.pixmap().isNull()
    assert ("livres" in win.lbl_free_space.text() or win.lbl_free_space.text() == "--")

    # Test library filter pills + go_home reset
    win.set_library_filter("autosync")
    assert len(win.explorer.displayed_folders) == 1
    assert win.explorer.displayed_folders[0].title == f1.title
    assert win.btn_filter_autosync.isChecked() is True

    win.go_home()
    assert win.library_filter == "all"
    assert win.btn_filter_all.isChecked() is True
    assert win.btn_filter_autosync.isChecked() is False
    assert len(win.explorer.displayed_folders) == 2

    win.set_library_filter("autosync")
    assert len(win.explorer.displayed_folders) == 1

    win.set_library_filter("all")
    assert len(win.explorer.displayed_folders) == 2
    assert win.btn_filter_all.isChecked() is True

    # Test inspector toggle
    initial_hidden = win.inspector.isHidden()
    win.toggle_inspector()
    assert win.inspector.isHidden() is (not initial_hidden)
    assert win.btn_toggle_inspector.isChecked() is (not win.inspector.isHidden())
    win.toggle_inspector()
    assert win.inspector.isHidden() is initial_hidden

    # Test theme toggle + persistence
    assert is_dark_theme() is True
    win.toggle_theme()
    assert is_dark_theme() is False
    assert config.get("theme") == "light"
    assert AppConfig(cfg_file).get("theme") == "light"

    win.toggle_theme()
    assert is_dark_theme() is True
    assert config.get("theme") == "dark"

    # Test SettingsDialog theme selector and tab organization
    emitted_themes = []
    dialog = SettingsDialog(config, parent=win, initial_tab=0)
    assert "Geral" in dialog.tabs.tabText(0)
    assert "Autenticação" in dialog.tabs.tabText(1)
    dialog.theme_changed.connect(emitted_themes.append)
    light_idx = dialog.theme_combo.findData("light")
    assert light_idx >= 0
    dialog.theme_combo.setCurrentIndex(light_idx)
    assert emitted_themes == ["light"]
    assert is_dark_theme() is False
    assert AppConfig(cfg_file).get("theme") == "light"

    # Reset theme to dark
    dark_idx = dialog.theme_combo.findData("dark")
    dialog.theme_combo.setCurrentIndex(dark_idx)
    assert is_dark_theme() is True

    dialog.close()

    # Test outside click dismissal on SettingsDialog
    outside_dlg = SettingsDialog(config, parent=win)
    outside_dlg.show()
    assert outside_dlg.isVisible() is True
    from PySide6 import QtTest

    # Clicks inside the dialog must NOT close it
    QtTest.QTest.mouseClick(outside_dlg.tabs.tabBar(), QtCore.Qt.MouseButton.LeftButton, pos=QtCore.QPoint(10, 10))
    QtWidgets.QApplication.processEvents()
    assert outside_dlg.isVisible() is True

    QtTest.QTest.mouseClick(outside_dlg.path_input, QtCore.Qt.MouseButton.LeftButton)
    QtWidgets.QApplication.processEvents()
    assert outside_dlg.isVisible() is True

    # Click on main window outside dialog closes it
    QtTest.QTest.mouseClick(win, QtCore.Qt.MouseButton.LeftButton, pos=QtCore.QPoint(5, 5))
    QtCore.QCoreApplication.processEvents()
    QtCore.QCoreApplication.processEvents()
    assert outside_dlg.isVisible() is False

    # Test navigation history back / forward buttons
    assert win.btn_back.isEnabled() is False
    assert win.btn_forward.isEnabled() is False
    assert win.address_bar.objectName() == "addressBarFrame"

    win.on_folder_opened(f1)
    assert win.current_folder is not None
    assert win.btn_back.isEnabled() is True
    assert win.btn_forward.isEnabled() is False

    win.btn_back.click()
    assert win.current_folder is None
    assert win.btn_back.isEnabled() is False
    assert win.btn_forward.isEnabled() is True

    win.btn_forward.click()
    assert win.current_folder is not None
    assert win.current_folder.path == f1.path
    assert win.btn_back.isEnabled() is True
    assert win.btn_forward.isEnabled() is False

    win.go_home()
    assert win.current_folder is None

    # Test toggleable search bar
    assert win.btn_toggle_search.isChecked() is False
    assert win.search_box.isHidden() is True

    win.btn_toggle_search.setChecked(True)
    assert win.search_box.isHidden() is False

    win.btn_toggle_search.setChecked(False)
    assert win.search_box.isHidden() is True

    win.close()


def test_mini_media_preview_and_frameless_titlebar(qapp, tmp_path):
    cfg_file = tmp_path / "cfg_preview.json"
    default_dir = tmp_path / "collection_preview"
    default_dir.mkdir()

    config = AppConfig(cfg_file)
    config.default_folder = default_dir

    folder = create_gallery_folder(default_dir, "Preview Galeria")

    # Create sample image, minimal GIF, and dummy mp4
    img_path = folder.path / "photo.png"
    img = QtGui.QImage(64, 64, QtGui.QImage.Format.Format_RGB32)
    img.fill(QtGui.QColor("#7C6BF2"))
    img.save(str(img_path))

    gif_path = folder.path / "anim.gif"
    from PIL import Image
    f_a = Image.new("RGB", (16, 16), "#7C6BF2")
    f_b = Image.new("RGB", (16, 16), "#10B981")
    f_a.save(str(gif_path), save_all=True, append_images=[f_b], loop=0, duration=100)

    vid_path = folder.path / "clip.mp4"
    vid_path.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    folder.db.sync_disk_files(folder.path)

    win = MainWindow(config=config)
    assert bool(win.windowFlags() & QtCore.Qt.WindowType.FramelessWindowHint) is True
    assert win.btn_win_min is not None
    assert win.btn_win_max is not None
    assert win.btn_win_close is not None

    preview = win.inspector.preview_widget
    assert preview._mode == "folder"

    win.on_folder_opened(folder)
    assert preview._mode == "folder"

    items = win.explorer.displayed_items
    by_name = {it["filename"]: it for it in items}

    # Image selection -> image preview
    win.explorer.on_media_clicked(by_name["photo.png"], is_ctrl=False, is_shift=False)
    assert preview._mode == "image"
    assert preview.video_controls.isHidden() is True
    assert preview._current_pixmap is not None

    # GIF selection -> autoplay QMovie
    win.explorer.on_media_clicked(by_name["anim.gif"], is_ctrl=False, is_shift=False)
    assert preview._mode == "gif"
    assert preview._current_movie is not None
    assert preview._current_movie.state() == QtGui.QMovie.MovieState.Running

    # Video selection -> thumbnail + inline controls + overlay play + speed/loop
    win.explorer.on_media_clicked(by_name["clip.mp4"], is_ctrl=False, is_shift=False)
    assert preview._mode == "video"
    assert preview.video_controls.isHidden() is False
    assert preview.btn_overlay_play.isHidden() is False
    assert preview.btn_speed.text() == "1x"
    preview.cycle_playback_rate()
    assert preview._playback_rate == 1.25
    assert preview.btn_speed.text() == "1.25x"
    assert preview._loop_enabled is True
    preview.btn_loop.setChecked(False)
    assert preview._loop_enabled is False

    # Clear selection -> reverts to folder icon
    win.explorer.clear_selection()
    assert preview._mode == "folder"

    # Opening modal from selected item preserves preview selection after modal closes
    win.explorer.on_media_clicked(by_name["photo.png"], is_ctrl=False, is_shift=False)
    assert preview._mode == "image"
    from gallery_grabber.ui import main_window as mw_mod
    orig_exec = mw_mod.MediaViewerDialog.exec
    mw_mod.MediaViewerDialog.exec = lambda self: 0
    try:
        win._on_preview_expand_requested(by_name["photo.png"])
    finally:
        mw_mod.MediaViewerDialog.exec = orig_exec
    assert preview._mode == "image"
    assert preview._current_item is not None
    assert preview._current_item["filename"] == "photo.png"

    # Modal dialogs are non-modal for outside clicks and direct MainWindow close
    from PySide6 import QtTest
    nf_dlg = NewFolderDialog(parent=win)
    assert bool(nf_dlg.windowFlags() & QtCore.Qt.WindowType.FramelessWindowHint) is True
    assert nf_dlg.windowModality() == QtCore.Qt.WindowModality.NonModal
    assert nf_dlg.dialog_header.objectName() == "dialogHeaderBar"
    nf_dlg.show()
    QtWidgets.QApplication.processEvents()
    assert nf_dlg.isVisible() is True
    QtTest.QTest.mouseClick(win, QtCore.Qt.MouseButton.LeftButton, pos=QtCore.QPoint(5, 5))
    QtWidgets.QApplication.processEvents()
    QtWidgets.QApplication.processEvents()
    assert nf_dlg.isVisible() is False

    # Clicking MainWindow's close button while a dialog is open closes both in 1 click
    win.show()
    dlg2 = NewFolderDialog(parent=win)
    dlg2.show()
    QtWidgets.QApplication.processEvents()
    assert win.isVisible() is True
    assert dlg2.isVisible() is True
    QtTest.QTest.mouseClick(win.btn_win_close, QtCore.Qt.MouseButton.LeftButton)
    QtWidgets.QApplication.processEvents()
    QtWidgets.QApplication.processEvents()
    assert dlg2.isVisible() is False
    assert win.isVisible() is False


def test_video_thumbnail_generation_and_worker(qapp, tmp_path):
    import shutil
    import subprocess
    from gallery_grabber.core.thumbnails import (
        ThumbnailWorker,
        generate_video_thumbnail,
        get_thumb_filename,
    )

    thumbs_dir = tmp_path / "thumbs"
    thumbs_dir.mkdir()

    # Dummy invalid mp4 gracefully returns False without creating corrupt 0-byte thumb
    dummy_vid = tmp_path / "broken.mp4"
    dummy_vid.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    dummy_out = thumbs_dir / "broken.jpg"
    assert generate_video_thumbnail(dummy_vid, dummy_out) is False
    assert dummy_out.exists() is False

    # If ffmpeg is available on system, verify real mp4 thumbnail extraction via ThumbnailWorker
    ffmpeg_bin = shutil.which("ffmpeg")
    if ffmpeg_bin:
        import os
        real_vid = tmp_path / "sample.mp4"
        clean_env = {k: v for k, v in os.environ.items() if k != "LD_LIBRARY_PATH"}
        subprocess.run(
            [ffmpeg_bin, "-y", "-f", "lavfi", "-i", "color=c=blue:s=320x240:d=1", "-pix_fmt", "yuv420p", str(real_vid)],
            env=clean_env,
            capture_output=True,
            check=True,
        )
        emitted = []
        worker = ThumbnailWorker("vid_key_1", real_vid, thumbs_dir)
        worker.signals.finished.connect(lambda k, p: emitted.append((k, p)))
        worker.run()

        expected_thumb = thumbs_dir / get_thumb_filename("vid_key_1", "sample.mp4")
        assert expected_thumb.is_file()
        assert expected_thumb.stat().st_size > 0
        assert emitted == [("vid_key_1", str(expected_thumb))]
        pix = QtGui.QPixmap(str(expected_thumb))
        assert not pix.isNull()


def test_inspector_exact_source_url_matching_and_validation(qapp, tmp_path):
    from gallery_grabber.ui.inspector import InspectorPanel

    folder = create_gallery_folder(
        tmp_path,
        "SourcesPrefixTest",
        urls=["https://x.com/artist", "https://x.com/artist/media"],
    )
    insp = InspectorPanel()
    insp.set_folder(folder)

    assert insp.sources_list.count() == 2
    insp.sources_list.setCurrentRow(1)
    assert insp._get_selected_source_url() == "https://x.com/artist/media"

    # Updating status for prefix URL must only modify row 0, leaving row 1 intact
    insp.update_source_status("https://x.com/artist", "ERROR")
    assert "https://x.com/artist/media" in insp.sources_list.item(1).text()
    assert insp.sources_list.item(0).text().startswith("🔴")
    assert not insp.sources_list.item(1).text().startswith("🔴")
    insp.close()


def test_main_window_auto_sync_scheduler_respects_cooldown(qapp, tmp_path):
    from datetime import datetime, timedelta
    from unittest.mock import MagicMock

    default_dir = tmp_path / "library"
    default_dir.mkdir()
    cfg = AppConfig(tmp_path / "settings.json")
    cfg.default_folder = default_dir

    due_folder = create_gallery_folder(
        default_dir,
        "AutoSyncDue",
        urls=["https://x.com/due_artist"],
        auto_sync=True,
        cooldown_minutes=30,
    )
    due_folder.config["last_auto_sync"] = (datetime.now() - timedelta(minutes=35)).isoformat()
    due_folder.save_config()

    recent_folder = create_gallery_folder(
        default_dir,
        "AutoSyncRecent",
        urls=["https://x.com/recent_artist"],
        auto_sync=True,
        cooldown_minutes=60,
    )
    recent_folder.config["last_auto_sync"] = (datetime.now() - timedelta(minutes=10)).isoformat()
    recent_folder.save_config()

    win = MainWindow(config=cfg)
    win.downloader.start_download = MagicMock()

    win._check_auto_sync_due()
    win.downloader.start_download.assert_called_once()
    called_folder = win.downloader.start_download.call_args.args[0]
    assert called_folder.path == due_folder.path

    # Second tick immediately after must NOT trigger either folder again
    win.downloader.start_download.reset_mock()
    win._check_auto_sync_due()
    win.downloader.start_download.assert_not_called()

    win.close()


def test_organization_mode_persistence_ui_and_live_subfolder_card(qapp, tmp_path):
    from gallery_grabber.ui.folder_view import FolderExplorerWidget
    from gallery_grabber.ui.inspector import InspectorPanel

    # 1. NewFolderDialog hides organization selector until a chapter-capable URL is entered
    dlg = NewFolderDialog()
    assert dlg.org_combo.value() == "auto"
    assert dlg.org_container.isHidden() is True

    dlg.urls_input.setText("https://x.com/artist")
    assert dlg.org_container.isHidden() is True

    dlg.name_input.setText("Solo Leveling")
    dlg.urls_input.setText("https://mangafire.to/manga/solo-leveling.3046")
    assert dlg.org_container.isHidden() is False
    dlg.org_combo.setValue("series_chapter")
    dlg.validate_and_accept()
    data = dlg.get_data()
    assert data["organization_mode"] == "series_chapter"

    # 2. create_gallery_folder persists organization_mode and InspectorPanel shows/hides selector by site type
    folder = create_gallery_folder(
        tmp_path,
        data["title"],
        urls=data["urls"],
        organization_mode=data["organization_mode"],
    )
    assert folder.organization_mode == "series_chapter"

    twitter_folder = create_gallery_folder(
        tmp_path,
        "TwitterArtist",
        urls=["https://x.com/artist"],
    )

    insp = InspectorPanel()
    insp.set_folder(twitter_folder)
    assert insp.org_container.isHidden() is True
    assert insp.combo_org.isEnabled() is False

    insp.set_folder(folder)
    assert insp.org_container.isHidden() is False
    assert insp.combo_org.isEnabled() is True
    assert insp.combo_org.value() == "series_chapter"
    insp.combo_org.setValue("flat")
    assert folder.organization_mode == "flat"
    assert folder.load_config()["organization_mode"] == "flat"
    insp.set_folder(None)
    assert insp.org_container.isHidden() is True
    assert insp.combo_org.isEnabled() is False
    insp.close()

    # 3. Downloading a file into Cap. 001/ appends RealSubfolderCard('Cap. 001') live in Explorer root
    explorer = FolderExplorerWidget(QtCore.QThreadPool.globalInstance())
    explorer.show_folder_contents(folder)
    assert "Cap. 001" not in explorer.subfolder_cards

    cap_dir = folder.path / "Cap. 001"
    cap_dir.mkdir()
    page1 = cap_dir / "mangafire_m1_c001_p001_image.png"
    img = QtGui.QImage(16, 16, QtGui.QImage.Format.Format_RGB32)
    img.fill(QtGui.QColor("#7C6BF2"))
    img.save(str(page1))

    explorer.add_single_media_item({
        "archive_key": "k_cap1_p1",
        "filename": page1.name,
        "relative_path": f"Cap. 001/{page1.name}",
        "extension": ".png",
        "media_type": "image",
        "file_size": page1.stat().st_size,
    })
    assert "Cap. 001" in explorer.subfolder_cards
    assert len(explorer.displayed_items) == 0
    explorer.close()


def test_twitter_category_options_persistence_and_downloader_expansion(qapp, tmp_path, monkeypatch):
    from gallery_grabber.core.downloader import GalleryDLDownloader
    from gallery_grabber.core.gdl_bootstrap import (
        any_url_is_twitter_account,
        expand_twitter_urls_with_categories,
        is_twitter_account_url,
    )
    from gallery_grabber.ui.inspector import InspectorPanel

    # 1. URL detection & expansion helpers
    assert is_twitter_account_url("https://x.com/WildFire78329") is True
    assert is_twitter_account_url("https://twitter.com/artist/with_replies") is True
    assert is_twitter_account_url("https://x.com/artist/status/12345") is False
    assert any_url_is_twitter_account(["https://www.pixiv.net/users/123"]) is False
    assert any_url_is_twitter_account(["https://x.com/WildFire78329"]) is True

    expanded = expand_twitter_urls_with_categories(
        ["https://x.com/WildFire78329"],
        mode="custom",
        categories=["media", "tweets"],
        organize_by_category=True,
    )
    assert expanded == [
        ("https://x.com/WildFire78329/media", "Mídia"),
        ("https://x.com/WildFire78329/tweets", "Posts"),
    ]

    expanded_auto = expand_twitter_urls_with_categories(
        ["https://x.com/WildFire78329"],
        mode="all",
        organize_by_category=True,
    )
    assert expanded_auto == [
        ("https://x.com/WildFire78329/media", "Mídia"),
        ("https://x.com/WildFire78329/tweets", "Posts"),
    ]

    # 2. NewFolderDialog shows Twitter options only for Twitter account URLs
    dlg = NewFolderDialog()
    dlg.name_input.setText("WildFire")
    dlg.urls_input.setText("https://www.pixiv.net/users/123")
    assert dlg.twitter_options.isHidden() is True

    dlg.urls_input.setText("https://x.com/WildFire78329")
    assert dlg.twitter_options.isHidden() is False
    dlg.twitter_options.set_state(
        mode="custom",
        categories=["media"],
        organize_by_category=True,
    )
    dlg.validate_and_accept()
    data = dlg.get_data()
    assert data["twitter_download_mode"] == "custom"
    assert data["twitter_categories"] == ["media"]
    assert data["twitter_organize_by_category"] is True

    # 3. Folder persistence & InspectorPanel sync
    tw_folder = create_gallery_folder(
        tmp_path,
        data["title"],
        urls=data["urls"],
        twitter_download_mode=data["twitter_download_mode"],
        twitter_categories=data["twitter_categories"],
        twitter_organize_by_category=data["twitter_organize_by_category"],
    )
    assert tw_folder.twitter_download_mode == "custom"
    assert tw_folder.twitter_categories == ["media"]
    assert tw_folder.twitter_organize_by_category is True

    non_tw = create_gallery_folder(tmp_path, "PixivArtist", urls=["https://www.pixiv.net/users/123"])
    insp = InspectorPanel()
    insp.set_folder(non_tw)
    assert insp.twitter_options.isHidden() is True

    insp.set_folder(tw_folder)
    assert insp.twitter_options.isHidden() is False
    assert set(insp.twitter_options.category_checks.keys()) == {"media", "tweets"}
    assert insp.twitter_options.minimumSizeHint().width() <= 300
    assert insp.twitter_options.mode() == "custom"
    assert insp.twitter_options.selected_categories() == ["media"]
    assert insp.twitter_options.organize_by_category() is True
    assert insp.twitter_options.chk_organize.text() == "Separar em subpastas por categoria"
    assert "rate limit" in insp.btn_rescan.toolTip().lower()
    insp.twitter_options.category_checks["tweets"].setChecked(True)
    assert "tweets" in tw_folder.twitter_categories
    insp.close()

    # ScanProgressDialog renders warning label when provided
    from gallery_grabber.ui.scan_progress_dialog import ScanProgressDialog
    warn_dlg = ScanProgressDialog(warning_text="Aviso de rate limit")
    assert warn_dlg.lbl_warning.isHidden() is False
    assert "rate limit" in warn_dlg.lbl_warning.text().lower()
    warn_dlg.close()

    # 4. Downloader expands Twitter account URL into selected categories & creates category subdirs
    dl = GalleryDLDownloader()
    monkeypatch.setattr(dl, "process_next_url", lambda: None)
    dl.start_download(tw_folder)
    assert dl.queue == [
        "https://x.com/WildFire78329/media",
        "https://x.com/WildFire78329/tweets",
    ]
    assert dl._url_subdir_map["https://x.com/WildFire78329/media"] == "Mídia"
    assert dl._url_subdir_map["https://x.com/WildFire78329/tweets"] == "Posts"

    # 5. Auto mode with organize_by_category preserves _gg_twitter_cat_dir across _transform_tweet
    import subprocess
    import sys
    check_script = f"""
from gallery_dl import config, path, extractor
from gallery_grabber.core.gdl_bootstrap import apply_gallery_dl_patches
apply_gallery_dl_patches()
config.set(("extractor",), "base-directory", {str(tmp_path / "auto_out")!r})
config.set(("extractor",), "directory", ["{{_gg_twitter_cat_dir:?//}}"])
extr = extractor.find("https://x.com/WildFire78329/media")
extr.initialize()
extr._transform_user = lambda u: {{"name": "WildFire78329", "id": 1}}
fake_tweet = {{"rest_id": "99", "_gg_twitter_cat_dir": "Mídia", "user": {{"rest_id": "1"}}, "views": {{"count": "0"}}, "legacy": {{"id_str": "99", "conversation_id_str": "99", "user_id_str": "1", "full_text": "hi", "lang": "en", "entities": {{}}, "favorite_count": 0, "retweet_count": 0, "reply_count": 0, "quote_count": 0, "bookmark_count": 0, "created_at": "Tue Nov 24 12:00:00 +0000 2026"}}}}
tdata = extr._transform_tweet(fake_tweet)
assert tdata.get("_gg_twitter_cat_dir") == "Mídia"
pf = path.PathFormat(extr)
pf.set_directory(tdata)
assert pf.directory.rstrip("/").endswith("Mídia")
"""
    subprocess.run([sys.executable, "-c", check_script], check=True)


def test_ui_ux_polish_regressions(qapp, tmp_path):
    from gallery_grabber.ui.inspector import InspectorPanel
    from gallery_grabber.ui.folder_view import FolderExplorerWidget, format_file_count
    from gallery_grabber.core.config import AppConfig

    assert format_file_count(1) == "1 arquivo"
    assert format_file_count(0) == "0 arquivos"
    assert format_file_count(3) == "3 arquivos"

    fb = FirstBootDialog(current_folder=tmp_path)
    assert "/home/usuario/Galerias" in fb.path_input.placeholderText()
    assert "/var/mnt/" not in fb.path_input.placeholderText()
    fb.close()

    apply_theme("dark")
    dark_qss = qapp.styleSheet()
    assert "gallerygrabber_qss_icons" in dark_qss
    assert ".svg" in dark_qss
    assert "QCheckBox::indicator:checked" in dark_qss
    assert "QComboBox::down-arrow" in dark_qss
    assert "#0A84FF" in dark_qss
    assert "#badgeWarning" in dark_qss
    assert "#statusSuccess" in dark_qss

    vid_path = tmp_path / "clip.mp4"
    vid_path.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    mv = MediaViewerDialog(
        [{"archive_key": "vid1", "filename": "clip.mp4", "media_type": "video", "relative_path": "clip.mp4", "extension": ".mp4", "file_size": 12}],
        0,
        folder_root=tmp_path,
    )
    assert mv.fit_btn.isHidden() is True
    assert "Reproduzir" in mv.play_btn.toolTip()
    mv.close()

    folder = create_gallery_folder(tmp_path, "Vazia")
    explorer = FolderExplorerWidget(QtCore.QThreadPool.globalInstance())
    explorer.show_folder_contents(folder)
    assert explorer.empty_state_label is not None
    assert explorer.btn_delete.isEnabled() is False
    assert explorer.btn_delete.text() == "Excluir"
    img_path = folder.path / "img1.png"
    QtGui.QImage(16, 16, QtGui.QImage.Format.Format_ARGB32).save(str(img_path))
    explorer.show_folder_contents(folder, sync_disk=True)
    assert explorer.empty_state_label is None
    explorer.select_all()
    assert explorer.btn_delete.isEnabled() is True
    assert explorer.btn_delete.text() == "Excluir (1)"
    explorer.clear_selection()
    assert explorer.btn_delete.isEnabled() is False
    assert explorer.btn_delete.text() == "Excluir"
    explorer.close()

    insp = InspectorPanel()
    assert insp._legacy_log_container.isHidden() is True
    assert insp.btn_open_queue.isHidden() is False
    assert insp.log_output.isHidden() is False
    insp.btn_toggle_log.click()
    assert insp.log_output.isHidden() is True
    insp.btn_toggle_log.click()
    assert insp.log_output.isHidden() is False
    insp.close()

    cfg_path = tmp_path / "cfg_polish.json"
    cfg = AppConfig(cfg_path)
    cfg.default_folder = tmp_path
    win = MainWindow(config=cfg)
    assert win.search_input.isClearButtonEnabled() is True
    win.close()


def test_redesign_inspector_tabs_and_new_folder_live_hints(qapp, tmp_path):
    from gallery_grabber.ui.inspector import InspectorPanel

    # 1. InspectorPanel 2-tab layout, adaptive preview height & clean QScrollArea
    insp = InspectorPanel()
    assert insp.inspector_tabs.count() == 2
    assert insp.inspector_tabs.tabText(0) == "Geral"
    assert insp.inspector_tabs.tabText(1) == "Opções"
    scrolls = insp.inspector_tabs.findChildren(QtWidgets.QScrollArea, "transparentScroll")
    assert len(scrolls) == 1
    assert scrolls[0].styleSheet() == ""

    folder = create_gallery_folder(
        tmp_path,
        "TwitterCreator",
        urls=["https://x.com/WildFire78329"],
        auto_sync=False,
        twitter_download_mode="all",
    )
    img_path = folder.path / "sample.png"
    QtGui.QImage(32, 32, QtGui.QImage.Format.Format_ARGB32).save(str(img_path))
    folder.db.sync_disk_files(folder.path)
    items = [dict(r) for r in folder.db.get_items(status="PRESENT")]
    assert len(items) == 1

    insp.set_folder(folder)
    assert insp.preview_widget.height() == 74
    assert insp.cooldown_container.isHidden() is True
    assert insp.twitter_options.isHidden() is False
    assert insp.twitter_options.categories_box.isHidden() is True

    insp.sync_toggle.setChecked(True)
    assert insp.cooldown_container.isHidden() is False

    insp.twitter_options.set_state(mode="custom", categories=["media"])
    assert insp.twitter_options.categories_box.isHidden() is False

    insp.preview_media(items[0])
    assert insp.preview_widget.height() == 220

    insp.clear_media_preview()
    assert insp.preview_widget.height() == 74
    insp.close()

    # 2. NewFolderDialog hero/chips/suggestion/adaptive options
    dlg = NewFolderDialog()
    assert dlg.error_label.isHidden() is True
    assert dlg.btn_suggest_name.isHidden() is True
    assert dlg.cooldown_container.isHidden() is True

    dlg.urls_input.setPlainText("https://x.com/WildFire78329\nnot-a-valid-url")
    chips = [
        lbl.text()
        for lbl in dlg.providers_container.findChildren(QtWidgets.QLabel)
        if lbl.objectName() in ("providerChip", "badgeWarning")
    ]
    assert "X / Twitter" in chips
    assert "1 link inválido" in chips
    assert dlg.twitter_options.isHidden() is False
    assert dlg.btn_suggest_name.isHidden() is False
    assert "WildFire78329" in dlg.btn_suggest_name.text()

    dlg.btn_suggest_name.click()
    assert dlg.name_input.text() == "WildFire78329"
    assert dlg.btn_suggest_name.isHidden() is True

    dlg.auto_sync_check.setChecked(True)
    assert dlg.cooldown_container.isHidden() is False

    dlg.validate_and_accept()
    assert dlg.error_label.isHidden() is False
    dlg.close()

    # 3. MainWindow splitter must allow resizing InspectorPanel without collapsing it
    cfg_file = tmp_path / "cfg_splitter.json"
    cfg = AppConfig(cfg_file)
    cfg.default_folder = tmp_path
    win = MainWindow(config=cfg)
    assert win.splitter.childrenCollapsible() is False
    assert win.splitter.isCollapsible(0) is False
    assert win.splitter.isCollapsible(1) is False
    assert win.inspector.minimumWidth() == 280
    assert win.inspector.maximumWidth() == 560
    win.close()


def _wait_view(qapp, cond, timeout: float = 3.0) -> None:
    import time

    deadline = time.monotonic() + timeout
    while not cond() and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)


def test_phase1_eagle_sidebar_and_workspace_views(qapp, tmp_path):
    cfg_file = tmp_path / "cfg_phase1.json"
    default_dir = tmp_path / "collection_phase1"
    default_dir.mkdir()

    config = AppConfig(cfg_file)
    config.default_folder = default_dir

    f1 = create_gallery_folder(default_dir, "AlphaGallery", auto_sync=True)
    img_path = f1.path / "recent1.png"
    img = QtGui.QImage(48, 48, QtGui.QImage.Format.Format_ARGB32)
    img.fill(QtGui.QColor("#7C6BF2"))
    img.save(str(img_path))
    f1.db.sync_disk_files(f1.path)

    f2 = create_gallery_folder(default_dir, "BetaGallery", auto_sync=False)

    win = MainWindow(config=config)
    assert win.left_sidebar.isHidden() is False
    assert win.btn_settings.isHidden() is True
    assert win.left_sidebar.btn_settings.isHidden() is False
    assert win.library_home_container.isHidden() is True
    assert win.btn_toggle_sidebar.isChecked() is True

    from gallery_grabber.ui.theme import get_accent_color
    assert get_accent_color("dark") == "#0A84FF"
    assert get_accent_color("light") == "#007AFF"
    assert win.workspace_stack.count() == 5
    assert win.workspace_stack.currentIndex() == 0
    assert "Biblioteca (2)" in win.left_sidebar.btn_all.text()
    assert "Auto-Sync (1)" in win.left_sidebar.btn_autosync.text()
    assert len(win.left_sidebar._folder_buttons) == 2

    # Toggle sidebar collapse & restore
    win.toggle_sidebar()
    assert win.left_sidebar.isHidden() is True
    assert win.btn_toggle_sidebar.isChecked() is False
    win.toggle_sidebar()
    assert win.left_sidebar.isHidden() is False
    assert win.btn_toggle_sidebar.isChecked() is True

    # Switch workspace views via sidebar
    win.switch_workspace_view("feed")
    assert win.workspace_stack.currentWidget() is win.feed_view
    _wait_view(qapp, lambda: len(win.feed_view._entries) == 1)
    assert len(win.feed_view._entries) == 1
    assert win.feed_view._entries[0][1]["filename"] == "recent1.png"

    win.switch_workspace_view("favorites")
    assert win.workspace_stack.currentWidget() is win.favorites_view

    win.switch_workspace_view("library")
    assert win.workspace_stack.currentIndex() == 0
    win.inspector.btn_open_queue.click()
    assert win.workspace_stack.currentWidget() is win.queue_view
    win.queue_view.set_status("Baixando 1/1...", active=True)
    assert win.queue_view.btn_stop.isHidden() is False
    win.queue_view.set_status("Status: Ocioso", active=False)
    assert win.queue_view.btn_stop.isHidden() is True

    # Open folder directly from sidebar click returns to explorer workspace
    win.left_sidebar._folder_buttons[1].click()
    assert win.workspace_stack.currentIndex() == 0
    assert win.current_folder is not None
    assert win.current_folder.path == f2.path

    # Theme refresh updates sidebar & views cleanly
    win.toggle_theme()
    assert is_dark_theme() is False
    win.toggle_theme()
    assert is_dark_theme() is True
    win.close()


def test_option1_single_sidebar_folder_settings_and_deselect(qapp, tmp_path, monkeypatch):
    from PySide6 import QtTest
    from gallery_grabber.ui import main_window as mw_mod
    from gallery_grabber.ui.folder_settings_dialog import FolderSettingsDialog

    monkeypatch.setattr(FolderSettingsDialog, "exec", lambda self: 0)
    monkeypatch.setattr(mw_mod.MediaViewerDialog, "exec", lambda self: 0)

    cfg_file = tmp_path / "cfg_opt1.json"
    default_dir = tmp_path / "collection_opt1"
    default_dir.mkdir()

    config = AppConfig(cfg_file)
    config.default_folder = default_dir

    f1 = create_gallery_folder(
        default_dir,
        "OneGallery",
        urls=["https://x.com/WildFire78329"],
        auto_sync=False,
    )
    img_path = f1.path / "photo1.png"
    QtGui.QImage(32, 32, QtGui.QImage.Format.Format_ARGB32).save(str(img_path))
    f1.db.sync_disk_files(f1.path)

    win = MainWindow(config=config)
    win.resize(1100, 740)
    win.show()
    qapp.processEvents()

    # 1. Option 1 keeps right inspector hidden by default & nothing auto-selected on Home
    assert win.inspector.isHidden() is True
    assert win.btn_toggle_inspector.isChecked() is False
    assert win.inspector.current_folder is None

    # 2. Selecting folder, then clicking outside card on Home deselects it
    assert len(win.explorer.folder_cards) == 1
    card = win.explorer.folder_cards[0]
    win.on_folder_selected(f1)
    assert win.inspector.current_folder == f1

    empty_pt = QtCore.QPoint(win.explorer.grid_container.width() - 10, win.explorer.grid_container.height() - 10)
    QtTest.QTest.mouseClick(win.explorer.grid_container, QtCore.Qt.MouseButton.LeftButton, pos=empty_pt)
    qapp.processEvents()
    assert win.inspector.current_folder is None
    assert card.cover_canvas._selected is False

    # 3. Hover gear button on FolderCard emits settings_requested
    settings_hits = []
    win.explorer.gallery_settings_requested.connect(settings_hits.append)
    card.btn_settings.click()
    assert len(settings_hits) == 1 and settings_hits[0].path == f1.path

    # 4. In-folder toolbar exposes Baixar + Configurar and Space opens Quick Look
    win.on_folder_opened(f1)
    assert win.explorer.btn_folder_download.isHidden() is False
    assert win.explorer.btn_folder_settings.isHidden() is False

    opened_items = []
    win.explorer.media_item_opened.connect(lambda lst, idx: opened_items.append((len(lst), idx)))
    win.explorer.select_all()
    QtTest.QTest.keyClick(win.explorer, QtCore.Qt.Key.Key_Space)
    qapp.processEvents()
    assert opened_items == [(1, 0)]

    # 5. FolderSettingsDialog allows editing folder options and triggering downloads
    dlg = FolderSettingsDialog(f1, parent=win)
    assert f1.title in dlg.lbl_title.text()
    assert dlg.sources_list.count() == 1
    assert dlg.cooldown_container.isHidden() is True
    dlg.sync_toggle.setChecked(True)
    assert dlg.cooldown_container.isHidden() is False
    assert f1.auto_sync_enabled is True
    assert dlg.twitter_options.isHidden() is False

    dl_reqs = []
    dlg.download_requested.connect(dl_reqs.append)
    dlg.btn_download.click()
    assert dl_reqs == [f1]
    dlg.close()
    win.close()


def test_icon_size_presets_ctrl_wheel_and_feed_multicolumn(qapp, tmp_path):
    from gallery_grabber.ui.folder_view import ICON_SIZE_PRESETS

    cfg_file = tmp_path / "cfg_grid.json"
    default_dir = tmp_path / "collection_grid"
    default_dir.mkdir()

    config = AppConfig(cfg_file)
    config.default_folder = default_dir

    folder = create_gallery_folder(default_dir, "GridFolder")
    for i in range(6):
        img_p = folder.path / f"img_{i}.png"
        QtGui.QImage(24, 24, QtGui.QImage.Format.Format_ARGB32).save(str(img_p))
    folder.db.sync_disk_files(folder.path)

    win = MainWindow(config=config)
    win.resize(1120, 740)
    win.show()
    qapp.processEvents()

    # 1. Novidades feed must arrange across multiple columns (never stuck in 1 column)
    win.switch_workspace_view("feed")
    _wait_view(qapp, lambda: len(win.feed_view._cards) > 0)
    cols_used = {
        win.feed_view._grid.getItemPosition(i)[1]
        for i in range(win.feed_view._grid.count())
    }
    assert max(cols_used) >= 2

    # 2. Inside folder: slider is hidden, P/M/G presets fit width, Ctrl+Wheel steps size & re-clicking M resets
    win.on_folder_opened(folder)
    qapp.processEvents()
    exp = win.explorer
    assert exp.slider_card_size.isHidden() is True
    assert exp.btn_size_small.isHidden() is False
    assert exp.btn_size_medium.isHidden() is False
    assert exp.btn_size_large.isHidden() is False

    exp.btn_size_large.click()
    qapp.processEvents()
    assert exp.target_card_width == ICON_SIZE_PRESETS["large"]
    assert exp.btn_size_large.isChecked() is True
    large_fitted = exp.card_width

    # Ctrl+Wheel zooms smoothly without leaving edge gap
    wheel_ev = QtGui.QWheelEvent(
        QtCore.QPointF(50, 50),
        QtCore.QPointF(50, 50),
        QtCore.QPoint(0, 0),
        QtCore.QPoint(0, -120),
        QtCore.Qt.MouseButton.NoButton,
        QtCore.Qt.KeyboardModifier.ControlModifier,
        QtCore.Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    exp.eventFilter(exp.scroll.viewport(), wheel_ev)
    assert exp.target_card_width == ICON_SIZE_PRESETS["large"] - 16
    assert exp.btn_size_large.isChecked() is False

    # Re-clicking preset button snaps back cleanly even if clicked again when checked
    exp.btn_size_small.click()
    assert exp.target_card_width == ICON_SIZE_PRESETS["small"]
    assert exp.card_width < large_fitted
    exp.eventFilter(exp.scroll.viewport(), wheel_ev)
    assert exp.target_card_width == ICON_SIZE_PRESETS["small"] - 16
    exp.btn_size_small.click()
    assert exp.target_card_width == ICON_SIZE_PRESETS["small"]
    assert exp.btn_size_small.isChecked() is True

    win.close()


def test_sidebar_queue_indicator_sync_icon_and_feed_ext_badge(qapp, tmp_path):
    """Verify hidden inspector toggle & Auto-Sync nav, folder sync icon, active Queue dot, and Novidades .EXT badge."""
    from gallery_grabber.ui.folder_view import FolderCard

    root_dir = tmp_path / "galerias"
    root_dir.mkdir(parents=True, exist_ok=True)

    folder_sync = create_gallery_folder(root_dir, "PastaSync")
    folder_sync.config["auto_sync_enabled"] = True
    folder_sync.config["cooldown_minutes"] = 15
    folder_sync.save_config()
    img_p = folder_sync.path / "foto_teste.png"
    QtGui.QImage(24, 24, QtGui.QImage.Format.Format_ARGB32).save(str(img_p))
    folder_sync.db.sync_disk_files(folder_sync.path)

    folder_plain = create_gallery_folder(root_dir, "PastaSimples")
    folder_plain.config["auto_sync_enabled"] = False
    folder_plain.save_config()

    cfg_path = tmp_path / "config.json"
    cfg = AppConfig(cfg_path)
    cfg.default_folder = root_dir

    win = MainWindow(config=cfg)

    # 1. Right-side inspector toggle & Auto-Sync nav item are hidden
    assert win.btn_toggle_inspector.isHidden() is True
    assert win.left_sidebar.btn_autosync.isHidden() is True

    # 2. FolderCard renders compact circular sync icon badge only when auto-sync is enabled
    card_sync = FolderCard(folder_sync)
    assert card_sync.sync_icon_badge is not None
    assert not card_sync.sync_icon_badge.pixmap().isNull()
    assert "15 min" in card_sync.sync_icon_badge.toolTip()

    card_plain = FolderCard(folder_plain)
    assert card_plain.sync_icon_badge is None

    # 3. Queue nav item indicates active work and clears cleanly
    win.left_sidebar.set_queue_active(True, "Baixando PastaSync...")
    assert "●" in win.left_sidebar.btn_queue.text()
    assert win.left_sidebar.btn_queue.toolTip() == "Baixando PastaSync..."
    win.left_sidebar.set_queue_active(False)
    assert win.left_sidebar.btn_queue.text() == "Fila"

    # 4. Novidades cards include .EXT badge and folder + size metadata
    win.switch_workspace_view("feed")
    _wait_view(qapp, lambda: len(win.feed_view._cards) == 1)
    assert len(win.feed_view._cards) == 1
    feed_card = win.feed_view._cards[0]
    assert feed_card.ext_badge.isHidden() is False
    assert feed_card.ext_badge.text() == ".PNG"
    assert "PastaSync" in feed_card.sub_lbl.text()
    assert "B" in feed_card.sub_lbl.text()

    win.close()


def test_skeleton_cards_external_folder_drop_and_responsive_toolbar(qapp, tmp_path, monkeypatch):
    """Verify skeleton cards replace add buttons, external folders link & unlink safely, and toolbar compacts when narrow."""
    root_dir = tmp_path / "galerias"
    root_dir.mkdir(parents=True, exist_ok=True)
    ext_dir = tmp_path / "PastaSistema"
    ext_dir.mkdir()
    sample_file = ext_dir / "foto_ext.png"
    QtGui.QImage(24, 24, QtGui.QImage.Format.Format_ARGB32).save(str(sample_file))

    cfg = AppConfig(tmp_path / "config_skel.json")
    cfg.default_folder = root_dir

    win = MainWindow(config=cfg)
    win.resize(1100, 720)
    win.show()
    qapp.processEvents()

    # 1. Sidebar Nova Pasta button hidden; Biblioteca shows SkeletonFolderCard even when empty
    assert win.left_sidebar.btn_new_folder.isHidden() is True
    assert win.explorer.add_folder_card is not None
    assert win.explorer.add_folder_card.title_lbl.text() == "Adicionar Pasta"
    assert len(win.explorer.folder_cards) == 0

    # 2. Dropping/linking an external OS directory links it in place and indexes existing media
    win.link_dropped_folders([ext_dir])
    qapp.processEvents()
    assert len(win.explorer.folder_cards) == 1
    assert win.explorer.folder_cards[0].folder.path == ext_dir.resolve()
    assert win.explorer.folder_cards[0].folder.db.get_stats()["total_files"] == 1

    # 3. Inside folder: Nova Subpasta skeleton card is shown while toolbar btn_new_subfolder is hidden
    linked_folder = win.explorer.folder_cards[0].folder
    win.on_folder_opened(linked_folder)
    qapp.processEvents()
    assert win.explorer.btn_new_subfolder.isHidden() is True
    assert win.explorer.add_subfolder_card is not None
    assert win.explorer.add_subfolder_card.title_lbl.text() == "Nova Subpasta"

    # 4. Narrow window activates compact controls bar; wide window restores labels
    win.resize(620, 600)
    qapp.processEvents()
    win.explorer._update_controls_bar_density()
    assert win.explorer.lbl_sort.isHidden() is True
    assert win.explorer.btn_folder_download.text() == ""
    assert win.explorer.btn_folder_settings.text() == ""

    win.resize(1120, 720)
    qapp.processEvents()
    win.explorer._update_controls_bar_density()
    assert win.explorer.lbl_sort.isHidden() is False
    assert win.explorer.btn_folder_download.text() == "Baixar"
    assert win.explorer.btn_folder_settings.text() == "Configurar"

    # 5. Removing linked folder unlinks it without deleting user files on disk
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        lambda *args, **kwargs: QtWidgets.QMessageBox.StandardButton.Yes,
    )
    win.delete_gallery(linked_folder)
    qapp.processEvents()
    assert cfg.linked_folders == []
    assert not (ext_dir / ".gallery").exists()
    assert sample_file.is_file()

    win.close()


def test_window_resize_grips_persistence_and_hidden_recent_tab(qapp, tmp_path, monkeypatch):
    """Verify Recentes is hidden, 8 edge resize grips exist, QSS uses softer radii, and window size/max state persists."""
    from gallery_grabber.ui.theme import DARK_THEME_QSS

    assert "border-radius: 14px" in DARK_THEME_QSS
    assert "border-radius: 16px" in DARK_THEME_QSS

    root_dir = tmp_path / "galerias"
    root_dir.mkdir(parents=True, exist_ok=True)
    cfg = AppConfig(tmp_path / "win_cfg.json")
    cfg.default_folder = root_dir

    win = MainWindow(config=cfg)
    win.show()
    qapp.processEvents()

    assert win.left_sidebar.btn_recent.isHidden() is True
    assert len(win._resize_grips) == 8
    cursors = {g.cursor().shape() for g in win._resize_grips}
    assert {
        QtCore.Qt.CursorShape.SizeHorCursor,
        QtCore.Qt.CursorShape.SizeVerCursor,
        QtCore.Qt.CursorShape.SizeFDiagCursor,
        QtCore.Qt.CursorShape.SizeBDiagCursor,
    }.issubset(cursors)

    win.resize(1040, 700)
    qapp.processEvents()
    win.close()

    assert cfg.get("window_width") == 1040
    assert cfg.get("window_height") == 700
    assert cfg.get("window_maximized") is False

    win2 = MainWindow(config=cfg)
    assert win2.width() == 1040
    assert win2.height() == 700
    win2.close()

    cfg.set("window_maximized", True)
    win3 = MainWindow(config=cfg)
    max_calls: list[bool] = []
    monkeypatch.setattr(win3, "showMaximized", lambda: max_calls.append(True))
    win3.show()
    qapp.processEvents()
    assert max_calls == [True]
    win3.close()


def test_add_folder_dialog_custom_directory_and_existing_mode(qapp, tmp_path, monkeypatch):
    """Verify Adicionar Pasta skeleton text, custom directory selector, and Pasta Existente linking."""
    root_dir = tmp_path / "lib"
    root_dir.mkdir()
    custom_parent = tmp_path / "custom_dest"
    custom_parent.mkdir()
    existing_dir = tmp_path / "ExistenteSistema"
    existing_dir.mkdir()
    (existing_dir / "img.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"Z" * 64)

    dlg = NewFolderDialog(default_dir=root_dir)
    assert dlg.create_btn.text() == "Adicionar Pasta"
    assert dlg.dir_input.text() == str(root_dir.resolve())

    # Mode "new" with custom destination directory
    dlg.dir_input.setText(str(custom_parent))
    dlg.name_input.setText("ColecaoCustom")
    dlg.validate_and_accept()
    assert dlg.result() == QtWidgets.QDialog.DialogCode.Accepted
    data_new = dlg.get_data()
    assert data_new["mode"] == "new"
    assert data_new["directory"] == str(custom_parent)
    dlg.close()

    # Mode "existing" rejects unsafe/nonexistent and auto-fills title for valid dir
    dlg2 = NewFolderDialog(default_dir=root_dir)
    dlg2.set_mode("existing")
    assert dlg2.dir_input.text() == ""
    dlg2.validate_and_accept()
    assert dlg2.error_label.isHidden() is False

    dlg2.dir_input.setText(str(Path.home()))
    dlg2.validate_and_accept()
    assert dlg2.error_label.isHidden() is False

    dlg2.dir_input.setText(str(existing_dir))
    dlg2.urls_input.setPlainText("https://danbooru.donmai.us/posts?tags=landscape")
    dlg2.auto_sync_check.setChecked(True)
    dlg2.validate_and_accept()
    assert dlg2.result() == QtWidgets.QDialog.DialogCode.Accepted
    data_existing = dlg2.get_data()
    assert data_existing["mode"] == "existing"
    assert data_existing["title"] == "ExistenteSistema"
    assert data_existing["directory"] == str(existing_dir)
    dlg2.close()

    # MainWindow integration for both custom destination & existing folder linking
    cfg = AppConfig(tmp_path / "cfg_add.json")
    cfg.default_folder = root_dir
    win = MainWindow(config=cfg)
    assert win.explorer.add_folder_card.cover_canvas._hint_text == "Adicionar Pasta"
    assert win.explorer.add_folder_card.title_lbl.isHidden() is True

    payloads = iter([data_new, data_existing])
    monkeypatch.setattr(NewFolderDialog, "exec", lambda self: QtWidgets.QDialog.DialogCode.Accepted)
    monkeypatch.setattr(NewFolderDialog, "get_data", lambda self: next(payloads))

    win.open_new_folder_dialog()
    custom_created = custom_parent / "ColecaoCustom"
    assert custom_created.is_dir()
    assert custom_created.resolve() in cfg.linked_folders

    win.open_new_folder_dialog()
    assert existing_dir.resolve() in cfg.linked_folders
    linked_f = next(f for f in win.folders if f.path == existing_dir.resolve())
    assert linked_f.auto_sync_enabled is True
    assert "https://danbooru.donmai.us/posts?tags=landscape" in [s["url"] for s in linked_f.sources]
    assert linked_f.db.get_stats()["total_files"] == 1

    win.close()


def test_folder_card_square_dimensions_and_empty_space_context_menus(qapp, tmp_path):
    """Verify matching square folder silhouettes and empty-space context menus in library & folder."""
    root_dir = tmp_path / "galerias"
    root_dir.mkdir(parents=True, exist_ok=True)
    f1 = create_gallery_folder(root_dir, "SquarePasta")

    cfg = AppConfig(tmp_path / "cfg_ctx.json")
    cfg.default_folder = root_dir

    win = MainWindow(config=cfg)
    win.show()
    qapp.processEvents()

    from gallery_grabber.ui.folder_view import FOLDER_CARD_WIDTH, FOLDER_COVER_HEIGHT

    skel = win.explorer.add_folder_card
    fcard = win.explorer.folder_cards[0]
    assert skel is not None
    assert fcard.size() == skel.size()
    assert fcard.cover_canvas.size() == skel.cover_canvas.size()
    assert fcard.width() >= 190
    assert fcard.cover_canvas.height() == int(round(fcard.width() * (FOLDER_COVER_HEIGHT / FOLDER_CARD_WIDTH)))

    home_menu = win.explorer._build_context_menu()
    home_texts = [a.text() for a in home_menu.actions() if not a.isSeparator()]
    assert "Adicionar Pasta" in home_texts
    assert "Atualizar Biblioteca" in home_texts
    assert "Abrir Pasta da Biblioteca no Sistema" in home_texts
    assert "Configurações do App" in home_texts

    win.on_folder_opened(f1)
    qapp.processEvents()
    sub_skel = win.explorer.add_subfolder_card
    assert sub_skel is not None
    assert sub_skel.cover_canvas._icon_name == "download"
    assert sub_skel.cover_canvas._hint_text == "Nova Subpasta"
    assert sub_skel.title_lbl.isHidden() is True
    assert sub_skel.cover_canvas.height() == int(sub_skel.card_width * 1.16)
    folder_menu = win.explorer._build_context_menu()
    folder_texts = [a.text() for a in folder_menu.actions() if not a.isSeparator()]
    assert "Nova Subpasta" in folder_texts
    assert "Colar (Ctrl+V)" in folder_texts
    assert "Baixar / Sincronizar Pasta" in folder_texts
    assert "Configurações da Pasta" in folder_texts
    assert "Abrir no Gerenciador de Arquivos" in folder_texts
    assert "Ordenar por" in folder_texts
    assert "Tamanho dos Ícones" in folder_texts
    assert "Selecionar Tudo (Ctrl+A)" in folder_texts
    assert "Atualizar" in folder_texts

    win.close()


def test_phase2_favorites_tags_global_search_and_duplicates_dialog(qapp, tmp_path):
    """Verify Phase 2 curation: card/viewer favorites, tags, live Favorites view, Global Search, and DuplicatesDialog."""
    from gallery_grabber.ui.duplicates_dialog import DuplicatesDialog

    root_dir = tmp_path / "phase2_lib"
    root_dir.mkdir(parents=True, exist_ok=True)
    f1 = create_gallery_folder(root_dir, "Paisagens")
    f2 = create_gallery_folder(root_dir, "Retratos")

    # Distinct visual content in f1 + exact duplicate copy in f2 + higher-res copy in f1
    img_hi = QtGui.QImage(64, 64, QtGui.QImage.Format.Format_ARGB32)
    img_hi.fill(QtGui.QColor("#0A84FF"))
    p_hi = f1.path / "monte_verde.png"
    img_hi.save(str(p_hi))

    img_lo = img_hi.scaled(32, 32)
    p_dup_exact = f2.path / "monte_verde_copia.png"
    p_dup_exact.write_bytes(p_hi.read_bytes())
    p_other = f2.path / "retrato_noite.png"
    img_other = QtGui.QImage(48, 48, QtGui.QImage.Format.Format_ARGB32)
    p = QtGui.QPainter(img_other)
    for x in range(0, 48, 8):
        p.fillRect(x, 0, 8, 48, QtGui.QColor("#EEEEEE") if (x // 8) % 2 == 0 else QtGui.QColor("#111111"))
    p.end()
    img_other.save(str(p_other))

    f1.db.sync_disk_files(f1.path)
    f2.db.sync_disk_files(f2.path)

    cfg = AppConfig(tmp_path / "cfg_phase2.json")
    cfg.default_folder = root_dir

    win = MainWindow(config=cfg)
    win.show()
    qapp.processEvents()

    # 1. Open f1, favorite MediaCard via star button, and verify FavoritesViewWidget updates live
    win.on_folder_opened(f1)
    qapp.processEvents()
    key1 = f1.db.get_item_by_filename("monte_verde.png")["archive_key"]
    card1 = win.explorer.media_cards[key1]
    card1.btn_favorite.click()
    assert f1.db.get_item_by_key(key1)["is_favorite"] == 1

    f1.db.set_tags(key1, "natureza, montanha")
    key2 = f2.db.get_item_by_filename("retrato_noite.png")["archive_key"]
    f2.db.set_tags(key2, "retrato, natureza")

    # Folder-level favorites filter shows only favorited items
    win.explorer.set_filter_type("favorites")
    assert len(win.explorer.displayed_items) == 1
    win.explorer.set_filter_type("all")

    # 2. Live FavoritesViewWidget shows favorited item + tag chips across folders
    win.switch_workspace_view("favorites")
    _wait_view(qapp, lambda: len(win.favorites_view._entries) == 1)
    assert len(win.favorites_view._entries) == 1
    assert win.favorites_view._entries[0][1]["filename"] == "monte_verde.png"
    assert any("#natureza (2)" in b.text() for b in win.favorites_view._tag_buttons)

    # Clicking tag chip filters across both folders by tag
    nat_btn = next(b for b in win.favorites_view._tag_buttons if b.text().startswith("#natureza"))
    nat_btn.click()
    assert len(win.favorites_view._entries) == 2

    # 3. MediaViewerDialog favorite toggle persists via folder_db
    item1 = dict(f1.db.get_item_by_key(key1))
    viewer = MediaViewerDialog([item1], 0, f1.path, parent=win, folder_db=f1.db)
    assert viewer.btn_favorite.isChecked() is True
    viewer.toggle_current_favorite()
    assert f1.db.get_item_by_key(key1)["is_favorite"] == 0
    viewer.toggle_current_favorite()
    assert f1.db.get_item_by_key(key1)["is_favorite"] == 1
    viewer.close()

    # 4. GlobalSearchViewWidget searches across all folders by filename & #tag
    win.search_input.setText("#natureza")
    win.run_global_search()
    assert win.workspace_stack.currentWidget() is win.global_search_view
    _wait_view(qapp, lambda: len(win.global_search_view._entries) == 2)
    assert len(win.global_search_view._entries) == 2

    win.global_search_view.search_edit.setText("retrato_noite")
    assert len(win.global_search_view._entries) == 1
    assert win.global_search_view._entries[0][0].title == "Retratos"

    # 5. DuplicatesDialog detects exact duplicate across f1 & f2 and deletes selected copy
    dup_dlg = DuplicatesDialog(win.folders, parent=win)
    dup_dlg.scan_now()
    assert len(dup_dlg._groups) == 1
    removed = dup_dlg.delete_checked_duplicates()
    assert removed == 1
    assert len(f1.db.get_items(status="PRESENT")) + len(f2.db.get_items(status="PRESENT")) == 2
    dup_dlg.close()

    win.close()


def test_media_card_context_menu_does_not_leak_and_menu_styling(qapp, tmp_path, monkeypatch):
    """Verify QMenu uses translucent rounded styling and MediaCard contextMenuEvent never leaks to folder menu."""
    from gallery_grabber.ui.theme import DARK_THEME_QSS, create_styled_menu

    assert "QMenu::separator" in DARK_THEME_QSS
    assert "border-radius: 12px" in DARK_THEME_QSS

    root_dir = tmp_path / "ctx_root"
    root_dir.mkdir()
    folder = create_gallery_folder(root_dir, "CtxFolder")
    img_p = folder.path / "ctx.png"
    QtGui.QImage(24, 24, QtGui.QImage.Format.Format_ARGB32).save(str(img_p))
    folder.db.sync_disk_files(folder.path)

    cfg = AppConfig(tmp_path / "ctx_cfg.json")
    cfg.default_folder = root_dir
    win = MainWindow(config=cfg)
    win.show()
    qapp.processEvents()

    styled_menu = win.explorer._build_context_menu()
    assert styled_menu.testAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground) is True

    # Parented to FolderCard must still paint opaque rounded surface (never transparent leak)
    fcard = win.explorer.folder_cards[0]
    card_menu = create_styled_menu(fcard)
    card_menu.addAction("Abrir Galeria")
    card_menu.ensurePolished()
    card_menu.resize(card_menu.sizeHint())
    grabbed = card_menu.grab().toImage()
    center_px = grabbed.pixelColor(grabbed.width() // 2, grabbed.height() // 2)
    assert center_px.alpha() == 255
    card_menu.deleteLater()

    win.on_folder_opened(folder)
    qapp.processEvents()

    key = folder.db.get_item_by_filename("ctx.png")["archive_key"]
    card = win.explorer.media_cards[key]

    class _NonBlockingMenu(QtWidgets.QMenu):
        def exec(self, *args, **kwargs):
            return None

    def _fake_styled_menu(parent=None, title: str = ""):
        m = _NonBlockingMenu(title, parent) if title else _NonBlockingMenu(parent)
        m.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        return m

    monkeypatch.setattr("gallery_grabber.ui.folder_view.create_styled_menu", _fake_styled_menu)

    card_signal_calls: list[dict] = []
    card.context_menu_requested.connect(lambda it, _pos: card_signal_calls.append(it))

    # Trigger contextMenuEvent directly on MediaCard -> handled & accepted once without blocking
    center = card.rect().center()
    ctx_ev = QtGui.QContextMenuEvent(
        QtGui.QContextMenuEvent.Reason.Mouse,
        center,
        card.mapToGlobal(center),
    )
    QtWidgets.QApplication.sendEvent(card, ctx_ev)
    assert ctx_ev.isAccepted() is True
    assert len(card_signal_calls) == 1

    # Invoking show_context_menu at a position inside card bounds is ignored cleanly
    scroll_pos = win.explorer.scroll.mapFromGlobal(card.mapToGlobal(center))
    empty_built: list[bool] = []
    monkeypatch.setattr(win.explorer, "_build_context_menu", lambda: empty_built.append(True) or _fake_styled_menu())
    win.explorer.show_context_menu(scroll_pos)
    assert empty_built == []

    # Invoking show_context_menu on actual empty space builds and runs non-blocking styled menu
    empty_pos = win.explorer.scroll.rect().bottomRight() - QtCore.QPoint(10, 10)
    win.explorer.show_context_menu(empty_pos)
    assert empty_built == [True]

    # Silence unused import warning cleanly while keeping create_styled_menu verified
    probe = create_styled_menu()
    assert probe.testAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground) is True
    probe.deleteLater()

    win.close()


def test_phase4_queue_view_and_folder_card_enqueue(qapp, tmp_path, monkeypatch):
    """Verify Phase 4 global multi-folder queue view UI, controls, and FolderCard enqueue action."""
    root_dir = tmp_path / "phase4_root"
    root_dir.mkdir()
    f1 = create_gallery_folder(root_dir, "FilaA", urls=["https://x.com/a"])
    f2 = create_gallery_folder(root_dir, "FilaB", urls=["https://pixiv.net/users/2"])

    cfg = AppConfig(tmp_path / "phase4_cfg.json")
    cfg.default_folder = root_dir
    win = MainWindow(config=cfg)
    win.show()
    qapp.processEvents()

    running = {"v": False}
    monkeypatch.setattr(win.downloader, "is_running", lambda: running["v"])
    monkeypatch.setattr(
        win.downloader,
        "start_download",
        lambda folder, **kw: running.__setitem__("v", True),
    )

    win.start_folder_download(f1)
    win.start_folder_download(f2)
    qapp.processEvents()

    assert len(win.queue_manager.jobs) == 2
    assert len(win.queue_view._job_rows) == 2
    assert "●" in win.left_sidebar.btn_queue.text()

    win.queue_view.btn_pause_resume.click()
    assert win.queue_manager.is_paused is True
    assert win.queue_view.btn_pause_resume.text() == "Retomar Fila"
    win.queue_view.btn_pause_resume.click()
    assert win.queue_manager.is_paused is False

    # Verify FolderCard context menu contains "Baixar / Adicionar à Fila"
    fcard = win.explorer.folder_cards[0]
    from gallery_grabber.ui import folder_view as fv
    captured_actions: list[str] = []

    class _ProbeMenu(QtWidgets.QMenu):
        def exec(self, *args, **kwargs):
            captured_actions.extend(a.text() for a in self.actions() if not a.isSeparator())
            return None

    monkeypatch.setattr(fv, "create_styled_menu", lambda p=None, t="": _ProbeMenu(p))
    ev = QtGui.QContextMenuEvent(
        QtGui.QContextMenuEvent.Reason.Mouse,
        fcard.rect().center(),
        fcard.mapToGlobal(fcard.rect().center()),
    )
    fcard.contextMenuEvent(ev)
    assert "Baixar / Adicionar à Fila" in captured_actions

    win.close()


def test_nova_subpasta_card_always_first_slot(qapp, tmp_path):
    """Verify 'Nova Subpasta' skeleton card stays fixed at (0, 0) even with real subfolders present."""
    root_dir = tmp_path / "sub_order_root"
    root_dir.mkdir()
    folder = create_gallery_folder(root_dir, "ComSubpastas", urls=["https://x.com/test"])
    (folder.path / "Mídia").mkdir()
    (folder.path / "Posts").mkdir()

    cfg = AppConfig(tmp_path / "sub_order_cfg.json")
    cfg.default_folder = root_dir
    win = MainWindow(config=cfg)
    win.resize(1200, 800)
    win.show()
    qapp.processEvents()

    win.on_folder_opened(folder)
    qapp.processEvents()

    assert win.explorer.add_subfolder_card is not None
    assert win.explorer.flow_layout.itemAtPosition(0, 0).widget() is win.explorer.add_subfolder_card
    assert win.explorer.flow_layout.itemAtPosition(0, 1).widget() is win.explorer.subfolder_cards["Mídia"]
    assert win.explorer.flow_layout.itemAtPosition(0, 2).widget() is win.explorer.subfolder_cards["Posts"]

    win.explorer.realign_grid()
    qapp.processEvents()

    assert win.explorer.flow_layout.itemAtPosition(0, 0).widget() is win.explorer.add_subfolder_card
    assert win.explorer.flow_layout.itemAtPosition(0, 1).widget() is win.explorer.subfolder_cards["Mídia"]
    assert win.explorer.flow_layout.itemAtPosition(0, 2).widget() is win.explorer.subfolder_cards["Posts"]

    win.close()


def _make_two_frame_gif_bytes() -> bytes:
    """Build a minimal valid 1x1 2-frame animated GIF89a without external libraries."""
    return (
        b"GIF89a"
        b"\x01\x00\x01\x00\x80\x00\x00"
        b"\xff\x00\x00\x00\x00\xff"
        b"\x21\xff\x0bNETSCAPE2.0\x03\x01\x00\x00\x00"
        b"\x21\xf9\x04\x04\x0a\x00\x00\x00"
        b"\x2c\x00\x00\x00\x00\x01\x00\x01\x00\x00"
        b"\x02\x02\x44\x01\x00"
        b"\x21\xf9\x04\x04\x0a\x00\x00\x00"
        b"\x2c\x00\x00\x00\x00\x01\x00\x01\x00\x00"
        b"\x02\x02\x4c\x01\x00"
        b"\x3b"
    )


def test_phase5_gif_and_video_player_refinements(qapp, tmp_path):
    """Verify Phase 5 GIF and Video player controls and shortcuts."""
    from PySide6 import QtTest

    img_path = tmp_path / "page_01.png"
    img = QtGui.QImage(800, 1200, QtGui.QImage.Format.Format_RGB32)
    img.fill(QtGui.QColor("red"))
    img.save(str(img_path))

    gif_path = tmp_path / "anim.gif"
    gif_path.write_bytes(_make_two_frame_gif_bytes())

    vid_path = tmp_path / "clip.mp4"
    vid_path.write_bytes(b"\x00\x00\x00\x18ftypmp42")

    items = [
        {"filename": "page_01.png", "relative_path": "page_01.png", "extension": ".png", "media_type": "image", "file_size": img_path.stat().st_size},
        {"filename": "anim.gif", "relative_path": "anim.gif", "extension": ".gif", "media_type": "gif", "file_size": gif_path.stat().st_size},
        {"filename": "clip.mp4", "relative_path": "clip.mp4", "extension": ".mp4", "media_type": "video", "file_size": 24},
    ]

    viewer = MediaViewerDialog(items=items, current_index=1, folder_root=tmp_path)
    viewer.resize(1100, 750)
    viewer.show()
    qapp.processEvents()

    # 1. GIF player refinements (play/pause, frame stepping, speed, loop)
    assert viewer.stack.currentIndex() == 1
    assert viewer.current_movie is not None
    assert viewer.gif_controls.isVisible() is True
    assert viewer.current_movie.frameCount() == 2

    viewer.toggle_gif_play_pause()
    assert viewer._gif_paused is True
    assert "Reproduzir" in viewer.gif_play_btn.toolTip()

    viewer.seek_gif_frame(0)
    assert viewer.current_movie.currentFrameNumber() == 0

    viewer.step_gif_frame(1)
    assert viewer.current_movie.currentFrameNumber() == 1
    assert "2 / 2" in viewer.gif_frame_label.text()

    viewer.step_gif_frame(-1)
    assert viewer.current_movie.currentFrameNumber() == 0
    assert "1 / 2" in viewer.gif_frame_label.text()

    viewer.step_playback_rate(1)
    assert viewer._playback_rate == 1.25
    assert viewer.gif_btn_speed.text() == "1.25x"
    assert viewer.current_movie.speed() == 125

    viewer.set_loop_enabled(False)
    assert viewer._loop_enabled is False
    assert viewer.gif_btn_loop.isChecked() is False

    # 2. Video controls & keyboard shortcuts (L, M, [, ], quick seek buttons)
    viewer.current_index = 2
    viewer.load_current_item()
    qapp.processEvents()
    assert viewer.stack.currentIndex() == 2
    assert hasattr(viewer, "btn_seek_back")
    assert hasattr(viewer, "btn_seek_fwd")

    QtTest.QTest.keyClick(viewer, QtCore.Qt.Key.Key_L)
    assert viewer._loop_enabled is True
    QtTest.QTest.keyClick(viewer, QtCore.Qt.Key.Key_M)
    assert viewer._muted is True
    QtTest.QTest.keyClick(viewer, QtCore.Qt.Key.Key_BracketRight)
    assert viewer._playback_rate == 1.5
    QtTest.QTest.keyClick(viewer, QtCore.Qt.Key.Key_BracketLeft)
    assert viewer._playback_rate == 1.25

    viewer.close()


def test_viewer_windows_photos_and_vlc_features(qapp, tmp_path, monkeypatch):
    """Verify Windows Photos & VLC features + modernized app-matched viewer UI."""
    from PySide6 import QtTest

    folder = create_gallery_folder(tmp_path, "ViewerPro", urls=["https://x.com/u"])
    img1_path = folder.path / "wide.png"
    img2_path = folder.path / "tall.png"
    img1 = QtGui.QImage(800, 400, QtGui.QImage.Format.Format_RGB32)
    img1.fill(QtGui.QColor("#2244AA"))
    img1.save(str(img1_path))
    img2 = QtGui.QImage(400, 700, QtGui.QImage.Format.Format_RGB32)
    img2.fill(QtGui.QColor("#22AA44"))
    img2.save(str(img2_path))

    vid_path = folder.path / "clip.mp4"
    vid_path.write_bytes(b"\x00\x00\x00\x18ftypmp42")

    folder.db.sync_disk_files(folder.path)
    items = [dict(r) for r in folder.db.get_items_at_level("", status="PRESENT")]
    items.sort(key=lambda it: it["filename"])
    # wide.png (2), tall.png (1), clip.mp4 (0) -> select wide.png index
    wide_idx = next(i for i, it in enumerate(items) if it["filename"] == "wide.png")

    viewer = MediaViewerDialog(items=items, current_index=wide_idx, folder_root=folder.path, folder_db=folder.db)
    viewer.resize(1120, 760)
    viewer.show()
    qapp.processEvents()

    # Keep theme stylesheet clean (uses app QSS objectNames)
    assert viewer.styleSheet() == ""
    assert viewer.content_area.objectName() == "viewerCanvas"
    assert viewer.image_controls.objectName() == "viewerFloatingBar"

    # 1. Windows Photos: rotate, flip, 1:1 zoom, slider zoom
    assert viewer._current_resolution == (800, 400)
    viewer.rotate_image(90)
    assert viewer._current_resolution == (400, 800)
    assert "Rotação: 90°" in viewer.osd.text()

    viewer.flip_image_horizontal()
    assert viewer.image_view._flipped_h is True

    viewer.set_actual_size()
    assert viewer.zoom_pct_label.text() == "100%"
    viewer.zoom_slider.setValue(200)
    assert viewer.zoom_pct_label.text() == "200%"

    # 2. Slideshow (F5)
    viewer.toggle_slideshow(True)
    assert viewer._slideshow_active is True
    assert viewer._slideshow_timer.isActive() is True
    viewer.toggle_slideshow(False)
    assert viewer._slideshow_active is False

    # 3. Info Drawer (I) & Filmstrip (B)
    QtTest.QTest.keyClick(viewer, QtCore.Qt.Key.Key_I)
    assert viewer.info_drawer.isVisible() is True
    assert "400 × 800 px" in viewer.info_drawer._fields["resolution"].text()

    QtTest.QTest.keyClick(viewer, QtCore.Qt.Key.Key_B)
    assert viewer.filmstrip.isVisible() is True
    assert len(viewer.filmstrip._buttons) == 3

    # 4. Copy to clipboard & safe delete
    assert viewer.copy_current_media() is True
    assert "Imagem copiada" in viewer.osd.text()

    tall_idx = next(i for i, it in enumerate(viewer.items) if it["filename"] == "tall.png")
    viewer._on_filmstrip_selected(tall_idx)
    assert viewer.items[viewer.current_index]["filename"] == "tall.png"
    assert viewer.delete_current_item(confirm=False) is True
    assert not img2_path.exists()
    assert viewer.curation_changed is True
    assert len(viewer.items) == 2

    # 5. VLC-style video controls (OSD, A-B loop, aspect, frame step, snapshot, timeline hover tooltip)
    vid_idx = next(i for i, it in enumerate(viewer.items) if it["filename"] == "clip.mp4")
    viewer.current_index = vid_idx
    viewer.load_current_item()
    qapp.processEvents()
    assert viewer.stack.currentIndex() == 2

    viewer.time_slider.setRange(0, 125000)
    assert viewer.time_slider.format_hover_value(65000) == "01:05"

    viewer.cycle_ab_loop()
    assert viewer._ab_start_ms is not None
    assert viewer._ab_end_ms is None
    viewer.cycle_ab_loop()
    assert viewer._ab_end_ms is not None
    viewer.cycle_ab_loop()
    assert viewer._ab_start_ms is None and viewer._ab_end_ms is None

    viewer.cycle_video_aspect_mode()
    assert viewer._video_aspect_expand is True
    viewer.step_video_frame()
    assert "Frame +33ms" in viewer.osd.text()

    snap_img = QtGui.QImage(64, 48, QtGui.QImage.Format.Format_RGB32)
    snap_img.fill(QtGui.QColor("#FFAA00"))
    monkeypatch.setattr(viewer, "_grab_video_frame_image", lambda: snap_img)
    snap_path = viewer.capture_video_snapshot()
    assert snap_path is not None and snap_path.exists()
    assert snap_path.parent == folder.path

    viewer.close()


def test_viewer_video_controls_autohide_wake_and_no_ghost_nav_arrows(qapp, tmp_path):
    """Verify video controls preserve fixed height, wake on MouseMove, and omit ghost nav arrows."""
    img_path = tmp_path / "img.png"
    img = QtGui.QImage(400, 300, QtGui.QImage.Format.Format_RGB32)
    img.fill(QtGui.QColor("purple"))
    img.save(str(img_path))

    vid_path = tmp_path / "sample.mp4"
    vid_path.write_bytes(b"\x00\x00\x00\x18ftypmp42")

    items = [
        {"filename": "img.png", "relative_path": "img.png", "extension": ".png", "media_type": "image", "file_size": img_path.stat().st_size},
        {"filename": "sample.mp4", "relative_path": "sample.mp4", "extension": ".mp4", "media_type": "video", "file_size": 24},
    ]

    viewer = MediaViewerDialog(items=items, current_index=0, folder_root=tmp_path)
    viewer.resize(1120, 760)
    viewer.show()
    qapp.processEvents()

    # On images with multiple items, floating overlay nav arrows are shown
    assert viewer.nav_prev_overlay.isVisible() is True
    assert viewer.nav_next_overlay.isVisible() is True

    # Fixed height wrapper prevents video jump when video_controls toggles (2-row layout = 90px)
    assert viewer.vid_bar_wrap.minimumHeight() == 90
    assert viewer.vid_bar_wrap.maximumHeight() == 90

    # Switch to video: ghost overlay arrows must be hidden
    viewer.current_index = 1
    viewer.load_current_item()
    qapp.processEvents()
    assert viewer.stack.currentIndex() == 2
    assert viewer.nav_prev_overlay.isVisible() is False
    assert viewer.nav_next_overlay.isVisible() is False

    # Simulate mouse-move wakeup after controls auto-hide
    viewer._video_available = True
    viewer.video_controls.hide()
    assert viewer.video_controls.isVisible() is False
    move_ev = QtGui.QMouseEvent(
        QtCore.QEvent.Type.MouseMove,
        QtCore.QPointF(200, 200),
        QtCore.QPointF(200, 200),
        QtCore.Qt.MouseButton.NoButton,
        QtCore.Qt.MouseButton.NoButton,
        QtCore.Qt.KeyboardModifier.NoModifier,
    )
    viewer.eventFilter(viewer.stack, move_ev)
    assert viewer.video_controls.isVisible() is True

    viewer.close()


def test_viewer_responsive_bars_and_more_menu(qapp, tmp_path):
    """Verify revamped top/bottom bars: centered pill, 2-row video/gif bars, 3 responsive breakpoints, and More menu."""
    img_path = tmp_path / "p.png"
    img = QtGui.QImage(800, 600, QtGui.QImage.Format.Format_RGB32)
    img.fill(QtGui.QColor("#336699"))
    img.save(str(img_path))

    vid_path = tmp_path / "v.mp4"
    vid_path.write_bytes(b"\x00\x00\x00\x18ftypmp42")

    items = [
        {"filename": "p.png", "relative_path": "p.png", "extension": ".png", "media_type": "image", "file_size": img_path.stat().st_size},
        {"filename": "v.mp4", "relative_path": "v.mp4", "extension": ".mp4", "media_type": "video", "file_size": 24},
    ]

    viewer = MediaViewerDialog(items=items, current_index=0, folder_root=tmp_path)
    viewer.resize(1120, 760)
    viewer.show()
    qapp.processEvents()

    # Centered compact image pill
    assert viewer.image_controls.sizePolicy().horizontalPolicy() == QtWidgets.QSizePolicy.Policy.Maximum
    assert viewer.zoom_pct_label.toolTip().startswith("Alternar")
    assert viewer.zoom_slider.isVisible() is True
    assert viewer.btn_tags.text() == "Tags"

    # Toggle 1:1 <-> fit by clicking zoom_pct_btn
    viewer.zoom_pct_btn.click()
    assert viewer.zoom_pct_btn.text() == "100%"
    viewer.zoom_pct_btn.click()
    assert "Ajustado" in viewer.osd.text()

    # Switch to video to verify 2-row controls & 3 breakpoints
    viewer.current_index = 1
    viewer.load_current_item()
    qapp.processEvents()
    viewer.video_controls.show()

    # Wide (>= 960px)
    assert viewer.btn_seek_back.text() == "-10s"
    assert viewer.btn_seek_fwd.text() == "+10s"
    assert viewer.btn_ab_loop.isVisible() is True
    assert viewer.btn_snapshot.isVisible() is True
    assert viewer.volume_label.isVisible() is True
    assert viewer.volume_slider.isVisible() is True

    # Medium (700 - 959px)
    viewer.resize(820, 700)
    qapp.processEvents()
    assert viewer.btn_tags.text() == ""
    assert viewer.btn_ab_loop.isVisible() is False
    assert viewer.btn_snapshot.isVisible() is False
    assert viewer.volume_label.isVisible() is False
    assert viewer.volume_slider.isVisible() is True
    assert viewer.zoom_slider.isHidden() is False

    # Compact (< 700px)
    viewer.resize(620, 620)
    qapp.processEvents()
    assert viewer.volume_slider.isVisible() is False
    assert viewer.zoom_slider.isVisible() is False

    # Video More menu (...) exposes all secondary VLC actions
    more_menu = viewer._build_video_more_menu()
    more_texts = [a.text() for a in more_menu.actions() if not a.isSeparator()]
    assert "Loop A–B (A)" in more_texts
    assert "Capturar Frame (Snapshot)" in more_texts
    assert "Alternar Proporção (V)" in more_texts
    assert "Avançar 1 Frame (E)" in more_texts

    viewer.close()


def test_viewer_slider_hover_badge_and_click_does_not_dismiss_dialog(qapp, tmp_path):
    """Verify fixed-above responsive slider badge tracks cursor and clicks inside dialog never dismiss."""
    vid_path = tmp_path / "v.mp4"
    vid_path.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    items = [
        {"filename": "v.mp4", "relative_path": "v.mp4", "extension": ".mp4", "media_type": "video", "file_size": 24},
    ]

    viewer = MediaViewerDialog(items=items, current_index=0, folder_root=tmp_path)
    viewer.resize(1120, 760)
    viewer.show()
    qapp.processEvents()

    viewer.video_controls.show()
    viewer.time_slider.setRange(0, 120000)
    qapp.processEvents()

    w = max(100, viewer.time_slider.width())
    ev1 = QtGui.QMouseEvent(
        QtCore.QEvent.Type.MouseMove,
        QtCore.QPointF(w * 0.25, 10),
        viewer.time_slider.mapToGlobal(QtCore.QPointF(w * 0.25, 10)),
        QtCore.Qt.MouseButton.NoButton,
        QtCore.Qt.MouseButton.NoButton,
        QtCore.Qt.KeyboardModifier.NoModifier,
    )
    viewer.time_slider.mouseMoveEvent(ev1)
    badge = viewer.time_slider._hover_badge
    assert badge is not None
    assert badge.objectName() == "viewerSliderBadge"
    assert bool(badge.windowFlags() & QtCore.Qt.WindowType.ToolTip) is True
    assert badge.isVisible() is True
    t1 = badge.text()
    x1 = badge.x()
    y1 = badge.y()
    slider_y = viewer.time_slider.mapToGlobal(QtCore.QPoint(0, 0)).y()
    assert y1 < slider_y

    ev2 = QtGui.QMouseEvent(
        QtCore.QEvent.Type.MouseMove,
        QtCore.QPointF(w * 0.75, 10),
        viewer.time_slider.mapToGlobal(QtCore.QPointF(w * 0.75, 10)),
        QtCore.Qt.MouseButton.NoButton,
        QtCore.Qt.MouseButton.NoButton,
        QtCore.Qt.KeyboardModifier.NoModifier,
    )
    viewer.time_slider.mouseMoveEvent(ev2)
    assert badge.text() != t1
    assert badge.x() > x1
    assert badge.y() == y1  # Always fixed height above slider

    viewer.time_slider.leaveEvent(QtCore.QEvent(QtCore.QEvent.Type.Leave))
    assert badge.isVisible() is False

    # Clicking on a tooltip/child widget within dialog bounds must NOT dismiss viewer
    tip = QtWidgets.QLabel("tip")
    tip.setWindowFlags(QtCore.Qt.WindowType.ToolTip)
    click_ev = QtGui.QMouseEvent(
        QtCore.QEvent.Type.MouseButtonPress,
        QtCore.QPointF(5, 5),
        QtCore.QPointF(viewer.geometry().center()),
        QtCore.Qt.MouseButton.LeftButton,
        QtCore.Qt.MouseButton.LeftButton,
        QtCore.Qt.KeyboardModifier.NoModifier,
    )
    for child in viewer.children():
        if child.__class__.__name__ == "_DialogOutsideClickFilter":
            child.eventFilter(tip, click_ev)
    qapp.processEvents()
    assert viewer.isVisible() is True
    tip.deleteLater()

    viewer.close()


def test_folder_card_context_menu_remove_and_delete_from_disk(qapp, tmp_path, monkeypatch):
    """Verify FolderCard context menu offers both 'Remover da Biblioteca' and 'Excluir Pasta do Disco'."""
    from gallery_grabber.core.folder import link_external_folder
    from gallery_grabber.ui import folder_view as fv

    root_dir = tmp_path / "lib_root"
    root_dir.mkdir()
    lib_folder = create_gallery_folder(root_dir, "Interna")
    lib_file = lib_folder.path / "keep_me.jpg"
    lib_file.write_bytes(b"img")

    ext_dir = tmp_path / "ExternaDisco"
    ext_dir.mkdir()
    ext_file = ext_dir / "bye.jpg"
    ext_file.write_bytes(b"img2")
    ext_folder = link_external_folder(ext_dir)

    cfg = AppConfig(tmp_path / "cfg_del.json")
    cfg.default_folder = root_dir
    cfg.add_linked_folder(ext_dir)

    win = MainWindow(config=cfg)
    win.show()
    qapp.processEvents()

    # 1. Context menu contains both options explicitly
    fcard = win.explorer.folder_cards[0]
    captured: list[str] = []

    class _ProbeMenu(QtWidgets.QMenu):
        def exec(self, *args, **kwargs):
            captured.extend(a.text() for a in self.actions() if not a.isSeparator())
            return None

    monkeypatch.setattr(fv, "create_styled_menu", lambda p=None, t="": _ProbeMenu(p))
    ev = QtGui.QContextMenuEvent(
        QtGui.QContextMenuEvent.Reason.Mouse,
        fcard.rect().center(),
        fcard.mapToGlobal(fcard.rect().center()),
    )
    fcard.contextMenuEvent(ev)
    assert "Remover da Biblioteca" in captured
    assert "Excluir Pasta do Disco" in captured

    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        lambda *args, **kwargs: QtWidgets.QMessageBox.StandardButton.Yes,
    )
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "warning",
        lambda *args, **kwargs: QtWidgets.QMessageBox.StandardButton.Yes,
    )

    # 2. Removing internal folder from library preserves user files on disk
    win.delete_gallery(lib_folder, delete_from_disk=False)
    qapp.processEvents()
    assert not lib_folder.gallery_dir.exists()
    assert lib_file.is_file()

    # 3. Deleting external linked folder from disk unlinks AND deletes directory
    win.delete_gallery(ext_folder, delete_from_disk=True)
    qapp.processEvents()
    assert cfg.linked_folders == []
    assert not ext_dir.exists()

    win.close()


def test_viewer_persists_volume_and_mute_state(qapp, tmp_path):
    """Verify MediaViewerDialog persists player_volume and player_muted across AppConfig reloads."""
    vid_path = tmp_path / "v.mp4"
    vid_path.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    items = [
        {"filename": "v.mp4", "relative_path": "v.mp4", "extension": ".mp4", "media_type": "video", "file_size": 24},
    ]

    cfg_file = tmp_path / "vol_cfg.json"
    cfg = AppConfig(cfg_file)
    viewer = MediaViewerDialog(items=items, current_index=0, folder_root=tmp_path, config=cfg)
    viewer.set_volume(0.35)
    viewer.toggle_mute()
    viewer.close()

    reloaded = AppConfig(cfg_file)
    assert reloaded.player_volume == 0.35
    assert reloaded.player_muted is True

    viewer2 = MediaViewerDialog(items=items, current_index=0, folder_root=tmp_path, config=reloaded)
    assert viewer2._volume == 0.35
    assert viewer2._muted is True
    assert viewer2.volume_slider.value() == 35
    assert viewer2.volume_label.text() == "35%"
    viewer2.close()


def test_empty_state_label_centered_full_width(qapp, tmp_path):
    """Verify empty_state_label spans full viewport width and stays centered even when Nova Subpasta is shown."""
    root_dir = tmp_path / "empty_center_root"
    root_dir.mkdir()
    folder = create_gallery_folder(root_dir, "FiltroVazio", urls=["https://x.com/test"])
    img_path = folder.path / "only_image.png"
    QtGui.QImage(64, 64, QtGui.QImage.Format.Format_RGB32).save(str(img_path))

    cfg = AppConfig(tmp_path / "empty_center_cfg.json")
    cfg.default_folder = root_dir
    win = MainWindow(config=cfg)
    win.resize(1120, 760)
    win.show()
    qapp.processEvents()

    win.on_folder_opened(folder)
    win.explorer.set_filter_type("gif")
    qapp.processEvents()

    lbl = win.explorer.empty_state_label
    assert lbl is not None
    assert "Nenhum item encontrado" in lbl.text()
    vp_w = win.explorer.scroll.viewport().width()
    assert lbl.width() >= vp_w - 40
    assert abs((lbl.x() + lbl.width() / 2) - (vp_w / 2)) <= 20

    win.close()

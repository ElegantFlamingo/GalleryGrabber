import pytest
from PySide6 import QtWidgets, QtCore, QtGui
from gallery_grabber.core.folder import create_gallery_folder
from gallery_grabber.core.operations import create_real_subfolder
from gallery_grabber.ui.folder_view import FolderExplorerWidget, RealSubfolderCard, MediaCard, MEDIA_BATCH_SIZE, _FolderCoverCanvas


def test_explorer_subfolder_and_virtual_modes(qapp, tmp_path):
    root = tmp_path / "collection"
    root.mkdir()
    folder = create_gallery_folder(root, "GaleriaInterativa")

    # Create 1 real subfolder
    create_real_subfolder(folder, "", "Destaques")

    # Create sample media with valid image headers
    dummy_img = QtGui.QImage(10, 10, QtGui.QImage.Format.Format_RGB32)
    dummy_img.fill(QtGui.QColor("red"))
    dummy_img.save(str(folder.path / "img1.png"))
    dummy_img.save(str(folder.path / "Destaques" / "destaque.jpg"))

    # Valid minimal 1x1 GIF89a
    gif_bytes = b"GIF89a\x01\x00\x01\x00\x80\x00\x00\xff\xff\xff\x00\x00\x00!\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;"
    (folder.path / "anim.gif").write_bytes(gif_bytes)

    folder.db.sync_disk_files(folder.path)

    pool = QtCore.QThreadPool.globalInstance()
    explorer = FolderExplorerWidget(pool)

    # 1. Show folder contents (initial mode: real subfolders)
    explorer.show_folder_contents(folder)
    assert explorer.view_mode == "real"
    assert "Destaques" in explorer.subfolder_cards

    # In root level: should have subfolder card 'Destaques' and 2 root files ('img1.png', 'anim.gif')
    assert len(explorer.displayed_items) == 2

    # 2. Enter real subfolder
    explorer.enter_real_subfolder("Destaques")
    assert explorer.current_rel_subfolder == "Destaques"
    assert len(explorer.displayed_items) == 1
    assert explorer.displayed_items[0]["filename"] == "destaque.jpg"

    # 3. Navigate up back to root
    explorer.navigate_up()
    assert explorer.current_rel_subfolder == ""
    assert len(explorer.displayed_items) == 2

    # 4. Test Filtering by media type
    explorer.set_filter_type("gif")
    assert len(explorer.displayed_items) == 1
    assert explorer.displayed_items[0]["filename"] == "anim.gif"

    explorer.set_filter_type("image")
    assert len(explorer.displayed_items) == 1
    assert explorer.displayed_items[0]["filename"] == "img1.png"

    explorer.set_filter_type("all")
    assert len(explorer.displayed_items) == 2

    # 5. Test Sorting
    explorer.set_sort_mode("name_asc")
    assert [it["filename"] for it in explorer.displayed_items] == ["anim.gif", "img1.png"]

    explorer.set_sort_mode("name_desc")
    assert [it["filename"] for it in explorer.displayed_items] == ["img1.png", "anim.gif"]

    # 6. Selection and clear selection
    explorer.select_all()
    assert len(explorer.selected_keys) == 2
    explorer.clear_selection()
    assert len(explorer.selected_keys) == 0

    explorer.close()


def test_explorer_subfolder_selection_and_deletion(qapp, tmp_path, monkeypatch):
    root = tmp_path / "collection"
    root.mkdir()
    folder = create_gallery_folder(root, "GaleriaExclusao")

    create_real_subfolder(folder, "", "Temporarios")
    assert (folder.path / "Temporarios").exists()

    create_real_subfolder(folder, "", "Cap. 001")
    cover_img = QtGui.QImage(24, 24, QtGui.QImage.Format.Format_RGB32)
    cover_img.fill(QtGui.QColor("#7C6BF2"))
    cover_img.save(str(folder.path / "Cap. 001" / "cover.png"))
    folder.db.sync_disk_files(folder.path)

    pool = QtCore.QThreadPool.globalInstance()
    explorer = FolderExplorerWidget(pool)
    explorer.show_folder_contents(folder)

    assert "Temporarios" in explorer.subfolder_cards
    card = explorer.subfolder_cards["Temporarios"]
    assert isinstance(card.cover_canvas, _FolderCoverCanvas)
    assert card.cover_canvas._cover_pixmap is None
    assert card.cover_canvas._file_count == 0
    labels_text = [lbl.text() for lbl in card.findChildren(type(card.name_lbl))]
    assert all("Subpasta Real" not in txt for txt in labels_text)
    assert "Nova Subpasta" in explorer.btn_new_subfolder.toolTip()
    assert "Real" not in explorer.btn_new_subfolder.toolTip()

    assert "Cap. 001" in explorer.subfolder_cards
    cap_card = explorer.subfolder_cards["Cap. 001"]
    assert isinstance(cap_card.cover_canvas, _FolderCoverCanvas)
    assert cap_card.cover_canvas._cover_pixmap is not None
    assert not cap_card.cover_canvas._cover_pixmap.isNull()
    assert cap_card.cover_canvas._file_count == 1
    assert cap_card.cover_canvas._total_size > 0

    # 1. Select the subfolder
    explorer.on_subfolder_clicked("Temporarios")
    assert "Temporarios" in explorer.selected_subfolders
    assert card.is_selected is True

    # 2. Deselect via clear_selection
    explorer.clear_selection()
    assert len(explorer.selected_subfolders) == 0
    assert card.is_selected is False

    # 3. Select again and delete via action_delete (mocking confirmation dialog)
    explorer.on_subfolder_clicked("Temporarios")
    monkeypatch.setattr(QtWidgets.QMessageBox, "question", lambda *args, **kwargs: QtWidgets.QMessageBox.StandardButton.Yes)
    explorer.action_delete()

    # Subfolder should be gone from disk and from UI
    assert not (folder.path / "Temporarios").exists()
    assert "Temporarios" not in explorer.subfolder_cards
    assert len(explorer.selected_subfolders) == 0

    explorer.close()


def test_sorting_and_filtering_options(qapp, tmp_path):
    root = tmp_path / "sort_filter_test"
    root.mkdir()
    folder = create_gallery_folder(root, "SortFilterGallery")

    # Add 3 items with distinct properties:
    # 1. aaa.png - size 500, id 1
    # 2. zzz.gif - size 100, id 2
    # 3. mmm.mp4 - size 900, id 3
    folder.db.add_or_update_item(
        archive_key="k1", filename="aaa.png", relative_path="aaa.png",
        extension=".png", media_type="image", file_size=500, hash_partial="h1", status="PRESENT"
    )
    folder.db.add_or_update_item(
        archive_key="k2", filename="zzz.gif", relative_path="zzz.gif",
        extension=".gif", media_type="gif", file_size=100, hash_partial="h2", status="PRESENT"
    )
    folder.db.add_or_update_item(
        archive_key="k3", filename="mmm.mp4", relative_path="mmm.mp4",
        extension=".mp4", media_type="video", file_size=900, hash_partial="h3", status="PRESENT"
    )

    pool = QtCore.QThreadPool.globalInstance()
    explorer = FolderExplorerWidget(pool)
    explorer.show_folder_contents(folder)
    assert len(explorer.displayed_items) == 3

    # Default: date_desc (newest created_at / highest ID first)
    assert [it["filename"] for it in explorer.displayed_items] == ["mmm.mp4", "zzz.gif", "aaa.png"]

    # Selection must survive sort change & refresh inside the same folder
    target_key = explorer.displayed_items[0]["archive_key"]
    explorer.on_media_clicked(explorer.displayed_items[0], is_ctrl=False, is_shift=False)
    assert explorer.selected_keys == {target_key}

    # Date asc (oldest created_at / lowest ID first)
    explorer.set_sort_mode("date_asc")
    assert [it["filename"] for it in explorer.displayed_items] == ["aaa.png", "zzz.gif", "mmm.mp4"]
    assert explorer.selected_keys == {target_key}
    assert explorer.media_cards[target_key].is_selected is True

    explorer.refresh()
    assert explorer.selected_keys == {target_key}
    assert explorer.media_cards[target_key].is_selected is True
    explorer.clear_selection()

    # Name asc (A-Z)
    explorer.set_sort_mode("name_asc")
    assert [it["filename"] for it in explorer.displayed_items] == ["aaa.png", "mmm.mp4", "zzz.gif"]

    # Name desc (Z-A)
    explorer.set_sort_mode("name_desc")
    assert [it["filename"] for it in explorer.displayed_items] == ["zzz.gif", "mmm.mp4", "aaa.png"]

    # Size desc (largest first)
    explorer.set_sort_mode("size_desc")
    assert [it["filename"] for it in explorer.displayed_items] == ["mmm.mp4", "aaa.png", "zzz.gif"]

    # Size asc (smallest first)
    explorer.set_sort_mode("size_asc")
    assert [it["filename"] for it in explorer.displayed_items] == ["zzz.gif", "aaa.png", "mmm.mp4"]

    # Filter: video
    explorer.set_filter_type("video")
    assert len(explorer.displayed_items) == 1
    assert explorer.displayed_items[0]["filename"] == "mmm.mp4"

    # Filter: gif
    explorer.set_filter_type("gif")
    assert len(explorer.displayed_items) == 1
    assert explorer.displayed_items[0]["filename"] == "zzz.gif"

    # Filter: image
    explorer.set_filter_type("image")
    assert len(explorer.displayed_items) == 1
    assert explorer.displayed_items[0]["filename"] == "aaa.png"

    # Filter: all
    explorer.set_filter_type("all")
    assert len(explorer.displayed_items) == 3

    # Test search query preservation across sort/filter change
    explorer.show_folder_contents(folder, search_query="aaa")
    assert len(explorer.displayed_items) == 1
    assert explorer.displayed_items[0]["filename"] == "aaa.png"
    # When sort mode changes, search query "aaa" should be retained!
    explorer.set_sort_mode("size_desc")
    assert len(explorer.displayed_items) == 1
    assert explorer.displayed_items[0]["filename"] == "aaa.png"

    # Reset search
    explorer.show_folder_contents(folder, search_query="")
    assert len(explorer.displayed_items) == 3

    # Test Shift+Click Range Selection
    explorer.set_sort_mode("name_asc")
    # items are: aaa.png, mmm.mp4, zzz.gif
    items = explorer.displayed_items
    # Click first item
    explorer.on_media_clicked(items[0], is_ctrl=False, is_shift=False)
    assert explorer.selected_keys == {items[0]["archive_key"]}
    # Shift-click third item (should select all 3: 0, 1, 2)
    explorer.on_media_clicked(items[2], is_ctrl=False, is_shift=True)
    assert len(explorer.selected_keys) == 3
    assert all(it["archive_key"] in explorer.selected_keys for it in items)

    explorer.close()


def test_explorer_lazy_loading_zoom_slider_and_unseen_filter(qapp, tmp_path):
    root = tmp_path / "collection_lazy"
    root.mkdir()
    folder = create_gallery_folder(root, "LargeGallery")

    for i in range(130):
        fname = f"item_{i:03d}.png"
        folder.db.add_or_update_item(
            archive_key=f"key_{i:03d}",
            filename=fname,
            relative_path=fname,
            extension=".png",
            media_type="image",
            file_size=1024 + i,
            hash_partial=f"hash_{i}",
            status="PRESENT",
            is_seen=1 if i < 5 else 0,
        )

    pool = QtCore.QThreadPool.globalInstance()
    explorer = FolderExplorerWidget(pool)
    explorer.show_folder_contents(folder)

    # Verify viewport virtualization mounts only visible cards + buffer while keeping full displayed_items
    assert len(explorer.displayed_items) == 130
    assert 0 < len(explorer.media_cards) < 130
    initial_mounted_count = len(explorer.media_cards)

    # Virtual height must cover all 130 items up front so the scrollbar thumb never shrinks on scroll
    cols = explorer.get_columns_count()
    rendered_60_h = explorer._compute_rows_height(60, 0, True, cols)
    initial_min_h = explorer.grid_container.minimumHeight()
    assert initial_min_h > rendered_60_h

    # Verify select_all spans full displayed_items and syncs to newly scrolled/rebound viewport cards
    explorer.select_all()
    assert len(explorer.selected_keys) == 130
    assert all(card.is_selected for card in explorer.media_cards.values())

    explorer.scroll.verticalScrollBar().setRange(0, max(1, initial_min_h - 600))
    explorer.scroll.verticalScrollBar().setValue(max(0, initial_min_h - 600))
    explorer._on_scroll_value_changed(explorer.scroll.verticalScrollBar().value())
    assert len(explorer.media_cards) < 130
    assert explorer.displayed_items[-1]["archive_key"] in explorer.media_cards
    assert explorer.grid_container.minimumHeight() == initial_min_h
    assert all(card.is_selected for card in explorer.media_cards.values())
    assert len(explorer._recycled_media_cards) >= 0 and len(explorer.media_cards) <= initial_mounted_count + cols * 2

    # Verify zoom slider resizes cards dynamically and updates virtual scroll height
    explorer.slider_card_size.setValue(210)
    assert explorer.card_width == 210
    assert explorer.grid_container.minimumHeight() > initial_min_h
    first_card = next(iter(explorer.media_cards.values()))
    assert first_card.width() == 210

    # Verify unseen option was removed and type filter works cleanly
    assert explorer.combo_filter_type.findData("unseen") == -1
    explorer.set_filter_type("image")
    assert len(explorer.displayed_items) == 130

    pool.waitForDone(2000)
    explorer.close()


def test_exiting_folder_or_subfolder_deselects_media_and_selects_exited_folder(qapp, tmp_path):
    from PySide6 import QtTest
    from gallery_grabber.core.config import AppConfig
    from gallery_grabber.ui.main_window import MainWindow

    collection = tmp_path / "collection"
    collection.mkdir()
    alpha = create_gallery_folder(collection, "Alpha")
    beta = create_gallery_folder(collection, "Beta")
    create_real_subfolder(beta, "", "SubA")

    img = QtGui.QImage(24, 24, QtGui.QImage.Format.Format_RGB32)
    img.fill(QtGui.QColor("#7C6BF2"))
    img.save(str(beta.path / "root_img.png"))
    img.save(str(beta.path / "SubA" / "sub_img.png"))
    beta.db.sync_disk_files(beta.path)

    cfg = AppConfig(tmp_path / "config.json")
    cfg.default_folder = collection
    win = MainWindow(config=cfg)

    # 1. Open Beta -> enter SubA -> select a file inside SubA
    win.on_folder_opened(beta)
    win.explorer.enter_real_subfolder("SubA")
    sub_item = win.explorer.displayed_items[0]
    sub_key = sub_item["archive_key"]
    QtTest.QTest.mouseClick(win.explorer.media_cards[sub_key], QtCore.Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert win.explorer.selected_keys == {sub_key}
    assert win.inspector.preview_widget._mode == "image"
    assert win.inspector.preview_widget._current_item["archive_key"] == sub_key

    # 2. Exit SubA back to Beta -> media deselected, SubA card selected & previewed
    win.navigate_back()
    qapp.processEvents()
    assert win.explorer.current_rel_subfolder == ""
    assert win.explorer.selected_keys == set()
    assert win.explorer.selected_subfolders == {"SubA"}
    assert win.explorer.subfolder_cards["SubA"].is_selected is True
    assert win.inspector.preview_widget._mode == "folder"
    assert win.inspector.preview_widget._current_item is None
    assert win.inspector.preview_widget._folder_title == "SubA"

    # Also test exiting SubA via root breadcrumb navigation
    win.explorer.enter_real_subfolder("SubA")
    QtTest.QTest.mouseClick(win.explorer.media_cards[sub_key], QtCore.Qt.MouseButton.LeftButton)
    qapp.processEvents()
    win.navigate_to_subfolder("")
    qapp.processEvents()
    assert win.explorer.selected_keys == set()
    assert win.explorer.selected_subfolders == {"SubA"}
    assert win.inspector.preview_widget._mode == "folder"
    assert win.inspector.preview_widget._folder_title == "SubA"

    # 3. Select a file inside Beta root and exit to Home -> media cleared, Beta folder selected & previewed
    root_item = win.explorer.displayed_items[0]
    root_key = root_item["archive_key"]
    QtTest.QTest.mouseClick(win.explorer.media_cards[root_key], QtCore.Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert win.explorer.selected_keys == {root_key}
    assert win.inspector.preview_widget._mode == "image"

    win.go_home()
    qapp.processEvents()
    assert win.current_folder is None
    assert win.explorer.selected_keys == set()
    assert win.explorer.selected_subfolders == set()
    assert win.inspector.current_folder.path == beta.path
    assert win.inspector.preview_widget._mode == "folder"
    assert win.inspector.preview_widget._current_item is None
    assert win.inspector.preview_widget._folder_title == "Beta"

    card_by_name = {c.folder.title: c for c in win.explorer.folder_cards}
    assert card_by_name["Beta"].cover_canvas._selected is True
    assert card_by_name["Alpha"].cover_canvas._selected is False

    # 4. Also test exiting Beta to Home via navigate_back
    win.on_folder_opened(beta)
    QtTest.QTest.mouseClick(win.explorer.media_cards[root_key], QtCore.Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert win.inspector.preview_widget._mode == "image"
    win.navigate_back()
    qapp.processEvents()
    assert win.current_folder is None
    assert win.explorer.selected_keys == set()
    assert win.inspector.preview_widget._mode == "folder"
    assert win.inspector.preview_widget._folder_title == "Beta"
    card_by_name = {c.folder.title: c for c in win.explorer.folder_cards}
    assert card_by_name["Beta"].cover_canvas._selected is True

    win.close()


def test_incremental_delete_container_swap_and_idle_opacity_effect(qapp, tmp_path):
    from PySide6 import QtGui, QtTest

    root = tmp_path / "perf_lib"
    root.mkdir()
    folder = create_gallery_folder(root, "PerfGallery")

    for i in range(4):
        fname = f"media_{i}.png"
        img = QtGui.QImage(32, 32, QtGui.QImage.Format.Format_RGB32)
        img.fill(QtGui.QColor("#3A86FF"))
        img.save(str(folder.path / fname), "PNG")
    folder.db.sync_disk_files(folder.path)

    pool = QtCore.QThreadPool()
    explorer = FolderExplorerWidget(pool)
    explorer.show_folder_contents(folder, sync_disk=False)
    assert len(explorer.displayed_items) == 4

    items = list(explorer.displayed_items)
    first_key = items[0]["archive_key"]
    second_key = items[1]["archive_key"]
    third_key = items[2]["archive_key"]
    fourth_key = items[3]["archive_key"]

    # First media card flows inline next to Nova Subpasta on row 0 and matches its exact size
    assert explorer.add_subfolder_card is not None
    assert explorer.add_subfolder_card.size() == explorer.media_cards[first_key].size()
    assert explorer.media_cards[first_key].pos().y() == 0
    assert explorer.media_cards[first_key].pos().x() > 0

    surviving_card = explorer.media_cards[second_key]
    dummy_pix = QtGui.QPixmap(32, 32)
    dummy_pix.fill(QtGui.QColor("#FF006E"))
    surviving_card.set_pixmap(dummy_pix)
    surviving_card_id = id(surviving_card)

    # 1. Idle MediaCard disables QGraphicsOpacityEffect; cut enables it; clearing disables it
    assert surviving_card._thumb_opacity_effect.isEnabled() is False
    assert surviving_card._thumb_opacity_effect.opacity() == 1.0
    surviving_card.set_clipboard_state("cut")
    assert surviving_card._thumb_opacity_effect.isEnabled() is True
    assert surviving_card._thumb_opacity_effect.opacity() < 0.6
    surviving_card.set_clipboard_state(None)
    assert surviving_card._thumb_opacity_effect.isEnabled() is False

    # 2. Incremental delete removes ONLY deleted card(s) and keeps surviving cards + thumbnails intact
    opened: list[tuple[list, int]] = []
    explorer.media_item_opened.connect(lambda lst, idx: opened.append((lst, idx)))

    removed = explorer.remove_media_items_from_grid({first_key})
    assert removed == 1
    assert first_key not in explorer.media_cards
    assert [it["archive_key"] for it in explorer.displayed_items] == [second_key, third_key, fourth_key]
    assert explorer._rendered_media_count == 3
    assert explorer.media_cards[second_key] is surviving_card
    assert id(explorer.media_cards[second_key]) == surviving_card_id
    assert surviving_card._raw_pixmap is not None and not surviving_card._raw_pixmap.isNull()

    # Double-clicking surviving card (formerly index 1, now index 0) emits index 0 dynamically
    surviving_card.double_clicked.emit(surviving_card.item)
    assert len(opened) == 1 and opened[0][1] == 0

    # 3. clear_grid() recycles mounted MediaCards into pool instead of destroying them
    explorer.clear_grid()
    assert len(explorer.media_cards) == 0
    assert len(explorer._recycled_media_cards) >= 3

    # 4. Persistent Library Home reuses FolderCard instances when returning from a folder
    second_folder = create_gallery_folder(root, "SecondGallery")
    explorer.show_folders([folder, second_folder])
    initial_fcards = list(explorer.folder_cards)
    assert len(initial_fcards) == 2

    explorer.show_folder_contents(folder, sync_disk=False)
    assert explorer._view_stack.currentIndex() == 1
    explorer.show_folders([folder, second_folder])
    assert explorer._view_stack.currentIndex() == 0
    assert explorer.folder_cards == initial_fcards

    # 5. ThumbnailWorker skips off-screen items immediately when should_skip returns True
    from gallery_grabber.core.thumbnails import ThumbnailWorker

    skipped_keys: list[str] = []
    ready_keys: list[str] = []
    worker = ThumbnailWorker(
        "offscreen_key",
        folder.path / "media_1.png",
        folder.thumbs_dir,
        target_size=QtCore.QSize(160, 120),
        should_skip=lambda: True,
    )
    worker.signals.skipped.connect(skipped_keys.append)
    worker.signals.image_ready.connect(lambda k, _img: ready_keys.append(k))
    worker.run()
    assert skipped_keys == ["offscreen_key"]
    assert ready_keys == []

    # 6. FolderCard hitbox matches folder silhouette + title text only (ignores top-right notch & title side margins)
    short_folder = create_gallery_folder(root, "Ab")
    explorer.invalidate_library_cache()
    explorer.show_folders([short_folder])
    explorer.show()
    qapp.processEvents()
    fcard = explorer.folder_cards[0]

    cover_center = fcard.cover_canvas.mapTo(fcard, fcard.cover_canvas.rect().center())
    title_center = fcard.title_lbl.mapTo(fcard, fcard.title_lbl.rect().center())
    top_right_notch = fcard.cover_canvas.mapTo(fcard, QtCore.QPoint(fcard.cover_canvas.width() - 6, 4))
    title_side_empty = fcard.title_lbl.mapTo(fcard, QtCore.QPoint(fcard.title_lbl.width() - 4, fcard.title_lbl.height() // 2))

    assert fcard.is_hit_at(cover_center) is True
    assert fcard.is_hit_at(title_center) is True
    assert fcard.is_hit_at(top_right_notch) is False
    assert fcard.is_hit_at(title_side_empty) is False

    # Clicking cover selects folder; clicking empty side margin next to title deselects it
    QtTest.QTest.mouseClick(fcard, QtCore.Qt.MouseButton.LeftButton, pos=cover_center)
    assert short_folder.path.resolve() in explorer.selected_folder_paths
    QtTest.QTest.mouseClick(fcard, QtCore.Qt.MouseButton.LeftButton, pos=title_side_empty)
    assert len(explorer.selected_folder_paths) == 0

    pool.waitForDone(2000)
    explorer.close()

"""Tests for automatic site tag extraction, downloader/verifier integration, booru search, and clickable UI chips."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

from gallery_grabber.core.config import AppConfig
from gallery_grabber.core.downloader import GalleryDLDownloader
from gallery_grabber.core.folder import create_gallery_folder
from gallery_grabber.core.gdl_bootstrap import GG_TAGS_PREFIX
from gallery_grabber.core.tags import (
    extract_tags_from_metadata,
    item_matches_search_query,
    parse_search_tokens,
)
from gallery_grabber.core.verifier import GalleryDLVerifier
from gallery_grabber.ui.main_window import MainWindow
from gallery_grabber.ui.viewer_widgets import ViewerInfoDrawer


def test_extract_tags_from_metadata_booru_pixiv_e621_twitter():
    # Rule34 / Danbooru space-separated + categorized tags
    booru_tags = extract_tags_from_metadata({
        "tags": "1girl solo blue_eyes #long_hair",
        "tags_artist": ["some_artist"],
        "tags_character": "char_one",
    })
    assert booru_tags == ["1girl", "solo", "blue_eyes", "long_hair", "some_artist", "char_one"]

    # Pixiv official English translations + dropping untranslated CJK tags
    pixiv_tags = extract_tags_from_metadata({
        "tags": [
            {"name": "風景", "translated_name": "landscape"},
            {"name": "オリジナル1000users入り", "translated_name": None},
            "Illustration",
            "日本語タグ",
        ],
        "tags_general": [{"name": "Digital Art"}],
    })
    assert pixiv_tags == ["landscape", "illustration", "digital art"]

    # e621 nested dict tags + Twitter hashtags
    e621_tags = extract_tags_from_metadata({
        "tags": {"artist": ["Painter_A"], "species": ["fox", "canid"]},
        "hashtags": ["Artwork", "#Sketch"],
    })
    assert e621_tags == ["painter_a", "fox", "canid", "artwork", "sketch"]

    assert extract_tags_from_metadata(None) == []


def test_booru_tag_search_query_and_exclusions():
    tokens = parse_search_tokens('#blue_eyes tag:1girl -nsfw "digital art"')
    assert tokens == [
        {"negate": False, "tag_only": True, "term": "blue_eyes"},
        {"negate": False, "tag_only": True, "term": "1girl"},
        {"negate": True, "tag_only": False, "term": "nsfw"},
        {"negate": False, "tag_only": False, "term": "digital art"},
    ]

    item_match = {
        "filename": "rule34_101.jpg",
        "extension": ".jpg",
        "tags": "1girl,blue_eyes,solo",
    }
    item_excluded = {
        "filename": "rule34_102.jpg",
        "extension": ".jpg",
        "tags": "1girl,blue_eyes,nsfw",
    }
    item_filename_only = {
        "filename": "blue_eyes_sketch.png",
        "extension": ".png",
        "tags": "sketch",
    }

    assert item_matches_search_query(item_match, "Rule34", "#blue_eyes #1girl -nsfw") is True
    assert item_matches_search_query(item_excluded, "Rule34", "#blue_eyes #1girl -nsfw") is False
    # `#` / `tag:` enforces strict tag matching (should not match filename alone)
    assert item_matches_search_query(item_filename_only, "Sketches", "#blue_eyes") is False
    # Plain term still matches filename/folder/tags
    assert item_matches_search_query(item_filename_only, "Sketches", "blue_eyes sketches") is True


def test_downloader_captures_gg_tags_marker_and_merges_with_manual_tags(tmp_path):
    lib = tmp_path / "Lib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "Rule34_Test", urls=["https://rule34.xxx/index.php?page=post&s=view&id=1"])

    dl_file = folder.path / "rule34_1.jpg"
    dl_file.write_bytes(b"\xff\xd8\xff\xd9fakejpeg")

    dl = GalleryDLDownloader()
    dl.current_folder = folder
    dl.current_url = folder.sources[0]["url"]

    # Seed manual tag after indexing to confirm site tags merge without overwriting manual tags
    class _FakeProc:
        def __init__(self, output: str):
            self._buf = output.encode("utf-8")

        def readAllStandardOutput(self):
            class _QByte:
                def __init__(self, b: bytes):
                    self._b = b

                def data(self):
                    return self._b

            b = self._buf
            self._buf = b""
            return _QByte(b)

    emitted_logs: list[str] = []
    dl.log_received.connect(emitted_logs.append)

    marker_payload = json.dumps({"path": str(dl_file), "tags": ["1girl", "solo", "blue_eyes"]})
    dl.process = _FakeProc(f"{dl_file}\n")
    dl._on_stdout()

    row = folder.db.get_item_by_filename("rule34_1.jpg")
    assert row is not None
    folder.db.add_tags(row["archive_key"], ["favorita_manual"])

    dl.process = _FakeProc(f"{GG_TAGS_PREFIX}{marker_payload}\n")
    dl._on_stdout()

    updated = folder.db.get_item_by_key(row["archive_key"])
    assert updated is not None
    saved_tags = set(updated["tags"].split(","))
    assert {"favorita_manual", "1girl", "solo", "blue_eyes"}.issubset(saved_tags)
    # Marker must stay hidden from user CMD logs
    assert all(GG_TAGS_PREFIX not in line for line in emitted_logs)


def test_verifier_sync_tags_mode_updates_existing_items_without_downloading(tmp_path):
    lib = tmp_path / "Lib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "Rule34_Existing", urls=["https://rule34.xxx/index.php?page=post&s=list"])

    img = folder.path / "pixiv_555_art.jpg"
    img.write_bytes(b"fakeimagecontent")
    folder.db.sync_disk_files(folder.path)
    existing_row = folder.db.get_item_by_filename("pixiv_555_art.jpg")
    assert existing_row is not None
    # Seed old Japanese tag + English manual tag; sync_tags should clean Japanese and keep English manual
    folder.db.set_tags(existing_row["archive_key"], ["風景", "manual_fav"])

    ver = GalleryDLVerifier()
    ver.folder = folder
    ver.mode = "sync_tags"
    ver.current_url = folder.sources[0]["url"]
    ver._parent_url_map = {ver.current_url: ver.current_url}
    ver.found_items.clear()
    ver.found_keys.clear()
    ver.is_cancelling = False
    ver._current_url_early_aborted = False

    ver._process_remote_item(
        "https://cdn.example/art.jpg",
        {
            "category": "pixiv",
            "id": 555,
            "filename": "art",
            "extension": "jpg",
            "tags": [
                {"name": "風景", "translated_name": "landscape"},
                {"name": "オリジナル", "translated_name": None},
            ],
        },
    )

    assert len(ver.found_items) == 1
    assert ver.found_items[0]["tags"] == ["manual_fav", "landscape"]
    row = folder.db.get_item_by_filename("pixiv_555_art.jpg")
    assert row is not None
    assert set(row["tags"].split(",")) == {"manual_fav", "landscape"}


def test_global_search_tag_chips_and_inspector_tag_click(qtbot, tmp_path):
    lib = tmp_path / "Library"
    lib.mkdir()
    f1 = create_gallery_folder(lib, "Galeria_A", urls=["https://rule34.xxx/1"])
    f2 = create_gallery_folder(lib, "Galeria_B", urls=["https://pixiv.net/1"])

    (f1.path / "a1.jpg").write_bytes(b"a1")
    (f2.path / "b1.png").write_bytes(b"b1")
    f1.db.sync_disk_files(f1.path)
    f2.db.sync_disk_files(f2.path)

    k1 = f1.db.get_item_by_filename("a1.jpg")["archive_key"]
    k2 = f2.db.get_item_by_filename("b1.png")["archive_key"]
    f1.db.add_tags(k1, ["blue_eyes", "1girl"])
    f2.db.add_tags(k2, ["blue_eyes", "landscape", "nsfw"])

    cfg = AppConfig(tmp_path / "settings.json")
    cfg.default_folder = lib
    cfg.minimize_to_tray = False

    win = MainWindow(config=cfg)
    qtbot.addWidget(win)
    win.load_galleries()

    # Clicking sidebar "Tags" button directly opens Tags & Busca Global view
    win.left_sidebar.btn_tags.click()
    assert win.workspace_stack.currentWidget() is win.global_search_view
    assert win.global_search_view.tag_chips_scroll.isHidden() is False

    # Open folder f1 and confirm explorer "Importar Tags" button emits sync_tags_requested
    win.on_folder_opened(f1)
    sync_signals: list[str] = []
    win.explorer.sync_tags_requested.disconnect(win.start_sync_tags)
    win.explorer.sync_tags_requested.connect(lambda fold: sync_signals.append(fold.title))
    win.explorer.btn_folder_sync_tags.click()
    assert sync_signals == ["Galeria_A"]

    item_a1 = dict(f1.db.get_item_by_key(k1))
    win.inspector.preview_media(item_a1)
    assert win.inspector.media_tags_card.isHidden() is False

    # Clicking a tag chip in Inspector opens Global Search filtered by #1girl
    chip_buttons = win.inspector.tags_chip_container.findChildren(type(win.inspector.btn_sync_tags))
    btn_1girl = next(b for b in chip_buttons if b.text() == "#1girl")
    btn_1girl.click()
    assert win.workspace_stack.currentWidget() is win.global_search_view
    assert win.search_input.text() == "#1girl"
    assert "1 resultado(s)" in win.global_search_view.lbl_subtitle.text()

    # Global Search top chips visible and booru exclusion query works across all folders
    assert win.global_search_view.tag_chips_scroll.isHidden() is False
    win.global_search_view.search(win.folders, "#blue_eyes -nsfw")
    assert "1 resultado(s)" in win.global_search_view.lbl_subtitle.text()

    win.global_search_view.search(win.folders, "#blue_eyes")
    assert "2 resultado(s)" in win.global_search_view.lbl_subtitle.text()

    # ViewerInfoDrawer clickable tag signal triggers search_by_tag cleanly
    drawer = ViewerInfoDrawer()
    qtbot.addWidget(drawer)
    drawer.tag_clicked.connect(win.search_by_tag)
    drawer.set_item_info(dict(f2.db.get_item_by_key(k2)), f2.path / "b1.png")
    assert "#landscape" in drawer._fields["tags"].text()
    drawer._fields["tags"].linkActivated.emit("landscape")
    assert win.search_input.text() == "#landscape"
    assert "1 resultado(s)" in win.global_search_view.lbl_subtitle.text()

    win.close()


def test_folder_excluded_tags_persistence_verifier_and_settings_ui(qtbot, tmp_path):
    from gallery_grabber.core.folder import GalleryFolder
    from gallery_grabber.core.tags import find_matching_excluded_tags, normalize_excluded_tags
    from gallery_grabber.ui.folder_settings_dialog import FolderSettingsDialog

    # 1. Normalization & case/underscore/hash insensitive matching
    assert normalize_excluded_tags(" #Beach, blue_eyes ; Beach ") == ["beach", "blue eyes"]
    assert find_matching_excluded_tags(["faust_(project_moon)", "beach", "1girl"], ["BEACH", "sketch"]) == ["beach"]
    assert find_matching_excluded_tags(["swimsuit", "blue_eyes"], ["blue_eyes"]) == ["blue eyes"]

    # 2. Persistence in GalleryFolder (.gallery/config.json)
    lib = tmp_path / "ExclLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "DanbooruFaust", urls=["https://danbooru.donmai.us/posts?tags=faust_(project_moon)"])
    folder.excluded_tags = ["beach", "nsfw"]
    reloaded = GalleryFolder(folder.path)
    assert reloaded.excluded_tags == ["beach", "nsfw"]

    # 3. Verifier skips items containing excluded tags during check_new / rescan
    ver = GalleryDLVerifier()
    ver.folder = reloaded
    ver.mode = "check_new"
    ver.current_url = reloaded.sources[0]["url"]
    ver._parent_url_map = {ver.current_url: ver.current_url}
    ver.found_items.clear()
    ver.found_keys.clear()
    ver.is_cancelling = False
    ver._current_url_early_aborted = False

    ver._process_remote_item(
        "https://cdn.example/beach_faust.jpg",
        {
            "category": "danbooru",
            "id": 1001,
            "filename": "beach_faust",
            "extension": "jpg",
            "tag_string": "faust_(project_moon) beach 1girl",
        },
    )
    assert len(ver.found_items) == 0

    ver._process_remote_item(
        "https://cdn.example/normal_faust.jpg",
        {
            "category": "danbooru",
            "id": 1002,
            "filename": "normal_faust",
            "extension": "jpg",
            "tag_string": "faust_(project_moon) 1girl solo",
        },
    )
    assert len(ver.found_items) == 1
    assert "normal_faust" in ver.found_items[0]["filename"]

    # 4. FolderSettingsDialog reads & saves excluded_tags_input cleanly
    dlg = FolderSettingsDialog(reloaded)
    qtbot.addWidget(dlg)
    assert dlg.excluded_tags_input.text() == "beach, nsfw"
    dlg.excluded_tags_input.setText("beach, comic, #sketch")
    dlg._on_excluded_tags_changed()
    assert reloaded.excluded_tags == ["beach", "comic", "sketch"]
    dlg.close()


def test_global_search_ctrl_a_selects_all_beyond_initial_batch_and_120_items(qapp, qtbot, tmp_path):
    from PySide6 import QtCore, QtTest
    from gallery_grabber.ui.views import FEED_BATCH_SIZE, GlobalSearchViewWidget

    lib = tmp_path / "ManyTagsLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "ManyTags", urls=[])
    total_items = 140
    for i in range(total_items):
        p = folder.path / f"img_{i:03d}.jpg"
        p.write_bytes(b"img")
    folder.db.sync_disk_files(folder.path)
    for row in folder.db.get_items(status="PRESENT"):
        folder.db.add_tags(row["archive_key"], ["faust"])

    view = GlobalSearchViewWidget()
    qtbot.addWidget(view)
    view.show()
    view.activateWindow()
    view.search([folder], "#faust")
    qapp.processEvents()

    assert len(view._entries) == total_items
    assert len(view._cards) == FEED_BATCH_SIZE

    view.search_edit.setFocus()
    view._toggle_tag_in_query("faust")
    view._toggle_tag_in_query("faust")
    qapp.processEvents()
    assert qapp.focusWidget() is view

    QtTest.QTest.keyClick(view, QtCore.Qt.Key.Key_A, QtCore.Qt.KeyboardModifier.ControlModifier)
    qapp.processEvents()
    assert len(view.selected_keys) == total_items
    assert all(card.is_selected is True for card in view._cards)

    # Scrolling down renders the next batch and preserves visual selection
    view._render_next_batch()
    assert len(view._cards) == FEED_BATCH_SIZE * 2
    assert all(card.is_selected is True for card in view._cards)
    view.close()

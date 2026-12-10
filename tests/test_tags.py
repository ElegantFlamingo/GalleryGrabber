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
    qtbot.waitUntil(lambda: not win.global_search_view.tag_chips_scroll.isHidden(), timeout=3000)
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
    qtbot.waitUntil(lambda: "1 resultado(s)" in win.global_search_view.lbl_subtitle.text(), timeout=3000)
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
    qtbot.waitUntil(lambda: "1 resultado(s)" in win.global_search_view.lbl_subtitle.text(), timeout=3000)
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

    # 4. FolderSettingsDialog reads & saves excluded_tags_editor chips cleanly
    dlg = FolderSettingsDialog(reloaded)
    qtbot.addWidget(dlg)
    assert dlg.excluded_tags_editor.tags() == ["beach", "nsfw"]
    dlg.excluded_tags_editor.set_tags(["beach", "comic", "#sketch"], emit=True)
    assert reloaded.excluded_tags == ["beach", "comic", "sketch"]
    dlg.excluded_tags_editor.line_edit.setText("wip")
    dlg.excluded_tags_editor.commit_pending_input()
    assert reloaded.excluded_tags == ["beach", "comic", "sketch", "wip"]
    dlg.close()


def test_tag_filter_full_package_rules_global_whitelist_ui_and_cleanup(qapp, qtbot, tmp_path, monkeypatch):
    from gallery_grabber.core.config import AppConfig
    from gallery_grabber.core.folder import GalleryFolder
    from gallery_grabber.core.tags import (
        evaluate_tag_filters,
        find_matching_excluded_tags,
        matches_required_tags,
        normalize_tag_rules,
    )
    from gallery_grabber.ui.folder_settings_dialog import FolderSettingsDialog
    from gallery_grabber.ui.folder_view import FolderExplorerWidget
    from gallery_grabber.ui.settings_dialog import SettingsDialog

    # 1. Wildcards + compound (+) rules + whitelist evaluation
    assert normalize_tag_rules("sketch*, #Comic + Monochrome, blue_eyes") == [
        "sketch*",
        "comic + monochrome",
        "blue eyes",
    ]
    assert find_matching_excluded_tags(["sketch_rough", "1girl"], ["sketch*"]) == ["sketch*"]
    assert find_matching_excluded_tags(["comic", "1girl"], ["comic + monochrome"]) == []
    assert find_matching_excluded_tags(["comic", "monochrome", "1girl"], ["comic + monochrome"]) == [
        "comic + monochrome"
    ]
    assert matches_required_tags(["1girl", "original"], ["1girl", "solo + elf"]) is True
    assert matches_required_tags(["1boy", "elf"], ["1girl", "solo + elf"]) is False
    assert matches_required_tags(["solo", "elf"], ["1girl", "solo + elf"]) is True

    allowed, reason = evaluate_tag_filters(
        ["1girl", "comic", "monochrome"],
        excluded_tags=["comic + monochrome"],
        required_tags=["1girl"],
    )
    assert allowed is False
    assert "comic + monochrome" in reason

    allowed2, reason2 = evaluate_tag_filters(
        ["1boy", "original"],
        excluded_tags=["sketch*"],
        required_tags=["1girl"],
    )
    assert allowed2 is False
    assert "1girl" in reason2

    # 2. AppConfig global blacklist + GalleryFolder inheritance & whitelist persistence
    cfg_path = tmp_path / "settings.json"
    cfg = AppConfig(config_file=cfg_path)
    cfg.global_excluded_tags = ["ai_generated", "censored*"]
    cfg_reloaded = AppConfig(config_file=cfg_path)
    assert cfg_reloaded.global_excluded_tags == ["ai generated", "censored*"]

    lib = tmp_path / "FullTagLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "ArtistA", urls=["https://danbooru.donmai.us/posts?tags=test"])
    folder.excluded_tags = ["sketch*"]
    folder.required_tags = ["1girl"]
    folder.inherit_global_excluded_tags = True

    reloaded = GalleryFolder(folder.path)
    assert reloaded.excluded_tags == ["sketch*"]
    assert reloaded.required_tags == ["1girl"]
    assert reloaded.inherit_global_excluded_tags is True
    assert reloaded.get_effective_excluded_tags(cfg_reloaded.global_excluded_tags) == [
        "ai generated",
        "censored*",
        "sketch*",
    ]

    reloaded.inherit_global_excluded_tags = False
    assert reloaded.get_effective_excluded_tags(cfg_reloaded.global_excluded_tags) == ["sketch*"]
    reloaded.inherit_global_excluded_tags = True

    # 3. Database tag counts + matching items query + Verifier respects global + whitelist
    (reloaded.path / "keep.jpg").write_bytes(b"keep")
    (reloaded.path / "drop_ai.jpg").write_bytes(b"drop_ai")
    (reloaded.path / "drop_no_girl.jpg").write_bytes(b"drop_no_girl")
    reloaded.db.sync_disk_files(reloaded.path)
    items_by_name = {row["filename"]: row["archive_key"] for row in reloaded.db.get_items(status="PRESENT")}
    reloaded.db.add_tags(items_by_name["keep.jpg"], ["1girl", "original"])
    reloaded.db.add_tags(items_by_name["drop_ai.jpg"], ["1girl", "ai_generated"])
    reloaded.db.add_tags(items_by_name["drop_no_girl.jpg"], ["1boy", "original"])

    counts = dict(reloaded.db.get_tag_counts())
    assert counts["original"] == 2
    assert counts["1girl"] == 2
    assert counts["ai generated"] == 1

    eff_excl = reloaded.get_effective_excluded_tags(cfg_reloaded.global_excluded_tags)
    matches = reloaded.db.get_items_matching_tag_filters(excluded_tags=eff_excl, required_tags=reloaded.required_tags)
    matched_names = sorted(m["filename"] for m in matches)
    assert matched_names == ["drop_ai.jpg", "drop_no_girl.jpg"]

    ver = GalleryDLVerifier()
    ver.folder = reloaded
    ver.global_excluded_tags = cfg_reloaded.global_excluded_tags
    ver.mode = "check_new"
    ver.current_url = reloaded.sources[0]["url"]
    ver._parent_url_map = {ver.current_url: ver.current_url}
    ver.found_items.clear()
    ver.found_keys.clear()
    ver.is_cancelling = False
    ver._current_url_early_aborted = False

    ver._process_remote_item(
        "https://cdn.example/global_blocked.jpg",
        {"category": "danbooru", "id": 1, "filename": "global_blocked", "extension": "jpg", "tag_string": "1girl ai_generated"},
    )
    ver._process_remote_item(
        "https://cdn.example/missing_whitelist.jpg",
        {"category": "danbooru", "id": 2, "filename": "missing_whitelist", "extension": "jpg", "tag_string": "1boy solo"},
    )
    ver._process_remote_item(
        "https://cdn.example/accepted.jpg",
        {"category": "danbooru", "id": 3, "filename": "accepted", "extension": "jpg", "tag_string": "1girl solo"},
    )
    assert len(ver.found_items) == 1
    assert "accepted" in ver.found_items[0]["filename"]

    # 4. FolderSettingsDialog chips, inherited global toggle, autocomplete & retroactive trash
    dlg = FolderSettingsDialog(reloaded, config=cfg_reloaded)
    qtbot.addWidget(dlg)
    assert dlg.chk_inherit_global.isChecked() is True
    assert dlg.excluded_tags_editor._inherited_tags == ["ai generated", "censored*"]
    assert dlg.excluded_tags_editor.tags() == ["sketch*"]
    assert dlg.required_tags_editor.tags() == ["1girl"]
    assert "2" in dlg.lbl_filter_impact.text()
    assert dlg.btn_preview_filtered.isEnabled() is True
    assert dlg.btn_trash_filtered.isEnabled() is True
    assert "1girl (2)" in dlg.excluded_tags_editor._completer_model.stringList()

    from PySide6 import QtWidgets
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        lambda *a, **kw: QtWidgets.QMessageBox.StandardButton.Yes,
    )
    dlg._on_trash_filtered_clicked()
    remaining = [r["filename"] for r in reloaded.db.get_items(status="PRESENT")]
    assert remaining == ["keep.jpg"]
    assert "0" in dlg.lbl_filter_impact.text()
    assert dlg.btn_trash_filtered.isEnabled() is False
    dlg.close()

    # 5. FolderExplorerWidget archive-key filter & banner
    from PySide6 import QtCore
    explorer = FolderExplorerWidget(QtCore.QThreadPool.globalInstance())
    qtbot.addWidget(explorer)
    explorer.show()
    explorer.show_folder_contents(reloaded, sync_disk=False)
    explorer.set_archive_key_filter([items_by_name["keep.jpg"]])
    assert explorer._tag_filter_banner.isVisible() is True
    assert len(explorer.displayed_items) == 1
    explorer.clear_archive_key_filter()
    assert explorer._tag_filter_banner.isVisible() is False

    # 6. SettingsDialog global blacklist chip editor persistence
    sdlg = SettingsDialog(cfg_reloaded)
    qtbot.addWidget(sdlg)
    assert sdlg.global_excluded_tags_editor.tags() == ["ai generated", "censored*"]
    sdlg.global_excluded_tags_editor.add_rules(["comic + monochrome"])
    assert AppConfig(config_file=cfg_path).global_excluded_tags == [
        "ai generated",
        "censored*",
        "comic + monochrome",
    ]
    sdlg.close()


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


def test_async_feed_and_global_search_with_recent_items_query(qapp, qtbot, tmp_path):
    import time
    from gallery_grabber.ui.views import FeedViewWidget, GlobalSearchViewWidget

    lib = tmp_path / "AsyncViewsLib"
    lib.mkdir()
    folder = create_gallery_folder(lib, "AsyncFolder", urls=[])
    for i in range(5):
        (folder.path / f"item_{i}.jpg").write_bytes(b"img")
    folder.db.sync_disk_files(folder.path)
    items = folder.db.get_items(status="PRESENT")
    folder.db.add_tags(items[0]["archive_key"], ["faust"])

    recent2 = folder.db.get_recent_items(limit=2)
    assert len(recent2) == 2

    feed = FeedViewWidget()
    qtbot.addWidget(feed)
    feed.refresh_async([folder])
    deadline = time.monotonic() + 3.0
    while len(feed._entries) == 0 and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
    assert len(feed._entries) == 5

    gsearch = GlobalSearchViewWidget()
    qtbot.addWidget(gsearch)
    gsearch.search_async([folder], "#faust")
    deadline = time.monotonic() + 3.0
    while len(gsearch._entries) == 0 and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
    assert len(gsearch._entries) == 1
    assert gsearch._entries[0][1]["filename"] == items[0]["filename"]
    feed.close()
    gsearch.close()

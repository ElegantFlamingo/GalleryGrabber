"""
Automated unit & integration tests for Stage 4:
- SSRF prevention (blocking private/local IPs and non-HTTP protocols);
- Content-Type validation for remote thumbnail fetcher;
- Full State Cycle test (PRESENT, IGNORED_OR_DELETED, MISSING, moved to subfolder);
- Early abort in 'Verificar Novos' and recovery in 'Reescanear Faltantes';
- Selection Dialog UI and persistence of ignored items.
"""

import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import pytest
from pathlib import Path
from PySide6 import QtWidgets, QtGui

from gallery_grabber.core.config import AppConfig
from gallery_grabber.core.folder import create_gallery_folder
from gallery_grabber.core.thumbnail_fetcher import (
    validate_remote_url_safety,
    fetch_remote_thumbnail_bytes,
    SecurityError
)
from gallery_grabber.core.verifier import GalleryDLVerifier
from gallery_grabber.ui.scan_progress_dialog import ScanProgressDialog
from gallery_grabber.ui.selection_dialog import SelectionDialog, SelectionItemWidget


@pytest.fixture(scope="session")
def qapp():
    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication([])
    return app


# ============================================================================
# 1. SSRF & Remote Thumbnail Security Tests
# ============================================================================

def test_ssrf_prevention_private_ips():
    # Test blocked schemes
    with pytest.raises(SecurityError, match="Protocolo inseguro"):
        validate_remote_url_safety("file:///etc/passwd")

    with pytest.raises(SecurityError, match="Protocolo inseguro"):
        validate_remote_url_safety("ftp://example.com/image.png")

    # Test blocked localhost and private IP addresses
    private_targets = [
        "http://127.0.0.1/secret.png",
        "http://127.0.0.2:8080/image.jpg",
        "http://localhost/thumb.png",
        "http://192.168.1.1/router.jpg",
        "http://10.0.0.1/admin.png",
        "http://172.16.0.1/intranet.png",
        "http://169.254.169.254/latest/meta-data/"
    ]
    for url in private_targets:
        with pytest.raises(SecurityError, match="Acesso bloqueado ao IP de rede privada/local"):
            validate_remote_url_safety(url)


def test_ssrf_allowed_public_ips(monkeypatch):
    import socket
    # Direct public IP literals require no DNS and should pass
    validate_remote_url_safety("http://8.8.8.8/image.png")
    validate_remote_url_safety("https://1.1.1.1/thumb.jpg")

    # Mocked public hostname resolution
    def mock_getaddrinfo(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', port))]

    monkeypatch.setattr(socket, "getaddrinfo", mock_getaddrinfo)
    validate_remote_url_safety("https://images.unsplash.com/photo-1.jpg")


def test_content_type_validation_rejects_non_images(monkeypatch):
    import urllib.request

    class MockResponse:
        def __init__(self):
            self.headers = {"Content-Type": "text/html; charset=utf-8"}
        def read(self, size=-1):
            return b"<html><body>Not an image</body></html>"
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass

    class MockOpener:
        def open(self, req, timeout=10.0):
            return MockResponse()

    monkeypatch.setattr(urllib.request, "build_opener", lambda *args: MockOpener())

    with pytest.raises(ValueError, match="Content-Type inválido ou não é imagem"):
        fetch_remote_thumbnail_bytes("http://8.8.8.8/not_an_image")


# ============================================================================
# 2. Full State Cycle Test (Etapa 4 Specification)
# ============================================================================

def test_full_state_cycle_verification(tmp_path):
    """
    Specification requirement:
    1. Folder with 5 PRESENT files.
    2. User deletes 2 files (IGNORED_OR_DELETED) and moves 1 file to a real subfolder.
    3. Run 'Verificar Novos' -> must return 0 new files.
    4. Run 'Reescanear Faltantes' -> must recognize the file in the subfolder and
       return exactly the 2 deleted files with is_previously_deleted=True.
    """
    folder = create_gallery_folder(
        default_folder=tmp_path,
        title="State Cycle Test",
        urls=["https://danbooru.donmai.us/posts"]
    )
    folder_path = folder.path

    # 1. Create 5 sample files and index them as PRESENT
    file_names = [f"file_{i}.png" for i in range(1, 6)]
    for fn in file_names:
        p = folder_path / fn
        p.write_bytes(f"content_{fn}".encode("utf-8"))

    # Initial disk sync -> 5 files PRESENT
    folder.db.sync_disk_files(folder.path)
    present_items = folder.db.get_items(status="PRESENT")
    assert len(present_items) == 5

    # 2. User deletes 2 files via the app (file_1.png and file_2.png)
    item1 = folder.db.find_item(filename="file_1.png")
    item2 = folder.db.find_item(filename="file_2.png")
    assert item1 is not None and item2 is not None

    folder.db.mark_as_ignored_or_deleted(item1["archive_key"])
    folder.db.mark_as_ignored_or_deleted(item2["archive_key"])
    (folder_path / "file_1.png").unlink()
    (folder_path / "file_2.png").unlink()

    # User moves 1 file to a real subfolder (file_3.png -> my_subfolder/file_3.png)
    subfolder = folder_path / "my_subfolder"
    subfolder.mkdir()
    (folder_path / "file_3.png").rename(subfolder / "file_3.png")

    # 3. Test 'Verificar Novos' mode simulation:
    # Remote feed lists all 5 original files.
    remote_feed = [
        {"filename": fn, "url": f"https://danbooru.donmai.us/files/{fn}", "extension": "png", "category": "danbooru"}
        for fn in file_names
    ]

    verifier = GalleryDLVerifier()
    verifier.folder = folder
    verifier.mode = "check_new"
    verifier.early_abort_threshold = 5

    found_new = []
    for item in remote_feed:
        # Simulate _process_remote_item logic
        fn = item["filename"]
        existing = folder.db.find_item(filename=fn)
        if existing and existing["status"] in ("PRESENT", "IGNORED_OR_DELETED"):
            # Already known -> ignored
            continue
        else:
            found_new.append(item)

    # Must return 0 new files because files 1 and 2 are IGNORED_OR_DELETED,
    # and files 3, 4, 5 are PRESENT!
    assert len(found_new) == 0

    # 4. Test 'Reescanear Faltantes' mode simulation:
    # First, physical sync: recognizes file_3.png inside 'my_subfolder' via hash!
    folder.db.sync_disk_files(folder.path)
    item3 = folder.db.find_item(filename="file_3.png")
    assert item3["status"] == "PRESENT"
    assert "my_subfolder" in item3["relative_path"]

    verifier.mode = "rescan_missing"
    found_missing = []
    for item in remote_feed:
        fn = item["filename"]
        existing = folder.db.find_item(filename=fn)
        if existing and existing["status"] == "PRESENT":
            continue
        else:
            is_prev_deleted = (existing is not None and existing["status"] == "IGNORED_OR_DELETED")
            found_missing.append({
                "filename": fn,
                "url": item["url"],
                "is_previously_deleted": is_prev_deleted
            })

    # Must return EXACTLY the 2 deleted files (file_1 and file_2)!
    assert len(found_missing) == 2
    missing_filenames = {m["filename"] for m in found_missing}
    assert missing_filenames == {"file_1.png", "file_2.png"}
    for m in found_missing:
        assert m["is_previously_deleted"] is True


# ============================================================================
# 3. Selection Dialog and Ignore Persistence Tests
# ============================================================================

def test_selection_dialog_ui_and_counter(qapp, tmp_path):
    items = [
        {"filename": "art_1.png", "url": "https://example.com/1.png", "extension": "png", "is_previously_deleted": False},
        {"filename": "art_2.jpg", "url": "https://example.com/2.jpg", "extension": "jpg", "is_previously_deleted": True},
        {"filename": "art_3.mp4", "url": "https://example.com/3.mp4", "extension": "mp4", "is_previously_deleted": False},
    ]

    dialog = SelectionDialog(items, folder_path=tmp_path)
    assert len(dialog.item_widgets) == 3
    assert "Selecionados: 3 de 3" in dialog.lbl_selected_counter.text()

    # Deselect all
    dialog.btn_deselect_all.click()
    assert "Selecionados: 0 de 3" in dialog.lbl_selected_counter.text()
    assert dialog.btn_download_selected.isEnabled() is False

    # Mark all
    dialog.btn_select_all.click()
    assert "Selecionados: 3 de 3" in dialog.lbl_selected_counter.text()
    assert dialog.btn_download_selected.isEnabled() is True

    # Filter items
    dialog.filter_input.setText("art_2")
    assert dialog.item_widgets[0].isHidden() is True
    assert dialog.item_widgets[1].isHidden() is False
    assert dialog.item_widgets[2].isHidden() is True


def test_ignore_unselected_items_persistence(tmp_path):
    folder = create_gallery_folder(default_folder=tmp_path, title="Ignore Test")

    unselected = [
        {"filename": "unwanted_1.png", "url": "https://example.com/u1.png", "extension": "png"},
        {"filename": "unwanted_2.jpg", "url": "https://example.com/u2.jpg", "extension": "jpg"},
    ]

    count = folder.db.mark_items_as_ignored(unselected)
    assert count == 2

    # Check that both are now stored as IGNORED_OR_DELETED
    row1 = folder.db.find_item(filename="unwanted_1.png")
    row2 = folder.db.find_item(filename="unwanted_2.jpg")
    assert row1 is not None and row1["status"] == "IGNORED_OR_DELETED"
    assert row2 is not None and row2["status"] == "IGNORED_OR_DELETED"


# ============================================================================
# 4. Scan Progress Dialog UI Test
# ============================================================================

def test_scan_progress_dialog(qapp):
    dialog = ScanProgressDialog("Verificando...")
    assert dialog.btn_stop.isEnabled() is True

    dialog.set_status(7, "Buscando metadados...")
    assert "7" in dialog.lbl_status.text()

    was_stop_emitted = []
    dialog.stop_requested.connect(lambda: was_stop_emitted.append(True))
    dialog.btn_stop.click()

    assert len(was_stop_emitted) == 1
    assert "Finalizando" in dialog.btn_stop.text()


def test_main_window_stage4_connections(qapp, tmp_path):
    from gallery_grabber.ui.main_window import MainWindow

    cfg = AppConfig(tmp_path / "settings.json")
    cfg.default_folder = tmp_path
    win = MainWindow(config=cfg)
    win.show()

    # Create folder
    folder = create_gallery_folder(tmp_path, "UI_Scan_Test", urls=["https://danbooru.donmai.us/posts"])
    win.load_galleries()
    win.on_folder_opened(folder)

    assert win.current_folder is not None
    assert win.verifier is not None
    assert win.downloader is not None

    win.close()


def test_verifier_streaming_multiline_json(tmp_path):
    folder = create_gallery_folder(tmp_path, "Stream_Test")
    verifier = GalleryDLVerifier()
    verifier.folder = folder
    verifier.mode = "rescan_missing"
    verifier._is_active = True

    user_multiline_sample = """[
      [
        2,
        {
          "category": "patreon"
        }
      ],
      [
        3,
        "https://file.pawchive.pw/data/18c/16/8c16e388946ea41316b38f096730c5f6e53645d6450ba3954fe968141edec03a.zip",
        {
          "count": 20,
          "date": "2023-04-30 18:00:31",
          "extension": "zip",
          "filename": "sb_april_3",
          "id": "82288616",
          "name": "sb_april_3.zip",
          "num": 19,
          "service": "patreon",
          "title": "April Bundle 3"
        }
      ],
      [
        3,
        "https://file.pawchive.pw/data/132/1e/321e025b2a1de1e4931c56cd6575159783de209a8c470289a916858cb8aa366a.gif",
        {
          "extension": "gif",
          "filename": "Ashley_CrankingIt_sb2023"
        }
      ]
    ]"""

    class DummyQByteArray:
        def __init__(self, text):
            self._text = text
        def data(self):
            return self._text.encode("utf-8")

    class DummyProcess:
        def __init__(self, chunks):
            self.chunks = list(chunks)
        def readAllStandardOutput(self):
            if self.chunks:
                return DummyQByteArray(self.chunks.pop(0))
            return DummyQByteArray("")

    chunk_size = 35
    chunks = [user_multiline_sample[i:i+chunk_size] for i in range(0, len(user_multiline_sample), chunk_size)]
    dummy_proc = DummyProcess(chunks)
    verifier.process = dummy_proc

    while dummy_proc.chunks:
        verifier._on_stdout()

    assert len(verifier.found_items) == 2
    filenames = [item["filename"] for item in verifier.found_items]
    assert any("sb_april_3" in f for f in filenames)
    assert any("Ashley_CrankingIt_sb2023" in f for f in filenames)


def test_verifier_streaming_jsonl_with_logs(tmp_path):
    folder = create_gallery_folder(tmp_path, "Stream_JSONL_Test")
    verifier = GalleryDLVerifier()
    verifier.folder = folder
    verifier.mode = "rescan_missing"
    verifier._is_active = True

    captured_logs = []
    verifier.log_received.connect(captured_logs.append)

    jsonl_sample = (
        '[2, {"category": "patreon"}]\n'
        '[gallery-dl][warning] Notice from pawchive\n'
        '[3, "https://example.com/item1.png", {"category": "patreon", "filename": "item1", "extension": "png"}]\n'
        '[pawchive][info] next page\n'
        '[3, "https://example.com/item2.png", {"category": "patreon", "filename": "item2", "extension": "png"}]\n'
    )

    class DummyQByteArray:
        def __init__(self, text):
            self._text = text
        def data(self):
            return self._text.encode("utf-8")

    class DummyProcess:
        def __init__(self, text):
            self.text = text
            self.done = False
        def readAllStandardOutput(self):
            if not self.done:
                self.done = True
                return DummyQByteArray(self.text)
            return DummyQByteArray("")

    verifier.process = DummyProcess(jsonl_sample)
    verifier._on_stdout()

    assert len(verifier.found_items) == 2
    assert len(captured_logs) == 2
    assert "[gallery-dl][warning] Notice from pawchive" in captured_logs
    assert "[pawchive][info] next page" in captured_logs


def test_resolve_thumbnail_url_endpoints():
    from gallery_grabber.core.verifier import resolve_thumbnail_url

    # 1. Pawchive image
    meta_pawchive = {
        "path": "/1db/d5/test1234.png",
        "extension": "png",
        "type": "attachment"
    }
    url_pawchive = resolve_thumbnail_url(
        "https://file.pawchive.pw/data/1db/d5/test1234.png",
        meta_pawchive,
        "https://pawchive.pw/patreon/user/580725"
    )
    assert url_pawchive == "https://img.pawchive.pw/thumbnail/data/1db/d5/test1234.png"

    # 2. Archive file (.zip) -> must have no remote thumbnail
    meta_zip = {
        "path": "/18c/16/bundle.zip",
        "extension": "zip",
        "type": "archive"
    }
    url_zip = resolve_thumbnail_url(
        "https://file.pawchive.pw/data/18c/16/bundle.zip",
        meta_zip,
        "https://pawchive.pw/patreon/user/580725"
    )
    assert url_zip == ""

    # 3. Direct image link fallback
    meta_img = {"extension": "jpg"}
    url_img = resolve_thumbnail_url("https://example.com/photo.jpg", meta_img)
    assert url_img == "https://example.com/photo.jpg"


def test_selection_dialog_virtual_lazy_loading(qapp, tmp_path):
    # Simulate 150 items
    items = [
        {"filename": f"img_{i}.png", "url": f"https://example.com/{i}.png", "extension": "png"}
        for i in range(150)
    ]
    dlg = SelectionDialog(items, folder_path=tmp_path)
    # Initial batch size is 60, while virtual height already covers all 150 items
    assert dlg.rendered_count == 60
    assert len(dlg.item_widgets) == 60
    initial_min_h = dlg.scroll_widget.minimumHeight()
    assert initial_min_h > 60 * dlg._row_pitch()
    assert "Selecionados: 150 de 150" in dlg.lbl_selected_counter.text()

    # Trigger scroll to load next batch and confirm container minimumHeight stays constant
    dlg._on_scroll(99999)
    assert dlg.rendered_count == 120
    assert len(dlg.item_widgets) == 120
    assert dlg.scroll_widget.minimumHeight() == initial_min_h

    # Deselect all works instantly across entire 150 items
    dlg.btn_deselect_all.click()
    assert "Selecionados: 0 de 150" in dlg.lbl_selected_counter.text()
    res = dlg.get_result()
    assert len(res["selected_items"]) == 0
    assert len(res["unselected_items"]) == 150

    dlg.close()


def test_downloader_batch_selected_items_renaming_and_indexing(tmp_path):
    from gallery_grabber.core.downloader import GalleryDLDownloader
    folder = create_gallery_folder(tmp_path, "Batch_Download_Test")
    from gallery_grabber.core.downloader import GalleryDLDownloader

    downloader = GalleryDLDownloader()
    downloader.current_folder = folder

    selected_items = [{
        "filename": "pawchive_12345_art.png",
        "url": "https://file.pawchive.pw/data/abc/art_raw.png",
        "source_url": "https://pawchive.pw/user/test",
        "extension": "png"
    }]

    downloader.start_download(folder, urls=["https://file.pawchive.pw/data/abc/art_raw.png"], batch_mode=True, selected_items=selected_items)

    # Simulate gallery-dl saving directlink file and outputting its path
    raw_saved_file = folder.path / "directlink_raw_hash.png"
    raw_saved_file.write_bytes(b"\x89PNG\r\n\x1a\n" + b"SAMPLE_DATA" * 50)

    class FakeProcess:
        def readAllStandardOutput(self):
            class D:
                def data(self):
                    return str(raw_saved_file).encode("utf-8") + b"\n"
            return D()

    downloader.process = FakeProcess()
    downloader._on_stdout()

    # Verify the file was renamed to target filename
    target_file = folder.path / "pawchive_12345_art.png"
    assert target_file.exists()
    assert not raw_saved_file.exists()

    # Verify indexed in DB with source_url and filename matching
    item = folder.db.find_item(filename="pawchive_12345_art.png")
    assert item is not None
    assert item["status"] == "PRESENT"
    assert item["filename"] == "pawchive_12345_art.png"


def test_safe_redirect_strips_auth_headers_cross_domain(monkeypatch):
    import urllib.request
    from gallery_grabber.core.thumbnail_fetcher import SafeRedirectHandler, validate_remote_url_safety

    monkeypatch.setattr(
        "gallery_grabber.core.thumbnail_fetcher.validate_remote_url_safety",
        lambda url: "93.184.216.34",
    )

    handler = SafeRedirectHandler()
    req_orig = urllib.request.Request(
        "https://cdn.example.com/img.png",
        headers={
            "Cookie": "session=secret123",
            "Authorization": "Bearer topsecret",
            "Referer": "https://example.com/",
        },
    )

    # Same host keeps Cookie & Authorization
    same_req = handler.redirect_request(
        req_orig, None, 302, "Found", {}, "https://cdn.example.com/img2.png"
    )
    assert same_req.get_header("Cookie") == "session=secret123"
    assert same_req.get_header("Authorization") == "Bearer topsecret"

    # Cross-domain redirect strips Cookie & Authorization
    cross_req = handler.redirect_request(
        req_orig, None, 302, "Found", {}, "https://attacker.evil.org/trap.png"
    )
    assert cross_req.get_header("Cookie") is None
    assert cross_req.get_header("Authorization") is None
    assert cross_req.get_header("Referer") == "https://example.com/"


def test_selection_dialog_filter_searches_items_between_61_and_100(qapp, tmp_path):
    items = [
        {"filename": f"media_{i:03d}.png", "url": f"https://example.com/{i}.png", "extension": "png"}
        for i in range(85)
    ]
    dlg = SelectionDialog(items, folder_path=tmp_path)
    assert dlg.rendered_count == 60

    dlg.filter_input.setText("media_075")
    assert len(dlg.filtered_indices) == 1
    assert dlg.filtered_indices[0] == 75
    assert len(dlg.item_widgets) == 1
    assert dlg.item_widgets[0].item["filename"] == "media_075.png"
    dlg.close()


def test_downloader_batch_blocks_traversal_and_keeps_alignment(tmp_path):
    from gallery_grabber.core.downloader import GalleryDLDownloader
    folder = create_gallery_folder(tmp_path, "Traversal_Align_Test")
    from gallery_grabber.core.downloader import GalleryDLDownloader

    downloader = GalleryDLDownloader()
    downloader.current_folder = folder

    selected_items = [
        {
            "filename": "../../evil.png",
            "url": "https://example.com/raw/item0.png",
            "source_url": "https://example.com/u",
            "extension": "png",
        },
        {
            "filename": "item_skipped.png",
            "url": "https://example.com/raw/item1.png",
            "source_url": "https://example.com/u",
            "extension": "png",
        },
        {
            "filename": "item2_final.png",
            "url": "https://example.com/raw/item2.png",
            "source_url": "https://example.com/u",
            "extension": "png",
        },
    ]

    downloader.start_download(
        folder,
        urls=[it["url"] for it in selected_items],
        batch_mode=True,
        selected_items=selected_items,
    )

    f0 = folder.path / "item0.png"
    f0.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    f2 = folder.path / "raw_two.png"
    f2.write_bytes(b"\x89PNG\r\n\x1a\n" + b"2" * 32)
    skipped_line = f"# {folder.path / 'item_skipped.png'}"

    class FakeProc:
        def __init__(self, payload):
            self.payload = payload
        def readAllStandardOutput(self):
            class D:
                def __init__(self, p):
                    self._p = p
                def data(self):
                    return self._p.encode("utf-8")
            p, self.payload = self.payload, ""
            return D(p)

    downloader.process = FakeProc(f"{f0}\n{skipped_line}\n{f2}\n")
    downloader._on_stdout()

    # Path traversal target outside folder must NOT exist
    assert not (tmp_path / "evil.png").exists()
    assert f0.exists()
    # Skipped item1 must not consume item2's rename target
    assert (folder.path / "item2_final.png").exists()
    assert not f2.exists()


# ============================================================================
# 5. Dispatch Queue Resolution, Partial Sync Early-Abort & Filename Parity
# ============================================================================

def test_verifier_queue_message_and_bootstrap_child_file_inheritance(tmp_path):
    """
    Verifies two behaviors for Dispatch extractors (like TwitterUserExtractor https://x.com/USER):
    1. Message.Queue ([6, url, meta]) emitted on stdout queues the sub-gallery URL cleanly
       and preserves the root source URL mapping.
    2. GALLERY_DL_VERIFIER_BOOTSTRAP's DataJob wrapper inherits parent stdout file when
       resolve=True creates child DataJobs with file=None and output.jsonl=true.
    """
    import json
    import re
    import subprocess
    import sys
    from gallery_grabber.core.verifier import GALLERY_DL_VERIFIER_BOOTSTRAP

    # 1. Message.Queue stdout parsing
    folder = create_gallery_folder(tmp_path, "Queue_Test", urls=["https://x.com/example_artist"])
    verifier = GalleryDLVerifier()
    verifier.folder = folder
    verifier.mode = "rescan_missing"
    verifier._is_active = True
    verifier.current_url = "https://x.com/example_artist"
    verifier._parent_url_map = {"https://x.com/example_artist": "https://x.com/example_artist"}
    verifier._visited_urls = {"https://x.com/example_artist"}

    class DummyByteArray:
        def __init__(self, text):
            self._text = text
        def data(self):
            return self._text.encode("utf-8")

    class DummyQueueProc:
        def __init__(self, payload):
            self._payload = payload
        def readAllStandardOutput(self):
            p, self._payload = self._payload, ""
            return DummyByteArray(p)

    queue_msg = json.dumps([6, "https://x.com/example_artist/timeline", {"category": "twitter"}]) + "\n"
    verifier.process = DummyQueueProc(queue_msg)
    verifier._on_stdout()

    assert verifier.queue == ["https://x.com/example_artist/timeline"]
    assert verifier._parent_url_map["https://x.com/example_artist/timeline"] == "https://x.com/example_artist"

    # 2. Verify DataJob child file=None inheritance via the exact bootstrap patch
    script = (
        "import re, sys, gallery_dl.job as j, gallery_dl.config as c, gallery_dl.extractor.common as cm\n"
        + GALLERY_DL_VERIFIER_BOOTSTRAP.replace("sys.exit(gallery_dl.main())", "")
        + "\nc.set(('output',), 'jsonl', True)\n"
        "class ChildExtr(cm.Extractor):\n"
        "    category = 'twitter'\n"
        "    subcategory = 'timeline'\n"
        "    pattern = re.compile(r'mock://(child)')\n"
        "    def items(self):\n"
        "        yield cm.Message.Directory, '', {'category': 'twitter'}\n"
        "        yield cm.Message.Url, 'https://pbs.twimg.com/media/1.jpg', {'category': 'twitter', 'id': 1, 'filename': '1', 'extension': 'jpg'}\n"
        "class ParentExtr(cm.Extractor):\n"
        "    category = 'twitter'\n"
        "    subcategory = 'user'\n"
        "    pattern = re.compile(r'mock://(parent)')\n"
        "    def items(self):\n"
        "        yield cm.Message.Queue, 'mock://child', {'_extractor': ChildExtr}\n"
        "dj = j.DataJob(ParentExtr.from_url('mock://parent'), resolve=True)\n"
        "dj.run()\n"
    )
    proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True)
    assert '[3,"https://pbs.twimg.com/media/1.jpg"' in proc.stdout


def test_partial_download_disables_early_abort_and_recovers_remaining_items(tmp_path):
    """
    Reproduces interrupted Twitter download:
    - Top 6 items are PRESENT in DB, items 7..10 are missing on disk.
    - While source status is PARTIAL (full_sync_completed=False), check_new MUST NOT early-abort
      after 5 known items and MUST discover items 7..10.
    - Once source is marked OK (full_sync_completed=True), check_new triggers Early Abort after 5 known items.
    """
    import json
    from PySide6 import QtCore
    from gallery_grabber.core.downloader import GalleryDLDownloader

    source_url = "https://x.com/artist_test"
    folder = create_gallery_folder(tmp_path, "Partial_Sync_Test", urls=[source_url])

    # Mark download as cancelled/partial through GalleryDLDownloader._on_process_finished
    from gallery_grabber.core.downloader import GalleryDLDownloader

    downloader = GalleryDLDownloader()
    downloader.current_folder = folder
    downloader.current_url = source_url
    downloader.is_cancelling = True

    class EmptyOutProc:
        def readAllStandardOutput(self):
            class D:
                def data(self):
                    return b""
            return D()

    downloader.process = EmptyOutProc()
    downloader._on_process_finished(1, QtCore.QProcess.ExitStatus.NormalExit)

    folder.load_config()
    assert folder.sources[0]["status"] == "PARTIAL"
    assert folder.sources[0]["full_sync_completed"] is False

    # Populate DB with first 6 downloaded items (top of timeline), leaving items 7..10 undownloaded
    for idx in range(1, 7):
        fn = f"twitter_tw{idx}__1tw{idx}.jpg"
        folder.db.add_or_update_item(
            archive_key=f"dl_{idx}",
            filename=fn,
            relative_path=fn,
            extension=".jpg",
            media_type="image",
            file_size=1024,
            hash_partial=f"hash_{idx}",
            source_url=source_url,
            status="PRESENT",
        )

    remote_feed_lines = "".join(
        json.dumps([
            3,
            f"https://pbs.twimg.com/media/tw{idx}.jpg",
            {
                "category": "twitter",
                "tweet_id": idx,
                "num": 1,
                "filename": f"tw{idx}",
                "extension": "jpg",
            },
        ]) + "\n"
        for idx in range(1, 11)
    )

    class MockScanProcess:
        def __init__(self, payload):
            self.payload = payload
            self.running = True
            self.terminated = False

        def state(self):
            return (
                QtCore.QProcess.ProcessState.Running
                if self.running
                else QtCore.QProcess.ProcessState.NotRunning
            )

        def terminate(self):
            self.terminated = True
            self.running = False

        def waitForFinished(self, _ms):
            return True

        def kill(self):
            self.running = False

        def readAllStandardOutput(self):
            p, self.payload = self.payload, ""
            class B:
                def __init__(self, txt):
                    self._t = txt
                def data(self):
                    return self._t.encode("utf-8")
            return B(p)

    # 1. Run check_new while PARTIAL -> should bypass early abort and find tw7..tw10
    verifier = GalleryDLVerifier()
    verifier.folder = folder
    verifier.mode = "check_new"
    verifier._is_active = True
    verifier.early_abort_threshold = 5
    verifier.current_url = source_url
    verifier._parent_url_map = {source_url: source_url}
    verifier._found_count_by_root = {source_url: 0}

    mock_proc_partial = MockScanProcess(remote_feed_lines)
    verifier.process = mock_proc_partial
    verifier._on_stdout()

    assert mock_proc_partial.terminated is False
    found_names = [it["filename"] for it in verifier.found_items]
    assert len(found_names) == 4
    assert found_names == [f"twitter_tw{i}__1tw{i}.jpg" for i in range(7, 11)]

    # 2. Mark source as completely synced -> check_new should early-abort at item 5
    folder.sources[0]["status"] = "OK"
    folder.sources[0]["full_sync_completed"] = True
    folder.save_config()

    verifier2 = GalleryDLVerifier()
    verifier2.folder = folder
    verifier2.mode = "check_new"
    verifier2._is_active = True
    verifier2.early_abort_threshold = 5
    verifier2.current_url = source_url
    verifier2._parent_url_map = {source_url: source_url}
    verifier2._found_count_by_root = {source_url: 0}

    mock_proc_full = MockScanProcess(remote_feed_lines)
    verifier2.process = mock_proc_full
    verifier2._on_stdout()

    assert mock_proc_full.terminated is True
    assert len(verifier2.found_items) == 0


def test_verifier_downloader_filename_parity_and_collapsed_underscore_compat(tmp_path):
    """
    Ensures Verifier preserves double underscores (`__`), applies EXTENSION_MAP (.jpeg -> .jpg),
    and stays backwards-compatible with DB entries saved with collapsed underscores.
    """
    from gallery_dl import path as gdl_path

    folder = create_gallery_folder(tmp_path, "Filename_Parity_Test")
    verifier = GalleryDLVerifier()
    verifier.folder = folder
    verifier.mode = "rescan_missing"
    verifier._is_active = True

    meta = {
        "category": "twitter",
        "tweet_id": 999,
        "num": 1,
        "filename": "Gabc123XYAA",
        "extension": "jpeg",
    }
    derived, mapped_ext = verifier._derive_filename("https://pbs.twimg.com/media/Gabc123XYAA?format=jpeg", meta)
    clean_seg = gdl_path._build_cleanfunc("\\\\|/<>:\"?*", "_", None)
    expected_from_gdl = clean_seg("twitter_Gabc123XYAA__1Gabc123XYAA.jpg")

    assert mapped_ext == "jpg"
    assert derived == expected_from_gdl == "twitter_Gabc123XYAA__1Gabc123XYAA.jpg"

    # Legacy DB entry with collapsed underscore must still be matched by find_item()
    folder.db.add_or_update_item(
        archive_key="legacy_1",
        filename="twitter_Gabc123XYAA_1Gabc123XYAA.jpg",
        relative_path="twitter_Gabc123XYAA_1Gabc123XYAA.jpg",
        extension=".jpg",
        media_type="image",
        file_size=500,
        hash_partial="legacyhash",
        source_url="https://x.com/artist",
        status="PRESENT",
    )
    matched = folder.db.find_item(filename="twitter_Gabc123XYAA__1Gabc123XYAA.jpg")
    assert matched is not None
    assert matched["status"] == "PRESENT"


def test_datajob_jsonl_error_forwarding():
    import subprocess
    import sys
    from gallery_grabber.core.verifier import GALLERY_DL_VERIFIER_BOOTSTRAP

    script = (
        "import re, sys, gallery_dl.job as j, gallery_dl.config as c, gallery_dl.extractor.common as cm\n"
        + GALLERY_DL_VERIFIER_BOOTSTRAP.replace("sys.exit(gallery_dl.main())", "")
        + "\nc.set(('output',), 'jsonl', True)\n"
        "class FailingExtr(cm.Extractor):\n"
        "    category = 'twitter'\n"
        "    subcategory = 'timeline'\n"
        "    pattern = re.compile(r'mock://(fail)')\n"
        "    def items(self):\n"
        "        raise RuntimeError('boom')\n"
        "dj = j.DataJob(FailingExtr.from_url('mock://fail'), resolve=True)\n"
        "dj.run()\n"
    )
    proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True)
    assert '"error":"RuntimeError"' in proc.stdout
    assert '"message":"boom"' in proc.stdout
    assert "[gallery-dl][error] RuntimeError: boom" in proc.stderr


def test_mangafire_and_chapter_filename_disambiguation(tmp_path):
    """
    Ensures manga/chapter extractors (e.g. MangaFire) generate unique filenames per volume,
    chapter, minor chapter, chapter_id, and page instead of colliding on generic `filename`.
    """
    from gallery_grabber.core.gdl_bootstrap import FILENAME_FORMAT_STRING
    from gallery_dl import formatter, util

    folder = create_gallery_folder(tmp_path, "MangaFire_Test")
    verifier = GalleryDLVerifier()
    verifier.folder = folder
    verifier.mode = "check_new"
    verifier._is_active = True

    fmt = formatter.parse(FILENAME_FORMAT_STRING, util.NONE)
    assert fmt is not None

    samples = [
        {"category": "mangafire", "manga_id": "m1", "chapter_id": 10, "chapter": 1, "chapter_minor": "", "volume": 0, "page": 1, "filename": "image", "extension": "jpg"},
        {"category": "mangafire", "manga_id": "m1", "chapter_id": 10, "chapter": 1, "chapter_minor": "", "volume": 0, "page": 2, "filename": "image", "extension": "jpg"},
        {"category": "mangafire", "manga_id": "m1", "chapter_id": 11, "chapter": 2, "chapter_minor": "", "volume": 0, "page": 1, "filename": "image", "extension": "jpg"},
        {"category": "mangafire", "manga_id": "m1", "chapter_id": 12, "chapter": 1, "chapter_minor": ".5", "volume": 0, "page": 1, "filename": "image", "extension": "jpg"},
        {"category": "mangafire", "manga_id": "m1", "chapter_id": 13, "chapter": 0, "chapter_minor": "", "volume": 1, "page": 1, "filename": "image", "extension": "jpg"},
        {"category": "mangafire", "manga_id": "m1", "chapter_id": 14, "chapter": 0, "chapter_minor": "", "volume": 0, "page": 1, "filename": "image", "extension": "jpg"},
    ]
    derived_names = []
    for m in samples:
        name, ext = verifier._derive_filename("https://cdn.mangafire.to/image.jpg", m)
        assert ext == "jpg"
        assert name == fmt.format_map(m)
        derived_names.append(name)

    assert len(set(derived_names)) == len(samples)

    # Confirm parity is preserved for pixiv and danbooru as well
    pixiv_name, _ = verifier._derive_filename(
        "https://i.pximg.net/img.png",
        {"category": "pixiv", "id": 555, "num": 0, "filename": "555_p0", "extension": "png"},
    )
    assert pixiv_name == "pixiv_555_555_p0.png"

    dan_name, _ = verifier._derive_filename(
        "https://cdn.donmai.us/abc.jpg",
        {"category": "danbooru", "id": 777, "filename": "abc", "extension": "jpg"},
    )
    assert dan_name == "danbooru_777_abc.jpg"


def test_organization_modes_path_format_and_downloader_args(tmp_path):
    import json
    import re
    from gallery_dl import config as gdl_config, path as gdl_path
    from gallery_dl.extractor import common
    from gallery_grabber.core.downloader import GalleryDLDownloader
    from gallery_grabber.core.gdl_bootstrap import apply_gallery_dl_patches, get_directory_format_for_mode

    apply_gallery_dl_patches()
    assert get_directory_format_for_mode("flat") is None
    auto_fmt = get_directory_format_for_mode("auto")
    series_fmt = get_directory_format_for_mode("series_chapter")
    assert isinstance(auto_fmt, list) and isinstance(series_fmt, list)

    class DummyExtr(common.Extractor):
        category = "mangafire"
        subcategory = "chapter"
        pattern = re.compile(r"mock://org")

    def resolve_dir(fmt_list, meta):
        gdl_config.clear()
        gdl_config.set(("extractor",), "base-directory", str(tmp_path / "gal"))
        gdl_config.set(("extractor",), "directory", fmt_list)
        pf = gdl_path.PathFormat(DummyExtr.from_url("mock://org"))
        pf.set_directory(meta)
        return pf.directory

    base = str((tmp_path / "gal").resolve())
    assert resolve_dir(auto_fmt, {"manga": "Solo", "chapter": 0, "chapter_minor": "", "volume": 0}) == f"{base}/Cap. 000/"
    assert resolve_dir(auto_fmt, {"manga": "Solo", "chapter": 0, "chapter_minor": ".1", "volume": 0}) == f"{base}/Cap. 000.1/"
    assert resolve_dir(auto_fmt, {"manga": "Solo", "chapter": 0, "chapter_minor": "", "volume": 1}) == f"{base}/Vol. 01/"
    assert resolve_dir(auto_fmt, {"manga": "Solo", "chapter": 1, "chapter_minor": "", "volume": 0}) == f"{base}/Cap. 001/"
    assert resolve_dir(auto_fmt, {"manga": "Solo", "chapter": 1, "chapter_minor": ".5", "volume": 0}) == f"{base}/Cap. 001.5/"
    assert resolve_dir(auto_fmt, {"manga": "Solo", "chapter": 5, "chapter_minor": "", "volume": 1}) == f"{base}/Vol. 01 Cap. 005/"
    assert resolve_dir(auto_fmt, {"comic": "TOG", "episode_no": 12}) == f"{base}/Ep. 012/"
    assert resolve_dir(auto_fmt, {"tweet_id": 123, "num": 1}) == f"{base}/"
    assert resolve_dir(series_fmt, {"manga": "Solo", "chapter": 1, "chapter_minor": "", "volume": 0}) == f"{base}/Solo/Cap. 001/"

    # Verify GalleryDLDownloader builds matching -D vs -d/-o args
    captured = {}

    class DummyQProc:
        class ProcessChannelMode:
            SeparateChannels = 0
        def __init__(self, parent=None):
            self.readyReadStandardOutput = type("S", (), {"connect": lambda *a: None})()
            self.readyReadStandardError = type("S", (), {"connect": lambda *a: None})()
            self.finished = type("S", (), {"connect": lambda *a: None})()
        def setProcessChannelMode(self, *_a): pass
        def setProcessEnvironment(self, *_a): pass
        def start(self, exe, args):
            captured["args"] = list(args)

    from PySide6 import QtCore
    orig_qproc = QtCore.QProcess
    try:
        QtCore.QProcess = DummyQProc
        folder_auto = create_gallery_folder(tmp_path, "OrgAuto", urls=["https://mangafire.to/title/abc"], organization_mode="auto")
        dl = GalleryDLDownloader()
        dl.start_download(folder_auto)
        assert "-d" in captured["args"]
        assert "-D" not in captured["args"]
        idx_o = captured["args"].index(f"directory={json.dumps(auto_fmt, ensure_ascii=False)}")
        assert captured["args"][idx_o - 1] == "-o"

        folder_flat = create_gallery_folder(tmp_path, "OrgFlat", urls=["https://x.com/artist"], organization_mode="flat")
        dl2 = GalleryDLDownloader()
        dl2.start_download(folder_flat)
        assert "-D" in captured["args"]
        assert "-d" not in captured["args"]
    finally:
        QtCore.QProcess = orig_qproc


def test_twitter_rescan_and_batch_download_preserves_category_subfolders(tmp_path):
    """
    Reproduces rescan/check_new + SelectionDialog batch_mode for Twitter folders
    with twitter_organize_by_category=True: downloaded files must be placed inside
    their category subdir (e.g. 'Mídia/', 'Respostas/') instead of the gallery root.
    """
    folder = create_gallery_folder(
        tmp_path,
        "TwitterBatchSubdirs",
        urls=["https://x.com/WildFire78329"],
        twitter_download_mode="custom",
        twitter_categories=["media", "tweets"],
        twitter_organize_by_category=True,
    )

    verifier = GalleryDLVerifier()
    verifier.process_next_url = lambda: None
    verifier.start_scan(folder, mode="rescan_missing")
    assert verifier.queue == [
        "https://x.com/WildFire78329/media",
        "https://x.com/WildFire78329/tweets",
    ]

    verifier.current_url = verifier.queue[0]
    verifier._process_remote_item(
        "https://pbs.twimg.com/media/abc1.jpg",
        {"category": "twitter", "id": "101", "filename": "abc1", "extension": "jpg"},
    )
    verifier.current_url = verifier.queue[1]
    verifier._process_remote_item(
        "https://pbs.twimg.com/media/rep2.jpg",
        {"category": "twitter", "id": "102", "filename": "rep2", "extension": "jpg"},
    )

    assert len(verifier.found_items) == 2
    assert verifier.found_items[0]["target_subdir"] == "Mídia"
    assert verifier.found_items[1]["target_subdir"] == "Posts"

    # Batch download puts files into category subfolders rather than folder root
    selected = [
        {
            "filename": "twitter_101_abc1.jpg",
            "url": "https://pbs.twimg.com/media/abc1.jpg",
            "source_url": "https://x.com/WildFire78329",
            "extension": "jpg",
            "target_subdir": "Mídia",
        },
        {
            "filename": "twitter_102_rep2.jpg",
            "url": "https://pbs.twimg.com/media/rep2.jpg",
            "source_url": "https://x.com/WildFire78329",
            "extension": "jpg",
            "target_subdir": "Posts",
        },
    ]

    from gallery_grabber.core.downloader import GalleryDLDownloader

    downloader = GalleryDLDownloader()
    downloader.process_next_url = lambda: None
    downloader.start_download(
        folder,
        urls=[it["url"] for it in selected],
        batch_mode=True,
        selected_items=selected,
    )

    dl_root_1 = folder.path / "abc1.jpg"
    dl_root_1.write_bytes(b"\xff\xd8\xff" + b"A" * 24)
    dl_root_2 = folder.path / "rep2.jpg"
    dl_root_2.write_bytes(b"\xff\xd8\xff" + b"B" * 24)

    class FakeProc:
        def __init__(self, payload):
            self.payload = payload
        def readAllStandardOutput(self):
            class D:
                def __init__(self, p):
                    self._p = p
                def data(self):
                    return self._p.encode("utf-8")
            p, self.payload = self.payload, ""
            return D(p)

    downloader.process = FakeProc(f"{dl_root_1}\n{dl_root_2}\n")
    downloader._on_stdout()

    assert not dl_root_1.exists()
    assert not dl_root_2.exists()
    expected_1 = folder.path / "Mídia" / "twitter_101_abc1.jpg"
    expected_2 = folder.path / "Posts" / "twitter_102_rep2.jpg"
    assert expected_1.is_file()
    assert expected_2.is_file()

    items_in_db = folder.db.get_items(status="PRESENT")
    rel_paths = {it["filename"]: it["relative_path"] for it in items_in_db}
    assert rel_paths["twitter_101_abc1.jpg"] == "Mídia/twitter_101_abc1.jpg"
    assert rel_paths["twitter_102_rep2.jpg"] == "Posts/twitter_102_rep2.jpg"

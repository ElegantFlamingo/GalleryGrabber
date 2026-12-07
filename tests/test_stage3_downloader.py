import pytest
import re
from pathlib import Path
from PySide6 import QtCore, QtWidgets

from gallery_grabber.core.folder import create_gallery_folder
from gallery_grabber.core.downloader import (
    validate_url,
    get_gallery_dl_version,
    GalleryDLDownloader
)
from gallery_grabber.core.gdl_bootstrap import (
    GDL_BOOTSTRAP_CODE,
    INTERNAL_GDL_FLAG,
    get_gdl_subprocess_prefix,
)
from gallery_grabber.ui.inspector import InspectorPanel


def test_gallery_dl_version_and_availability(monkeypatch):
    version = get_gallery_dl_version()
    assert re.match(r"^\d+\.\d+(\.\d+)?", version), f"Versão inesperada: {version}"
    assert "Indisponível" not in version

    assert get_gdl_subprocess_prefix() == ["-c", GDL_BOOTSTRAP_CODE]
    monkeypatch.setattr("sys.frozen", True, raising=False)
    assert get_gdl_subprocess_prefix() == [INTERNAL_GDL_FLAG]


def test_shell_injection_prevention(tmp_path):
    # 1. URLs with shell metacharacters must be rejected by validator
    malicious_urls = [
        "https://example.com/post; touch /tmp/pwned_semicolon.txt",
        "https://example.com/post | cat /etc/passwd",
        "https://example.com/$(id)",
        "https://example.com/`whoami`",
        "https://example.com/post > /tmp/pwned_redirect.txt",
        "https://example.com/post < /etc/shadow",
        "http://example.com/post && echo hacked",
        "https://example.com/post&&id",
        "https://example.com/post&evil",
        "https://danbooru.donmai.us/posts?tags=$(whoami)",
        "   ",
        "ftp://example.com/not_http"
    ]

    for evil_url in malicious_urls:
        with pytest.raises(ValueError):
            validate_url(evil_url)

    # Valid query-string URLs containing '&' parameter separators must be accepted
    assert validate_url("https://pbs.twimg.com/media/G0WtZVgWAAAYbgZ?format=jpg&name=orig") == (
        "https://pbs.twimg.com/media/G0WtZVgWAAAYbgZ?format=jpg&name=orig"
    )
    assert validate_url("https://danbooru.donmai.us/posts?tags=art&page=2") == (
        "https://danbooru.donmai.us/posts?tags=art&page=2"
    )
    assert validate_url("https://danbooru.donmai.us/posts?tags=faust_(project_moon)") == (
        "https://danbooru.donmai.us/posts?tags=faust_(project_moon)"
    )

    # 2. Even if an evil string bypassed, QProcess runs with shell=False (argv list)
    root = tmp_path / "coll"
    root.mkdir()
    folder = create_gallery_folder(root, "TesteSeguranca")

    marker_file = tmp_path / "never_created.txt"
    evil_arg_url = f"https://example.com/;touch {marker_file}"

    downloader = GalleryDLDownloader()
    downloader.start_download(folder, urls=[evil_arg_url])

    # The marker file should never have been touched or created by a shell
    assert not marker_file.exists()


def test_name_collision_prevention(tmp_path):
    root = tmp_path / "coll"
    root.mkdir()
    folder = create_gallery_folder(root, "TesteColisao")

    # Simulate two files with identical base names from different posts/categories
    f1 = folder.path / "danbooru_100_arte.jpg"
    f2 = folder.path / "twitter_200_arte.jpg"

    f1.write_bytes(b"\xff\xd8\xff" + b"DanbooruFileContent" * 50)
    f2.write_bytes(b"\xff\xd8\xff" + b"TwitterFileContent" * 50)

    downloader = GalleryDLDownloader()
    downloader.current_folder = folder
    downloader.current_url = "https://danbooru.donmai.us/posts/100"

    item1 = downloader._index_downloaded_file(f1)
    downloader.current_url = "https://twitter.com/user/status/200"
    item2 = downloader._index_downloaded_file(f2)

    assert item1 is not None and item2 is not None
    assert item1["filename"] == "danbooru_100_arte.jpg"
    assert item2["filename"] == "twitter_200_arte.jpg"
    assert item1["archive_key"] != item2["archive_key"]

    # Both records must be present in SQLite
    all_items = folder.db.get_items(status="PRESENT")
    assert len(all_items) == 2
    filenames = {it["filename"] for it in all_items}
    assert "danbooru_100_arte.jpg" in filenames
    assert "twitter_200_arte.jpg" in filenames


def test_downloader_indexing_and_signals(tmp_path):
    root = tmp_path / "coll"
    root.mkdir()
    folder = create_gallery_folder(root, "TesteIndexacao")

    downloader = GalleryDLDownloader()
    downloader.current_folder = folder
    downloader.current_url = "https://test.site/art/1"

    # Create dummy downloaded file
    media_file = folder.path / "test_1_sample.png"
    media_file.write_bytes(b"\x89PNG\r\n\x1a\n" + b"X" * 1000)

    received_items = []
    downloader.file_downloaded.connect(received_items.append)

    item = downloader._index_downloaded_file(media_file)
    assert item is not None
    assert item["filename"] == "test_1_sample.png"
    assert item["relative_path"] == "test_1_sample.png"
    assert item["media_type"] == "image"
    assert item["status"] == "PRESENT"
    assert item["source_url"] == "https://test.site/art/1"


def test_inspector_cmd_console_and_controls(qapp, tmp_path):
    root = tmp_path / "coll"
    root.mkdir()
    folder = create_gallery_folder(root, "TesteInspectorCMD")
    folder.add_source("https://danbooru.donmai.us/posts?tags=scenery")

    panel = InspectorPanel()
    panel.show()
    panel.set_folder(folder)

    # 1. Test append_log and timestamps
    panel.append_log("Linha de teste do console CMD")
    log_text = panel.log_output.toPlainText()
    assert "Linha de teste do console CMD" in log_text
    assert re.search(r"\[\d{2}:\d{2}:\d{2}\]", log_text)

    # 2. Test clear log button
    panel.btn_clear_log.click()
    assert panel.log_output.toPlainText() == ""

    # 3. Test downloading state toggles
    panel.set_downloading_state(True)
    assert panel.btn_download_now.isHidden() is True
    assert panel.btn_stop_download.isHidden() is False
    assert "Baixando" in panel.lbl_download_status.text()

    panel.set_downloading_state(False)
    assert panel.btn_download_now.isHidden() is False
    assert panel.btn_stop_download.isHidden() is True
    assert "Ocioso" in panel.lbl_download_status.text()

    # 4. Test source status updates (online, error, syncing)
    panel.update_source_status("https://danbooru.donmai.us/posts?tags=scenery", "SYNCING")
    assert "⏳" in panel.sources_list.item(0).text()

    panel.update_source_status("https://danbooru.donmai.us/posts?tags=scenery", "OK")
    assert "🟢" in panel.sources_list.item(0).text()

    panel.update_source_status("https://danbooru.donmai.us/posts?tags=scenery", "ERROR")
    assert "🔴" in panel.sources_list.item(0).text()

    panel.close()


def test_main_window_download_integration(qapp, tmp_path):
    from gallery_grabber.ui.main_window import MainWindow
    from gallery_grabber.core.config import AppConfig

    cfg_file = tmp_path / "cfg.json"
    default_dir = tmp_path / "collection"
    default_dir.mkdir()

    config = AppConfig(cfg_file)
    config.default_folder = default_dir

    f = create_gallery_folder(default_dir, "ArteAoVivo")
    f.add_source("https://danbooru.donmai.us/posts?tags=cyberpunk")

    win = MainWindow(config=config)
    win.on_folder_opened(f)

    # 1. Trigger download start
    win.start_folder_download(f)
    assert win.downloader.is_running() is True
    assert win.inspector.btn_download_now.isHidden() is True
    assert win.inspector.btn_stop_download.isHidden() is False

    # 2. Simulate downloaded file signal
    sample_file = f.path / "cyberpunk_1_neon.jpg"
    sample_file.write_bytes(b"\xff\xd8\xff" + b"X" * 200)

    item = win.downloader._index_downloaded_file(sample_file)
    win.on_file_downloaded(item)

    # Inspector stats must update
    stats = f.get_stats()
    assert stats["total_files"] >= 1

    # 3. Stop download
    win.stop_folder_download()
    assert win.downloader.is_running() is False
    assert win.inspector.btn_stop_download.isHidden() is True
    assert win.inspector.btn_download_now.isHidden() is False

    win.close()


def test_gdl_bootstrap_normalize_source_url():
    from gallery_grabber.core.gdl_bootstrap import normalize_source_url

    assert normalize_source_url("https://x.com/RayraySugarbutt/reposts") == "https://x.com/RayraySugarbutt"
    assert normalize_source_url("https://x.com/RayraySugarbutt/replies") == "https://x.com/RayraySugarbutt/with_replies"
    assert normalize_source_url("https://x.com/RayraySugarbutt/posts") == "https://x.com/RayraySugarbutt/tweets"
    assert normalize_source_url("https://x.com/RayraySugarbutt/media?filter=photo") == "https://x.com/RayraySugarbutt/media"
    assert normalize_source_url("https://x.com/i/bookmarks") == "https://x.com/i/bookmarks"
    assert normalize_source_url("https://danbooru.donmai.us/posts?tags=art") == "https://danbooru.donmai.us/posts?tags=art"


def test_twitter_timeline_fallback_and_urt_module_patch():
    import subprocess
    import sys

    script = """
import sys
from gallery_grabber.core.gdl_bootstrap import apply_gallery_dl_patches
import gallery_dl.extractor.twitter as tw

apply_gallery_dl_patches()

extr = tw.TwitterTimelineExtractor.from_url("https://x.com/test_artist/timeline")
extr.initialize()
assert extr.retweets is True
assert extr.quoted is True
assert extr.quoted_expand is True
assert "rweb_cashtags_enabled" in extr.api.features_pagination

# 1. Verify timeline multi-source fallback when primary source returns 0 media tweets
extr._user = {"name": "test_artist"}
fallback_tweet = {
    "rest_id": "999",
    "legacy": {
        "id_str": "999",
        "extended_entities": {"media": [{"media_url_https": "https://pbs.twimg.com/media/abc.jpg"}]},
    },
}
extr.api.user_tweets = lambda u: iter(())
extr.api.user_media = lambda u: iter(())
extr.api.user_tweets_and_replies = lambda u: iter((fallback_tweet,))
extr.api.search_timeline = lambda q: iter(())

res = list(extr.tweets())
assert len(res) == 1
assert res[0]["rest_id"] == "999"

# 2. Verify _pagination_tweets preserves TimelineAddEntries cursor when TimelineAddToModule is present,
# normalizes custom entryIds, and logs warnings on TweetUnavailable.
warnings = []
extr.api.log.warning = lambda msg, *args: warnings.append(msg % args if args else msg)

def fake_tweet_entry(eid, tid):
    return {
        "entryId": eid,
        "item": {
            "itemContent": {
                "tweet_results": {
                    "result": {
                        "__typename": "Tweet",
                        "rest_id": tid,
                        "core": {"user_results": {"result": {"rest_id": "1"}}},
                        "legacy": {"id_str": tid, "full_text": "hi"},
                    }
                }
            }
        },
    }

pages = [
    {
        "data": {
            "user": {
                "result": {
                    "timeline": {
                        "timeline": {
                            "instructions": [
                                {
                                    "type": "TimelineAddEntries",
                                    "entries": [
                                        {
                                            "entryId": "unavail-1",
                                            "content": {
                                                "itemContent": {
                                                    "tweet_results": {
                                                        "result": {
                                                            "__typename": "TweetUnavailable",
                                                            "reason": "NsfwViewerHasNoStatedAge",
                                                        }
                                                    }
                                                }
                                            },
                                        },
                                        {
                                            "entryId": "cursor-bottom-1",
                                            "content": {"value": "CURSOR_PAGE_2"},
                                        },
                                    ],
                                },
                                {
                                    "type": "TimelineAddToModule",
                                    "moduleItems": [
                                        fake_tweet_entry("custom-media-1", "101"),
                                    ],
                                },
                            ]
                        }
                    }
                }
            }
        }
    },
    {
        "data": {
            "user": {
                "result": {
                    "timeline": {
                        "timeline": {
                            "instructions": [
                                {
                                    "type": "TimelineAddEntries",
                                    "entries": [
                                        {
                                            "entryId": "custom-tweet-2",
                                            "content": fake_tweet_entry("custom-tweet-2", "102")["item"],
                                        }
                                    ],
                                }
                            ]
                        }
                    }
                }
            }
        }
    },
]

calls = []
def mock_call(endpoint, params):
    calls.append(params)
    return pages.pop(0)

extr.api._call = mock_call
yielded = list(extr.api._pagination_tweets("/graphql/mock/UserMedia", {}))
assert [t["rest_id"] for t in yielded] == ["101", "102"]
assert len(calls) == 2
assert any("NsfwViewerHasNoStatedAge" in w for w in warnings)
"""
    subprocess.run([sys.executable, "-c", script], check=True)


def test_selection_and_preview_preserved_during_active_download(qapp, tmp_path):
    from PySide6 import QtGui, QtTest
    from gallery_grabber.core.config import AppConfig
    from gallery_grabber.ui.main_window import MainWindow

    cfg_file = tmp_path / "cfg_sel.json"
    default_dir = tmp_path / "collection"
    default_dir.mkdir()

    config = AppConfig(cfg_file)
    config.default_folder = default_dir

    f1 = create_gallery_folder(default_dir, "GaleriaAtiva")
    f2 = create_gallery_folder(default_dir, "OutraGaleria")

    def save_png(path: Path, color: str) -> None:
        img = QtGui.QImage(32, 32, QtGui.QImage.Format.Format_RGB32)
        img.fill(QtGui.QColor(color))
        img.save(str(path))

    img1 = f1.path / "01_newest_top.png"
    save_png(img1, "#7C6BF2")

    win = MainWindow(config=config)
    win.downloader.current_folder = f1
    item1 = win.downloader._index_downloaded_file(img1)
    assert item1 is not None
    key1 = item1["archive_key"]

    win.on_folder_opened(f1)
    assert len(win.explorer.displayed_items) == 1
    card1 = win.explorer.media_cards[key1]

    # Real mouse click selects the card ONCE without leaking to grid background
    QtTest.QTest.mouseClick(card1, QtCore.Qt.MouseButton.LeftButton)
    QtWidgets.QApplication.processEvents()
    assert win.explorer.selected_keys == {key1}
    assert card1.is_selected is True
    assert win.inspector.preview_widget._mode == "image"
    assert win.inspector.preview_widget._current_item["archive_key"] == key1

    # Simulate new item downloaded while card1 is selected + 300ms inspector timer firing
    img2 = f1.path / "02_older_next.png"
    save_png(img2, "#10B981")
    item2 = win.downloader._index_downloaded_file(img2)
    win.on_file_downloaded(item2)
    win._do_inspector_update()

    # Selection and active media preview must NOT be cleared during download
    assert win.explorer.selected_keys == {key1}
    assert win.explorer.media_cards[key1].is_selected is True
    assert win.inspector.preview_widget._mode == "image"
    assert win.inspector.preview_widget._current_item["archive_key"] == key1
    assert "2 arquivos" in win.inspector.lbl_totals.text()

    # Download completes -> Explorer refreshes (sync_disk=True) and keeps selection + preview + top-down order
    win.on_download_finished(True, 1)
    assert [it["filename"] for it in win.explorer.displayed_items] == ["01_newest_top.png", "02_older_next.png"]
    assert win.explorer.selected_keys == {key1}
    assert win.explorer.media_cards[key1].is_selected is True
    assert win.inspector.preview_widget._mode == "image"
    assert win.inspector.preview_widget._current_item["archive_key"] == key1

    # Navigating to a different folder during another folder's download does NOT pollute explorer
    win.on_folder_opened(f2)
    img3 = f1.path / "03_other.png"
    save_png(img3, "#EF4444")
    item3 = win.downloader._index_downloaded_file(img3)
    win.on_file_downloaded(item3)
    assert len(win.explorer.displayed_items) == 0

    win.close()


def test_twitter_transaction_id_ondemand_fallback():
    import subprocess
    import sys
    from gallery_grabber.core.gdl_bootstrap import _extract_ondemand_s

    html_braced = '{59924:"ondemand.s",60041:"i18n/emoji-gu"} ... {59924:"a86c82a0821a68b7"}'
    assert _extract_ondemand_s(html_braced) == "a86c82a0821a68b7"

    html_direct = '<script src="https://abs.twimg.com/responsive-web/client-web/ondemand.s.deadbeef1234a.js"></script>'
    assert _extract_ondemand_s(html_direct) == "deadbeef1234"
    assert _extract_ondemand_s("<html>no chunk</html>") is None

    script = """
import base64
from types import SimpleNamespace
from gallery_grabber.core.gdl_bootstrap import apply_gallery_dl_patches
from gallery_dl.extractor.utils import twitter_transaction_id as ttid

apply_gallery_dl_patches()
assert getattr(ttid.ClientTransaction, "_gg_patched", False) is True

# Build valid minimal homepage HTML for /i/jf/ with verification key, animation frame, and chunk hash
key_bytes = bytes([0] * 48)
verif_b64 = base64.b64encode(key_bytes).decode("ascii")
svg_frame = '<svg id="loading-x-anim-0"><path></path><path d="M0 0 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15"></path></svg>'
jf_html = (
    f'<meta name="twitter-site-verification" content="{verif_b64}">'
    + (svg_frame * 4)
    + '{59924:"ondemand.s"} ... {59924:"abc123def456"}'
)
home_html = f'<meta name="twitter-site-verification" content="{verif_b64}"><html>no ondemand here</html>'

requested_urls = []
class DummyResp:
    def __init__(self, status_code, text):
        self.status_code = status_code
        self.text = text
        self.headers = {}

class DummyLog:
    def warning(self, *a, **kw): pass
    def error(self, *a, **kw): raise AssertionError(f"Unexpected error log: {a}")

class DummyExtractor:
    root = "https://x.com"
    log = DummyLog()
    def request(self, url, allow_redirects=True):
        requested_urls.append(url)
        if url.endswith("/home"):
            return DummyResp(200, home_html)
        if url.endswith("/i/jf/"):
            return DummyResp(200, jf_html)
        if "ondemand.s.abc123def456a.js" in url:
            return DummyResp(200, "function(n){return(n[1],16)+(n[2],16)+(n[3],16)}")
        raise AssertionError(f"Unexpected URL requested: {url}")
    def cache(self, fn, arg, *args, **kwargs):
        return fn(arg, *args)

ct = ttid.ClientTransaction()
ct.initialize(DummyExtractor())
assert requested_urls == [
    "https://x.com/home",
    "https://x.com/i/jf/",
    "https://abs.twimg.com/responsive-web/client-web/ondemand.s.abc123def456a.js",
]
assert not any("Nonea.js" in u for u in requested_urls)
assert len(ct.key_bytes) == 48
assert isinstance(ct.animation_key, str) and len(ct.animation_key) > 0
"""
    subprocess.run([sys.executable, "-c", script], check=True)


def test_download_queue_manager_multi_folder_reorder_pause_and_rate_limit(qapp, tmp_path, monkeypatch):
    """Verify DownloadQueueManager queues multi-folder jobs, reorders, pauses, cancels, and skips rate-limited domains."""
    from gallery_grabber.core.queue_manager import DownloadQueueManager, extract_primary_domain

    root = tmp_path / "queue_root"
    root.mkdir()
    f1 = create_gallery_folder(root, "TwitterA", urls=["https://x.com/userA"])
    f2 = create_gallery_folder(root, "TwitterB", urls=["https://twitter.com/userB"])
    f3 = create_gallery_folder(root, "PixivC", urls=["https://www.pixiv.net/users/999"])

    assert extract_primary_domain(f2) == "x.com"
    assert extract_primary_domain(f3) == "pixiv.net"

    dl = GalleryDLDownloader()
    started_folders: list[str] = []
    running_flag = {"active": False}

    monkeypatch.setattr(dl, "is_running", lambda: running_flag["active"])

    def fake_start(folder, **kwargs):
        running_flag["active"] = True
        started_folders.append(folder.title)

    monkeypatch.setattr(dl, "start_download", fake_start)
    monkeypatch.setattr(dl, "stop", lambda: running_flag.__setitem__("active", False))

    qm = DownloadQueueManager(dl, rate_limit_cooldown=60.0)

    j1 = qm.enqueue(f1)
    assert j1.status == "running"
    assert started_folders == ["TwitterA"]

    j2 = qm.enqueue(f2)
    j2_dup = qm.enqueue(f2)
    assert j2_dup is j2
    j3 = qm.enqueue(f3)
    assert j2.status == "queued"
    assert j3.status == "queued"

    # Reorder f3 ahead of f2
    assert qm.move_job(j3.job_id, -1) is True
    assert [j.folder.title for j in qm.jobs] == ["TwitterA", "PixivC", "TwitterB"]

    # Simulate rate limit hit on x.com during f1, then move PixivC back behind TwitterB to verify smart skip
    assert qm.move_job(j3.job_id, 1) is True
    assert [j.folder.title for j in qm.jobs] == ["TwitterA", "TwitterB", "PixivC"]
    qm._on_log_received("[CMD] 429 Too Many Requests / rate limit")

    # Finish f1 -> f2 (x.com) is cooled down so f3 (pixiv.net) runs automatically instead!
    running_flag["active"] = False
    dl.download_finished.emit(False, 0)
    assert j1.status == "failed"
    assert j2.status == "rate_limited"
    assert j3.status == "running"
    assert started_folders == ["TwitterA", "PixivC"]

    # Pause / Resume / Cancel / Clear finished
    qm.pause_queue()
    assert qm.is_paused is True
    f4 = create_gallery_folder(root, "DanbooruD", urls=["https://danbooru.donmai.us/posts?tags=sky"])
    j4 = qm.enqueue(f4)
    assert j4.status == "paused"

    running_flag["active"] = False
    dl.download_finished.emit(True, 3)
    assert j3.status == "done"
    assert j3.downloaded_count == 3

    qm.resume_queue()
    assert j4.status == "running"
    assert started_folders == ["TwitterA", "PixivC", "DanbooruD"]

    assert qm.cancel_job(j2.job_id) is True
    assert j2.status == "cancelled"
    assert qm.clear_finished() == 3  # j1 (failed), j3 (done), j2 (cancelled)
    assert [j.folder.title for j in qm.jobs] == ["DanbooruD"]


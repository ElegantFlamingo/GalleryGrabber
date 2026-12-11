"""
Stage 5 tests for GalleryGrabber:
- Installed browser detection;
- 1-Click Firefox sqlite cookie extraction + Netscape export with 0600 permissions;
- Netscape cookies.txt parser (#HttpOnly_ support) and gallery-dl site classifier (VALID / EXPIRED / NO_LOGIN);
- Strict 0600 permission enforcement when importing cookies.txt;
- SettingsDialog UI (Favicons, status badges, summary) & cookie injection into MainWindow, Downloader, Verifier, and SelectionDialog.
"""

import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import sqlite3
import stat
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from PySide6 import QtCore, QtWidgets

from gallery_grabber.core.config import AppConfig
from gallery_grabber.core.folder import create_gallery_folder
from gallery_grabber.core.auth import (
    analyze_cookies,
    build_cookie_header_for_url,
    detect_installed_browsers,
    extract_cookies_from_browser,
    get_or_create_site_favicon,
    import_cookies_txt_file,
    parse_cookies_txt,
)
from gallery_grabber.ui.main_window import MainWindow
from gallery_grabber.ui.selection_dialog import SelectionDialog
from gallery_grabber.ui.settings_dialog import SettingsDialog


@pytest.fixture(scope="session")
def qapp():
    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication([])
    return app


def test_detect_installed_browsers(tmp_path):
    # Create simulated Firefox profile with cookies.sqlite
    ff_profile = tmp_path / "mozilla" / "abc123.default-release"
    ff_profile.mkdir(parents=True)
    ff_db = ff_profile / "cookies.sqlite"
    ff_db.write_bytes(b"SQLite format 3\x00")

    # Create simulated Brave profile with Default/Network/Cookies
    brave_net = tmp_path / "brave" / "Default" / "Network"
    brave_net.mkdir(parents=True)
    brave_db = brave_net / "Cookies"
    brave_db.write_bytes(b"SQLite format 3\x00")

    # Empty folder for Chrome (not actually installed with cookie DB)
    chrome_empty = tmp_path / "chrome"
    chrome_empty.mkdir()

    search_roots = {
        "firefox": tmp_path / "mozilla",
        "brave": tmp_path / "brave",
        "chrome": chrome_empty,
    }

    detected = detect_installed_browsers(search_roots=search_roots)
    detected_ids = {b["id"]: b for b in detected}

    assert set(detected_ids.keys()) == {"firefox", "brave"}
    assert detected_ids["firefox"]["db_path"] == ff_db
    assert detected_ids["firefox"]["family"] == "firefox"
    assert detected_ids["brave"]["db_path"] == brave_db
    assert detected_ids["brave"]["family"] == "chromium"


def test_extract_firefox_cookies_1click_and_permissions(tmp_path):
    ff_profile = tmp_path / "ff_profile"
    ff_profile.mkdir()
    db_path = ff_profile / "cookies.sqlite"

    future_exp = int(time.time()) + 86400
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            """
            CREATE TABLE moz_cookies (
                id INTEGER PRIMARY KEY,
                originAttributes TEXT DEFAULT '',
                name TEXT,
                value TEXT,
                host TEXT,
                path TEXT,
                expiry INTEGER,
                isSecure INTEGER,
                isHttpOnly INTEGER
            )
            """
        )
        conn.execute(
            "INSERT INTO moz_cookies (name, value, host, path, expiry, isSecure, isHttpOnly) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("PHPSESSID", "pixiv_secret_session_999", ".pixiv.net", "/", future_exp, 1, 1),
        )
        conn.execute(
            "INSERT INTO moz_cookies (name, value, host, path, expiry, isSecure, isHttpOnly) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("auth_token", "x_secret_token_123", ".x.com", "/", future_exp * 1000, 1, 1),
        )
        conn.commit()
    finally:
        conn.close()

    out_file = tmp_path / "config" / "cookies.txt"
    extracted = extract_cookies_from_browser("firefox", out_file, db_path=db_path)

    assert len(extracted) == 2
    assert out_file.is_file()
    mode = stat.S_IMODE(out_file.stat().st_mode)
    assert mode == 0o600

    # Re-parse Netscape output and confirm content matches and ms timestamps normalized to seconds
    reparsed = parse_cookies_txt(out_file)
    names = {c["name"]: c["value"] for c in reparsed}
    expiries = {c["name"]: c["expires"] for c in reparsed}
    assert names["PHPSESSID"] == "pixiv_secret_session_999"
    assert names["auth_token"] == "x_secret_token_123"
    assert expiries["auth_token"] == future_exp


def test_cookies_txt_parser_and_site_classifier():
    now = 1_700_000_000
    future = now + 100_000
    past = now - 100_000

    raw_cookies_txt = "\n".join([
        "# Netscape HTTP Cookie File",
        f"#HttpOnly_.pixiv.net\tTRUE\t/\tTRUE\t{future}\tPHPSESSID\tvalid_pixiv_sess",
        f".pixiv.net\tTRUE\t/\tFALSE\t{future}\t_ga\tGA1.2.123",
        f"#HttpOnly_.patreon.com\tTRUE\t/\tTRUE\t{past}\tsession_id\texpired_patreon_sess",
        f".x.com\tTRUE\t/\tTRUE\t{future}\t_ga\tGA1.2.999",
        f".x.com\tTRUE\t/\tTRUE\t{future}\tguest_id\tv1%3A999",
        f".x.com\tTRUE\t/\tTRUE\t{future}\tct0\tguest_csrf_only",
        f".not-a-gallery-site.example\tTRUE\t/\tFALSE\t{future}\tsession\tirrelevant",
    ])

    parsed = parse_cookies_txt(raw_cookies_txt)
    assert len(parsed) == 7

    analysis = analyze_cookies(parsed, current_time=now)
    by_domain = {item["domain"]: item for item in analysis}

    # Irrelevant non-gallery domain should not clutter supported sites list
    assert "not-a-gallery-site.example" not in by_domain

    # 1. Valid Pixiv session
    assert by_domain["pixiv.net"]["status"] == "VALID"
    assert "🟢" in by_domain["pixiv.net"]["status_label"]
    assert "PHPSESSID" in by_domain["pixiv.net"]["auth_cookie_names"]

    # 2. Expired Patreon session
    assert by_domain["patreon.com"]["status"] == "EXPIRED"
    assert "🔴" in by_domain["patreon.com"]["status_label"]
    assert "session_id" in by_domain["patreon.com"]["auth_cookie_names"]

    # 3. X/Twitter visited without login (only _ga, guest_id, and ct0 without auth_token)
    assert by_domain["x.com"]["status"] == "NO_LOGIN"
    assert "🟡" in by_domain["x.com"]["status_label"]


def test_import_cookies_txt_enforces_0600_permissions(tmp_path):
    src = tmp_path / "exported_from_browser.txt"
    future = int(time.time()) + 36000
    src.write_text(
        f"# Netscape HTTP Cookie File\n.pawchive.pw\tTRUE\t/\tTRUE\t{future}\tsession\tabcdef\n",
        encoding="utf-8",
    )
    os.chmod(src, 0o644)
    assert stat.S_IMODE(src.stat().st_mode) == 0o644

    target = tmp_path / "app_cfg" / "cookies.txt"
    cookies = import_cookies_txt_file(src, target)

    assert len(cookies) == 1
    assert target.is_file()
    assert stat.S_IMODE(target.stat().st_mode) == 0o600

    # Also verify Cookie HTTP header generation for matching HTTPS URL
    hdr = build_cookie_header_for_url(target, "https://img.pawchive.pw/thumb.jpg")
    assert "session=abcdef" in hdr


def test_settings_dialog_ui_and_main_window_cookie_injection(qapp, tmp_path):
    cfg_dir = tmp_path / "app_config"
    cfg_dir.mkdir()
    default_dir = tmp_path / "collections"
    default_dir.mkdir()

    config = AppConfig(cfg_dir / "settings.json")
    config.default_folder = default_dir

    # Create sample cookies.txt to import through SettingsDialog
    future = int(time.time()) + 50000
    past = int(time.time()) - 50000
    src_cookies = tmp_path / "user_cookies.txt"
    src_cookies.write_text(
        "\n".join([
            "# Netscape HTTP Cookie File",
            f".pixiv.net\tTRUE\t/\tTRUE\t{future}\tPHPSESSID\tpixiv_ok",
            f".patreon.com\tTRUE\t/\tTRUE\t{past}\tsession_id\tpatreon_old",
            f".x.com\tTRUE\t/\tTRUE\t{future}\tguest_id\tx_guest",
        ]),
        encoding="utf-8",
    )

    dialog = SettingsDialog(config)
    dialog.import_cookies_from_path(src_cookies)

    # Check UI summary and rows
    assert config.cookies_file == config.managed_cookies_path
    assert stat.S_IMODE(config.cookies_file.stat().st_mode) == 0o600
    assert dialog.sites_list.count() == 3
    assert "3 site(s)" in dialog.lbl_sites_summary.text()
    assert "1 válido(s)" in dialog.lbl_sites_summary.text()
    assert "1 expirado(s)" in dialog.lbl_sites_summary.text()
    assert "1 sem login" in dialog.lbl_sites_summary.text()

    # Check Favicon generation on fallback QImage
    fav = get_or_create_site_favicon("pixiv.net", "Pixiv", config.favicons_dir, fetch_remote=False)
    assert not fav.isNull()
    assert fav.width() == 32 and fav.height() == 32
    assert dialog.site_rows[0].lbl_favicon.pixmap() is not None
    assert not dialog.site_rows[0].lbl_favicon.pixmap().isNull()

    dialog.close()

    # Wait briefly for any background favicon QRunnables spawned on offscreen pool
    QtCore.QThreadPool.globalInstance().waitForDone(2000)

    # Verify MainWindow passes cookies_file to Downloader, Verifier, and SelectionDialog
    gallery = create_gallery_folder(default_dir, "Pixiv Galeria", ["https://www.pixiv.net/users/123"])
    win = MainWindow(config=config)
    win.downloader.start_download = MagicMock()
    win.verifier.start_scan = MagicMock()

    win.start_folder_download(gallery)
    win.downloader.start_download.assert_called_once()
    _, dl_kwargs = win.downloader.start_download.call_args
    assert dl_kwargs.get("cookies_file") == config.managed_cookies_path

    # Mock ScanProgressDialog.exec to return without blocking UI modal loop
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("gallery_grabber.ui.main_window.ScanProgressDialog.exec", lambda self: 0)
        win.start_check_new(gallery)
        win.verifier.start_scan.assert_called_once()
        _, ver_kwargs = win.verifier.start_scan.call_args
        assert ver_kwargs.get("cookies_file") == config.managed_cookies_path
        assert ver_kwargs.get("mode") == "check_new"

    # Verify SelectionDialog accepts cookies_file and attaches Cookie header to RemoteThumbnailWorker
    items = [
        {
            "filename": "art_01.jpg",
            "url": "https://www.pixiv.net/artworks/1",
            "thumbnail_url": "https://www.pixiv.net/thumb/1.jpg",
            "source_url": "https://www.pixiv.net/users/123",
            "extension": "jpg",
        }
    ]
    with pytest.MonkeyPatch.context() as mp:
        started_workers = []
        mp.setattr(QtCore.QThreadPool, "start", lambda pool, w: started_workers.append(w))
        sel_dlg = SelectionDialog(items, gallery.path, cookies_file=config.managed_cookies_path)
        assert len(started_workers) == 1
        assert "PHPSESSID=pixiv_ok" in started_workers[0].headers.get("Cookie", "")
        sel_dlg.close()

    win.close()


def test_pixiv_refresh_token_storage_0600_and_injection(qapp, tmp_path):
    """Verify Pixiv OAuth refresh-token is persisted with 0600 permissions and injected via --config."""
    import json
    from unittest.mock import MagicMock
    from gallery_grabber.core.config import AppConfig
    from gallery_grabber.core.downloader import GalleryDLDownloader
    from gallery_grabber.core.verifier import GalleryDLVerifier
    from gallery_grabber.core.folder import create_gallery_folder
    from gallery_grabber.ui.settings_dialog import SettingsDialog
    from gallery_grabber.ui.main_window import MainWindow

    cfg_file = tmp_path / "pixiv_cfg" / "settings.json"
    cfg = AppConfig(cfg_file)
    default_dir = tmp_path / "Galerias"
    default_dir.mkdir(parents=True, exist_ok=True)
    cfg.default_folder = default_dir

    # 1. SettingsDialog saves and clears Pixiv refresh-token securely
    dlg = SettingsDialog(cfg, initial_tab=1)
    assert dlg.lbl_pixiv_status.text() == "Não configurado"
    assert cfg.pixiv_auth_file is None

    dlg.pixiv_token_input.setText("pixiv_oauth_secret_abc123")
    dlg.save_pixiv_token()
    assert dlg.lbl_pixiv_status.text() == "Conectado"

    auth_file = cfg.managed_pixiv_auth_path
    assert auth_file.is_file()
    assert stat.S_IMODE(auth_file.stat().st_mode) == 0o600
    payload = json.loads(auth_file.read_text(encoding="utf-8"))
    assert payload == {"extractor": {"pixiv": {"refresh-token": "pixiv_oauth_secret_abc123"}}}
    # Token secret must never be stored in plain settings.json
    assert "pixiv_oauth_secret_abc123" not in cfg_file.read_text(encoding="utf-8")

    # 2. Downloader & Verifier inject --config <pixiv_auth.json> without putting secret in argv
    gallery = create_gallery_folder(default_dir, "PixivOAuth", ["https://www.pixiv.net/users/105175842"])
    dl = GalleryDLDownloader()
    ver = GalleryDLVerifier()

    captured_dl_args = []
    captured_ver_args = []

    def _capture_dl(self_proc, exe, args):
        captured_dl_args.append(list(args))

    def _capture_ver(self_proc, exe, args):
        captured_ver_args.append(list(args))

    with pytest.MonkeyPatch.context() as mp:
        from PySide6 import QtCore
        mp.setattr(QtCore.QProcess, "start", _capture_dl)
        dl.start_download(gallery, pixiv_auth_file=cfg.pixiv_auth_file)
        assert len(captured_dl_args) == 1
        assert "--config" in captured_dl_args[0]
        idx = captured_dl_args[0].index("--config")
        assert captured_dl_args[0][idx + 1] == str(auth_file)
        assert all("pixiv_oauth_secret_abc123" not in a for a in captured_dl_args[0])

        mp.setattr(QtCore.QProcess, "start", _capture_ver)
        ver.start_scan(gallery, mode="check_new", pixiv_auth_file=cfg.pixiv_auth_file)
        assert len(captured_ver_args) == 1
        assert "--config" in captured_ver_args[0]
        vidx = captured_ver_args[0].index("--config")
        assert captured_ver_args[0][vidx + 1] == str(auth_file)
        assert all("pixiv_oauth_secret_abc123" not in a for a in captured_ver_args[0])

    # 3. MainWindow passes pixiv_auth_file through queue_manager & verifier
    win = MainWindow(config=cfg)
    win.downloader.start_download = MagicMock()
    win.verifier.start_scan = MagicMock()
    win.start_folder_download(gallery)
    _, dl_kwargs = win.downloader.start_download.call_args
    assert dl_kwargs.get("pixiv_auth_file") == auth_file

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("gallery_grabber.ui.main_window.ScanProgressDialog.exec", lambda self: 0)
        win.start_check_new(gallery)
        _, ver_kwargs = win.verifier.start_scan.call_args
        assert ver_kwargs.get("pixiv_auth_file") == auth_file

    # 4. Clearing token removes pixiv_auth.json
    dlg.clear_pixiv_token()
    assert not auth_file.exists()
    assert dlg.lbl_pixiv_status.text() == "Não configurado"

    dlg.close()
    win.close()


def test_pixiv_pkce_link_and_code_extraction():
    """Verify PKCE link generation and authorization code extraction from callback URLs."""
    import base64
    import hashlib
    import urllib.parse
    from gallery_grabber.core.auth import (
        PIXIV_AUTH_URL,
        extract_pixiv_oauth_code,
        generate_pixiv_pkce_login,
    )

    url, verifier = generate_pixiv_pkce_login()
    assert url.startswith(PIXIV_AUTH_URL + "?")
    assert len(verifier) >= 43

    parsed = urllib.parse.urlsplit(url)
    qs = urllib.parse.parse_qs(parsed.query)
    assert qs.get("client") == ["pixiv-android"]
    assert qs.get("code_challenge_method") == ["S256"]

    expected_challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    assert qs.get("code_challenge") == [expected_challenge]

    assert (
        extract_pixiv_oauth_code(
            "https://app-api.pixiv.net/web/v1/users/auth/pixiv/callback?state=abc&code=XYZ123"
        )
        == "XYZ123"
    )
    assert extract_pixiv_oauth_code("pixiv://account/login?code=XYZ123&via=login") == "XYZ123"
    assert extract_pixiv_oauth_code("code=XYZ123&state=1") == "XYZ123"
    assert extract_pixiv_oauth_code("  XYZ123  ") == "XYZ123"

    with pytest.raises(ValueError):
        extract_pixiv_oauth_code("   ")


def test_pixiv_oauth_exchange_and_settings_ui_flow(qapp, tmp_path):
    """Verify exchange_pixiv_oauth_code HTTP payload/errors and SettingsDialog 2-step flow."""
    import io
    import json
    import urllib.error
    import urllib.parse
    import urllib.request
    from PySide6 import QtCore, QtWidgets
    from gallery_grabber.core.auth import PIXIV_REDIRECT_URI, PIXIV_TOKEN_URL, exchange_pixiv_oauth_code
    from gallery_grabber.core.config import AppConfig
    from gallery_grabber.ui.settings_dialog import SettingsDialog

    # 1. Unit test HTTP exchange & error mapping
    captured_req = {}

    class _FakeResp:
        def __init__(self, body: bytes):
            self._body = body

        def read(self) -> bytes:
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def _fake_urlopen(req, timeout=15.0):
        captured_req["url"] = req.full_url
        captured_req["method"] = req.get_method()
        captured_req["data"] = urllib.parse.parse_qs(req.data.decode("utf-8"))
        return _FakeResp(json.dumps({"refresh_token": "tok_exchanged_999"}).encode("utf-8"))

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(urllib.request, "urlopen", _fake_urlopen)
        token = exchange_pixiv_oauth_code(
            "https://app-api.pixiv.net/web/v1/users/auth/pixiv/callback?state=s1&code=code_abc",
            "verifier_xyz",
        )
        assert token == "tok_exchanged_999"
        assert captured_req["url"] == PIXIV_TOKEN_URL
        assert captured_req["method"] == "POST"
        assert captured_req["data"]["code"] == ["code_abc"]
        assert captured_req["data"]["code_verifier"] == ["verifier_xyz"]
        assert captured_req["data"]["grant_type"] == ["authorization_code"]
        assert captured_req["data"]["redirect_uri"] == [PIXIV_REDIRECT_URI]
        assert captured_req["data"]["client_id"][0]
        assert captured_req["data"]["client_secret"][0]

    def _fake_urlopen_expired(req, timeout=15.0):
        raise urllib.error.HTTPError(
            PIXIV_TOKEN_URL,
            400,
            "Bad Request",
            hdrs=None,
            fp=io.BytesIO(json.dumps({"error": "invalid_grant"}).encode("utf-8")),
        )

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(urllib.request, "urlopen", _fake_urlopen_expired)
        with pytest.raises(RuntimeError, match="expirado"):
            exchange_pixiv_oauth_code("code_old", "verifier_xyz")

    # 2. UI 2-step flow in SettingsDialog (without launching external browser)
    cfg = AppConfig(tmp_path / "ui_pixiv" / "settings.json")
    default_dir = tmp_path / "Lib"
    default_dir.mkdir(parents=True, exist_ok=True)
    cfg.default_folder = default_dir

    dlg = SettingsDialog(cfg, initial_tab=1)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "gallery_grabber.ui.settings_dialog.exchange_pixiv_oauth_code",
            lambda code, verifier: f"rt_{code}_{len(verifier)}",
        )
        dlg.btn_gen_pixiv_link.click()
        link = dlg.pixiv_link_output.text()
        assert link.startswith("https://app-api.pixiv.net/web/v1/login?")
        verifier_len = len(dlg._pixiv_code_verifier)
        assert verifier_len >= 43
        cb = QtWidgets.QApplication.clipboard()
        if cb is not None:
            assert cb.text() == link

        dlg.pixiv_code_input.setText(
            "https://app-api.pixiv.net/web/v1/users/auth/pixiv/callback?state=s&code=mycode42"
        )
        dlg.btn_exchange_pixiv_code.click()

        # Process thread pool & queued Qt signal events
        QtCore.QThreadPool.globalInstance().waitForDone(5000)
        qapp.processEvents()

        assert cfg.pixiv_refresh_token == f"rt_mycode42_{verifier_len}"
        assert cfg.managed_pixiv_auth_path.is_file()
        assert stat.S_IMODE(cfg.managed_pixiv_auth_path.stat().st_mode) == 0o600
        assert dlg.lbl_pixiv_status.text() == "Conectado"
        assert dlg.pixiv_code_input.text() == ""
        assert dlg._pixiv_code_verifier == ""

    dlg.close()


def test_settings_dialog_responsive_layout_and_pixiv_instructions(qapp, tmp_path):
    """Verify SettingsDialog screen-aware sizing, maximize/grip controls, responsive breakpoint, and Pixiv instructions."""
    from PySide6 import QtGui, QtWidgets
    from gallery_grabber.core.config import AppConfig
    from gallery_grabber.ui.settings_dialog import SettingsDialog

    cfg = AppConfig(tmp_path / "resp_cfg" / "settings.json")
    default_dir = tmp_path / "Lib"
    default_dir.mkdir(parents=True, exist_ok=True)
    cfg.default_folder = default_dir

    dlg = SettingsDialog(cfg, initial_tab=1)
    screen = QtGui.QGuiApplication.primaryScreen()
    if screen is not None:
        avail = screen.availableGeometry()
        expected_w = max(760, min(1120, int(avail.width() * 0.88), 1080))
        expected_h = max(560, min(780, int(avail.height() * 0.88), 740))
        assert dlg.width() == expected_w
        assert dlg.height() == expected_h
    else:
        assert dlg.width() >= 960 and dlg.height() >= 680

    assert hasattr(dlg.dialog_header, "btn_max")
    assert hasattr(dlg, "_size_grip")

    # Instructions box & label must explain F12 / Network / callback
    inst_text = dlg.lbl_pixiv_instructions.text()
    assert "F12" in inst_text
    assert "Network" in inst_text
    assert "callback" in inst_text

    # Responsive breakpoint (< 860 switches to TopToBottom, >= 860 switches to LeftToRight)
    dlg.show()
    qapp.processEvents()

    dlg.resize(760, 620)
    qapp.processEvents()
    assert dlg._auth_columns.direction() == QtWidgets.QBoxLayout.Direction.TopToBottom

    dlg.resize(1080, 740)
    qapp.processEvents()
    assert dlg._auth_columns.direction() == QtWidgets.QBoxLayout.Direction.LeftToRight

    dlg.close()


def test_flatpak_roots_multiprofile_merge_and_last_browser_ui(qapp, tmp_path):
    """Verify Flatpak roots, multi-profile selector, cookie merge, and last_cookie_browser memory."""
    import os
    import sqlite3
    import sys
    import time
    from gallery_grabber.core.auth import (
        _default_browser_roots,
        detect_installed_browsers,
        extract_cookies_from_browser,
        import_cookies_txt_file,
        merge_cookies,
        parse_cookies_txt,
    )
    from gallery_grabber.core.config import AppConfig
    from gallery_grabber.ui.settings_dialog import SettingsDialog

    # 1. Linux Flatpak root appears in _default_browser_roots
    if sys.platform.startswith("linux"):
        ff_roots = _default_browser_roots("firefox", "firefox")
        assert any(".var/app/org.mozilla.firefox/.mozilla/firefox" in r.as_posix() for r in ff_roots)

    # 2. Multi-profile Firefox detection (native + Flatpak simulated paths)
    ff_native_dir = tmp_path / "native_ff" / "aaaa1111.default"
    ff_flatpak_dir = tmp_path / ".var" / "app" / "org.mozilla.firefox" / ".mozilla" / "firefox" / "bbbb2222.work"
    ff_native_dir.mkdir(parents=True)
    ff_flatpak_dir.mkdir(parents=True)

    def _make_ff_db(db_file: Path, domain: str, name: str, value: str, mtime_offset: int) -> None:
        conn = sqlite3.connect(str(db_file))
        conn.execute("CREATE TABLE moz_cookies (name TEXT, value TEXT, host TEXT, path TEXT, isSecure INTEGER, expiry INTEGER)")
        conn.execute(
            "INSERT INTO moz_cookies VALUES (?, ?, ?, '/', 1, ?)",
            (name, value, domain, int(time.time()) + 86400),
        )
        conn.commit()
        conn.close()
        ts = time.time() + mtime_offset
        os.utime(db_file, (ts, ts))

    db_native = ff_native_dir / "cookies.sqlite"
    db_flatpak = ff_flatpak_dir / "cookies.sqlite"
    _make_ff_db(db_native, ".pixiv.net", "PHPSESSID", "pixiv_native_1", -10)
    _make_ff_db(db_flatpak, ".x.com", "auth_token", "x_flatpak_2", 10)

    detected = detect_installed_browsers(search_roots={"firefox": [ff_native_dir.parent, ff_flatpak_dir.parent]})
    assert len(detected) == 1
    ff = detected[0]
    assert ff["id"] == "firefox"
    assert ff["is_flatpak"] is True
    assert ff["profile_name"] == "bbbb2222.work"
    assert len(ff["profiles"]) == 2
    assert {p["profile_name"] for p in ff["profiles"]} == {"aaaa1111.default", "bbbb2222.work"}

    # 3. merge_cookies, extract_cookies_from_browser(..., merge=True), import_cookies_txt_file(..., merge=True)
    merged = merge_cookies(
        [{"domain": ".pixiv.net", "path": "/", "name": "PHPSESSID", "value": "old", "expires": 999}],
        [
            {"domain": "pixiv.net", "path": "/", "name": "PHPSESSID", "value": "new", "expires": 1000},
            {"domain": ".x.com", "path": "/", "name": "auth_token", "value": "tok", "expires": 1000},
        ],
    )
    assert len(merged) == 2
    assert next(c for c in merged if c["name"] == "PHPSESSID")["value"] == "new"

    target_cookies = tmp_path / "managed_cookies.txt"
    extract_cookies_from_browser("firefox", target_cookies, db_path=db_native, merge=False)
    extract_cookies_from_browser("firefox", target_cookies, db_path=db_flatpak, merge=True)
    assert stat.S_IMODE(target_cookies.stat().st_mode) == 0o600
    parsed = parse_cookies_txt(target_cookies)
    assert {c["name"] for c in parsed} == {"PHPSESSID", "auth_token"}

    extra_txt = tmp_path / "extra.txt"
    extra_txt.write_text(f".patreon.com\tTRUE\t/\tTRUE\t{int(time.time()) + 3600}\tsession_id\tpat_ok\n", encoding="utf-8")
    import_cookies_txt_file(extra_txt, target_cookies, merge=True)
    assert stat.S_IMODE(target_cookies.stat().st_mode) == 0o600
    assert {c["name"] for c in parse_cookies_txt(target_cookies)} == {"PHPSESSID", "auth_token", "session_id"}

    # 4. SettingsDialog profile_combo + chk_merge_cookies + last_cookie_browser persistence
    cfg = AppConfig(tmp_path / "ui_cfg" / "settings.json")
    default_dir = tmp_path / "Galerias"
    default_dir.mkdir(exist_ok=True)
    cfg.default_folder = default_dir

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("gallery_grabber.ui.settings_dialog.detect_installed_browsers", lambda: detected)
        dlg = SettingsDialog(cfg, initial_tab=1)
        assert dlg.profile_row_widget.isHidden() is False
        assert dlg.profile_combo.count() == 2
        assert dlg.chk_merge_cookies.isChecked() is True
        assert "(Flatpak)" in dlg.browser_combo.currentText()

        # Select native profile (not the newest flatpak one) and extract
        native_idx = next(i for i in range(dlg.profile_combo.count()) if dlg.profile_combo.itemData(i)["db_path"] == db_native)
        dlg.profile_combo.setCurrentIndex(native_idx)
        dlg.on_extract_browser_clicked()

        assert cfg.last_cookie_browser is not None
        assert cfg.last_cookie_browser["id"] == "firefox"
        assert cfg.last_cookie_browser["profile_name"] == "aaaa1111.default"
        assert cfg.last_cookie_browser["db_path"] == str(db_native)
        dlg.close()

        # Re-open SettingsDialog and confirm remembered profile is pre-selected
        dlg2 = SettingsDialog(cfg, initial_tab=1)
        assert dlg2.profile_combo.currentData()["db_path"] == db_native
        dlg2.close()


def test_oauth_api_tab_multi_provider_0600_and_live_validation(qapp, tmp_path, monkeypatch):
    import json
    from gallery_grabber.core.auth import OAUTH_API_PROVIDERS, test_oauth_provider
    from gallery_grabber.core.config import AppConfig
    from gallery_grabber.ui.settings_dialog import SettingsDialog

    cfg = AppConfig(tmp_path / "oauth_cfg" / "settings.json")
    default_dir = tmp_path / "GaleriasOAuth"
    default_dir.mkdir(parents=True, exist_ok=True)
    cfg.default_folder = default_dir

    # 1. Multi-provider storage persists securely in 0600 JSON without overwriting sibling providers
    cfg.set_pixiv_refresh_token("pixiv_rt_111")
    cfg.set_oauth_credentials("sankaku", {"username": "sk_user", "password": "sk_secret_pw"})
    cfg.set_oauth_credentials("wallhaven", {"api-key": "wh_key_777"})

    assert cfg.pixiv_refresh_token == "pixiv_rt_111"
    assert cfg.get_oauth_credentials("sankaku") == {"username": "sk_user", "password": "sk_secret_pw"}
    assert cfg.get_oauth_credentials("wallhaven") == {"api-key": "wh_key_777"}
    assert set(cfg.list_configured_oauth_providers()) == {"pixiv", "sankaku", "wallhaven"}
    assert cfg.oauth_auth_file == cfg.managed_pixiv_auth_path
    assert stat.S_IMODE(cfg.managed_pixiv_auth_path.stat().st_mode) == 0o600

    # Clearing one provider keeps the others intact
    cfg.set_pixiv_refresh_token(None)
    assert cfg.pixiv_refresh_token is None
    assert cfg.pixiv_auth_file == cfg.managed_pixiv_auth_path
    assert cfg.get_oauth_credentials("sankaku") == {"username": "sk_user", "password": "sk_secret_pw"}

    # 2. Missing required fields fail immediately without outbound network calls
    ok_missing, msg_missing = test_oauth_provider("sankaku", {"username": "only_user"})
    assert ok_missing is False
    assert "Senha" in msg_missing

    # 3. Live provider validators handle valid & invalid responses cleanly (mocked HTTP)
    def _fake_http(url, *, method="GET", headers=None, body=None, timeout=10.0):
        if "sankakuapi.com" in url:
            data = json.loads((body or b"{}").decode("utf-8"))
            if data.get("password") == "sk_secret_pw":
                return 200, {"success": True, "access_token": "tok_ok"}, "{}"
            return 401, {"success": False}, "{}"
        if "oauth.secure.pixiv.net" in url:
            return 200, {"access_token": "px_access"}, "{}"
        if "bsky.social" in url:
            return 200, {"accessJwt": "bsky_jwt"}, "{}"
        if "danbooru.donmai.us" in url:
            return 200, {"id": 42, "name": "dan_user"}, "{}"
        if "api.rule34.xxx" in url:
            if "api_key=r34_ok" in url and "user_id=999" in url:
                return 200, [{"id": 123}], '[{"id": 123}]'
            return 200, None, "Missing authentication. Go to api.rule34.xxx for more information"
        if "wallhaven.cc" in url:
            return 401, {"error": "Unauthorized"}, "{}"
        return 404, {}, ""

    monkeypatch.setattr("gallery_grabber.core.auth._safe_json_http_request", _fake_http)
    assert test_oauth_provider("sankaku", {"username": "sk_user", "password": "sk_secret_pw"})[0] is True
    assert test_oauth_provider("sankaku", {"username": "sk_user", "password": "wrong"})[0] is False
    assert test_oauth_provider("pixiv", {"refresh-token": "rt"})[0] is True
    assert test_oauth_provider("bluesky", {"username": "u.bsky.social", "password": "app"})[0] is True
    assert test_oauth_provider("danbooru", {"username": "dan", "api-key": "k"})[0] is True
    assert test_oauth_provider("rule34", {"user-id": "999", "api-key": "r34_ok"})[0] is True
    assert test_oauth_provider("rule34", {"user-id": "999", "api-key": "bad"})[0] is False
    assert test_oauth_provider("wallhaven", {"api-key": "bad"})[0] is False

    # 4. SettingsDialog exposes Tab 2 'OAuth & API' with all non-Pixiv providers + validation UI
    dlg = SettingsDialog(cfg, initial_tab=2)
    assert dlg.tabs.count() == 3
    assert dlg.tabs.tabText(0) == "Geral"
    assert dlg.tabs.tabText(1) == "Autenticação"
    assert dlg.tabs.tabText(2) == "OAuth & API"
    assert dlg.tabs.currentIndex() == 2

    expected_card_ids = {spec["id"] for spec in OAUTH_API_PROVIDERS if spec["id"] != "pixiv"}
    assert set(dlg.oauth_cards.keys()) == expected_card_ids

    sk_card = dlg.oauth_cards["sankaku"]
    assert sk_card.field_inputs["username"].text() == "sk_user"
    assert sk_card.lbl_status.text() == "Configurado"

    # Synchronous _on_validation_finished updates badge & feedback cleanly
    sk_card._on_validation_finished(True, "Login Sankaku ativo e válido.")
    assert sk_card.lbl_status.text() == "Ativo"
    assert "ativo e válido" in sk_card.lbl_feedback.text()

    sk_card.clear_credentials()
    assert cfg.get_oauth_credentials("sankaku") == {}
    assert sk_card.lbl_status.text() == "Não configurado"

    # Save via card UI (including Rule34 extractor section in auth JSON)
    sk_card.field_inputs["username"].setText("new_sk")
    sk_card.field_inputs["password"].setText("new_pw")
    sk_card.save_credentials()
    assert cfg.get_oauth_credentials("sankaku") == {"username": "new_sk", "password": "new_pw"}
    assert sk_card.lbl_status.text() == "Configurado"

    r34_card = dlg.oauth_cards["rule34"]
    r34_card.field_inputs["user-id"].setText("999")
    r34_card.field_inputs["api-key"].setText("r34_secret")
    r34_card.save_credentials()
    assert cfg.get_oauth_credentials("rule34") == {"user-id": "999", "api-key": "r34_secret"}
    saved_auth = json.loads(cfg.managed_pixiv_auth_path.read_text(encoding="utf-8"))
    assert saved_auth["extractor"]["rule34"] == {"user-id": "999", "api-key": "r34_secret"}
    dlg.close()

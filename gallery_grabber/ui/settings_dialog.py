"""
Settings and Authentication Hub Dialog for GalleryGrabber (Etapa 5).
Provides:
- Tab 1: Central de Autenticação Simplificada (1-Click Browser Import + cookies.txt Netscape +
  Detected Gallery Sites list with Favicons, status badges, and session testing).
- Tab 2: Pasta Padrão & Geral (Default collection folder picker with quick drive detection).
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from PySide6 import QtCore, QtGui, QtWidgets

from gallery_grabber import __version__
from gallery_grabber.core.config import AppConfig
from gallery_grabber.core.folder import discover_folders
from gallery_grabber.core.i18n import (
    LANGUAGE_LABELS,
    SUPPORTED_LANGUAGES,
    normalize_language,
    retranslate_all_widgets,
    set_language,
    tr,
)
from gallery_grabber.core.system_integration import is_autostart_enabled, set_autostart_enabled
from gallery_grabber.core.thumbnails import cleanup_orphan_thumbnails
from gallery_grabber.core.updater import (
    UpdateApplyWorker,
    UpdateCheckWorker,
    UpdateInstallWorker,
    is_git_checkout,
    trigger_app_restart,
    validate_github_repo,
)
from gallery_grabber.core.auth import (
    OAUTH_API_PROVIDERS,
    analyze_cookies,
    detect_installed_browsers,
    exchange_pixiv_oauth_code,
    extract_cookies_from_browser,
    extract_pixiv_oauth_code,
    generate_pixiv_pkce_login,
    get_oauth_provider_spec,
    get_or_create_site_favicon,
    import_cookies_txt_file,
    parse_cookies_txt,
    test_oauth_provider,
    test_site_session,
)
from gallery_grabber.core.tags import COMMON_TAG_FILTER_PRESETS
from gallery_grabber.ui.tag_filter_widgets import TagChipEditor
from gallery_grabber.ui.theme import apply_theme, normalize_theme
from gallery_grabber.ui.icons import get_icon
from gallery_grabber.ui.dialog_chrome import setup_frameless_dialog_surface, run_non_modal_dialog


class _BrowserDetectSignals(QtCore.QObject):
    finished = QtCore.Signal(int, list)


class _BrowserDetectWorker(QtCore.QRunnable):
    """Detects installed browsers and profiles off the UI thread."""

    def __init__(self, generation: int, signals: _BrowserDetectSignals):
        super().__init__()
        self.generation = generation
        self.signals = signals

    def run(self) -> None:
        try:
            browsers = detect_installed_browsers()
        except Exception:
            browsers = []
        try:
            self.signals.finished.emit(self.generation, browsers)
        except RuntimeError:
            pass


class _FaviconFetchSignals(QtCore.QObject):
    ready = QtCore.Signal(str, QtGui.QImage)


class _FaviconFetchWorker(QtCore.QRunnable):
    """Fetches a real site favicon in background and caches it locally."""
    def __init__(self, domain: str, site_name: str, favicons_dir: Path):
        super().__init__()
        self.domain = domain
        self.site_name = site_name
        self.favicons_dir = favicons_dir
        self.signals = _FaviconFetchSignals()

    def run(self) -> None:
        try:
            img = get_or_create_site_favicon(
                self.domain,
                self.site_name,
                self.favicons_dir,
                fetch_remote=True,
            )
            if not img.isNull():
                try:
                    self.signals.ready.emit(self.domain, img)
                except RuntimeError:
                    pass
        except Exception:
            pass


class _SessionTestSignals(QtCore.QObject):
    finished = QtCore.Signal(bool, str)


class _SessionTestWorker(QtCore.QRunnable):
    """Runs live HTTP cookie session validation without blocking UI."""
    def __init__(self, site_info: dict):
        super().__init__()
        self.site_info = site_info
        self.signals = _SessionTestSignals()

    def run(self) -> None:
        ok, msg = test_site_session(self.site_info)
        try:
            self.signals.finished.emit(ok, msg)
        except RuntimeError:
            pass


class _PixivExchangeSignals(QtCore.QObject):
    succeeded = QtCore.Signal(str)
    failed = QtCore.Signal(str)


class _PixivExchangeWorker(QtCore.QRunnable):
    """Exchanges a Pixiv OAuth2 authorization code + PKCE verifier in background."""

    def __init__(self, code: str, code_verifier: str):
        super().__init__()
        self.code = code
        self.code_verifier = code_verifier
        self.signals = _PixivExchangeSignals()

    def run(self) -> None:
        try:
            refresh_token = exchange_pixiv_oauth_code(self.code, self.code_verifier)
            try:
                self.signals.succeeded.emit(refresh_token)
            except RuntimeError:
                pass
        except Exception as e:
            try:
                self.signals.failed.emit(str(e))
            except RuntimeError:
                pass


class _OAuthTestSignals(QtCore.QObject):
    finished = QtCore.Signal(bool, str)


class _OAuthTestWorker(QtCore.QRunnable):
    """Validates OAuth/API credentials against the remote provider off the UI thread."""

    def __init__(self, provider_id: str, credentials: dict[str, str]):
        super().__init__()
        self.provider_id = provider_id
        self.credentials = dict(credentials)
        self.signals = _OAuthTestSignals()

    def run(self) -> None:
        ok, msg = test_oauth_provider(self.provider_id, self.credentials)
        try:
            self.signals.finished.emit(ok, msg)
        except RuntimeError:
            pass


def _set_status_label(label: QtWidgets.QLabel, object_name: str, text: str) -> None:
    label.setObjectName(object_name)
    label.setStyleSheet("")
    label.setText(tr(text))
    style = label.style()
    if style:
        style.unpolish(label)
        style.polish(label)


class SiteAuthRowWidget(QtWidgets.QFrame):
    """Row card displaying a gallery site's Favicon, name, cookie summary, status badge, and Test button."""

    layout_height_changed = QtCore.Signal()

    BADGE_OBJECT_NAMES = {
        "VALID": "badgeValid",
        "EXPIRED": "badgeExpired",
        "NO_LOGIN": "badgeNoLogin",
    }

    def __init__(self, site_info: dict, favicon_img: QtGui.QImage, parent=None):
        super().__init__(parent)
        self.site_info = site_info
        self._test_worker: _SessionTestWorker | None = None
        self._closing = False

        self.setObjectName("siteAuthRow")

        root_layout = QtWidgets.QVBoxLayout(self)
        root_layout.setContentsMargins(12, 10, 12, 10)
        root_layout.setSpacing(8)

        # Top row: Favicon + Site Name + Cookie Details
        top_row = QtWidgets.QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(10)

        self.lbl_favicon = QtWidgets.QLabel(self)
        self.lbl_favicon.setFixedSize(32, 32)
        self.lbl_favicon.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        if not favicon_img.isNull():
            self.lbl_favicon.setPixmap(QtGui.QPixmap.fromImage(favicon_img))
        top_row.addWidget(self.lbl_favicon, 0, QtCore.Qt.AlignmentFlag.AlignTop | QtCore.Qt.AlignmentFlag.AlignHCenter)

        info_col = QtWidgets.QVBoxLayout()
        info_col.setContentsMargins(0, 0, 0, 0)
        info_col.setSpacing(3)

        title_text = f"{site_info['site_name']}  ({site_info['domain']})"
        self.lbl_title = QtWidgets.QLabel(title_text, self)
        self.lbl_title.setObjectName("cardTitle")
        self.lbl_title.setWordWrap(True)
        self.lbl_title.setAlignment(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignTop)
        self.lbl_title.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Preferred,
        )
        info_col.addWidget(self.lbl_title)

        details_parts = [tr(f"{site_info['cookie_count']} cookie(s)")]
        auth_names = site_info.get("auth_cookie_names") or []
        if auth_names:
            details_parts.append(tr(f"Sessão: {', '.join(auth_names)}"))
        exp = site_info.get("earliest_expiry", 0)
        if exp and exp > 0:
            try:
                dt_str = datetime.fromtimestamp(exp).strftime("%d/%m/%Y")
                details_parts.append(tr(f"Validade: {dt_str}"))
            except Exception:
                pass

        self.lbl_details = QtWidgets.QLabel(" • ".join(details_parts), self)
        self.lbl_details.setObjectName("subMutedLabel")
        self.lbl_details.setWordWrap(True)
        self.lbl_details.setAlignment(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignTop)
        self.lbl_details.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Preferred,
        )
        info_col.addWidget(self.lbl_details)

        top_row.addLayout(info_col, stretch=1)
        root_layout.addLayout(top_row)

        # Bottom row: Status Badge + Test Session Button
        bottom_row = QtWidgets.QHBoxLayout()
        bottom_row.setContentsMargins(0, 0, 0, 0)
        bottom_row.setSpacing(8)

        status = site_info.get("status", "NO_LOGIN")
        status_text = (
            site_info.get("status_label", "")
            .replace("🟢", "")
            .replace("🔴", "")
            .replace("🟡", "")
            .strip()
        )
        self.lbl_status = QtWidgets.QLabel(tr(status_text), self)
        self.lbl_status.setObjectName(self.BADGE_OBJECT_NAMES.get(status, "badgeNoLogin"))
        self.lbl_status.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Fixed,
            QtWidgets.QSizePolicy.Policy.Fixed,
        )
        bottom_row.addWidget(self.lbl_status)
        bottom_row.addStretch(1)

        self.btn_test = QtWidgets.QPushButton(tr("Testar Sessão"), self)
        self.btn_test.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Fixed,
            QtWidgets.QSizePolicy.Policy.Fixed,
        )
        self.btn_test.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_test.setStyleSheet("padding: 5px 10px; font-size: 11px;")
        self.btn_test.clicked.connect(self.run_connection_test)
        bottom_row.addWidget(self.btn_test)
        root_layout.addLayout(bottom_row)

        # Feedback row
        self.lbl_test_feedback = QtWidgets.QLabel("", self)
        self.lbl_test_feedback.setObjectName("subMutedLabel")
        self.lbl_test_feedback.setWordWrap(True)
        self.lbl_test_feedback.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Preferred,
        )
        self.lbl_test_feedback.setVisible(False)
        root_layout.addWidget(self.lbl_test_feedback)

    def preferred_height_for_width(self, width: int) -> int:
        self.ensurePolished()
        self.lbl_title.ensurePolished()
        self.lbl_details.ensurePolished()

        w = max(240, int(width))
        info_w = max(140, w - 24 - 32 - 10 - 6)

        title_h = max(
            self.lbl_title.heightForWidth(info_w),
            self.lbl_title.fontMetrics().height() + 2,
        )
        details_h = max(
            self.lbl_details.heightForWidth(info_w),
            self.lbl_details.fontMetrics().height() + 2,
        )
        self.lbl_title.setMinimumHeight(title_h)
        self.lbl_details.setMinimumHeight(details_h)

        fb_h = 0
        if not self.lbl_test_feedback.isHidden():
            self.lbl_test_feedback.ensurePolished()
            fb_w = max(160, w - 24 - 6)
            fb_h = max(
                self.lbl_test_feedback.heightForWidth(fb_w),
                self.lbl_test_feedback.fontMetrics().height() + 2,
            )
            self.lbl_test_feedback.setMinimumHeight(fb_h)

        top_h = max(32, title_h + 3 + details_h)
        bottom_h = max(
            self.lbl_status.sizeHint().height(),
            self.btn_test.sizeHint().height(),
            26,
        )
        return 20 + top_h + 8 + bottom_h + (8 + fb_h if fb_h else 0) + 6

    def update_favicon(self, img: QtGui.QImage) -> None:
        if self._closing or img.isNull():
            return
        try:
            self.lbl_favicon.setPixmap(QtGui.QPixmap.fromImage(img))
        except RuntimeError:
            pass

    def run_connection_test(self) -> None:
        self.btn_test.setEnabled(False)
        self.btn_test.setText(tr("Testando..."))
        self.lbl_test_feedback.setVisible(True)
        _set_status_label(self.lbl_test_feedback, "statusInfo", "Verificando sessão com o servidor...")
        self.layout_height_changed.emit()

        worker = _SessionTestWorker(self.site_info)
        worker.signals.finished.connect(self._on_test_finished)
        self._test_worker = worker
        QtCore.QThreadPool.globalInstance().start(worker)

    def _on_test_finished(self, ok: bool, message: str) -> None:
        if self._closing:
            return
        try:
            self.btn_test.setEnabled(True)
            self.btn_test.setText(tr("Testar Sessão"))
            self.lbl_test_feedback.setVisible(True)
            if ok:
                _set_status_label(self.lbl_test_feedback, "statusSuccess", message)
            else:
                _set_status_label(self.lbl_test_feedback, "statusError", message)
            self.layout_height_changed.emit()
        except RuntimeError:
            pass

    def mark_closing(self) -> None:
        self._closing = True


class OAuthProviderCard(QtWidgets.QFrame):
    """Reusable OAuth/API credential card with 0600 save/clear and live validation."""

    credentials_changed = QtCore.Signal()

    def __init__(self, spec: dict, config: AppConfig, parent=None):
        super().__init__(parent)
        self.spec = spec
        self.provider_id = str(spec["id"])
        self.config = config
        self.field_inputs: dict[str, QtWidgets.QLineEdit] = {}
        self._workers: list[_OAuthTestWorker] = []
        self._closing = False

        self.setObjectName("cardFrame")
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        hdr = QtWidgets.QHBoxLayout()
        hdr.setSpacing(10)

        icon_img = get_or_create_site_favicon(
            spec["domain"], spec["name"], self.config.favicons_dir, fetch_remote=False
        )
        self.lbl_favicon = QtWidgets.QLabel(self)
        self.lbl_favicon.setFixedSize(28, 28)
        self.lbl_favicon.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        if not icon_img.isNull():
            self.lbl_favicon.setPixmap(
                QtGui.QPixmap.fromImage(icon_img).scaled(
                    24,
                    24,
                    QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                    QtCore.Qt.TransformationMode.SmoothTransformation,
                )
            )
        hdr.addWidget(self.lbl_favicon)

        title_lbl = QtWidgets.QLabel(f"{spec['name']}  ({spec['domain']})", self)
        title_lbl.setObjectName("cardTitle")
        title_lbl.setWordWrap(True)
        hdr.addWidget(title_lbl, stretch=1)

        kind_lbl = QtWidgets.QLabel(spec["auth_kind"], self)
        kind_lbl.setObjectName("badgeNoLogin")
        hdr.addWidget(kind_lbl)

        self.lbl_status = QtWidgets.QLabel(tr("Não configurado"), self)
        self.lbl_status.setObjectName("badge")
        hdr.addWidget(self.lbl_status)
        root.addLayout(hdr)

        desc_lbl = QtWidgets.QLabel(tr(spec["description"]), self)
        desc_lbl.setObjectName("subMutedLabel")
        desc_lbl.setWordWrap(True)
        root.addWidget(desc_lbl)

        for f in spec["fields"]:
            row = QtWidgets.QHBoxLayout()
            row.setSpacing(8)
            lbl = QtWidgets.QLabel(tr(f["label"]), self)
            lbl.setObjectName("mutedLabel")
            lbl.setMinimumWidth(145)
            row.addWidget(lbl)

            edit = QtWidgets.QLineEdit(self)
            edit.setMinimumHeight(30)
            edit.setPlaceholderText(tr(f["placeholder"]))
            if f.get("secret"):
                edit.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
            row.addWidget(edit, stretch=1)
            self.field_inputs[f["key"]] = edit
            root.addLayout(row)

        self.lbl_feedback = QtWidgets.QLabel("", self)
        self.lbl_feedback.setWordWrap(True)
        self.lbl_feedback.setVisible(False)
        root.addWidget(self.lbl_feedback)

        btn_row = QtWidgets.QHBoxLayout()
        btn_row.setSpacing(8)

        self.btn_save = QtWidgets.QPushButton(tr("Salvar"), self)
        self.btn_save.setObjectName("primaryButton")
        self.btn_save.setIcon(get_icon("key", color="#FFFFFF"))
        self.btn_save.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_save.clicked.connect(self.save_credentials)
        btn_row.addWidget(self.btn_save)

        self.btn_validate = QtWidgets.QPushButton(tr("Validar"), self)
        self.btn_validate.setIcon(get_icon("check_circle"))
        self.btn_validate.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_validate.clicked.connect(self.validate_now)
        btn_row.addWidget(self.btn_validate)

        self.btn_clear = QtWidgets.QPushButton(tr("Limpar"), self)
        self.btn_clear.setIcon(get_icon("trash"))
        self.btn_clear.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_clear.clicked.connect(self.clear_credentials)
        btn_row.addWidget(self.btn_clear)

        btn_row.addStretch()
        root.addLayout(btn_row)

        self.sync_from_config()

    def _collect_credentials(self) -> dict[str, str]:
        return {k: inp.text().strip() for k, inp in self.field_inputs.items() if inp.text().strip()}

    def has_credentials(self) -> bool:
        return bool(self._collect_credentials() or self.config.get_oauth_credentials(self.provider_id))

    def _set_status_badge(self, text: str, obj_name: str) -> None:
        self.lbl_status.setText(tr(text))
        self.lbl_status.setObjectName(obj_name)
        style = self.lbl_status.style()
        if style:
            style.unpolish(self.lbl_status)
            style.polish(self.lbl_status)

    def sync_from_config(self) -> None:
        creds = self.config.get_oauth_credentials(self.provider_id)
        for key, edit in self.field_inputs.items():
            edit.setText(creds.get(key, ""))
        has_creds = bool(creds)
        self.btn_clear.setEnabled(has_creds)
        self._set_status_badge(
            "Configurado" if has_creds else "Não configurado",
            "badgeValid" if has_creds else "badge",
        )

    def save_credentials(self) -> None:
        creds = self._collect_credentials()
        self.config.set_oauth_credentials(self.provider_id, creds or None)
        self.sync_from_config()
        self.lbl_feedback.setVisible(True)
        if creds:
            _set_status_label(
                self.lbl_feedback,
                "statusSuccess",
                "Credenciais salvas com segurança (0600).",
            )
        else:
            _set_status_label(
                self.lbl_feedback,
                "mutedLabel",
                "Credenciais removidas.",
            )
        self.credentials_changed.emit()

    def clear_credentials(self) -> None:
        self.config.set_oauth_credentials(self.provider_id, None)
        for edit in self.field_inputs.values():
            edit.clear()
        self.sync_from_config()
        self.lbl_feedback.setVisible(False)
        self.credentials_changed.emit()

    def validate_now(self) -> None:
        creds = self._collect_credentials() or self.config.get_oauth_credentials(self.provider_id)
        self.btn_validate.setEnabled(False)
        self.btn_validate.setText(tr("Validando..."))
        self.lbl_feedback.setVisible(True)
        _set_status_label(self.lbl_feedback, "statusInfo", "Validando credenciais no servidor...")

        worker = _OAuthTestWorker(self.provider_id, creds)
        worker.signals.finished.connect(self._on_validation_finished)
        self._workers.append(worker)
        QtCore.QThreadPool.globalInstance().start(worker)

    def _on_validation_finished(self, ok: bool, message: str) -> None:
        if self._closing:
            return
        try:
            self.btn_validate.setEnabled(True)
            self.btn_validate.setText(tr("Validar"))
            self.lbl_feedback.setVisible(True)
            if ok:
                self._set_status_badge("Ativo", "badgeValid")
                _set_status_label(self.lbl_feedback, "statusSuccess", message)
            else:
                has_saved = bool(self.config.get_oauth_credentials(self.provider_id))
                self._set_status_badge("Inválido" if has_saved else "Não configurado", "badgeExpired" if has_saved else "badge")
                _set_status_label(self.lbl_feedback, "statusError", message)
        except RuntimeError:
            pass

    def refresh_theme(self) -> None:
        self.btn_save.setIcon(get_icon("key", color="#FFFFFF"))
        self.btn_validate.setIcon(get_icon("check_circle"))
        self.btn_clear.setIcon(get_icon("trash"))

    def mark_closing(self) -> None:
        self._closing = True


class SettingsDialog(QtWidgets.QDialog):
    """
    Application Settings & Authentication Hub Dialog.
    """
    cookies_updated = QtCore.Signal()
    theme_changed = QtCore.Signal(str)
    language_changed = QtCore.Signal(str)

    def __init__(self, config: AppConfig, parent=None, initial_tab: int = 0, folders: list | None = None):
        super().__init__(parent)
        self.config = config
        self._folders: list = list(folders) if folders is not None else []
        self.setWindowTitle("Configurações e Autenticação — GalleryGrabber")
        screen = QtGui.QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            w = max(760, min(1120, int(avail.width() * 0.88), 1080))
            h = max(560, min(780, int(avail.height() * 0.88), 740))
        else:
            w, h = 1080, 740
        self.resize(w, h)
        self.setMinimumSize(680, 500)

        self.detected_browsers: list[dict] = []
        self.site_rows: list[SiteAuthRowWidget] = []
        self.oauth_cards: dict[str, OAuthProviderCard] = {}
        self._favicon_workers: list[_FaviconFetchWorker] = []
        self._pixiv_workers: list[_PixivExchangeWorker] = []
        self._oauth_workers: list[_OAuthTestWorker] = []
        self._browser_detect_gen: int = 0
        self._auth_tab_loaded: bool = False
        self._update_check_worker: UpdateCheckWorker | None = None
        self._update_apply_worker: UpdateInstallWorker | UpdateApplyWorker | None = None
        self._last_update_info = None
        self._pixiv_code_verifier: str = ""
        self._closing = False

        self.selected_default_folder: Path | None = self.config.default_folder
        self.default_folder_changed: bool = False
        self.available_drives = []

        self.setup_ui()
        if initial_tab == 1:
            self._ensure_auth_tab_loaded(async_browsers=False)
        if 0 <= initial_tab < self.tabs.count():
            self.tabs.blockSignals(True)
            self.tabs.setCurrentIndex(initial_tab)
            self.tabs.blockSignals(False)
            if initial_tab == 1:
                QtCore.QTimer.singleShot(0, self._sync_site_row_heights)

        self._sync_pixiv_token_ui()

    def setup_ui(self) -> None:
        self.dialog_header, surface_layout = setup_frameless_dialog_surface(
            self, "Configurações", show_maximize=True
        )

        content_widget = QtWidgets.QWidget(self)
        root_layout = QtWidgets.QVBoxLayout(content_widget)
        root_layout.setContentsMargins(18, 14, 18, 8)
        root_layout.setSpacing(12)

        self.tabs = QtWidgets.QTabWidget(self)
        self.tabs.setObjectName("settingsTabs")
        self.tabs.currentChanged.connect(self._on_settings_tab_changed)

        # --- Tab 1: Geral ---
        self.general_tab = QtWidgets.QWidget(self)
        self._build_general_tab()
        self.tabs.addTab(self.general_tab, get_icon("settings"), "Geral")

        # --- Tab 2: Autenticação ---
        self.auth_tab = QtWidgets.QWidget(self)
        self._build_auth_tab()
        self.tabs.addTab(self.auth_tab, get_icon("key"), "Autenticação")

        # --- Tab 3: OAuth & API ---
        self.oauth_tab = QtWidgets.QWidget(self)
        self._build_oauth_tab()
        self.tabs.addTab(self.oauth_tab, get_icon("globe"), "OAuth & API")

        root_layout.addWidget(self.tabs, stretch=1)

        # Retained hidden bottom button for API compatibility (header X and outside click close modal)
        self.btn_close = QtWidgets.QPushButton("Fechar", self)
        self.btn_close.setObjectName("primaryButton")
        self.btn_close.setVisible(False)
        self.btn_close.clicked.connect(self._on_close_clicked)

        surface_layout.addWidget(content_widget, stretch=1)

        grip_row = QtWidgets.QHBoxLayout()
        grip_row.setContentsMargins(0, 0, 4, 2)
        grip_row.addStretch()
        self._size_grip = QtWidgets.QSizeGrip(self)
        self._size_grip.setFixedSize(14, 14)
        self._size_grip.setStyleSheet("background: transparent;")
        grip_row.addWidget(self._size_grip)
        surface_layout.addLayout(grip_row)

        self._update_responsive_layout()

    def _build_auth_tab(self) -> None:
        layout = QtWidgets.QVBoxLayout(self.auth_tab)
        layout.setSpacing(10)

        header = QtWidgets.QLabel("Central de Autenticação Simplificada", self.auth_tab)
        header.setObjectName("titleLabel")
        layout.addWidget(header)

        desc = QtWidgets.QLabel(
            "Configure seus cookies para baixar galerias privadas, +18 ou protegidas por login. "
            "Os cookies são salvos localmente com proteção restrita e injetados automaticamente.",
            self.auth_tab,
        )
        desc.setObjectName("subtitleLabel")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        # Responsive main content: Import cards in left scroll area, tall sites strip on right
        self._auth_columns = QtWidgets.QBoxLayout(QtWidgets.QBoxLayout.Direction.LeftToRight)
        self._auth_columns.setSpacing(14)

        self._auth_left_scroll = QtWidgets.QScrollArea(self.auth_tab)
        self._auth_left_scroll.setWidgetResizable(True)
        self._auth_left_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self._auth_left_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._auth_left_scroll.viewport().setAutoFillBackground(False)
        self._auth_left_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        left_container = QtWidgets.QWidget(self._auth_left_scroll)
        left_container.setStyleSheet("background: transparent;")
        left_col = QtWidgets.QVBoxLayout(left_container)
        left_col.setContentsMargins(0, 0, 6, 0)
        left_col.setSpacing(12)

        # Option 1: 1-Click Browser Import
        card1 = QtWidgets.QFrame(left_container)
        card1.setObjectName("cardFrame")
        c1_layout = QtWidgets.QVBoxLayout(card1)
        c1_layout.setContentsMargins(14, 12, 14, 12)
        c1_layout.setSpacing(8)

        c1_title = QtWidgets.QLabel("Opção 1 — 1-Click dos Navegadores", card1)
        c1_title.setObjectName("cardTitle")
        c1_layout.addWidget(c1_title)

        c1_desc = QtWidgets.QLabel("Detecta navegadores instalados e importa cookies ativos em 1 clique.", card1)
        c1_desc.setWordWrap(True)
        c1_desc.setObjectName("subMutedLabel")
        c1_layout.addWidget(c1_desc)

        browser_row = QtWidgets.QHBoxLayout()
        self.browser_combo = QtWidgets.QComboBox(card1)
        self.browser_combo.setMinimumHeight(32)
        self.browser_combo.currentIndexChanged.connect(self._on_browser_combo_changed)
        browser_row.addWidget(self.browser_combo, stretch=1)

        self.btn_refresh_browsers = QtWidgets.QPushButton(card1)
        self.btn_refresh_browsers.setIcon(get_icon("refresh"))
        self.btn_refresh_browsers.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_refresh_browsers.setToolTip("Atualizar navegadores detectados")
        self.btn_refresh_browsers.setFixedWidth(36)
        self.btn_refresh_browsers.clicked.connect(self.refresh_browsers)
        browser_row.addWidget(self.btn_refresh_browsers)
        c1_layout.addLayout(browser_row)

        self.profile_row_widget = QtWidgets.QWidget(card1)
        profile_row = QtWidgets.QHBoxLayout(self.profile_row_widget)
        profile_row.setContentsMargins(0, 0, 0, 0)
        profile_row.setSpacing(8)
        lbl_profile = QtWidgets.QLabel("Perfil:", self.profile_row_widget)
        lbl_profile.setObjectName("mutedLabel")
        profile_row.addWidget(lbl_profile)
        self.profile_combo = QtWidgets.QComboBox(self.profile_row_widget)
        self.profile_combo.setMinimumHeight(28)
        profile_row.addWidget(self.profile_combo, stretch=1)
        self.profile_row_widget.setVisible(False)
        c1_layout.addWidget(self.profile_row_widget)

        self.chk_merge_cookies = QtWidgets.QCheckBox(
            "Mesclar com cookies já salvos (manter outros sites)", card1
        )
        self.chk_merge_cookies.setChecked(True)
        self.chk_merge_cookies.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        c1_layout.addWidget(self.chk_merge_cookies)

        self.btn_extract_browser = QtWidgets.QPushButton("Extrair Cookies em 1-Click", card1)
        self.btn_extract_browser.setIcon(get_icon("download", color="#FFFFFF"))
        self.btn_extract_browser.setObjectName("primaryButton")
        self.btn_extract_browser.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_extract_browser.clicked.connect(self.on_extract_browser_clicked)
        c1_layout.addWidget(self.btn_extract_browser)

        left_col.addWidget(card1)

        # Option 2: cookies.txt Netscape Import
        card2 = QtWidgets.QFrame(left_container)
        card2.setObjectName("cardFrame")
        c2_layout = QtWidgets.QVBoxLayout(card2)
        c2_layout.setContentsMargins(14, 12, 14, 12)
        c2_layout.setSpacing(8)

        c2_title = QtWidgets.QLabel("Opção 2 — Importar cookies.txt", card2)
        c2_title.setObjectName("cardTitle")
        c2_layout.addWidget(c2_title)

        c2_desc = QtWidgets.QLabel("Selecione um arquivo Netscape cookies.txt exportado de uma extensão.", card2)
        c2_desc.setWordWrap(True)
        c2_desc.setObjectName("subMutedLabel")
        c2_layout.addWidget(c2_desc)

        self.btn_import_cookies_txt = QtWidgets.QPushButton("Selecionar Arquivo cookies.txt...", card2)
        self.btn_import_cookies_txt.setIcon(get_icon("folder"))
        self.btn_import_cookies_txt.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_import_cookies_txt.clicked.connect(self.on_import_cookies_txt_clicked)
        c2_layout.addWidget(self.btn_import_cookies_txt)

        self.btn_clear_cookies = QtWidgets.QPushButton("Limpar Cookies Salvos", card2)
        self.btn_clear_cookies.setIcon(get_icon("trash"))
        self.btn_clear_cookies.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_clear_cookies.clicked.connect(self.on_clear_cookies_clicked)
        c2_layout.addWidget(self.btn_clear_cookies)

        left_col.addWidget(card2)

        self.lbl_auth_source = QtWidgets.QLabel("Nenhum cookie configurado.", left_container)
        self.lbl_auth_source.setObjectName("mutedLabel")
        self.lbl_auth_source.setWordWrap(True)
        left_col.addWidget(self.lbl_auth_source)
        left_col.addStretch()

        self._auth_left_scroll.setWidget(left_container)
        self._auth_columns.addWidget(self._auth_left_scroll, stretch=5)

        # Right Column: Tall strip of Detected Compatible Sites
        self._auth_right_container = QtWidgets.QWidget(self.auth_tab)
        self._auth_right_container.setStyleSheet("background: transparent;")
        right_col = QtWidgets.QVBoxLayout(self._auth_right_container)
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(6)

        sites_label = QtWidgets.QLabel("Sites Compatíveis Detectados:", self._auth_right_container)
        sites_label.setObjectName("sectionTitle")
        right_col.addWidget(sites_label)

        self.lbl_sites_summary = QtWidgets.QLabel("", self._auth_right_container)
        self.lbl_sites_summary.setObjectName("mutedLabel")
        self.lbl_sites_summary.setWordWrap(True)
        right_col.addWidget(self.lbl_sites_summary)

        self.sites_list = QtWidgets.QListWidget(self._auth_right_container)
        self.sites_list.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.NoSelection)
        self.sites_list.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.sites_list.setUniformItemSizes(False)
        self.sites_list.setResizeMode(QtWidgets.QListView.ResizeMode.Adjust)
        self.sites_list.setStyleSheet("QListWidget::item { padding: 0px; margin: 0px; background: transparent; }")
        self.sites_list.setSpacing(6)
        self.sites_list.viewport().installEventFilter(self)
        right_col.addWidget(self.sites_list, stretch=1)

        self._auth_columns.addWidget(self._auth_right_container, stretch=6)
        layout.addLayout(self._auth_columns, stretch=1)

    def _build_oauth_tab(self) -> None:
        outer = QtWidgets.QVBoxLayout(self.oauth_tab)
        outer.setSpacing(10)

        hdr_row = QtWidgets.QHBoxLayout()
        hdr_row.setSpacing(10)

        hdr_text = QtWidgets.QVBoxLayout()
        hdr_text.setSpacing(2)
        header = QtWidgets.QLabel("Credenciais OAuth & API", self.oauth_tab)
        header.setObjectName("titleLabel")
        hdr_text.addWidget(header)

        desc = QtWidgets.QLabel(
            "Configure credenciais OAuth, API Keys ou tokens para sites que não usam apenas cookies do navegador. "
            "Todos os segredos são salvos localmente com permissão 0600.",
            self.oauth_tab,
        )
        desc.setObjectName("subtitleLabel")
        desc.setWordWrap(True)
        hdr_text.addWidget(desc)
        hdr_row.addLayout(hdr_text, stretch=1)

        self.btn_validate_all_oauth = QtWidgets.QPushButton("Validar Todos", self.oauth_tab)
        self.btn_validate_all_oauth.setIcon(get_icon("check_circle"))
        self.btn_validate_all_oauth.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_validate_all_oauth.clicked.connect(self._on_validate_all_oauth_clicked)
        hdr_row.addWidget(self.btn_validate_all_oauth)
        outer.addLayout(hdr_row)

        oauth_scroll = QtWidgets.QScrollArea(self.oauth_tab)
        oauth_scroll.setWidgetResizable(True)
        oauth_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        oauth_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        oauth_scroll.viewport().setAutoFillBackground(False)
        oauth_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        container = QtWidgets.QWidget(oauth_scroll)
        container.setStyleSheet("background: transparent;")
        cards_layout = QtWidgets.QVBoxLayout(container)
        cards_layout.setContentsMargins(0, 0, 6, 8)
        cards_layout.setSpacing(12)

        # Card 1: Pixiv OAuth2 PKCE + manual refresh-token fallback + Live Validator
        card3 = QtWidgets.QFrame(container)
        card3.setObjectName("cardFrame")
        c3_layout = QtWidgets.QVBoxLayout(card3)
        c3_layout.setContentsMargins(14, 14, 14, 14)
        c3_layout.setSpacing(10)

        c3_hdr = QtWidgets.QHBoxLayout()
        c3_hdr.setSpacing(10)
        pixiv_img = get_or_create_site_favicon("pixiv.net", "Pixiv", self.config.favicons_dir, fetch_remote=False)
        pixiv_icon_lbl = QtWidgets.QLabel(card3)
        pixiv_icon_lbl.setFixedSize(28, 28)
        pixiv_icon_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        if not pixiv_img.isNull():
            pixiv_icon_lbl.setPixmap(
                QtGui.QPixmap.fromImage(pixiv_img).scaled(
                    24,
                    24,
                    QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                    QtCore.Qt.TransformationMode.SmoothTransformation,
                )
            )
        c3_hdr.addWidget(pixiv_icon_lbl)

        c3_title = QtWidgets.QLabel("Pixiv — Refresh Token (OAuth)", card3)
        c3_title.setObjectName("cardTitle")
        c3_hdr.addWidget(c3_title, stretch=1)

        pixiv_kind = QtWidgets.QLabel("OAuth2 PKCE", card3)
        pixiv_kind.setObjectName("badgeNoLogin")
        c3_hdr.addWidget(pixiv_kind)

        self.lbl_pixiv_status = QtWidgets.QLabel("Não configurado", card3)
        self.lbl_pixiv_status.setObjectName("badge")
        c3_hdr.addWidget(self.lbl_pixiv_status)
        c3_layout.addLayout(c3_hdr)

        c3_desc = QtWidgets.QLabel(
            "O Pixiv exige refresh-token OAuth no gallery-dl (cookies do navegador não bastam).",
            card3,
        )
        c3_desc.setWordWrap(True)
        c3_desc.setObjectName("subMutedLabel")
        c3_layout.addWidget(c3_desc)

        self.pixiv_instructions_box = QtWidgets.QFrame(card3)
        self.pixiv_instructions_box.setStyleSheet(
            "QFrame { background-color: rgba(128, 128, 128, 0.08); "
            "border: 1px solid rgba(128, 128, 128, 0.22); border-radius: 8px; }"
        )
        inst_layout = QtWidgets.QVBoxLayout(self.pixiv_instructions_box)
        inst_layout.setContentsMargins(10, 8, 10, 8)
        inst_layout.setSpacing(4)

        self.lbl_pixiv_instructions = QtWidgets.QLabel(
            "<b>Como conectar pelo seu navegador logado:</b><br>"
            "1. Clique em <b>1. Gerar e Copiar Link de Login</b> (o app não abre o navegador padrão).<br>"
            "2. No seu navegador já logado, aperte <b>F12</b> → aba <b>Rede / Network</b> e cole o link na barra.<br>"
            "3. Conclua o login, procure na aba Network a requisição <code>callback?state=...&amp;code=...</code>, "
            "copie a URL (ou só o <code>code</code>) e cole abaixo em até <b>30s</b>.<br>"
            "4. Clique em <b>Conectar</b> para salvar o <code>refresh-token</code> com segurança (0600).",
            self.pixiv_instructions_box,
        )
        self.lbl_pixiv_instructions.setTextFormat(QtCore.Qt.TextFormat.RichText)
        self.lbl_pixiv_instructions.setWordWrap(True)
        self.lbl_pixiv_instructions.setObjectName("subMutedLabel")
        self.lbl_pixiv_instructions.setStyleSheet("border: none; background: transparent;")
        inst_layout.addWidget(self.lbl_pixiv_instructions)
        c3_layout.addWidget(self.pixiv_instructions_box)

        self.btn_gen_pixiv_link = QtWidgets.QPushButton("1. Gerar e Copiar Link de Login", card3)
        self.btn_gen_pixiv_link.setObjectName("primaryButton")
        self.btn_gen_pixiv_link.setIcon(get_icon("copy", color="#FFFFFF"))
        self.btn_gen_pixiv_link.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_gen_pixiv_link.clicked.connect(self.generate_pixiv_login_link)
        c3_layout.addWidget(self.btn_gen_pixiv_link)

        self.pixiv_link_output = QtWidgets.QLineEdit(card3)
        self.pixiv_link_output.setReadOnly(True)
        self.pixiv_link_output.setMinimumHeight(30)
        self.pixiv_link_output.setPlaceholderText("Link de login Pixiv aparecerá aqui (cole no seu navegador)...")
        c3_layout.addWidget(self.pixiv_link_output)

        c3_code_row = QtWidgets.QHBoxLayout()
        c3_code_row.setSpacing(6)
        self.pixiv_code_input = QtWidgets.QLineEdit(card3)
        self.pixiv_code_input.setMinimumHeight(30)
        self.pixiv_code_input.setPlaceholderText("2. Cole o código ou URL callback?state=...&code=...")
        self.pixiv_code_input.returnPressed.connect(self.exchange_pixiv_code)
        c3_code_row.addWidget(self.pixiv_code_input, stretch=1)

        self.btn_exchange_pixiv_code = QtWidgets.QPushButton("Conectar", card3)
        self.btn_exchange_pixiv_code.setObjectName("primaryButton")
        self.btn_exchange_pixiv_code.setIcon(get_icon("check_circle", color="#FFFFFF"))
        self.btn_exchange_pixiv_code.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_exchange_pixiv_code.clicked.connect(self.exchange_pixiv_code)
        c3_code_row.addWidget(self.btn_exchange_pixiv_code)
        c3_layout.addLayout(c3_code_row)

        self.lbl_pixiv_feedback = QtWidgets.QLabel("", card3)
        self.lbl_pixiv_feedback.setWordWrap(True)
        self.lbl_pixiv_feedback.setVisible(False)
        c3_layout.addWidget(self.lbl_pixiv_feedback)

        self.pixiv_token_input = QtWidgets.QLineEdit(card3)
        self.pixiv_token_input.setMinimumHeight(30)
        self.pixiv_token_input.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
        self.pixiv_token_input.setPlaceholderText("Ou cole o refresh-token manualmente...")
        c3_layout.addWidget(self.pixiv_token_input)

        c3_btns = QtWidgets.QHBoxLayout()
        c3_btns.setSpacing(8)
        self.btn_save_pixiv_token = QtWidgets.QPushButton("Salvar", card3)
        self.btn_save_pixiv_token.setIcon(get_icon("key"))
        self.btn_save_pixiv_token.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_save_pixiv_token.clicked.connect(self.save_pixiv_token)
        c3_btns.addWidget(self.btn_save_pixiv_token)

        self.btn_validate_pixiv = QtWidgets.QPushButton("Validar", card3)
        self.btn_validate_pixiv.setIcon(get_icon("check_circle"))
        self.btn_validate_pixiv.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_validate_pixiv.clicked.connect(self.validate_pixiv_token)
        c3_btns.addWidget(self.btn_validate_pixiv)

        self.btn_clear_pixiv_token = QtWidgets.QPushButton("Limpar", card3)
        self.btn_clear_pixiv_token.setIcon(get_icon("trash"))
        self.btn_clear_pixiv_token.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_clear_pixiv_token.clicked.connect(self.clear_pixiv_token)
        c3_btns.addWidget(self.btn_clear_pixiv_token)
        c3_btns.addStretch()
        c3_layout.addLayout(c3_btns)

        cards_layout.addWidget(card3)

        # Remaining OAuth / API Providers (Sankaku, DeviantArt, Reddit, Tumblr, Bluesky, Danbooru, Gelbooru, Wallhaven)
        for spec in OAUTH_API_PROVIDERS:
            if spec["id"] == "pixiv":
                continue
            card = OAuthProviderCard(spec, self.config, parent=container)
            card.credentials_changed.connect(self.cookies_updated.emit)
            self.oauth_cards[spec["id"]] = card
            cards_layout.addWidget(card)

        cards_layout.addStretch()
        oauth_scroll.setWidget(container)
        outer.addWidget(oauth_scroll, stretch=1)

    def _build_general_tab(self) -> None:
        outer = QtWidgets.QVBoxLayout(self.general_tab)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        gen_scroll = QtWidgets.QScrollArea(self.general_tab)
        gen_scroll.setWidgetResizable(True)
        gen_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        gen_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        gen_scroll.viewport().setAutoFillBackground(False)
        gen_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        gen_container = QtWidgets.QWidget(gen_scroll)
        gen_container.setStyleSheet("background: transparent;")
        layout = QtWidgets.QVBoxLayout(gen_container)
        layout.setContentsMargins(2, 4, 6, 4)
        layout.setSpacing(14)

        header = QtWidgets.QLabel("Configurações Gerais", gen_container)
        header.setObjectName("titleLabel")
        layout.addWidget(header)

        desc = QtWidgets.QLabel(
            "Gerencie a pasta onde as galerias são armazenadas, aparência e comportamento em segundo plano.",
            gen_container,
        )
        desc.setObjectName("subtitleLabel")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        # Card: Local das Galerias
        folder_card = QtWidgets.QFrame(gen_container)
        folder_card.setObjectName("cardFrame")
        fc_layout = QtWidgets.QVBoxLayout(folder_card)
        fc_layout.setContentsMargins(14, 14, 14, 14)
        fc_layout.setSpacing(10)

        folder_title = QtWidgets.QLabel("Local das Galerias", folder_card)
        folder_title.setObjectName("cardTitle")
        fc_layout.addWidget(folder_title)

        folder_desc = QtWidgets.QLabel(
            "Pasta onde suas galerias e conteúdos baixados ficam armazenados (.gallery/):",
            folder_card,
        )
        folder_desc.setObjectName("subMutedLabel")
        folder_desc.setWordWrap(True)
        fc_layout.addWidget(folder_desc)

        picker_row = QtWidgets.QHBoxLayout()
        picker_row.setSpacing(8)

        self.path_input = QtWidgets.QLineEdit(folder_card)
        self.path_input.setPlaceholderText("Selecione ou digite o caminho da pasta...")
        if self.selected_default_folder:
            self.path_input.setText(str(self.selected_default_folder))
        self.path_input.textChanged.connect(self._on_default_path_changed)
        picker_row.addWidget(self.path_input, stretch=1)

        self.btn_browse = QtWidgets.QPushButton("Procurar...", folder_card)
        self.btn_browse.setIcon(get_icon("folder"))
        self.btn_browse.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_browse.clicked.connect(self._browse_default_folder)
        picker_row.addWidget(self.btn_browse)
        fc_layout.addLayout(picker_row)

        self.lbl_folder_feedback = QtWidgets.QLabel("", folder_card)
        self.lbl_folder_feedback.setWordWrap(True)
        fc_layout.addWidget(self.lbl_folder_feedback)

        apply_row = QtWidgets.QHBoxLayout()
        self.btn_apply_folder = QtWidgets.QPushButton("Salvar e Aplicar Pasta", folder_card)
        self.btn_apply_folder.setIcon(get_icon("check_circle", color="#FFFFFF"))
        self.btn_apply_folder.setObjectName("primaryButton")
        self.btn_apply_folder.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_apply_folder.clicked.connect(self._apply_default_folder)
        apply_row.addWidget(self.btn_apply_folder)
        apply_row.addStretch()
        fc_layout.addLayout(apply_row)

        layout.addWidget(folder_card)

        # Card: Aparência e Idioma
        theme_box = QtWidgets.QFrame(gen_container)
        theme_box.setObjectName("cardFrame")
        tl = QtWidgets.QVBoxLayout(theme_box)
        tl.setContentsMargins(14, 14, 14, 14)
        tl.setSpacing(10)

        t_title = QtWidgets.QLabel("Aparência e Idioma", theme_box)
        t_title.setObjectName("cardTitle")
        tl.addWidget(t_title)

        t_desc = QtWidgets.QLabel("Selecione o esquema de cores para a interface:", theme_box)
        t_desc.setObjectName("subMutedLabel")
        tl.addWidget(t_desc)

        theme_row = QtWidgets.QHBoxLayout()
        lbl_theme = QtWidgets.QLabel("Tema:", theme_box)
        lbl_theme.setObjectName("mutedLabel")
        theme_row.addWidget(lbl_theme)

        self.theme_combo = QtWidgets.QComboBox(theme_box)
        self.theme_combo.addItem(get_icon("moon"), "Tema Escuro", "dark")
        self.theme_combo.addItem(get_icon("sun"), "Tema Claro", "light")
        self.theme_combo.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        cur_theme = normalize_theme(self.config.get("theme", "dark"))
        idx = self.theme_combo.findData(cur_theme)
        if idx >= 0:
            self.theme_combo.setCurrentIndex(idx)
        self.theme_combo.currentIndexChanged.connect(self._on_theme_combo_changed)
        theme_row.addWidget(self.theme_combo, stretch=1)
        tl.addLayout(theme_row)

        lang_row = QtWidgets.QHBoxLayout()
        lbl_lang = QtWidgets.QLabel("Idioma:", theme_box)
        lbl_lang.setObjectName("mutedLabel")
        lang_row.addWidget(lbl_lang)

        self.language_combo = QtWidgets.QComboBox(theme_box)
        self.language_combo.setProperty("_i18n_skip_items", True)
        self.language_combo.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        for code in SUPPORTED_LANGUAGES:
            self.language_combo.addItem(get_icon("globe"), LANGUAGE_LABELS[code], code)
        lang_idx = self.language_combo.findData(self.config.language)
        if lang_idx >= 0:
            self.language_combo.setCurrentIndex(lang_idx)
        self.language_combo.currentIndexChanged.connect(self._on_language_combo_changed)
        lang_row.addWidget(self.language_combo, stretch=1)
        tl.addLayout(lang_row)

        layout.addWidget(theme_box)

        # Card: Segundo Plano & Sistema (Etapa 6)
        sys_box = QtWidgets.QFrame(gen_container)
        sys_box.setObjectName("cardFrame")
        sl = QtWidgets.QVBoxLayout(sys_box)
        sl.setContentsMargins(14, 14, 14, 14)
        sl.setSpacing(10)

        s_title = QtWidgets.QLabel("Segundo Plano & Sistema", sys_box)
        s_title.setObjectName("cardTitle")
        sl.addWidget(s_title)

        self.chk_minimize_to_tray = QtWidgets.QCheckBox(
            "Minimizar para a bandeja do sistema ao fechar", sys_box
        )
        self.chk_minimize_to_tray.setChecked(self.config.minimize_to_tray)
        self.chk_minimize_to_tray.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.chk_minimize_to_tray.toggled.connect(
            lambda checked: setattr(self.config, "minimize_to_tray", bool(checked))
        )
        sl.addWidget(self.chk_minimize_to_tray)

        self.chk_notifications = QtWidgets.QCheckBox(
            "Ativar notificações desktop", sys_box
        )
        self.chk_notifications.setToolTip(
            "Controla todas as notificações desktop do aplicativo "
            "(downloads concluídos e avisos em segundo plano)."
        )
        self.chk_notifications.setChecked(self.config.notifications_enabled)
        self.chk_notifications.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.chk_notifications.toggled.connect(
            lambda checked: setattr(self.config, "notifications_enabled", bool(checked))
        )
        sl.addWidget(self.chk_notifications)

        self.chk_autostart = QtWidgets.QCheckBox(
            "Iniciar automaticamente com o sistema", sys_box
        )
        self.chk_autostart.setChecked(is_autostart_enabled())
        self.chk_autostart.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.chk_autostart.toggled.connect(self._on_autostart_toggled)
        sl.addWidget(self.chk_autostart)

        self.lbl_system_feedback = QtWidgets.QLabel("", sys_box)
        self.lbl_system_feedback.setWordWrap(True)
        self.lbl_system_feedback.setVisible(False)
        sl.addWidget(self.lbl_system_feedback)

        layout.addWidget(sys_box)

        # Card: Lixeira & Cache de Thumbnails
        trash_box = QtWidgets.QFrame(gen_container)
        trash_box.setObjectName("cardFrame")
        trl = QtWidgets.QVBoxLayout(trash_box)
        trl.setContentsMargins(14, 14, 14, 14)
        trl.setSpacing(10)

        tr_title = QtWidgets.QLabel("Lixeira & Cache", trash_box)
        tr_title.setObjectName("cardTitle")
        trl.addWidget(tr_title)

        self.chk_use_trash = QtWidgets.QCheckBox(
            "Enviar arquivos e subpastas excluídos para a Lixeira do sistema",
            trash_box,
        )
        self.chk_use_trash.setChecked(self.config.use_trash)
        self.chk_use_trash.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.chk_use_trash.toggled.connect(
            lambda checked: setattr(self.config, "use_trash", bool(checked))
        )
        trl.addWidget(self.chk_use_trash)

        cache_row = QtWidgets.QHBoxLayout()
        self.btn_clean_thumbs = QtWidgets.QPushButton("Limpar thumbnails órfãs", trash_box)
        self.btn_clean_thumbs.setIcon(get_icon("trash"))
        self.btn_clean_thumbs.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_clean_thumbs.clicked.connect(self._on_clean_orphan_thumbs)
        cache_row.addWidget(self.btn_clean_thumbs)
        cache_row.addStretch()
        trl.addLayout(cache_row)

        self.lbl_cache_feedback = QtWidgets.QLabel("", trash_box)
        self.lbl_cache_feedback.setWordWrap(True)
        self.lbl_cache_feedback.setVisible(False)
        trl.addWidget(self.lbl_cache_feedback)
        layout.addWidget(trash_box)

        # Card: Filtro Global de Tags (Blacklist)
        global_tags_box = QtWidgets.QFrame(gen_container)
        global_tags_box.setObjectName("cardFrame")
        gtl = QtWidgets.QVBoxLayout(global_tags_box)
        gtl.setContentsMargins(14, 14, 14, 14)
        gtl.setSpacing(8)

        gt_title = QtWidgets.QLabel("Filtro Global de Tags (Blacklist)", global_tags_box)
        gt_title.setObjectName("cardTitle")
        gtl.addWidget(gt_title)

        gt_desc = QtWidgets.QLabel(
            "Tags bloqueadas em todas as pastas que herdam a blacklist global. "
            "Suporta wildcards (*) e combinações (tag1 + tag2):",
            global_tags_box,
        )
        gt_desc.setObjectName("mutedLabel")
        gt_desc.setWordWrap(True)
        gtl.addWidget(gt_desc)

        self.global_excluded_tags_editor = TagChipEditor(
            variant="blacklist",
            placeholder="Ex: ai generated, censored, comic + monochrome",
            presets=COMMON_TAG_FILTER_PRESETS,
            parent=global_tags_box,
        )
        self.global_excluded_tags_editor.set_tags(self.config.global_excluded_tags)
        self.global_excluded_tags_editor.tags_changed.connect(
            lambda tags: setattr(self.config, "global_excluded_tags", list(tags))
        )
        gtl.addWidget(self.global_excluded_tags_editor)
        layout.addWidget(global_tags_box)

        # Card: Atualizações Automáticas (GitHub)
        upd_box = QtWidgets.QFrame(gen_container)
        upd_box.setObjectName("cardFrame")
        ul = QtWidgets.QVBoxLayout(upd_box)
        ul.setContentsMargins(14, 14, 14, 14)
        ul.setSpacing(10)

        u_title = QtWidgets.QLabel(f"Atualizações (GitHub · v{__version__})", upd_box)
        u_title.setObjectName("cardTitle")
        ul.addWidget(u_title)

        repo_str = self.config.update_repo
        self.lbl_update_repo_info = QtWidgets.QLabel(
            f"Repositório: {repo_str}"
            if repo_str
            else "Repositório não detectado (defina GALLERYGRABBER_UPDATE_REPO no .env).",
            upd_box,
        )
        self.lbl_update_repo_info.setObjectName("mutedLabel")
        self.lbl_update_repo_info.setWordWrap(True)
        ul.addWidget(self.lbl_update_repo_info)

        self.chk_auto_updates = QtWidgets.QCheckBox(
            "Verificar novas versões automaticamente ao iniciar o aplicativo",
            upd_box,
        )
        self.chk_auto_updates.setChecked(self.config.auto_check_updates)
        self.chk_auto_updates.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.chk_auto_updates.toggled.connect(
            lambda checked: setattr(self.config, "auto_check_updates", bool(checked))
        )
        ul.addWidget(self.chk_auto_updates)

        upd_btn_row = QtWidgets.QHBoxLayout()
        self.btn_check_updates = QtWidgets.QPushButton("Verificar Atualizações", upd_box)
        self.btn_check_updates.setIcon(get_icon("refresh"))
        self.btn_check_updates.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_check_updates.clicked.connect(self._on_check_updates_clicked)
        upd_btn_row.addWidget(self.btn_check_updates)

        self.btn_apply_update = QtWidgets.QPushButton("Atualizar Agora", upd_box)
        self.btn_apply_update.setObjectName("primaryButton")
        self.btn_apply_update.setIcon(get_icon("download", color="#FFFFFF"))
        self.btn_apply_update.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_apply_update.setVisible(False)
        self.btn_apply_update.clicked.connect(self._on_apply_update_clicked)
        upd_btn_row.addWidget(self.btn_apply_update)

        self.btn_cancel_update = QtWidgets.QPushButton("Cancelar", upd_box)
        self.btn_cancel_update.setObjectName("ghostButton")
        self.btn_cancel_update.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_cancel_update.setVisible(False)
        self.btn_cancel_update.clicked.connect(self._on_cancel_update_clicked)
        upd_btn_row.addWidget(self.btn_cancel_update)
        upd_btn_row.addStretch()
        ul.addLayout(upd_btn_row)

        self.update_progress_bar = QtWidgets.QProgressBar(upd_box)
        self.update_progress_bar.setRange(0, 100)
        self.update_progress_bar.setValue(0)
        self.update_progress_bar.setTextVisible(True)
        self.update_progress_bar.setVisible(False)
        ul.addWidget(self.update_progress_bar)

        self.lbl_update_status = QtWidgets.QLabel("", upd_box)
        self.lbl_update_status.setWordWrap(True)
        self.lbl_update_status.setOpenExternalLinks(True)
        self.lbl_update_status.setVisible(False)
        ul.addWidget(self.lbl_update_status)

        layout.addWidget(upd_box)
        layout.addStretch()

        gen_scroll.setWidget(gen_container)
        outer.addWidget(gen_scroll)

        self._on_default_path_changed(self.path_input.text())

    def _on_clean_orphan_thumbs(self) -> None:
        folders = list(self._folders)
        if not folders and self.config.default_folder:
            folders = discover_folders(self.config.default_folder)
        removed, reclaimed = cleanup_orphan_thumbnails(folders)
        self.lbl_cache_feedback.setVisible(True)
        if removed == 0:
            _set_status_label(
                self.lbl_cache_feedback,
                "statusInfo",
                "Nenhuma thumbnail órfã encontrada no cache.",
            )
        else:
            mb = reclaimed / (1024 * 1024)
            _set_status_label(
                self.lbl_cache_feedback,
                "statusSuccess",
                f"{removed} thumbnail(s) órfã(s) removida(s) ({mb:.2f} MB liberados).",
            )

    def _on_check_updates_clicked(self) -> None:
        raw_repo = self.config.update_repo
        try:
            clean_repo = validate_github_repo(raw_repo)
        except ValueError as exc:
            self.lbl_update_status.setVisible(True)
            _set_status_label(self.lbl_update_status, "statusError", str(exc))
            return

        self.btn_check_updates.setEnabled(False)
        self.btn_apply_update.setVisible(False)
        self.lbl_update_status.setVisible(True)
        _set_status_label(self.lbl_update_status, "statusInfo", f"Consultando GitHub ({clean_repo})...")

        worker = UpdateCheckWorker(
            clean_repo,
            current_version=__version__,
            token=self.config.github_token,
            parent=self,
        )
        worker.completed.connect(self._on_update_check_completed)
        self._update_check_worker = worker
        worker.start()

    @QtCore.Slot(object)
    def _on_update_check_completed(self, info) -> None:
        self._update_check_worker = None
        self._last_update_info = info
        if self._closing:
            return
        self.btn_check_updates.setEnabled(True)
        self.lbl_update_status.setVisible(True)
        if info.error:
            _set_status_label(self.lbl_update_status, "statusError", info.error)
            return
        if info.available:
            _set_status_label(
                self.lbl_update_status,
                "statusSuccess",
                f"Nova versão disponível: {info.latest_version} (atual: v{info.current_version}).",
            )
            self.btn_apply_update.setText("Atualizar Agora")
            self.btn_apply_update.setVisible(True)
        else:
            self.btn_apply_update.setVisible(False)
            _set_status_label(
                self.lbl_update_status,
                "statusInfo",
                f"Você já está na versão mais recente (v{info.current_version} / {info.latest_version}).",
            )

    def _on_apply_update_clicked(self) -> None:
        info = self._last_update_info
        if info is None:
            return
        self.btn_apply_update.setEnabled(False)
        self.btn_check_updates.setEnabled(False)
        self.btn_cancel_update.setVisible(not is_git_checkout())
        self.update_progress_bar.setRange(0, 0)
        self.update_progress_bar.setVisible(True)
        self.lbl_update_status.setVisible(True)
        _set_status_label(self.lbl_update_status, "statusInfo", "Iniciando atualização...")

        worker = UpdateInstallWorker(
            info,
            token=self.config.github_token,
            parent=self,
        )
        worker.progress.connect(self._on_update_install_progress)
        worker.completed.connect(self._on_update_install_completed)
        self._update_apply_worker = worker
        worker.start()

    def _on_cancel_update_clicked(self) -> None:
        worker = self._update_apply_worker
        if worker is not None and hasattr(worker, "request_cancel"):
            worker.request_cancel()
            self.btn_cancel_update.setEnabled(False)
            _set_status_label(self.lbl_update_status, "statusInfo", "Cancelando atualização...")

    @QtCore.Slot(int, int, str)
    def _on_update_install_progress(self, done: int, total: int, status_text: str) -> None:
        if self._closing:
            return
        self.lbl_update_status.setVisible(True)
        self.update_progress_bar.setVisible(True)
        if total > 0:
            pct = max(0, min(100, int(done * 100 / total)))
            self.update_progress_bar.setRange(0, 100)
            self.update_progress_bar.setValue(pct)
            done_mb = done / (1024 * 1024)
            total_mb = total / (1024 * 1024)
            _set_status_label(
                self.lbl_update_status,
                "statusInfo",
                f"{status_text} {done_mb:.1f} / {total_mb:.1f} MB ({pct}%)",
            )
        else:
            self.update_progress_bar.setRange(0, 0)
            _set_status_label(self.lbl_update_status, "statusInfo", status_text)

    @QtCore.Slot(bool, str, object)
    def _on_update_install_completed(self, ok: bool, message: str, restart_info) -> None:
        self._update_apply_worker = None
        if self._closing:
            return
        self.btn_cancel_update.setVisible(False)
        self.btn_cancel_update.setEnabled(True)
        self.btn_check_updates.setEnabled(True)
        self.lbl_update_status.setVisible(True)
        if not ok:
            self.update_progress_bar.setVisible(False)
            self.btn_apply_update.setEnabled(True)
            _set_status_label(self.lbl_update_status, "statusError", message)
            return

        self.update_progress_bar.setRange(0, 100)
        self.update_progress_bar.setValue(100)
        _set_status_label(self.lbl_update_status, "statusSuccess", message)

        info = self._last_update_info
        pending_payload = (
            {
                "version": info.latest_version,
                "notes": info.release_notes,
                "release_url": info.release_url,
            }
            if info is not None and info.latest_version
            else None
        )
        is_win_script = isinstance(restart_info, dict) and restart_info.get("kind") == "windows_script"
        if pending_payload and not is_win_script:
            self.config.pending_changelog = pending_payload

        ans = QtWidgets.QMessageBox.question(
            self,
            "Atualização Concluída",
            f"{message}\n\nDeseja reiniciar o GalleryGrabber agora para abrir na nova versão?",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.Yes,
        )
        if ans == QtWidgets.QMessageBox.StandardButton.Yes:
            if trigger_app_restart(restart_info):
                if pending_payload and is_win_script:
                    self.config.pending_changelog = pending_payload
                parent = self.parent()
                self.accept()
                if parent is not None and hasattr(parent, "quit_application"):
                    parent.quit_application()
                else:
                    app = QtWidgets.QApplication.instance()
                    if app is not None:
                        app.quit()
            else:
                _set_status_label(
                    self.lbl_update_status,
                    "statusWarning",
                    "Atualização instalada. Feche e abra o aplicativo manualmente para concluir.",
                )
        elif is_win_script:
            _set_status_label(
                self.lbl_update_status,
                "statusWarning",
                "No Windows, clique em 'Atualizar' novamente e confirme a reinicialização automática para substituir os arquivos.",
            )

    @QtCore.Slot(bool, str)
    def _on_update_apply_completed(self, ok: bool, message: str) -> None:
        self._update_apply_worker = None
        if self._closing:
            return
        self.btn_apply_update.setEnabled(True)
        self.btn_check_updates.setEnabled(True)
        self.lbl_update_status.setVisible(True)
        _set_status_label(self.lbl_update_status, "statusSuccess" if ok else "statusError", message)

    def _on_autostart_toggled(self, checked: bool) -> None:
        try:
            set_autostart_enabled(bool(checked))
            self.lbl_system_feedback.setVisible(True)
            _set_status_label(
                self.lbl_system_feedback,
                "statusSuccess",
                "Inicialização automática ativada." if checked else "Inicialização automática removida.",
            )
        except Exception as e:
            self.chk_autostart.blockSignals(True)
            self.chk_autostart.setChecked(not checked)
            self.chk_autostart.blockSignals(False)
            self.lbl_system_feedback.setVisible(True)
            _set_status_label(
                self.lbl_system_feedback,
                "statusError",
                f"Falha ao configurar inicialização automática: {e}",
            )

    def _on_theme_combo_changed(self) -> None:
        theme_key = normalize_theme(self.theme_combo.currentData())
        self.config.set("theme", theme_key)
        apply_theme(theme_key)
        self.refresh_theme()
        self.theme_changed.emit(theme_key)

    def _on_settings_tab_changed(self, idx: int) -> None:
        if idx == 1:
            self._ensure_auth_tab_loaded(async_browsers=True)
            QtCore.QTimer.singleShot(0, self._sync_site_row_heights)

    def _ensure_auth_tab_loaded(self, async_browsers: bool = True) -> None:
        if self._auth_tab_loaded:
            return
        self._auth_tab_loaded = True
        if async_browsers:
            self._refresh_browsers_async()
        else:
            self.refresh_browsers()
        self.load_current_cookies()

    def _on_language_combo_changed(self) -> None:
        lang = normalize_language(self.language_combo.currentData())
        self.config.language = lang
        set_language(lang)
        retranslate_all_widgets()
        if self._auth_tab_loaded:
            self.load_current_cookies(fetch_remote_favicons=False)
        self._on_default_path_changed(self.path_input.text())
        self.refresh_theme()
        self.language_changed.emit(lang)

    def refresh_theme(self) -> None:
        self.tabs.setTabIcon(0, get_icon("settings"))
        self.tabs.setTabIcon(1, get_icon("key"))
        if self.tabs.count() > 2:
            self.tabs.setTabIcon(2, get_icon("globe"))
        self.btn_refresh_browsers.setIcon(get_icon("refresh"))
        self.btn_import_cookies_txt.setIcon(get_icon("folder"))
        self.btn_clear_cookies.setIcon(get_icon("trash"))
        if hasattr(self, "btn_validate_all_oauth"):
            self.btn_validate_all_oauth.setIcon(get_icon("check_circle"))
        if hasattr(self, "btn_gen_pixiv_link"):
            self.btn_gen_pixiv_link.setIcon(get_icon("copy", color="#FFFFFF"))
        if hasattr(self, "btn_exchange_pixiv_code"):
            self.btn_exchange_pixiv_code.setIcon(get_icon("check_circle", color="#FFFFFF"))
        if hasattr(self, "btn_save_pixiv_token"):
            self.btn_save_pixiv_token.setIcon(get_icon("key"))
        if hasattr(self, "btn_validate_pixiv"):
            self.btn_validate_pixiv.setIcon(get_icon("check_circle"))
        if hasattr(self, "btn_clear_pixiv_token"):
            self.btn_clear_pixiv_token.setIcon(get_icon("trash"))
        for card in self.oauth_cards.values():
            card.refresh_theme()
        self.btn_browse.setIcon(get_icon("folder"))
        self.theme_combo.setItemIcon(0, get_icon("moon"))
        self.theme_combo.setItemIcon(1, get_icon("sun"))
        if hasattr(self, "language_combo"):
            for i in range(self.language_combo.count()):
                self.language_combo.setItemIcon(i, get_icon("globe"))
        for i in range(self.browser_combo.count()):
            if self.browser_combo.itemData(i) is not None:
                self.browser_combo.setItemIcon(i, get_icon("globe"))
        if hasattr(self.dialog_header, "btn_max"):
            self.dialog_header.btn_max.setIcon(
                get_icon("restore" if self.isMaximized() else "maximize", size=12)
            )
        if hasattr(self.dialog_header, "btn_close"):
            self.dialog_header.btn_close.setIcon(get_icon("close", size=14))

    def _apply_detected_browsers(self, browsers: list[dict]) -> None:
        self.browser_combo.blockSignals(True)
        self.browser_combo.clear()
        self.detected_browsers = list(browsers or [])
        last = self.config.last_cookie_browser or {}
        last_id = last.get("id", "")
        selected_idx = 0
        if self.detected_browsers:
            for idx, b in enumerate(self.detected_browsers):
                label = f"{b['name']} (Flatpak)" if b.get("is_flatpak") else b["name"]
                self.browser_combo.addItem(get_icon("globe"), label, b)
                if last_id and b["id"] == last_id:
                    selected_idx = idx
            self.browser_combo.setCurrentIndex(selected_idx)
            self.browser_combo.setEnabled(True)
            self.btn_extract_browser.setEnabled(True)
        else:
            self.browser_combo.addItem("Nenhum navegador detectado", None)
            self.browser_combo.setEnabled(False)
            self.btn_extract_browser.setEnabled(False)
        self.browser_combo.blockSignals(False)
        self._on_browser_combo_changed()

    def _refresh_browsers_async(self) -> None:
        self._browser_detect_gen += 1
        gen = self._browser_detect_gen
        self.browser_combo.blockSignals(True)
        self.browser_combo.clear()
        self.browser_combo.addItem("Detectando navegadores...", None)
        self.browser_combo.setEnabled(False)
        self.btn_extract_browser.setEnabled(False)
        self.browser_combo.blockSignals(False)
        signals = _BrowserDetectSignals()
        signals.finished.connect(
            self._on_browsers_detected_async,
            QtCore.Qt.ConnectionType.QueuedConnection,
        )
        worker = _BrowserDetectWorker(gen, signals)
        QtCore.QThreadPool.globalInstance().start(worker)

    @QtCore.Slot(int, list)
    def _on_browsers_detected_async(self, gen: int, browsers: list) -> None:
        if self._closing or gen != self._browser_detect_gen:
            return
        self._apply_detected_browsers(browsers)

    def refresh_browsers(self) -> None:
        self._browser_detect_gen += 1
        self._apply_detected_browsers(detect_installed_browsers())

    def _on_browser_combo_changed(self) -> None:
        self.profile_combo.clear()
        data = self.browser_combo.currentData()
        if not data:
            self.profile_row_widget.setVisible(False)
            return

        profiles = data.get("profiles") or [
            {
                "db_path": data.get("db_path"),
                "profile_name": data.get("profile_name") or "Padrão",
                "is_flatpak": bool(data.get("is_flatpak", False)),
            }
        ]
        last = self.config.last_cookie_browser or {}
        last_db = last.get("db_path", "") if last.get("id") == data["id"] else ""
        selected_prof_idx = 0
        for idx, prof in enumerate(profiles):
            pname = prof.get("profile_name") or "Padrão"
            if prof.get("is_flatpak"):
                pname = f"{pname} (Flatpak)"
            self.profile_combo.addItem(pname, prof)
            if last_db and str(prof.get("db_path") or "") == last_db:
                selected_prof_idx = idx
        if len(profiles) > 0:
            self.profile_combo.setCurrentIndex(selected_prof_idx)
        self.profile_row_widget.setVisible(len(profiles) > 1)

    def on_extract_browser_clicked(self) -> None:
        data = self.browser_combo.currentData()
        if not data:
            return
        browser_id = data["id"]
        prof_data = self.profile_combo.currentData() if hasattr(self, "profile_combo") else None
        db_path = (prof_data or data).get("db_path")
        prof_name = (prof_data or data).get("profile_name") or ""
        target = self.config.managed_cookies_path
        merge = bool(getattr(self, "chk_merge_cookies", None) and self.chk_merge_cookies.isChecked())
        try:
            extract_cookies_from_browser(browser_id, target, db_path=db_path, merge=merge)
            self.config.cookies_file = target
            source_label = f"{data['name']} ({prof_name})" if prof_name else data["name"]
            self.config.set("cookies_source", source_label)
            self.config.last_cookie_browser = {
                "id": browser_id,
                "name": data["name"],
                "db_path": str(db_path) if db_path else "",
                "profile_name": prof_name,
            }
            self.load_current_cookies()
            self.cookies_updated.emit()
        except Exception as e:
            QtWidgets.QMessageBox.warning(
                self,
                "Falha ao Extrair Cookies",
                f"Não foi possível extrair os cookies de {data['name']}:\n{e}\n\n"
                "Dica: Você pode exportar um arquivo cookies.txt no navegador e usar a Opção 2.",
            )

    def on_import_cookies_txt_clicked(self) -> None:
        file_path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self,
            "Selecionar arquivo cookies.txt",
            str(Path.home()),
            "Arquivos de Cookies (*.txt);;Todos os Arquivos (*)",
        )
        if file_path:
            self.import_cookies_from_path(Path(file_path))

    def import_cookies_from_path(self, source_path: Path) -> None:
        merge = bool(getattr(self, "chk_merge_cookies", None) and self.chk_merge_cookies.isChecked())
        try:
            target = self.config.managed_cookies_path
            import_cookies_txt_file(source_path, target, merge=merge)
            self.config.cookies_file = target
            self.config.set("cookies_source", source_path.name)
            self.load_current_cookies()
            self.cookies_updated.emit()
        except Exception as e:
            QtWidgets.QMessageBox.critical(
                self,
                "Erro ao Importar Cookies",
                f"Não foi possível importar '{source_path}':\n{e}",
            )

    def on_clear_cookies_clicked(self) -> None:
        cpath = self.config.cookies_file
        if cpath and cpath.is_file():
            try:
                cpath.unlink()
            except OSError:
                pass
        self.config.cookies_file = None
        self.config.set("cookies_source", None)
        self.load_current_cookies()
        self.cookies_updated.emit()

    def _sync_pixiv_token_ui(self) -> None:
        token = self.config.pixiv_refresh_token
        has_token = bool(token)
        if hasattr(self, "pixiv_token_input"):
            self.pixiv_token_input.setText(token or "")
        if hasattr(self, "btn_clear_pixiv_token"):
            self.btn_clear_pixiv_token.setEnabled(has_token)
        if hasattr(self, "lbl_pixiv_status"):
            self.lbl_pixiv_status.setText("Conectado" if has_token else "Não configurado")
            self.lbl_pixiv_status.setObjectName("badgeValid" if has_token else "badge")
            self.lbl_pixiv_status.style().unpolish(self.lbl_pixiv_status)
            self.lbl_pixiv_status.style().polish(self.lbl_pixiv_status)

    def save_pixiv_token(self) -> None:
        raw = self.pixiv_token_input.text().strip().strip('"').strip("'")
        self.config.set_pixiv_refresh_token(raw)
        self._sync_pixiv_token_ui()
        self.cookies_updated.emit()

    def clear_pixiv_token(self) -> None:
        self.config.set_pixiv_refresh_token(None)
        self._sync_pixiv_token_ui()
        self.cookies_updated.emit()

    def validate_pixiv_token(self) -> None:
        token = self.pixiv_token_input.text().strip() or (self.config.pixiv_refresh_token or "")
        self.btn_validate_pixiv.setEnabled(False)
        self.btn_validate_pixiv.setText(tr("Validando..."))
        self.lbl_pixiv_feedback.setVisible(True)
        _set_status_label(self.lbl_pixiv_feedback, "statusInfo", "Validando credenciais no servidor...")

        worker = _OAuthTestWorker("pixiv", {"refresh-token": token} if token else {})
        worker.signals.finished.connect(self._on_pixiv_validation_finished)
        self._oauth_workers.append(worker)
        QtCore.QThreadPool.globalInstance().start(worker)

    def _on_pixiv_validation_finished(self, ok: bool, message: str) -> None:
        if self._closing:
            return
        try:
            self.btn_validate_pixiv.setEnabled(True)
            self.btn_validate_pixiv.setText(tr("Validar"))
            self.lbl_pixiv_feedback.setVisible(True)
            if ok:
                self.lbl_pixiv_status.setText(tr("Ativo"))
                self.lbl_pixiv_status.setObjectName("badgeValid")
                _set_status_label(self.lbl_pixiv_feedback, "statusSuccess", message)
            else:
                has_token = bool(self.config.pixiv_refresh_token)
                self.lbl_pixiv_status.setText(tr("Inválido" if has_token else "Não configurado"))
                self.lbl_pixiv_status.setObjectName("badgeExpired" if has_token else "badge")
                _set_status_label(self.lbl_pixiv_feedback, "statusError", message)
            style = self.lbl_pixiv_status.style()
            if style:
                style.unpolish(self.lbl_pixiv_status)
                style.polish(self.lbl_pixiv_status)
        except RuntimeError:
            pass

    def _on_validate_all_oauth_clicked(self) -> None:
        if self.pixiv_token_input.text().strip() or self.config.pixiv_refresh_token:
            self.validate_pixiv_token()
        for card in self.oauth_cards.values():
            if card.has_credentials():
                card.validate_now()

    def generate_pixiv_login_link(self) -> str:
        url, verifier = generate_pixiv_pkce_login()
        self._pixiv_code_verifier = verifier
        self.pixiv_link_output.setText(url)
        cb = QtWidgets.QApplication.clipboard()
        if cb is not None:
            cb.setText(url)
        self.lbl_pixiv_feedback.setVisible(True)
        _set_status_label(
            self.lbl_pixiv_feedback,
            "statusInfo",
            "Link copiado! Abra no navegador logado com F12 → Network, faça login e cole o código (ou URL callback) abaixo em até 30s.",
        )
        return url

    def exchange_pixiv_code(self) -> None:
        if not self._pixiv_code_verifier:
            self.lbl_pixiv_feedback.setVisible(True)
            _set_status_label(
                self.lbl_pixiv_feedback,
                "statusWarning",
                "Clique primeiro em '1. Gerar e Copiar Link de Login'.",
            )
            return

        raw = self.pixiv_code_input.text().strip()
        try:
            code = extract_pixiv_oauth_code(raw)
        except ValueError as e:
            self.lbl_pixiv_feedback.setVisible(True)
            _set_status_label(self.lbl_pixiv_feedback, "statusError", str(e))
            return

        self.btn_exchange_pixiv_code.setEnabled(False)
        self.btn_exchange_pixiv_code.setText("Conectando...")
        self.lbl_pixiv_feedback.setVisible(True)
        _set_status_label(self.lbl_pixiv_feedback, "statusInfo", "Trocando código pelo refresh-token...")

        worker = _PixivExchangeWorker(code, self._pixiv_code_verifier)
        worker.signals.succeeded.connect(self._on_pixiv_exchange_succeeded)
        worker.signals.failed.connect(self._on_pixiv_exchange_failed)
        self._pixiv_workers.append(worker)
        QtCore.QThreadPool.globalInstance().start(worker)

    def _on_pixiv_exchange_succeeded(self, refresh_token: str) -> None:
        if self._closing:
            return
        self.config.set_pixiv_refresh_token(refresh_token)
        self._pixiv_code_verifier = ""
        self.pixiv_code_input.clear()
        self.pixiv_link_output.clear()
        self.btn_exchange_pixiv_code.setEnabled(True)
        self.btn_exchange_pixiv_code.setText("Conectar")
        self._sync_pixiv_token_ui()
        self.cookies_updated.emit()
        self.lbl_pixiv_feedback.setVisible(True)
        _set_status_label(
            self.lbl_pixiv_feedback,
            "statusSuccess",
            "Pixiv conectado! Refresh-token salvo com segurança (0600).",
        )

    def _on_pixiv_exchange_failed(self, err_msg: str) -> None:
        if self._closing:
            return
        self.btn_exchange_pixiv_code.setEnabled(True)
        self.btn_exchange_pixiv_code.setText("Conectar")
        self.lbl_pixiv_feedback.setVisible(True)
        _set_status_label(self.lbl_pixiv_feedback, "statusError", err_msg)

    def load_current_cookies(self, fetch_remote_favicons: bool = True) -> None:
        for r in self.site_rows:
            r.mark_closing()
        self.site_rows.clear()
        self.sites_list.clear()

        cpath = self.config.cookies_file
        if not cpath or not cpath.is_file():
            self.lbl_auth_source.setText(tr("Nenhum arquivo de cookies importado."))
            self.lbl_sites_summary.setText(tr("0 sites detectados"))
            self.btn_clear_cookies.setEnabled(False)
            return

        self.btn_clear_cookies.setEnabled(True)
        src_label = self.config.get("cookies_source") or cpath.name
        self.lbl_auth_source.setText(tr(f"Fonte ativa: {src_label} ({cpath.name} — protegido localmente)"))

        try:
            cookies = parse_cookies_txt(cpath)
        except Exception as e:
            self.lbl_sites_summary.setText(tr(f"Erro ao ler cookies: {e}"))
            return

        sites = analyze_cookies(cookies)
        valid_c = sum(1 for s in sites if s["status"] == "VALID")
        expired_c = sum(1 for s in sites if s["status"] == "EXPIRED")
        nologin_c = sum(1 for s in sites if s["status"] == "NO_LOGIN")

        self.lbl_sites_summary.setText(
            tr(f"{len(sites)} site(s) · {valid_c} válido(s) · {expired_c} expirado(s) · {nologin_c} sem login")
        )

        favicons_dir = self.config.favicons_dir
        for s in sites:
            dom = s["domain"]
            icon_img = get_or_create_site_favicon(dom, s["site_name"], favicons_dir, fetch_remote=False)

            row_widget = SiteAuthRowWidget(s, icon_img, parent=self.sites_list)
            row_widget.layout_height_changed.connect(self._sync_site_row_heights)
            item = QtWidgets.QListWidgetItem(self.sites_list)
            avail_w = max(240, self.sites_list.viewport().width() - (self.sites_list.spacing() * 2) - 4)
            item.setSizeHint(QtCore.QSize(avail_w, row_widget.preferred_height_for_width(avail_w)))
            self.sites_list.addItem(item)
            self.sites_list.setItemWidget(item, row_widget)
            self.site_rows.append(row_widget)

            if fetch_remote_favicons:
                safe_dom = "".join(ch if ch.isalnum() or ch in ".-_" else "_" for ch in dom.lower())
                if not (favicons_dir / f"{safe_dom}.png").is_file():
                    worker = _FaviconFetchWorker(dom, s["site_name"], favicons_dir)
                    worker.signals.ready.connect(
                        lambda d, img, rw=row_widget: rw.update_favicon(img)
                    )
                    self._favicon_workers.append(worker)
                    QtCore.QThreadPool.globalInstance().start(worker)

        QtCore.QTimer.singleShot(0, self._sync_site_row_heights)

    def _sync_site_row_heights(self) -> None:
        if self._closing or not hasattr(self, "sites_list"):
            return
        avail_w = max(240, self.sites_list.viewport().width() - (self.sites_list.spacing() * 2) - 4)
        for i in range(self.sites_list.count()):
            item = self.sites_list.item(i)
            row = self.sites_list.itemWidget(item) if item is not None else None
            if item is not None and isinstance(row, SiteAuthRowWidget):
                h = row.preferred_height_for_width(avail_w)
                item.setSizeHint(QtCore.QSize(avail_w, h))

    def _on_default_path_changed(self, text: str) -> None:
        clean = text.strip()
        if not clean:
            self.btn_apply_folder.setEnabled(False)
            _set_status_label(self.lbl_folder_feedback, "mutedLabel", "Nenhum caminho informado.")
            return

        p = Path(clean).resolve()
        if p.is_dir():
            self.btn_apply_folder.setEnabled(True)
            existing = discover_folders(p)
            if existing:
                _set_status_label(
                    self.lbl_folder_feedback,
                    "statusSuccess",
                    f"Pasta válida com {len(existing)} galeria(s) encontrada(s).",
                )
            else:
                _set_status_label(
                    self.lbl_folder_feedback,
                    "statusInfo",
                    "Pasta existente e válida.",
                )
        elif p.parent.is_dir():
            self.btn_apply_folder.setEnabled(True)
            _set_status_label(
                self.lbl_folder_feedback,
                "statusWarning",
                f"A pasta '{p.name}' será criada ao aplicar.",
            )
        else:
            self.btn_apply_folder.setEnabled(False)
            _set_status_label(
                self.lbl_folder_feedback,
                "statusError",
                "O caminho informado não existe.",
            )

    def _browse_default_folder(self) -> None:
        start_dir = str(self.selected_default_folder or Path.home())
        chosen = QtWidgets.QFileDialog.getExistingDirectory(
            self,
            "Selecione a Pasta da Biblioteca",
            start_dir,
            QtWidgets.QFileDialog.Option.ShowDirsOnly,
        )
        if chosen:
            self.path_input.setText(str(Path(chosen).resolve()))

    def _apply_default_folder(self) -> None:
        clean = self.path_input.text().strip()
        if not clean:
            return
        new_path = Path(clean).resolve()
        new_path.mkdir(parents=True, exist_ok=True)
        prev = self.config.default_folder
        if prev != new_path:
            self.config.default_folder = new_path
            self.selected_default_folder = new_path
            self.default_folder_changed = True
        _set_status_label(
            self.lbl_folder_feedback,
            "statusSuccess",
            "Pasta padrão salva com sucesso!",
        )

    def _update_responsive_layout(self) -> None:
        if not hasattr(self, "_auth_columns"):
            return
        stacked = self.width() < 860
        target_dir = (
            QtWidgets.QBoxLayout.Direction.TopToBottom
            if stacked
            else QtWidgets.QBoxLayout.Direction.LeftToRight
        )
        if self._auth_columns.direction() != target_dir:
            self._auth_columns.setDirection(target_dir)

        if stacked:
            self._auth_left_scroll.setMinimumWidth(0)
            self._auth_columns.setStretch(0, 3)
            self._auth_columns.setStretch(1, 2)
            self.sites_list.setMinimumHeight(180)
        else:
            self._auth_left_scroll.setMinimumWidth(400)
            self._auth_columns.setStretch(0, 5)
            self._auth_columns.setStretch(1, 6)
            self.sites_list.setMinimumHeight(0)
        self._sync_site_row_heights()

    def eventFilter(self, watched, event) -> bool:
        if (
            hasattr(self, "sites_list")
            and watched is self.sites_list.viewport()
            and event.type() == QtCore.QEvent.Type.Resize
        ):
            self._sync_site_row_heights()
        return super().eventFilter(watched, event)

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        QtCore.QTimer.singleShot(0, self._sync_site_row_heights)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._update_responsive_layout()
        self._sync_site_row_heights()

    def exec(self) -> int:
        return run_non_modal_dialog(self)

    def reject(self) -> None:
        self._mark_closing()
        super().reject()

    def accept(self) -> None:
        if hasattr(self, "global_excluded_tags_editor"):
            self.global_excluded_tags_editor.commit_pending_input()
        self._mark_closing()
        super().accept()

    def _on_close_clicked(self) -> None:
        self.accept()

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        if hasattr(self, "global_excluded_tags_editor"):
            self.global_excluded_tags_editor.commit_pending_input()
        self._mark_closing()
        super().closeEvent(event)

    def _mark_closing(self) -> None:
        self._closing = True
        for r in self.site_rows:
            r.mark_closing()
        for card in self.oauth_cards.values():
            card.mark_closing()
        for w in (self._update_check_worker, self._update_apply_worker):
            if w is not None and w.isRunning():
                if hasattr(w, "request_cancel"):
                    w.request_cancel()
                w.wait(500)

"""
Visual Source Link row card and Bulk Add Sources dialog for FolderSettingsDialog.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import urllib.parse
from PySide6 import QtCore, QtGui, QtWidgets

from gallery_grabber.core.auth import get_or_create_site_favicon
from gallery_grabber.core.downloader import validate_url
from gallery_grabber.core.i18n import tr
from gallery_grabber.ui.dialog_chrome import run_non_modal_dialog, setup_frameless_dialog_surface
from gallery_grabber.ui.icons import get_icon, get_pixmap

_FRIENDLY_HOSTS: dict[str, str] = {
    "pixiv.net": "Pixiv",
    "x.com": "X / Twitter",
    "twitter.com": "X / Twitter",
    "danbooru.donmai.us": "Danbooru",
    "gelbooru.com": "Gelbooru",
    "safebooru.org": "Safebooru",
    "rule34.xxx": "Rule34",
    "chan.sankakucomplex.com": "Sankaku",
    "sankakucomplex.com": "Sankaku",
    "kemono.su": "Kemono",
    "kemono.cr": "Kemono",
    "coomer.su": "Coomer",
    "fanbox.cc": "Pixiv FANBOX",
    "patreon.com": "Patreon",
    "deviantart.com": "DeviantArt",
    "reddit.com": "Reddit",
    "tumblr.com": "Tumblr",
    "bsky.app": "Bluesky",
    "furaffinity.net": "FurAffinity",
    "e621.net": "e621",
    "wallhaven.cc": "Wallhaven",
}


def extract_source_site_info(url: str) -> tuple[str, str]:
    """Returns `(domain, friendly_site_name)` for a gallery source URL."""
    try:
        host = (urllib.parse.urlsplit((url or "").strip()).hostname or "").lower().removeprefix("www.")
    except Exception:
        host = ""
    if not host:
        return "link", "Site"
    if host in _FRIENDLY_HOSTS:
        return host, _FRIENDLY_HOSTS[host]
    for known_dom, label in _FRIENDLY_HOSTS.items():
        if host.endswith("." + known_dom):
            return host, label
    base = host.split(".")[0] if "." in host else host
    return host, base.capitalize()


def format_relative_check_time(iso_str: str | None) -> str:
    """Formats an ISO timestamp string into a concise relative check time in PT-BR."""
    raw = str(iso_str or "").strip()
    if not raw:
        return tr("Nunca verificado")
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is not None:
            dt = dt.astimezone().replace(tzinfo=None)
        delta_sec = max(0, int((datetime.now() - dt).total_seconds()))
    except Exception:
        return tr("Nunca verificado")

    if delta_sec < 60:
        return tr("Agora mesmo")
    mins = delta_sec // 60
    if mins < 60:
        return tr(f"Há {mins} min")
    hours = mins // 60
    if hours < 24:
        return tr(f"Há {hours}h")
    days = hours // 24
    if days < 30:
        return tr(f"Há {days}d")
    return dt.strftime("%d/%m/%Y")


class SourceRowWidget(QtWidgets.QFrame):
    """Rich row card for a single gallery source URL with inline reorder, pause, download, edit & remove."""

    move_up_requested = QtCore.Signal(str)
    move_down_requested = QtCore.Signal(str)
    toggle_enabled_requested = QtCore.Signal(str, bool)
    download_single_requested = QtCore.Signal(str)
    edit_requested = QtCore.Signal(str)
    remove_requested = QtCore.Signal(str)

    _STATUS_MAP = {
        "OK": ("OK", "badgeValid"),
        "PARTIAL": ("Parcial", "badgeWarning"),
        "ERROR": ("Erro", "badgeExpired"),
    }

    def __init__(
        self,
        source: dict,
        index: int,
        total: int,
        favicons_dir: Path | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.source = dict(source)
        self.url = str(source.get("url") or "").strip()
        self.enabled = bool(source.get("enabled", True))
        self.setObjectName("siteAuthRow")

        domain, site_name = extract_source_site_info(self.url)

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(6)

        # Row 1: Favicon + Site Name + Status Badge + Relative last check
        top_row = QtWidgets.QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(8)

        lbl_icon = QtWidgets.QLabel(self)
        lbl_icon.setFixedSize(22, 22)
        lbl_icon.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        if favicons_dir is not None and domain and domain != "link":
            img = get_or_create_site_favicon(domain, site_name, favicons_dir, fetch_remote=False)
            if not img.isNull():
                lbl_icon.setPixmap(
                    QtGui.QPixmap.fromImage(img).scaled(
                        20,
                        20,
                        QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                        QtCore.Qt.TransformationMode.SmoothTransformation,
                    )
                )
            else:
                lbl_icon.setPixmap(get_pixmap("globe", size=16))
        else:
            lbl_icon.setPixmap(get_pixmap("globe", size=16))
        top_row.addWidget(lbl_icon)

        self.lbl_site = QtWidgets.QLabel(f"{site_name} ({domain})", self)
        self.lbl_site.setObjectName("cardTitle")
        self.lbl_site.setProperty("_i18n_skip", True)
        top_row.addWidget(self.lbl_site)

        if not self.enabled:
            badge_text, badge_obj = "Pausado", "badge"
        else:
            raw_status = str(source.get("status") or "OK").upper()
            badge_text, badge_obj = self._STATUS_MAP.get(raw_status, ("OK", "badgeValid"))

        self.lbl_status = QtWidgets.QLabel(tr(badge_text), self)
        self.lbl_status.setObjectName(badge_obj)
        top_row.addWidget(self.lbl_status)

        top_row.addStretch(1)

        self.lbl_last_check = QtWidgets.QLabel(
            format_relative_check_time(source.get("last_checked")),
            self,
        )
        self.lbl_last_check.setObjectName("subMutedLabel")
        top_row.addWidget(self.lbl_last_check)
        root.addLayout(top_row)

        # Row 2: Clean elided URL
        elided_url = self.fontMetrics().elidedText(self.url, QtCore.Qt.TextElideMode.ElideMiddle, 430)
        self.lbl_url = QtWidgets.QLabel(elided_url, self)
        self.lbl_url.setObjectName("subMutedLabel")
        self.lbl_url.setProperty("_i18n_skip", True)
        self.lbl_url.setToolTip(self.url)
        root.addWidget(self.lbl_url)

        # Row 3: Inline quick actions
        act_row = QtWidgets.QHBoxLayout()
        act_row.setContentsMargins(0, 0, 0, 0)
        act_row.setSpacing(4)

        self.btn_up = QtWidgets.QPushButton(self)
        self.btn_up.setObjectName("ghostButton")
        self.btn_up.setIcon(get_icon("chevron_up", size=13))
        self.btn_up.setFixedSize(26, 24)
        self.btn_up.setToolTip(tr("Mover para cima"))
        self.btn_up.setEnabled(index > 0)
        self.btn_up.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_up.clicked.connect(lambda: self.move_up_requested.emit(self.url))
        act_row.addWidget(self.btn_up)

        self.btn_down = QtWidgets.QPushButton(self)
        self.btn_down.setObjectName("ghostButton")
        self.btn_down.setIcon(get_icon("chevron_down", size=13))
        self.btn_down.setFixedSize(26, 24)
        self.btn_down.setToolTip(tr("Mover para baixo"))
        self.btn_down.setEnabled(index < total - 1)
        self.btn_down.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_down.clicked.connect(lambda: self.move_down_requested.emit(self.url))
        act_row.addWidget(self.btn_down)

        self.btn_toggle = QtWidgets.QPushButton(tr("Pausar" if self.enabled else "Ativar"), self)
        self.btn_toggle.setObjectName("ghostButton")
        self.btn_toggle.setIcon(get_icon("pause" if self.enabled else "play", size=12))
        self.btn_toggle.setFixedHeight(24)
        self.btn_toggle.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_toggle.clicked.connect(
            lambda: self.toggle_enabled_requested.emit(self.url, not self.enabled)
        )
        act_row.addWidget(self.btn_toggle)

        self.btn_download_one = QtWidgets.QPushButton(tr("Baixar"), self)
        self.btn_download_one.setObjectName("ghostButton")
        self.btn_download_one.setIcon(get_icon("download", size=12))
        self.btn_download_one.setFixedHeight(24)
        self.btn_download_one.setEnabled(self.enabled)
        self.btn_download_one.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_download_one.clicked.connect(lambda: self.download_single_requested.emit(self.url))
        act_row.addWidget(self.btn_download_one)

        act_row.addStretch(1)

        self.btn_open = QtWidgets.QPushButton(tr("Abrir"), self)
        self.btn_open.setObjectName("ghostButton")
        self.btn_open.setIcon(get_icon("external_link", size=12))
        self.btn_open.setFixedHeight(24)
        self.btn_open.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_open.clicked.connect(
            lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl(self.url))
        )
        act_row.addWidget(self.btn_open)

        self.btn_edit = QtWidgets.QPushButton(tr("Editar"), self)
        self.btn_edit.setObjectName("ghostButton")
        self.btn_edit.setIcon(get_icon("edit", size=12))
        self.btn_edit.setFixedHeight(24)
        self.btn_edit.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_edit.clicked.connect(lambda: self.edit_requested.emit(self.url))
        act_row.addWidget(self.btn_edit)

        self.btn_remove = QtWidgets.QPushButton(tr("Remover"), self)
        self.btn_remove.setObjectName("ghostButton")
        self.btn_remove.setIcon(get_icon("trash", size=12))
        self.btn_remove.setFixedHeight(24)
        self.btn_remove.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_remove.clicked.connect(lambda: self.remove_requested.emit(self.url))
        act_row.addWidget(self.btn_remove)

        root.addLayout(act_row)


class BulkAddSourcesDialog(QtWidgets.QDialog):
    """Multi-line modal for adding one or many gallery source URLs at once."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("Adicionar Links de Origem"))
        self.setMinimumWidth(480)
        self.setMaximumWidth(560)
        self._valid_urls: list[str] = []

        _hdr, surface = setup_frameless_dialog_surface(self, tr("Adicionar Links de Origem"))
        body = QtWidgets.QWidget(self)
        layout = QtWidgets.QVBoxLayout(body)
        layout.setContentsMargins(20, 14, 20, 18)
        layout.setSpacing(10)

        hint = QtWidgets.QLabel(tr("Cole uma ou mais URLs (uma por linha):"), body)
        hint.setObjectName("mutedLabel")
        layout.addWidget(hint)

        self.urls_edit = QtWidgets.QPlainTextEdit(body)
        self.urls_edit.setPlaceholderText("https://www.pixiv.net/users/...\nhttps://x.com/...")
        self.urls_edit.setMinimumHeight(130)
        self.urls_edit.textChanged.connect(self._recompute_validation)
        layout.addWidget(self.urls_edit)

        self.lbl_summary = QtWidgets.QLabel("", body)
        self.lbl_summary.setObjectName("subMutedLabel")
        layout.addWidget(self.lbl_summary)

        footer = QtWidgets.QHBoxLayout()
        footer.addStretch()
        self.btn_cancel = QtWidgets.QPushButton(tr("Cancelar"), body)
        self.btn_cancel.setObjectName("ghostButton")
        self.btn_cancel.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_cancel.clicked.connect(self.reject)
        footer.addWidget(self.btn_cancel)

        self.btn_add = QtWidgets.QPushButton(tr("Adicionar"), body)
        self.btn_add.setObjectName("primaryButton")
        self.btn_add.setIcon(get_icon("plus", color="#FFFFFF"))
        self.btn_add.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_add.setEnabled(False)
        self.btn_add.clicked.connect(self.accept)
        footer.addWidget(self.btn_add)
        layout.addLayout(footer)

        surface.addWidget(body, stretch=1)
        self._recompute_validation()

    def exec(self) -> int:
        return run_non_modal_dialog(self)

    def _recompute_validation(self) -> None:
        raw_lines = self.urls_edit.toPlainText().splitlines()
        valid: list[str] = []
        seen: set[str] = set()
        invalid_cnt = 0
        for line in raw_lines:
            txt = line.strip()
            if not txt:
                continue
            try:
                clean = validate_url(txt)
            except ValueError:
                invalid_cnt += 1
                continue
            if clean not in seen:
                seen.add(clean)
                valid.append(clean)

        self._valid_urls = valid
        self.btn_add.setEnabled(bool(valid))
        cnt = len(valid)
        if cnt == 0 and invalid_cnt == 0:
            self.lbl_summary.setText("")
        elif invalid_cnt > 0:
            self.lbl_summary.setText(
                f"{tr(f'{cnt} URL(s) válida(s) pronta(s) para adicionar')} · {tr(f'{invalid_cnt} links inválidos')}"
            )
        else:
            self.lbl_summary.setText(tr(f"{cnt} URL(s) válida(s) pronta(s) para adicionar"))

    def valid_urls(self) -> list[str]:
        self._recompute_validation()
        return list(self._valid_urls)

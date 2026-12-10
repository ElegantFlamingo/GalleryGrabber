"""
Compact single-line Source Link row bar and Bulk Add Sources dialog for FolderSettingsDialog.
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
from gallery_grabber.ui.theme import get_accent_color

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
    """Compact two-line source card: header (favicon + URL + status) and labeled action bar."""

    move_up_requested = QtCore.Signal(str)
    move_down_requested = QtCore.Signal(str)
    toggle_enabled_requested = QtCore.Signal(str, bool)
    download_single_requested = QtCore.Signal(str)
    edit_requested = QtCore.Signal(str)
    remove_requested = QtCore.Signal(str)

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
        self.last_error = str(source.get("last_error") or "").strip()
        self._move_anim: QtCore.QPropertyAnimation | None = None
        self.setObjectName("siteAuthRow")
        self.setFixedHeight(64)

        domain, site_name = extract_source_site_info(self.url)
        rel_time = format_relative_check_time(source.get("last_checked"))

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(8, 6, 8, 6)
        root.setSpacing(5)

        top_row = QtWidgets.QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(6)

        self.lbl_grip = QtWidgets.QLabel("⋮⋮", self)
        self.lbl_grip.setObjectName("subMutedLabel")
        self.lbl_grip.setProperty("_i18n_skip", True)
        self.lbl_grip.setFixedWidth(12)
        self.lbl_grip.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.lbl_grip.setCursor(QtCore.Qt.CursorShape.OpenHandCursor)
        self.lbl_grip.setToolTip(tr("Arraste para reordenar"))
        self.lbl_grip.setVisible(total > 1)
        top_row.addWidget(self.lbl_grip)

        lbl_icon = QtWidgets.QLabel(self)
        lbl_icon.setFixedSize(18, 18)
        lbl_icon.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        lbl_icon.setToolTip(f"{site_name} ({domain})")
        if favicons_dir is not None and domain and domain != "link":
            img = get_or_create_site_favicon(domain, site_name, favicons_dir, fetch_remote=False)
            if not img.isNull():
                lbl_icon.setPixmap(
                    QtGui.QPixmap.fromImage(img).scaled(
                        16,
                        16,
                        QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                        QtCore.Qt.TransformationMode.SmoothTransformation,
                    )
                )
            else:
                lbl_icon.setPixmap(get_pixmap("globe", size=14))
        else:
            lbl_icon.setPixmap(get_pixmap("globe", size=14))
        top_row.addWidget(lbl_icon)

        self.lbl_url = QtWidgets.QLabel(self.url, self)
        self.lbl_url.setProperty("_i18n_skip", True)
        self.lbl_url.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored,
            QtWidgets.QSizePolicy.Policy.Preferred,
        )
        url_tip_parts = [self.url, f"{site_name} ({domain}) · {rel_time}"]
        if self.last_error:
            url_tip_parts.append(f"{tr('Motivo do erro:')}\n{self.last_error}")
        self.lbl_url.setToolTip("\n".join(url_tip_parts))
        top_row.addWidget(self.lbl_url, stretch=1)

        raw_status = str(source.get("status") or "OK").upper()
        badge_text = ""
        badge_obj = "badge"
        badge_tip = ""
        if not self.enabled:
            badge_text, badge_obj = "Pausado", "badge"
        elif raw_status == "ERROR":
            badge_text, badge_obj = "Erro", "badgeExpired"
            if self.last_error:
                badge_tip = f"{tr('Motivo do erro:')}\n{self.last_error}"
            else:
                badge_tip = tr("Erro na última execução (tente baixar novamente para ver o detalhe).")
        elif raw_status == "PARTIAL":
            badge_text, badge_obj = "Parcial", "badgeWarning"

        self.lbl_status = QtWidgets.QLabel(tr(badge_text) if badge_text else "", self)
        self.lbl_status.setObjectName(badge_obj)
        if badge_tip:
            self.lbl_status.setToolTip(badge_tip)
        self.lbl_status.setVisible(bool(badge_text))
        top_row.addWidget(self.lbl_status)
        root.addLayout(top_row)

        bot_row = QtWidgets.QHBoxLayout()
        bot_row.setContentsMargins(0, 0, 0, 0)
        bot_row.setSpacing(4)

        def _arrow_btn(icon_name: str, tip: str) -> QtWidgets.QPushButton:
            b = QtWidgets.QPushButton(self)
            b.setObjectName("ghostButton")
            b.setIcon(get_icon(icon_name, size=12))
            b.setFixedSize(24, 22)
            b.setToolTip(tip)
            b.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            return b

        def _action_btn(icon_name: str, label: str, tip: str) -> QtWidgets.QPushButton:
            b = QtWidgets.QPushButton(get_icon(icon_name, size=12), tr(label), self)
            b.setObjectName("ghostButton")
            b.setFixedHeight(22)
            b.setStyleSheet("padding: 2px 7px; font-size: 11px;")
            b.setToolTip(tip)
            b.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            return b

        self.btn_up = _arrow_btn("chevron_up", tr("Mover para cima"))
        self.btn_up.setEnabled(index > 0)
        self.btn_up.clicked.connect(lambda: self.move_up_requested.emit(self.url))
        bot_row.addWidget(self.btn_up)

        self.btn_down = _arrow_btn("chevron_down", tr("Mover para baixo"))
        self.btn_down.setEnabled(index < total - 1)
        self.btn_down.clicked.connect(lambda: self.move_down_requested.emit(self.url))
        bot_row.addWidget(self.btn_down)

        toggle_label = "Pausar" if self.enabled else "Ativar"
        self.btn_toggle = _action_btn(
            "pause" if self.enabled else "play",
            toggle_label,
            tr(toggle_label),
        )
        self.btn_toggle.clicked.connect(
            lambda: self.toggle_enabled_requested.emit(self.url, not self.enabled)
        )
        bot_row.addWidget(self.btn_toggle)

        self.btn_download_one = _action_btn("download", "Baixar", tr("Baixar este link"))
        self.btn_download_one.setEnabled(self.enabled)
        self.btn_download_one.clicked.connect(lambda: self.download_single_requested.emit(self.url))
        bot_row.addWidget(self.btn_download_one)

        self.btn_open = _action_btn("external_link", "Abrir", tr("Abrir no navegador"))
        self.btn_open.clicked.connect(
            lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl(self.url))
        )
        bot_row.addWidget(self.btn_open)

        bot_row.addStretch(1)

        self.btn_edit = _action_btn("edit", "Editar", tr("Editar Link"))
        self.btn_edit.clicked.connect(lambda: self.edit_requested.emit(self.url))
        bot_row.addWidget(self.btn_edit)

        self.btn_remove = _action_btn("trash", "Remover", tr("Remover Link"))
        self.btn_remove.clicked.connect(lambda: self.remove_requested.emit(self.url))
        bot_row.addWidget(self.btn_remove)

        root.addLayout(bot_row)

        self._update_elided_url()

    def _update_elided_url(self) -> None:
        w = max(80, self.lbl_url.width() or 220)
        elided = self.lbl_url.fontMetrics().elidedText(
            self.url, QtCore.Qt.TextElideMode.ElideMiddle, w
        )
        self.lbl_url.setText(elided)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._update_elided_url()

    def play_move_feedback(self, direction: int = 0) -> None:
        """Applies a temporary accent highlight + optional slide animation after reordering."""
        accent = get_accent_color()
        self.setStyleSheet(
            f"QFrame#siteAuthRow {{ border: 1.5px solid {accent}; "
            "background-color: rgba(10, 132, 255, 0.14); border-radius: 10px; }}"
        )

        def _clear_highlight() -> None:
            try:
                self.setStyleSheet("")
            except RuntimeError:
                pass

        QtCore.QTimer.singleShot(450, _clear_highlight)

        if direction != 0:
            def _start_slide() -> None:
                try:
                    end_pos = self.pos()
                    offset_y = 20 if direction < 0 else -20
                    start_pos = QtCore.QPoint(end_pos.x(), end_pos.y() + offset_y)
                    anim = QtCore.QPropertyAnimation(self, b"pos", self)
                    anim.setDuration(180)
                    anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
                    anim.setStartValue(start_pos)
                    anim.setEndValue(end_pos)
                    self._move_anim = anim
                    anim.start(QtCore.QAbstractAnimation.DeletionPolicy.DeleteWhenStopped)
                except RuntimeError:
                    pass

            QtCore.QTimer.singleShot(0, _start_slide)


class SourceListWidget(QtWidgets.QListWidget):
    """Drag-and-drop reorderable list with a single centered drop-slot guide."""

    order_changed = QtCore.Signal(list, str)  # ordered_urls, moved_url

    def __init__(self, parent=None):
        super().__init__(parent)
        self._drop_insert_row: int = -1
        self._drag_src_row: int = -1
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(False)
        self.setDragDropMode(QtWidgets.QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(QtCore.Qt.DropAction.MoveAction)
        self.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSpacing(6)
        self.setStyleSheet(
            "QListWidget { background: transparent; border: none; } "
            "QListWidget::item { padding: 0px; margin: 0px; border: none; background: transparent; } "
            "QListWidget::item:selected { background: transparent; border: none; }"
        )

    def startDrag(self, supportedActions: QtCore.Qt.DropAction) -> None:
        item = self.currentItem()
        if item is None:
            selected = self.selectedItems()
            item = selected[0] if selected else None
        if item is None:
            return

        src_row = self.row(item)
        if src_row < 0:
            return
        self._drag_src_row = src_row

        mime = QtCore.QMimeData()
        mime.setData(
            "application/x-gallerygrabber-source-row",
            str(src_row).encode("utf-8"),
        )
        drag = QtGui.QDrag(self)
        drag.setMimeData(mime)

        row_widget = self.itemWidget(item)
        if row_widget is not None and row_widget.width() > 0 and row_widget.height() > 0:
            src_pix = row_widget.grab()
            translucent = QtGui.QPixmap(src_pix.size())
            translucent.fill(QtCore.Qt.GlobalColor.transparent)
            p = QtGui.QPainter(translucent)
            p.setOpacity(0.82)
            p.drawPixmap(0, 0, src_pix)
            p.end()
            drag.setPixmap(translucent)
            drag.setHotSpot(QtCore.QPoint(24, row_widget.height() // 2))

        try:
            drag.exec(QtCore.Qt.DropAction.MoveAction)
        finally:
            self._drag_src_row = -1
            if self._drop_insert_row != -1:
                self._drop_insert_row = -1
                self.viewport().update()

    def _compute_drop_row(self, y: int) -> int:
        """Returns the single insertion slot [0..count] by comparing y to each card's midpoint."""
        for i in range(self.count()):
            rect = self.visualItemRect(self.item(i))
            if y < rect.center().y():
                return i
        return self.count()

    def dragEnterEvent(self, event: QtGui.QDragEnterEvent) -> None:
        if event.source() is not self:
            event.ignore()
            return
        event.setDropAction(QtCore.Qt.DropAction.MoveAction)
        event.accept()

    def dragMoveEvent(self, event: QtGui.QDragMoveEvent) -> None:
        if event.source() is not self:
            event.ignore()
            return

        event.setDropAction(QtCore.Qt.DropAction.MoveAction)
        event.accept()

        y = int(event.position().y())
        vbar = self.verticalScrollBar()
        if vbar is not None and vbar.maximum() > vbar.minimum():
            if y < 24:
                vbar.setValue(vbar.value() - 12)
            elif y > self.viewport().height() - 24:
                vbar.setValue(vbar.value() + 12)

        curr = self.currentItem()
        src_row = (
            self._drag_src_row
            if self._drag_src_row >= 0
            else (self.row(curr) if curr is not None else -1)
        )
        slot = self._compute_drop_row(y)
        if src_row >= 0 and slot in (src_row, src_row + 1):
            slot = -1
        if slot != self._drop_insert_row:
            self._drop_insert_row = slot
            self.viewport().update()

    def dragLeaveEvent(self, event: QtGui.QDragLeaveEvent) -> None:
        if self._drop_insert_row != -1:
            self._drop_insert_row = -1
            self.viewport().update()
        event.accept()

    def dropEvent(self, event: QtGui.QDropEvent) -> None:
        if event.source() is not self:
            event.ignore()
            return

        src_row = self._drag_src_row
        if src_row < 0:
            curr = self.currentItem()
            if curr is None:
                selected = self.selectedItems()
                curr = selected[0] if selected else None
            src_row = self.row(curr) if curr is not None else -1

        item = self.item(src_row) if 0 <= src_row < self.count() else None
        moved_url = str(item.data(QtCore.Qt.ItemDataRole.UserRole) or "") if item is not None else ""

        dst_slot = self._compute_drop_row(int(event.position().y()))
        self._drop_insert_row = -1
        self.viewport().update()

        if src_row < 0 or self.count() < 2 or not moved_url:
            event.ignore()
            return

        target_idx = dst_slot if dst_slot <= src_row else dst_slot - 1
        target_idx = max(0, min(self.count() - 1, target_idx))
        if target_idx == src_row:
            event.ignore()
            return

        urls = [
            str(self.item(i).data(QtCore.Qt.ItemDataRole.UserRole) or "")
            for i in range(self.count())
        ]
        urls = [u for u in urls if u]
        if 0 <= src_row < len(urls):
            moved = urls.pop(src_row)
            urls.insert(min(target_idx, len(urls)), moved)
            event.setDropAction(QtCore.Qt.DropAction.MoveAction)
            event.accept()
            self.order_changed.emit(urls, moved_url)
        else:
            event.ignore()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        super().paintEvent(event)
        slot = self._drop_insert_row
        count = self.count()
        if slot < 0 or count == 0:
            return

        if slot == 0:
            line_y = max(2, self.visualItemRect(self.item(0)).top() - 3)
        elif slot >= count:
            line_y = min(
                self.viewport().height() - 3,
                self.visualItemRect(self.item(count - 1)).bottom() + 3,
            )
        else:
            prev_r = self.visualItemRect(self.item(slot - 1))
            next_r = self.visualItemRect(self.item(slot))
            line_y = (prev_r.bottom() + next_r.top()) // 2

        painter = QtGui.QPainter(self.viewport())
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        color = QtGui.QColor(get_accent_color())
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.setBrush(color)
        w = max(24, self.viewport().width() - 20)
        painter.drawRoundedRect(QtCore.QRectF(10.0, float(line_y - 1), float(w), 2.5), 1.25, 1.25)
        painter.drawEllipse(QtCore.QPointF(10.0, float(line_y)), 3.0, 3.0)
        painter.drawEllipse(QtCore.QPointF(float(10 + w), float(line_y)), 3.0, 3.0)
        painter.end()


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

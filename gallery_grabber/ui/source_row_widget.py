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
from gallery_grabber.core.system_integration import open_external_url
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
        self.setFixedHeight(66)

        domain, site_name = extract_source_site_info(self.url)
        rel_time = format_relative_check_time(source.get("last_checked"))

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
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
        bot_row.setSpacing(2)

        def _arrow_btn(icon_name: str, tip: str) -> QtWidgets.QPushButton:
            b = QtWidgets.QPushButton(self)
            b.setObjectName("sourceCardIconBtn")
            b.setIcon(get_icon(icon_name, size=11))
            b.setFixedSize(22, 24)
            b.setToolTip(tip)
            b.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            return b

        def _action_btn(
            icon_name: str, label: str, tip: str, danger: bool = False
        ) -> QtWidgets.QPushButton:
            b = QtWidgets.QPushButton(get_icon(icon_name, size=11), tr(label), self)
            b.setObjectName("sourceCardDangerBtn" if danger else "sourceCardBtn")
            b.setFixedHeight(24)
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
        self.btn_open.clicked.connect(lambda: open_external_url(self.url))
        bot_row.addWidget(self.btn_open)

        bot_row.addStretch(1)

        self.btn_edit = _action_btn("edit", "Editar", tr("Editar Link"))
        self.btn_edit.clicked.connect(lambda: self.edit_requested.emit(self.url))
        bot_row.addWidget(self.btn_edit)

        self.btn_remove = _action_btn("trash", "Remover", tr("Remover Link"), danger=True)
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

    def play_move_feedback(
        self, direction: int = 0, start_offset_y: int | None = None
    ) -> None:
        """Applies a temporary accent highlight + optional slide animation after reordering."""
        accent = get_accent_color()
        self.setStyleSheet(
            f"QFrame#siteAuthRow {{ border: 2px solid {accent}; "
            "background-color: rgba(10, 132, 255, 0.14); border-radius: 14px; }"
        )

        def _clear_highlight() -> None:
            try:
                self.setStyleSheet("")
            except RuntimeError:
                pass

        QtCore.QTimer.singleShot(450, _clear_highlight)

        offset_y: int | None = None
        duration_ms = 180
        if start_offset_y is not None:
            if start_offset_y != 0:
                offset_y = int(start_offset_y)
                duration_ms = 130
        elif direction != 0:
            offset_y = 20 if direction < 0 else -20
            duration_ms = 180

        if offset_y is not None and offset_y != 0:
            def _start_slide() -> None:
                try:
                    if self._move_anim is not None:
                        try:
                            self._move_anim.stop()
                            self._move_anim.deleteLater()
                        except RuntimeError:
                            pass
                        self._move_anim = None
                    end_pos = self.pos()
                    start_pos = QtCore.QPoint(end_pos.x(), end_pos.y() + offset_y)
                    anim = QtCore.QPropertyAnimation(self, b"pos", self)
                    anim.setDuration(duration_ms)
                    anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
                    anim.setStartValue(start_pos)
                    anim.setEndValue(end_pos)
                    self._move_anim = anim
                    anim.start()
                except RuntimeError:
                    pass

            QtCore.QTimer.singleShot(0, _start_slide)


class SourceListWidget(QtWidgets.QListWidget):
    """Fluid in-list drag-and-drop reorderable list with live card shifting."""

    order_changed = QtCore.Signal(list, str)  # ordered_urls, moved_url

    def __init__(self, parent=None):
        super().__init__(parent)
        self.last_drop_settle_offset_y: int = 0
        self._press_row: int = -1
        self._press_pos: QtCore.QPoint = QtCore.QPoint()
        self._drag_active: bool = False
        self._drag_src_row: int = -1
        self._drag_target_row: int = -1
        self._grab_offset_y: int = 0
        self._app_filter_installed: bool = False
        self._hidden_src_widget: QtWidgets.QWidget | None = None
        self._card_x: int = 0
        self._card_w: int = 0
        self._card_h: int = 66
        self._card_pitch: int = 72
        self._base_content_ys: list[int] = []
        self._last_drag_pos: QtCore.QPoint = QtCore.QPoint()
        self._drag_overlay: QtWidgets.QFrame | None = None
        self._shift_anims: dict[int, QtCore.QPropertyAnimation] = {}
        self._autoscroll_timer = QtCore.QTimer(self)
        self._autoscroll_timer.setInterval(16)
        self._autoscroll_timer.timeout.connect(self._on_autoscroll_tick)

        self.setDragEnabled(False)
        self.setAcceptDrops(False)
        self.setDropIndicatorShown(False)
        self.setVerticalScrollMode(QtWidgets.QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSpacing(6)
        self.setStyleSheet(
            "QListWidget { background: transparent; border: none; } "
            "QListWidget::item { padding: 0px; margin: 0px; border: none; background: transparent; } "
            "QListWidget::item:selected { background: transparent; border: none; }"
        )

    def _compute_drop_row(self, y: int) -> int:
        """Returns the single insertion slot [0..count] by comparing y to each card's midpoint."""
        for i in range(self.count()):
            rect = self.visualItemRect(self.item(i))
            if y < rect.center().y():
                return i
        return self.count()

    def _compute_target_index(self, card_center_y: int) -> int:
        """Maps the dragged card's viewport vertical center to its closest target row index."""
        count = self.count()
        if count <= 1 or not self._base_content_ys:
            return 0
        vbar = self.verticalScrollBar()
        vscroll = vbar.value() if vbar is not None else 0
        content_center_y = card_center_y + vscroll
        first_center = self._base_content_ys[0] + self._card_h / 2.0
        idx = int(round((content_center_y - first_center) / max(1, self._card_pitch)))
        return max(0, min(count - 1, idx))

    def _shifted_row_y(self, row: int, target_row: int) -> int:
        vbar = self.verticalScrollBar()
        vscroll = vbar.value() if vbar is not None else 0
        visual_slot = row
        if self._drag_src_row < row <= target_row:
            visual_slot = row - 1
        elif target_row <= row < self._drag_src_row:
            visual_slot = row + 1
        if 0 <= visual_slot < len(self._base_content_ys):
            return self._base_content_ys[visual_slot] - vscroll
        return row * self._card_pitch - vscroll

    def _stop_shift_anim(self, row: int) -> None:
        anim = self._shift_anims.pop(row, None)
        if anim is not None:
            try:
                anim.stop()
                anim.deleteLater()
            except RuntimeError:
                pass

    def _clear_shift_anims(self) -> None:
        for row in list(self._shift_anims.keys()):
            self._stop_shift_anim(row)

    def _animate_other_cards(self, animate: bool = True) -> None:
        for i in range(self.count()):
            if i == self._drag_src_row:
                continue
            item = self.item(i)
            w = self.itemWidget(item) if item is not None else None
            if w is None:
                continue
            target_pos = QtCore.QPoint(w.x(), self._shifted_row_y(i, self._drag_target_row))
            self._stop_shift_anim(i)
            if animate and w.pos() != target_pos:
                anim = QtCore.QPropertyAnimation(w, b"pos", self)
                anim.setDuration(130)
                anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
                anim.setStartValue(w.pos())
                anim.setEndValue(target_pos)
                self._shift_anims[i] = anim
                anim.start()
            else:
                w.move(target_pos)

    def _begin_fluid_drag(
        self, src_row: int, press_pos: QtCore.QPoint, cur_pos: QtCore.QPoint
    ) -> None:
        if not (0 <= src_row < self.count()) or self.count() < 2:
            return
        vbar = self.verticalScrollBar()
        vscroll = vbar.value() if vbar is not None else 0
        self._base_content_ys = [
            self.visualItemRect(self.item(i)).top() + vscroll for i in range(self.count())
        ]
        src_item = self.item(src_row)
        src_rect = self.visualItemRect(src_item)
        src_widget = self.itemWidget(src_item)

        self._grab_offset_y = press_pos.y() - src_rect.top()
        card_w = (
            src_widget.width()
            if src_widget is not None and src_widget.width() > 0
            else src_rect.width()
        )
        card_h = (
            src_widget.height()
            if src_widget is not None and src_widget.height() > 0
            else src_rect.height()
        )
        self._card_x = src_rect.left()
        self._card_w = max(1, card_w)
        self._card_h = max(1, card_h)
        self._card_pitch = (
            self._base_content_ys[1] - self._base_content_ys[0]
            if len(self._base_content_ys) >= 2
            else self._card_h + self.spacing()
        )

        card_size = QtCore.QSize(self._card_w, self._card_h)
        overlay = QtWidgets.QFrame(self.viewport())
        overlay.setObjectName("sourceDragOverlay")
        overlay.setFixedSize(card_size)
        overlay.setStyleSheet("background: transparent; border: none;")
        overlay.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        ov_layout = QtWidgets.QVBoxLayout(overlay)
        ov_layout.setContentsMargins(0, 0, 0, 0)
        ov_layout.setSpacing(0)

        ov_lbl = QtWidgets.QLabel(overlay)
        ov_lbl.setFixedSize(card_size)
        ov_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop | QtCore.Qt.AlignmentFlag.AlignLeft)
        ov_lbl.setStyleSheet("background: transparent; border: none;")
        ov_lbl.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        if src_widget is not None and src_widget.width() > 0 and src_widget.height() > 0:
            src_pix = src_widget.grab()
            dpr = src_pix.devicePixelRatio() or 1.0
            canvas = QtGui.QPixmap(src_pix.size())
            canvas.setDevicePixelRatio(dpr)
            canvas.fill(QtCore.Qt.GlobalColor.transparent)
            p = QtGui.QPainter(canvas)
            p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
            clip_path = QtGui.QPainterPath()
            clip_path.addRoundedRect(
                QtCore.QRectF(0.0, 0.0, float(self._card_w), float(self._card_h)),
                14.0,
                14.0,
            )
            p.setClipPath(clip_path)
            p.drawPixmap(0, 0, src_pix)
            p.setClipping(False)
            accent = get_accent_color()
            p.setPen(QtGui.QPen(QtGui.QColor(accent), 1.5))
            p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(
                QtCore.QRectF(
                    0.75,
                    0.75,
                    max(4.0, float(self._card_w) - 1.5),
                    max(4.0, float(self._card_h) - 1.5),
                ),
                13.25,
                13.25,
            )
            p.end()
            ov_lbl.setPixmap(canvas)
        ov_layout.addWidget(ov_lbl)

        max_y = max(0, self.viewport().height() - self._card_h)
        overlay_y = max(0, min(max_y, cur_pos.y() - self._grab_offset_y))
        overlay.move(self._card_x, overlay_y)
        overlay.show()
        overlay.raise_()

        # Keep src_widget visible with opacity 0.0 so Qt preserves native implicit grab on Wayland
        if src_widget is not None:
            opacity_fx = QtWidgets.QGraphicsOpacityEffect(src_widget)
            opacity_fx.setOpacity(0.0)
            src_widget.setGraphicsEffect(opacity_fx)
            self._hidden_src_widget = src_widget
        else:
            self._hidden_src_widget = None

        app = QtWidgets.QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
            self._app_filter_installed = True

        self._drag_overlay = overlay
        self._drag_active = True
        self._drag_src_row = src_row
        self._drag_target_row = src_row
        self._last_drag_pos = cur_pos
        self.viewport().setCursor(QtCore.Qt.CursorShape.ClosedHandCursor)
        self._autoscroll_timer.start()
        self._update_fluid_drag(cur_pos)

    def _update_fluid_drag(self, cur_pos: QtCore.QPoint) -> None:
        if not self._drag_active or self._drag_overlay is None:
            return
        self._last_drag_pos = cur_pos
        max_y = max(0, self.viewport().height() - self._card_h)
        overlay_y = max(0, min(max_y, cur_pos.y() - self._grab_offset_y))
        self._drag_overlay.move(self._card_x, overlay_y)
        new_target = self._compute_target_index(overlay_y + self._card_h // 2)
        if new_target != self._drag_target_row:
            self._drag_target_row = new_target
            self._animate_other_cards(animate=True)
        self.viewport().update()

    def _on_autoscroll_tick(self) -> None:
        if not self._drag_active:
            self._autoscroll_timer.stop()
            return
        vbar = self.verticalScrollBar()
        if vbar is None or vbar.maximum() <= vbar.minimum():
            return
        y = self._last_drag_pos.y()
        step = 0
        if y < 28:
            step = -8
        elif y > self.viewport().height() - 28:
            step = 8
        if step == 0:
            return
        old_val = vbar.value()
        vbar.setValue(old_val + step)
        if vbar.value() != old_val:
            self._animate_other_cards(animate=False)
            self._update_fluid_drag(self._last_drag_pos)
            self.viewport().update()

    def _finish_fluid_drag(self, commit: bool) -> None:
        if self._app_filter_installed:
            self._app_filter_installed = False
            app = QtWidgets.QApplication.instance()
            if app is not None:
                try:
                    app.removeEventFilter(self)
                except RuntimeError:
                    pass
        if self._hidden_src_widget is not None:
            try:
                self._hidden_src_widget.setGraphicsEffect(None)
            except RuntimeError:
                pass
            self._hidden_src_widget = None
        self._autoscroll_timer.stop()
        self._clear_shift_anims()
        self.viewport().unsetCursor()

        overlay_y = self._drag_overlay.y() if self._drag_overlay is not None else 0
        if self._drag_overlay is not None:
            self._drag_overlay.hide()
            self._drag_overlay.deleteLater()
            self._drag_overlay = None

        src_row = self._drag_src_row
        dst_row = self._drag_target_row if commit else src_row
        vbar = self.verticalScrollBar()
        vscroll = vbar.value() if vbar is not None else 0
        settle_delta = 0
        if 0 <= dst_row < len(self._base_content_ys):
            dest_y = self._base_content_ys[dst_row] - vscroll
            settle_delta = max(-40, min(40, overlay_y - dest_y))

        self._drag_active = False
        self._press_row = -1
        self._drag_src_row = -1
        self._drag_target_row = -1

        if (
            commit
            and 0 <= src_row < self.count()
            and 0 <= dst_row < self.count()
            and dst_row != src_row
        ):
            urls = [
                str(self.item(i).data(QtCore.Qt.ItemDataRole.UserRole) or "")
                for i in range(self.count())
            ]
            urls = [u for u in urls if u]
            if 0 <= src_row < len(urls):
                moved_url = urls.pop(src_row)
                urls.insert(min(dst_row, len(urls)), moved_url)
                self.last_drop_settle_offset_y = settle_delta
                self.viewport().update()
                self.order_changed.emit(urls, moved_url)
                return

        if 0 <= src_row < self.count():
            src_item = self.item(src_row)
            src_widget = self.itemWidget(src_item) if src_item is not None else None
            if src_widget is not None:
                src_widget.show()
        self.doItemsLayout()
        self.viewport().update()

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:
        if self._drag_active and isinstance(watched, QtWidgets.QWidget):
            etype = event.type()
            if etype == QtCore.QEvent.Type.MouseMove and isinstance(event, QtGui.QMouseEvent):
                if not (event.buttons() & QtCore.Qt.MouseButton.LeftButton):
                    self._finish_fluid_drag(commit=True)
                    return True
                vp_pos = self.viewport().mapFromGlobal(event.globalPosition().toPoint())
                self._update_fluid_drag(vp_pos)
                return True
            if etype == QtCore.QEvent.Type.MouseButtonRelease and isinstance(event, QtGui.QMouseEvent):
                self._finish_fluid_drag(commit=True)
                return True
            if (
                etype == QtCore.QEvent.Type.KeyPress
                and isinstance(event, QtGui.QKeyEvent)
                and event.key() == QtCore.Qt.Key.Key_Escape
            ):
                self._finish_fluid_drag(commit=False)
                return True
        return super().eventFilter(watched, event)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton and self.count() >= 2:
            pos = event.position().toPoint()
            item = self.itemAt(pos)
            self._press_row = self.row(item) if item is not None else -1
            self._press_pos = pos
        else:
            self._press_row = -1
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._drag_active and not (event.buttons() & QtCore.Qt.MouseButton.LeftButton):
            self._finish_fluid_drag(commit=True)
            event.accept()
            return
        if self._press_row >= 0 and (event.buttons() & QtCore.Qt.MouseButton.LeftButton):
            pos = event.position().toPoint()
            if not self._drag_active:
                if (pos - self._press_pos).manhattanLength() >= QtWidgets.QApplication.startDragDistance():
                    self._begin_fluid_drag(self._press_row, self._press_pos, pos)
            if self._drag_active:
                self._update_fluid_drag(pos)
                event.accept()
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._drag_active:
            self._finish_fluid_drag(commit=True)
            event.accept()
            return
        self._press_row = -1
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        if self._drag_active and event.key() == QtCore.Qt.Key.Key_Escape:
            self._finish_fluid_drag(commit=False)
            event.accept()
            return
        super().keyPressEvent(event)

    def hideEvent(self, event: QtGui.QHideEvent) -> None:
        if self._drag_active:
            self._finish_fluid_drag(commit=False)
        super().hideEvent(event)

    def focusOutEvent(self, event: QtGui.QFocusEvent) -> None:
        if self._drag_active:
            self._finish_fluid_drag(commit=False)
        super().focusOutEvent(event)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        super().paintEvent(event)
        if not self._drag_active or not (0 <= self._drag_target_row < len(self._base_content_ys)):
            return
        vbar = self.verticalScrollBar()
        vscroll = vbar.value() if vbar is not None else 0
        slot_y = self._base_content_ys[self._drag_target_row] - vscroll
        rect = QtCore.QRectF(
            float(self._card_x) + 1.0,
            float(slot_y) + 1.0,
            max(20.0, float(self._card_w) - 2.0),
            max(16.0, float(self._card_h) - 2.0),
        )

        painter = QtGui.QPainter(self.viewport())
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        accent = QtGui.QColor(get_accent_color())
        fill_color = QtGui.QColor(accent)
        fill_color.setAlpha(22)
        pen_color = QtGui.QColor(accent)
        pen_color.setAlpha(165)
        pen = QtGui.QPen(pen_color, 1.5, QtCore.Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.setBrush(fill_color)
        painter.drawRoundedRect(rect, 14.0, 14.0)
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

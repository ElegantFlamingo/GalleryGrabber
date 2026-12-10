"""
Folder explorer: supports real subfolders with Drag & Drop, multi-selection (Ctrl / Shift),
cut/copy/paste/delete context menus, and fast dropdown sorting and filtering.
"""

from collections import OrderedDict, deque
from pathlib import Path
import json
import threading
import time
from PySide6 import QtCore, QtGui, QtWidgets

from gallery_grabber.core.folder import GalleryFolder
from gallery_grabber.core.i18n import tr
from gallery_grabber.core.database import (
    ALL_SUPPORTED_EXTS,
    get_physical_subdirectories,
    normalize_tags,
)
from gallery_grabber.core.slideshow import (
    SLIDESHOW_INTERVAL_PRESETS,
    SLIDESHOW_ORDER_OPTIONS,
    collect_slideshow_items,
    sort_slideshow_items,
)
from gallery_grabber.core.operations import (
    ClipboardManager,
    create_real_subfolder,
    delete_media_items,
    delete_real_subfolder,
    move_media_items,
    rename_media_item,
    rename_real_subfolder,
    execute_paste
)
from gallery_grabber.core.thumbnails import (
    ThumbnailWorker,
    create_thumb_cache_thread_pool,
    generate_video_thumbnail,
    get_thumb_filename,
)
from gallery_grabber.ui.inspector import format_bytes
from gallery_grabber.ui.theme import create_styled_menu, get_accent_color, is_dark_theme
from gallery_grabber.ui.icons import get_icon, get_pixmap

MEDIA_BATCH_SIZE = 60
FOLDER_CARD_WIDTH = 240
FOLDER_COVER_HEIGHT = 186
FOLDER_CARD_HEIGHT = 220
FOLDER_SIZE_PRESETS: dict[str, int] = {
    "small": 175,
    "medium": 240,
    "large": 320,
}
ICON_SIZE_PRESETS: dict[str, int] = {
    "small": 144,
    "medium": 192,
    "large": 256,
}


def format_file_count(count: int) -> str:
    """Format a media count in the active locale with singular/plural agreement."""
    return tr("1 arquivo" if count == 1 else f"{count} arquivos")


def _load_cover_pixmap_for_item(
    folder: GalleryFolder,
    archive_key: str,
    rel_path: str,
    media_type: str,
    allow_video_subprocess: bool = False,
) -> QtGui.QPixmap | None:
    try:
        thumb_name = get_thumb_filename(archive_key, Path(rel_path).name)
        thumb_path = folder.thumbs_dir / thumb_name
        if thumb_path.is_file():
            pix = QtGui.QPixmap(str(thumb_path))
            if not pix.isNull():
                return pix

        media_file = folder.path / rel_path
        if media_file.is_file():
            if media_type == "video":
                if allow_video_subprocess and generate_video_thumbnail(media_file, thumb_path) and thumb_path.is_file():
                    pix = QtGui.QPixmap(str(thumb_path))
                    if not pix.isNull():
                        return pix
                return None
            reader = QtGui.QImageReader(str(media_file))
            reader.setAutoTransform(True)
            orig_size = reader.size()
            if orig_size.isValid() and (orig_size.width() > 360 or orig_size.height() > 240):
                reader.setScaledSize(orig_size.scaled(360, 240, QtCore.Qt.AspectRatioMode.KeepAspectRatio))
            img = reader.read()
            if not img.isNull():
                return QtGui.QPixmap.fromImage(img)
    except Exception:
        pass
    return None


def _folder_silhouette_path(w: int, h: int, tab_h: int = 12, r: int = 13) -> tuple[QtGui.QPainterPath, int]:
    """Builds the rounded folder-with-tab silhouette QPainterPath for cover and skeleton canvases."""
    x0, y0 = 1, 1
    tab_w = min(82, max(54, int(w * 0.34)))
    body_top = y0 + tab_h
    path = QtGui.QPainterPath()
    path.moveTo(x0 + r, y0)
    path.lineTo(x0 + tab_w - 10, y0)
    path.cubicTo(x0 + tab_w - 2, y0, x0 + tab_w, body_top, x0 + tab_w + 10, body_top)
    path.lineTo(x0 + w - r, body_top)
    path.quadTo(x0 + w, body_top, x0 + w, body_top + r)
    path.lineTo(x0 + w, y0 + h - r)
    path.quadTo(x0 + w, y0 + h, x0 + w - r, y0 + h)
    path.lineTo(x0 + r, y0 + h)
    path.quadTo(x0, y0 + h, x0, y0 + h - r)
    path.lineTo(x0, y0 + r)
    path.quadTo(x0, y0, x0 + r, y0)
    path.closeSubpath()
    return path, body_top


def _folder_card_hit_test(
    card: QtWidgets.QWidget,
    pos: QtCore.QPoint,
    cover_canvas: QtWidgets.QWidget,
    title_lbl: QtWidgets.QLabel | None = None,
) -> bool:
    """Returns True only when `pos` (in `card` coordinates) hits the folder silhouette or rendered title text."""
    c_pos = cover_canvas.mapFrom(card, pos)
    if cover_canvas.rect().contains(c_pos):
        w = max(0, cover_canvas.width() - 2)
        h = max(0, cover_canvas.height() - 2)
        if w <= 0 or h <= 0:
            return False
        path, _body_top = _folder_silhouette_path(w, h, tab_h=12)
        return path.contains(QtCore.QPointF(c_pos))

    if title_lbl is not None and not title_lbl.isHidden():
        t_pos = title_lbl.mapFrom(card, pos)
        if title_lbl.rect().contains(t_pos):
            txt = title_lbl.text()
            if not txt:
                return False
            fm = QtGui.QFontMetrics(title_lbl.font())
            text_w = min(title_lbl.width(), fm.horizontalAdvance(txt))
            text_h = min(title_lbl.height(), fm.height())
            pad_x, pad_y = 8, 4
            x0 = max(0, (title_lbl.width() - text_w) // 2 - pad_x)
            y0 = max(0, (title_lbl.height() - text_h) // 2 - pad_y)
            pill_w = min(title_lbl.width() - x0, text_w + pad_x * 2)
            pill_h = min(title_lbl.height() - y0, text_h + pad_y * 2)
            return QtCore.QRect(x0, y0, pill_w, pill_h).contains(t_pos)

    return False


class _FolderCoverCanvas(QtWidgets.QWidget):
    """Paints a modern rounded folder silhouette with top-left tab and cover preview."""

    def __init__(self, parent=None, width: int = FOLDER_CARD_WIDTH, height: int = FOLDER_COVER_HEIGHT):
        super().__init__(parent)
        self._cover_pixmap: QtGui.QPixmap | None = None
        self._hovered: bool = False
        self._selected: bool = False
        self._drag_over: bool = False
        self._file_count: int = 0
        self._total_size: int = 0
        self.setFixedSize(width, height)

    def set_canvas_size(self, width: int, height: int) -> None:
        self.setFixedSize(width, height)
        self.update()

    def set_drag_over(self, drag_over: bool) -> None:
        if self._drag_over != drag_over:
            self._drag_over = drag_over
            self.update()

    def set_cover(self, pixmap: QtGui.QPixmap | None, file_count: int, total_size: int) -> None:
        self._cover_pixmap = pixmap
        self._file_count = file_count
        self._total_size = total_size
        self.update()

    def set_hovered(self, hovered: bool) -> None:
        if self._hovered != hovered:
            self._hovered = hovered
            self.update()

    def set_selected(self, selected: bool) -> None:
        if self._selected != selected:
            self._selected = selected
            self.update()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform)

        dark = is_dark_theme()
        active_highlight = self._hovered or self._selected or self._drag_over
        bg_fill = (
            QtGui.QColor("#2C2C2E" if active_highlight else "#242426")
            if dark
            else QtGui.QColor("#F5F5F7" if active_highlight else "#FFFFFF")
        )
        tab_fill = QtGui.QColor("#2C2C2E" if dark else "#E5E5EA")
        accent_border = QtGui.QColor(get_accent_color())
        normal_border = QtGui.QColor(255, 255, 255, 32) if dark else QtGui.QColor("#D1D1D6")
        border_color = accent_border if active_highlight else normal_border

        w = self.width() - 2
        h = self.height() - 2
        x0, y0 = 1, 1
        tab_h = 12

        # Build folder silhouette path with top-left ear tab
        path, body_top = _folder_silhouette_path(w, h, tab_h=tab_h)

        if self._drag_over:
            pen = QtGui.QPen(accent_border, 2.0, QtCore.Qt.PenStyle.DashLine)
        else:
            pen_width = 2.0 if self._selected else (1.5 if self._hovered else 1.1)
            pen = QtGui.QPen(border_color, pen_width)
        painter.setPen(pen)
        painter.setBrush(tab_fill)
        painter.drawPath(path)

        # Inner body card surface
        body_rect = QtCore.QRectF(x0 + 1, body_top + 1, w - 2, h - tab_h - 2)
        body_path = QtGui.QPainterPath()
        body_path.addRoundedRect(body_rect, 12, 12)
        painter.fillPath(body_path, bg_fill)

        # Cover image area inside folder frame
        inner_rect = QtCore.QRectF(x0 + 7, body_top + 7, w - 14, h - tab_h - 14)
        inner_path = QtGui.QPainterPath()
        inner_path.addRoundedRect(inner_rect, 10, 10)

        painter.save()
        painter.setClipPath(inner_path)
        if self._cover_pixmap and not self._cover_pixmap.isNull():
            scaled = self._cover_pixmap.scaled(
                int(inner_rect.width()),
                int(inner_rect.height()),
                QtCore.Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                QtCore.Qt.TransformationMode.SmoothTransformation,
            )
            sx = max(0, (scaled.width() - int(inner_rect.width())) // 2)
            sy = max(0, (scaled.height() - int(inner_rect.height())) // 2)
            painter.drawPixmap(
                int(inner_rect.x()),
                int(inner_rect.y()),
                scaled,
                sx,
                sy,
                int(inner_rect.width()),
                int(inner_rect.height()),
            )
        else:
            grad = QtGui.QLinearGradient(inner_rect.topLeft(), inner_rect.bottomRight())
            if dark:
                grad.setColorAt(0.0, QtGui.QColor("#242426"))
                grad.setColorAt(1.0, QtGui.QColor("#1C1C1E"))
            else:
                grad.setColorAt(0.0, QtGui.QColor("#F5F5F7"))
                grad.setColorAt(1.0, QtGui.QColor("#E5E5EA"))
            painter.fillRect(inner_rect, grad)

            icon_size = max(24, min(36, int(inner_rect.height() * 0.34)))
            folder_icon_pix = get_pixmap("folder", color="#98989D" if dark else "#6E6E73", size=icon_size)
            ix = int(inner_rect.x() + (inner_rect.width() - folder_icon_pix.width()) / 2)
            iy = int(inner_rect.y() + (inner_rect.height() - folder_icon_pix.height()) / 2 - 6)
            painter.drawPixmap(ix, iy, folder_icon_pix)

        # Subtle bottom overlay gradient bar for file count
        footer_h = 26
        footer_rect = QtCore.QRectF(inner_rect.x(), inner_rect.bottom() - footer_h, inner_rect.width(), footer_h)
        footer_grad = QtGui.QLinearGradient(footer_rect.topLeft(), footer_rect.bottomLeft())
        footer_grad.setColorAt(0.0, QtGui.QColor(11, 12, 16, 0))
        footer_grad.setColorAt(1.0, QtGui.QColor(11, 12, 16, 185 if self._cover_pixmap else 110))
        painter.fillRect(footer_rect, footer_grad)

        painter.setPen(QtGui.QColor("#E5E7EB" if (dark or self._cover_pixmap) else "#334155"))
        info_font = painter.font()
        info_font.setPointSize(8)
        info_font.setWeight(QtGui.QFont.Weight.DemiBold)
        painter.setFont(info_font)
        footer_text = f"{format_file_count(self._file_count)} · {format_bytes(self._total_size)}"
        footer_fm = QtGui.QFontMetrics(info_font)
        elided_footer = footer_fm.elidedText(
            footer_text,
            QtCore.Qt.TextElideMode.ElideRight,
            max(20, int(footer_rect.width() - 16)),
        )
        painter.drawText(
            footer_rect.adjusted(8, 0, -8, -4),
            QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignBottom,
            elided_footer,
        )
        painter.restore()


class _SkeletonFolderCanvas(QtWidgets.QWidget):
    """Paints a dashed folder-silhouette skeleton for adding folders/subfolders and external drag-and-drop."""

    def __init__(
        self,
        icon_name: str = "download",
        hint_text: str = "",
        parent=None,
        width: int = FOLDER_CARD_WIDTH,
        height: int = FOLDER_COVER_HEIGHT,
    ):
        super().__init__(parent)
        self._icon_name = icon_name
        self._hint_text = hint_text
        self._hovered = False
        self._drag_over = False
        self.setFixedSize(width, height)

    def set_canvas_size(self, width: int, height: int) -> None:
        self.setFixedSize(width, height)
        self.update()

    def set_hovered(self, hovered: bool) -> None:
        if self._hovered != hovered:
            self._hovered = hovered
            self.update()

    def set_drag_over(self, drag_over: bool) -> None:
        if self._drag_over != drag_over:
            self._drag_over = drag_over
            self.update()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform)

        dark = is_dark_theme()
        active = self._hovered or self._drag_over
        accent = QtGui.QColor(get_accent_color())
        border_color = accent if active else (QtGui.QColor(255, 255, 255, 62) if dark else QtGui.QColor("#AEAEB2"))
        bg_fill = (
            QtGui.QColor(255, 255, 255, 12 if active else 5)
            if dark
            else QtGui.QColor(0, 0, 0, 12 if active else 5)
        )
        tab_fill = (
            QtGui.QColor(255, 255, 255, 18 if active else 9)
            if dark
            else QtGui.QColor(0, 0, 0, 16 if active else 8)
        )

        w = self.width() - 2
        h = self.height() - 2
        path, body_top = _folder_silhouette_path(w, h)

        pen = QtGui.QPen(border_color, 1.8 if active else 1.4, QtCore.Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.setBrush(tab_fill)
        painter.drawPath(path)

        body_rect = QtCore.QRectF(2, body_top + 1, w - 2, h - 14)
        body_path = QtGui.QPainterPath()
        body_path.addRoundedRect(body_rect, 12, 12)
        painter.fillPath(body_path, bg_fill)

        icon_color = get_accent_color() if active else ("#A1A1AA" if dark else "#6E6E73")
        icon_size = max(22, min(32, int(body_rect.height() * 0.30)))
        pix = get_pixmap(self._icon_name, color=icon_color, size=icon_size)
        y_offset = -10 if self._hint_text else 0
        ix = int(body_rect.x() + (body_rect.width() - pix.width()) / 2)
        iy = int(body_rect.y() + (body_rect.height() - pix.height()) / 2 + y_offset)
        painter.drawPixmap(ix, iy, pix)

        if self._hint_text:
            painter.setPen(QtGui.QColor(get_accent_color()) if self._drag_over else QtGui.QColor("#8E8E93" if dark else "#6E6E73"))
            hint_font = painter.font()
            hint_font.setPointSize(8)
            painter.setFont(hint_font)
            hint_rect = QtCore.QRectF(body_rect.x() + 8, iy + pix.height() + 6, body_rect.width() - 16, 20)
            caption = tr("Solte para vincular" if self._drag_over else self._hint_text)
            painter.drawText(hint_rect, QtCore.Qt.AlignmentFlag.AlignHCenter | QtCore.Qt.AlignmentFlag.AlignTop, caption)


class SkeletonFolderCard(QtWidgets.QFrame):
    """Interactive skeleton folder card to add folders/subfolders or drop OS directories."""

    clicked = QtCore.Signal()
    external_folders_dropped = QtCore.Signal(list)

    def __init__(
        self,
        title: str,
        icon_name: str = "download",
        hint_text: str = "",
        card_width: int = FOLDER_CARD_WIDTH,
        card_height: int = FOLDER_CARD_HEIGHT,
        canvas_height: int | None = None,
        accept_folder_drops: bool = False,
        show_title: bool = True,
        parent=None,
    ):
        super().__init__(parent)
        self.title_text = title
        self._accept_folder_drops = accept_folder_drops
        self._show_title = show_title
        self.card_width = card_width
        self.card_height = card_height
        self.setFixedSize(card_width, card_height)
        self.setMouseTracking(True)
        self.setCursor(QtCore.Qt.CursorShape.ArrowCursor)
        self.setStyleSheet("SkeletonFolderCard { background: transparent; border: none; }")
        if accept_folder_drops:
            self.setAcceptDrops(True)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6 if show_title else 0)

        canvas_h = (
            canvas_height
            if canvas_height is not None
            else (max(84, card_height - 34) if show_title else card_height)
        )
        self.cover_canvas = _SkeletonFolderCanvas(
            icon_name=icon_name,
            hint_text=hint_text,
            parent=self,
            width=card_width,
            height=canvas_h,
        )
        self.cover_canvas.setMouseTracking(True)
        layout.addWidget(self.cover_canvas)

        self.title_lbl = QtWidgets.QLabel(title, self)
        self.title_lbl.setObjectName("mediaTitle")
        self.title_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.title_lbl.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.title_lbl.setVisible(show_title)
        layout.addWidget(self.title_lbl)
        if not show_title:
            layout.addStretch()

    def set_folder_card_size(self, card_width: int) -> None:
        w = max(150, min(380, int(card_width)))
        cover_h = int(round(w * (FOLDER_COVER_HEIGHT / FOLDER_CARD_WIDTH)))
        card_h = cover_h + (FOLDER_CARD_HEIGHT - FOLDER_COVER_HEIGHT)
        self.card_width = w
        self.card_height = card_h
        self.setFixedSize(w, card_h)
        self.cover_canvas.set_canvas_size(w, cover_h)
        fm = QtGui.QFontMetrics(self.title_lbl.font())
        self.title_lbl.setText(fm.elidedText(self.title_text, QtCore.Qt.TextElideMode.ElideRight, max(40, w - 12)))
        if self.layout() is not None:
            self.layout().activate()

    def set_card_width(self, card_width: int) -> None:
        w = max(120, min(360, int(card_width)))
        h = int(w * 1.16)
        canvas_h = h if not self._show_title else max(84, h - 34)
        self.card_width = w
        self.card_height = h
        self.setFixedSize(w, h)
        self.cover_canvas.set_canvas_size(w, canvas_h)
        fm = QtGui.QFontMetrics(self.title_lbl.font())
        self.title_lbl.setText(fm.elidedText(self.title_text, QtCore.Qt.TextElideMode.ElideRight, max(40, w - 12)))
        if self.layout() is not None:
            self.layout().activate()

    def is_hit_at(self, pos: QtCore.QPoint) -> bool:
        return _folder_card_hit_test(self, pos, self.cover_canvas, self.title_lbl)

    def _set_hover_state(self, hovered: bool) -> None:
        self.cover_canvas.set_hovered(hovered)
        self.setCursor(
            QtCore.Qt.CursorShape.PointingHandCursor
            if hovered
            else QtCore.Qt.CursorShape.ArrowCursor
        )

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:
        self._set_hover_state(self.is_hit_at(event.position().toPoint()))
        super().enterEvent(event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        self._set_hover_state(self.is_hit_at(event.position().toPoint()))
        super().mouseMoveEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        self._set_hover_state(False)
        super().leaveEvent(event)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            if not self.is_hit_at(event.position().toPoint()):
                event.ignore()
                return
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            if not self.is_hit_at(event.position().toPoint()):
                event.ignore()
                return
            self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    @staticmethod
    def _extract_dir_paths(mime: QtCore.QMimeData) -> list[Path]:
        if not mime or not mime.hasUrls():
            return []
        dirs: list[Path] = []
        for url in mime.urls():
            if url.isLocalFile():
                p = Path(url.toLocalFile())
                if p.is_dir():
                    dirs.append(p)
        return dirs

    def dragEnterEvent(self, event: QtGui.QDragEnterEvent) -> None:
        if self._accept_folder_drops and self._extract_dir_paths(event.mimeData()):
            self.cover_canvas.set_drag_over(True)
            event.acceptProposedAction()
            return
        event.ignore()

    def dragLeaveEvent(self, event: QtGui.QDragLeaveEvent) -> None:
        self.cover_canvas.set_drag_over(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QtGui.QDropEvent) -> None:
        self.cover_canvas.set_drag_over(False)
        dirs = self._extract_dir_paths(event.mimeData()) if self._accept_folder_drops else []
        if dirs:
            event.acceptProposedAction()
            self.external_folders_dropped.emit(dirs)
            return
        event.ignore()


class _FloatingGearButton(QtWidgets.QPushButton):
    """Custom-painted rounded squircle gear button resilient to inherited QSS sizing."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("folderCardSettingsBtn")
        self.setFixedSize(32, 32)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setStyleSheet("background: transparent; border: none;")
        self._hovered = False
        self._pressed = False
        self._gear_pix = get_pixmap("settings", color="#FFFFFF", size=16)

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        self._hovered = False
        self._pressed = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self._pressed = True
            self.update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        self._pressed = False
        self.update()
        super().mouseReleaseEvent(event)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        rect = QtCore.QRectF(1.0, 1.0, max(4.0, float(self.width()) - 2.0), max(4.0, float(self.height()) - 2.0))
        accent = QtGui.QColor(get_accent_color())
        if self._pressed:
            bg = accent.darker(120)
            border = accent
        elif self._hovered:
            bg = accent
            border = accent
        else:
            bg = QtGui.QColor(20, 20, 24, 210)
            border = QtGui.QColor(255, 255, 255, 62)

        painter.setPen(QtGui.QPen(border, 1.0))
        painter.setBrush(bg)
        painter.drawRoundedRect(rect, 10.0, 10.0)

        if not self._gear_pix.isNull():
            logical_w = self._gear_pix.width() / (self._gear_pix.devicePixelRatio() or 1.0)
            logical_h = self._gear_pix.height() / (self._gear_pix.devicePixelRatio() or 1.0)
            px = int(round((self.width() - logical_w) / 2.0))
            py = int(round((self.height() - logical_h) / 2.0))
            painter.drawPixmap(px, py, self._gear_pix)
        painter.end()


class FolderCard(QtWidgets.QFrame):
    clicked = QtCore.Signal(object, bool, bool)  # GalleryFolder, is_ctrl, is_shift
    double_clicked = QtCore.Signal(object)
    rename_requested = QtCore.Signal(object)
    delete_requested = QtCore.Signal(object)
    delete_from_disk_requested = QtCore.Signal(object)
    settings_requested = QtCore.Signal(object)
    priority_changed = QtCore.Signal(object, str)
    download_requested = QtCore.Signal(object)
    sync_tags_requested = QtCore.Signal(object)
    duplicates_requested = QtCore.Signal(object)
    slideshow_requested = QtCore.Signal(object, str)       # GalleryFolder, order
    add_to_slideshow_requested = QtCore.Signal(object)     # GalleryFolder

    def __init__(
        self,
        folder: GalleryFolder,
        parent=None,
        card_width: int = FOLDER_CARD_WIDTH,
        thread_pool: QtCore.QThreadPool | None = None,
        cover_cache: dict | None = None,
    ):
        super().__init__(parent)
        self.folder = folder
        self.card_width = max(150, min(380, int(card_width)))
        self._thread_pool = thread_pool
        self._cover_cache = cover_cache
        cover_h = int(round(self.card_width * (FOLDER_COVER_HEIGHT / FOLDER_CARD_WIDTH)))
        card_h = cover_h + (FOLDER_CARD_HEIGHT - FOLDER_COVER_HEIGHT)
        self.setFixedSize(self.card_width, card_h)
        self.setMouseTracking(True)
        self.setCursor(QtCore.Qt.CursorShape.ArrowCursor)
        self.setStyleSheet("FolderCard { background: transparent; border: none; }")
        self._cover_worker: ThumbnailWorker | None = None
        self._alive = True
        self.destroyed.connect(lambda *_a: setattr(self, "_alive", False))
        self.setup_ui()

    def _schedule_async_video_cover(self, archive_key: str, rel_path: str, stats: dict) -> None:
        media_file = self.folder.path / rel_path
        if not media_file.is_file():
            return
        worker = ThumbnailWorker(archive_key, media_file, self.folder.thumbs_dir)

        def _on_ready(_key: str, thumb_path: str) -> None:
            if not getattr(self, "_alive", False):
                return
            try:
                pix = QtGui.QPixmap(thumb_path)
                if not pix.isNull():
                    if self._cover_cache is not None:
                        cache_key = (
                            self.folder.path.resolve(),
                            int(stats["total_files"]),
                            int(stats["total_size"]),
                        )
                        self._cover_cache[cache_key] = pix
                    self.cover_canvas.set_cover(pix, stats["total_files"], stats["total_size"])
            except RuntimeError:
                pass

        worker.signals.finished.connect(_on_ready)
        self._cover_worker = worker
        pool = self._thread_pool or QtCore.QThreadPool.globalInstance()
        pool.start(worker)

    def _load_cover_pixmap(self) -> tuple[QtGui.QPixmap | None, tuple[str, str, str] | None]:
        try:
            with self.folder.db.get_connection() as conn:
                row = conn.execute(
                    "SELECT archive_key, relative_path, media_type FROM media_items "
                    "WHERE status = 'PRESENT' AND media_type IN ('image', 'gif', 'video') "
                    "ORDER BY CASE WHEN media_type IN ('image', 'gif') THEN 0 ELSE 1 END, id ASC LIMIT 1"
                ).fetchone()
            if not row:
                return None, None
            pix = _load_cover_pixmap_for_item(
                self.folder, row["archive_key"], row["relative_path"], row["media_type"]
            )
            meta = (row["archive_key"], row["relative_path"], row["media_type"])
            return pix, meta
        except Exception:
            return None, None

    def setup_ui(self) -> None:
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        cover_h = int(round(self.card_width * (FOLDER_COVER_HEIGHT / FOLDER_CARD_WIDTH)))
        self.cover_canvas = _FolderCoverCanvas(self, width=self.card_width, height=cover_h)
        self.cover_canvas.setMouseTracking(True)
        stats = self.folder.get_stats()
        cache_key = (self.folder.path.resolve(), int(stats["total_files"]), int(stats["total_size"]))
        if self._cover_cache is not None and cache_key in self._cover_cache:
            cover_pix = self._cover_cache[cache_key]
            cover_meta = None
        else:
            cover_pix, cover_meta = self._load_cover_pixmap()
            if self._cover_cache is not None and (cover_pix is not None or stats["total_files"] == 0):
                self._cover_cache[cache_key] = cover_pix
        self.cover_canvas.set_cover(cover_pix, stats["total_files"], stats["total_size"])
        if cover_pix is None and cover_meta and cover_meta[2] == "video":
            self._schedule_async_video_cover(cover_meta[0], cover_meta[1], stats)

        overlay_layout = QtWidgets.QVBoxLayout(self.cover_canvas)
        overlay_layout.setContentsMargins(10, 20, 10, 10)
        top_row = QtWidgets.QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        self.sync_icon_badge: QtWidgets.QLabel | None = None
        if self.folder.auto_sync_enabled:
            self.sync_icon_badge = QtWidgets.QLabel(self.cover_canvas)
            self.sync_icon_badge.setFixedSize(24, 24)
            self.sync_icon_badge.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            self.sync_icon_badge.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self.sync_icon_badge.setPixmap(get_pixmap("refresh", color="#30D158", size=13))
            self.sync_icon_badge.setStyleSheet(
                "background-color: rgba(20, 20, 22, 0.72);"
                "border: 1px solid rgba(48, 209, 88, 0.45);"
                "border-radius: 12px;"
            )
            self.sync_icon_badge.setToolTip(
                f"Auto-Sync ativo (a cada {self.folder.cooldown_minutes} min)"
            )
            top_row.addWidget(self.sync_icon_badge)
        top_row.addStretch()

        self.btn_settings = _FloatingGearButton(self.cover_canvas)
        self.btn_settings.setToolTip("Configurações da Pasta")
        self.btn_settings.setVisible(False)
        self.btn_settings.clicked.connect(lambda: self.settings_requested.emit(self.folder))
        top_row.addWidget(self.btn_settings)

        overlay_layout.addLayout(top_row)
        overlay_layout.addStretch()

        layout.addWidget(self.cover_canvas)

        self.title_lbl = QtWidgets.QLabel(self.folder.title, self)
        self.title_lbl.setObjectName("folderCardTitle")
        self.title_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.title_lbl.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.title_lbl.setToolTip(f"{self.folder.title} ({format_file_count(stats['total_files'])} · {format_bytes(stats['total_size'])})")
        fm = QtGui.QFontMetrics(self.title_lbl.font())
        self.title_lbl.setText(fm.elidedText(self.folder.title, QtCore.Qt.TextElideMode.ElideRight, max(40, self.card_width - 12)))
        layout.addWidget(self.title_lbl)

    def set_card_size(self, card_width: int) -> None:
        w = max(150, min(380, int(card_width)))
        if self.card_width == w:
            return
        self.card_width = w
        cover_h = int(round(w * (FOLDER_COVER_HEIGHT / FOLDER_CARD_WIDTH)))
        card_h = cover_h + (FOLDER_CARD_HEIGHT - FOLDER_COVER_HEIGHT)
        self.setFixedSize(w, card_h)
        self.cover_canvas.set_canvas_size(w, cover_h)
        fm = QtGui.QFontMetrics(self.title_lbl.font())
        self.title_lbl.setText(fm.elidedText(self.folder.title, QtCore.Qt.TextElideMode.ElideRight, max(40, w - 12)))
        if self.layout() is not None:
            self.layout().activate()

    def refresh_stats_and_cover(self) -> None:
        """Refreshes only this FolderCard's stats, title, and cover in place without rebuilding the grid."""
        stats = self.folder.get_stats()
        cache_key = (self.folder.path.resolve(), int(stats["total_files"]), int(stats["total_size"]))
        if self._cover_cache is not None and cache_key in self._cover_cache:
            cover_pix = self._cover_cache[cache_key]
            cover_meta = None
        else:
            cover_pix, cover_meta = self._load_cover_pixmap()
            if self._cover_cache is not None and (cover_pix is not None or stats["total_files"] == 0):
                self._cover_cache[cache_key] = cover_pix
        self.cover_canvas.set_cover(cover_pix, stats["total_files"], stats["total_size"])
        if cover_pix is None and cover_meta and cover_meta[2] == "video":
            self._schedule_async_video_cover(cover_meta[0], cover_meta[1], stats)
        if hasattr(self, "sync_icon_badge") and self.sync_icon_badge is not None:
            self.sync_icon_badge.setVisible(self.folder.auto_sync_enabled)
        self.title_lbl.setToolTip(
            f"{self.folder.title} ({format_file_count(stats['total_files'])} · {format_bytes(stats['total_size'])})"
        )
        fm = QtGui.QFontMetrics(self.title_lbl.font())
        self.title_lbl.setText(
            fm.elidedText(self.folder.title, QtCore.Qt.TextElideMode.ElideRight, max(40, self.card_width - 12))
        )

    def set_selected(self, selected: bool) -> None:
        self.cover_canvas.set_selected(selected)

    def is_hit_at(self, pos: QtCore.QPoint) -> bool:
        return _folder_card_hit_test(self, pos, self.cover_canvas, self.title_lbl)

    def _set_hover_state(self, hovered: bool) -> None:
        self.cover_canvas.set_hovered(hovered)
        if hasattr(self, "btn_settings"):
            self.btn_settings.setVisible(hovered)
        self.setCursor(
            QtCore.Qt.CursorShape.PointingHandCursor
            if hovered
            else QtCore.Qt.CursorShape.ArrowCursor
        )

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:
        self._set_hover_state(self.is_hit_at(event.position().toPoint()))
        super().enterEvent(event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        self._set_hover_state(self.is_hit_at(event.position().toPoint()))
        super().mouseMoveEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        self._set_hover_state(False)
        super().leaveEvent(event)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            if not self.is_hit_at(event.position().toPoint()):
                event.ignore()
                return
            mods = event.modifiers()
            is_ctrl = bool(mods & QtCore.Qt.KeyboardModifier.ControlModifier)
            is_shift = bool(mods & QtCore.Qt.KeyboardModifier.ShiftModifier)
            self.clicked.emit(self.folder, is_ctrl, is_shift)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            if not self.is_hit_at(event.position().toPoint()):
                event.ignore()
                return
            self.double_clicked.emit(self.folder)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def _multi_selected_count(self) -> int:
        p = self.parentWidget()
        while p is not None:
            if hasattr(p, "selected_folder_paths") and hasattr(p, "current_folder"):
                if p.current_folder is None:
                    sel = getattr(p, "selected_folder_paths", set())
                    if len(sel) > 1 and self.folder.path.resolve() in sel:
                        return len(sel)
                return 0
            p = p.parentWidget()
        return 0

    def contextMenuEvent(self, event: QtGui.QContextMenuEvent) -> None:
        if not self.is_hit_at(event.pos()):
            event.ignore()
            return
        multi_cnt = self._multi_selected_count()
        menu = create_styled_menu(self)
        open_act = menu.addAction(get_icon("folder"), "Abrir Galeria")
        play_act = menu.addAction(get_icon("play"), "Reproduzir em Slideshow")
        shuffle_act = menu.addAction(get_icon("shuffle"), "Slideshow Aleatório")
        basket_act = menu.addAction(get_icon("plus"), "Juntar ao Slideshow")
        menu.addSeparator()
        dl_act = menu.addAction(get_icon("download"), "Baixar / Adicionar à Fila")
        tags_act = menu.addAction(get_icon("tag"), "Importar Tags dos Sites")
        dup_act = menu.addAction(get_icon("copy"), "Detectar Duplicatas nesta Pasta")
        cfg_act = menu.addAction(get_icon("settings"), "Configurações da Pasta")

        prio_menu = menu.addMenu(get_icon("star"), "Prioridade de Verificação")
        prio_actions: dict[object, str] = {}
        cur_prio = getattr(self.folder, "sync_priority", "normal")
        for p_key, p_label in (("high", "Alta"), ("normal", "Normal"), ("low", "Baixa")):
            act = prio_menu.addAction(p_label)
            act.setCheckable(True)
            act.setChecked(cur_prio == p_key)
            prio_actions[act] = p_key

        menu.addSeparator()
        rename_act = menu.addAction(get_icon("edit"), "Renomear Galeria")
        remove_label = (
            f"Remover {multi_cnt} Pastas da Biblioteca" if multi_cnt > 1 else "Remover da Biblioteca"
        )
        del_disk_label = (
            f"Excluir {multi_cnt} Pastas do Disco" if multi_cnt > 1 else "Excluir Pasta do Disco"
        )
        remove_act = menu.addAction(get_icon("close"), remove_label)
        del_disk_act = menu.addAction(get_icon("trash"), del_disk_label)

        chosen = menu.exec(event.globalPos())
        if chosen == open_act:
            self.double_clicked.emit(self.folder)
        elif chosen == play_act:
            self.slideshow_requested.emit(self.folder, "current")
        elif chosen == shuffle_act:
            self.slideshow_requested.emit(self.folder, "random")
        elif chosen == basket_act:
            self.add_to_slideshow_requested.emit(self.folder)
        elif chosen == dl_act:
            self.download_requested.emit(self.folder)
        elif chosen == tags_act:
            self.sync_tags_requested.emit(self.folder)
        elif chosen == dup_act:
            self.duplicates_requested.emit(self.folder)
        elif chosen == cfg_act:
            self.settings_requested.emit(self.folder)
        elif chosen in prio_actions:
            self.priority_changed.emit(self.folder, prio_actions[chosen])
        elif chosen == rename_act:
            self.rename_requested.emit(self.folder)
        elif chosen == remove_act:
            self.delete_requested.emit(self.folder)
        elif chosen == del_disk_act:
            self.delete_from_disk_requested.emit(self.folder)
        event.accept()


class RealSubfolderCard(QtWidgets.QFrame):
    clicked = QtCore.Signal(str, bool, bool)             # subfolder name, is_ctrl, is_shift
    double_clicked = QtCore.Signal(str)                  # subfolder name
    context_menu_requested = QtCore.Signal(str, QtCore.QPoint)  # subfolder name, global pos
    items_dropped = QtCore.Signal(str, list)             # subfolder name, items list

    @classmethod
    def height_for_width(cls, card_width: int) -> int:
        return int(card_width * 0.78) + 32

    def __init__(
        self,
        name: str,
        parent=None,
        folder: GalleryFolder | None = None,
        file_count: int = 0,
        total_size: int = 0,
        cover_item: dict | None = None,
        card_width: int = 180,
    ):
        super().__init__(parent)
        self.subfolder_name = name
        self.folder = folder
        self._file_count = max(0, int(file_count))
        self._total_size = max(0, int(total_size))
        self._cover_item = cover_item
        self._cover_media_type: str | None = cover_item.get("media_type") if cover_item else None
        self._cover_pixmap: QtGui.QPixmap | None = None
        self._cover_worker: ThumbnailWorker | None = None
        self._alive = True
        self.destroyed.connect(lambda *_a: setattr(self, "_alive", False))
        self.card_width = max(140, min(240, int(card_width)))
        self.setObjectName("cardFrame")
        self.setFixedSize(self.card_width, self.height_for_width(self.card_width))
        self.setMouseTracking(True)
        self.setStyleSheet("RealSubfolderCard { background: transparent; border: none; }")
        self.setCursor(QtCore.Qt.CursorShape.ArrowCursor)
        self.setAcceptDrops(True)
        self.is_selected = False
        self.setup_ui()

    def _update_title_and_tooltip(self) -> None:
        tooltip = f"{self.subfolder_name} ({format_file_count(self._file_count)} · {format_bytes(self._total_size)})"
        self.setToolTip(tooltip)
        self.name_lbl.setToolTip(tooltip)
        fm = QtGui.QFontMetrics(self.name_lbl.font())
        self.name_lbl.setText(
            fm.elidedText(self.subfolder_name, QtCore.Qt.TextElideMode.ElideRight, max(40, self.card_width - 12))
        )

    def _schedule_async_video_cover(self, archive_key: str, rel_path: str) -> None:
        if not self.folder:
            return
        media_file = self.folder.path / rel_path
        if not media_file.is_file():
            return
        worker = ThumbnailWorker(archive_key, media_file, self.folder.thumbs_dir)

        def _on_ready(_key: str, thumb_path: str) -> None:
            if not getattr(self, "_alive", False):
                return
            try:
                pix = QtGui.QPixmap(thumb_path)
                if not pix.isNull():
                    self._cover_pixmap = pix
                    self.cover_canvas.set_cover(pix, self._file_count, self._total_size)
            except RuntimeError:
                pass

        worker.signals.finished.connect(_on_ready)
        self._cover_worker = worker
        QtCore.QThreadPool.globalInstance().start(worker)

    def setup_ui(self) -> None:
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        canvas_h = int(self.card_width * 0.78)
        self.cover_canvas = _FolderCoverCanvas(self, width=self.card_width, height=canvas_h)
        self.cover_canvas.setMouseTracking(True)
        if self.folder and self._cover_item:
            akey = self._cover_item.get("archive_key", "")
            rpath = self._cover_item.get("relative_path", "")
            mtype = self._cover_item.get("media_type", "image")
            pix = _load_cover_pixmap_for_item(self.folder, akey, rpath, mtype)
            if pix and not pix.isNull():
                self._cover_pixmap = pix
            elif mtype == "video" and rpath:
                self._schedule_async_video_cover(akey, rpath)
        self.cover_canvas.set_cover(self._cover_pixmap, self._file_count, self._total_size)
        layout.addWidget(self.cover_canvas)

        self.name_lbl = QtWidgets.QLabel(self.subfolder_name, self)
        self.name_lbl.setObjectName("folderCardTitle")
        self.name_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.name_lbl.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._update_title_and_tooltip()
        layout.addWidget(self.name_lbl)

    def set_card_width(self, card_width: int) -> None:
        self.card_width = max(120, min(360, int(card_width)))
        self.setFixedSize(self.card_width, self.height_for_width(self.card_width))
        self.cover_canvas.set_canvas_size(self.card_width, int(self.card_width * 0.78))
        self._update_title_and_tooltip()
        if self.layout() is not None:
            self.layout().activate()

    def update_live_item(self, item: dict) -> None:
        self._file_count += 1
        self._total_size += int(item.get("file_size", 0) or 0)
        media_type = item.get("media_type", "")
        should_try_cover = media_type in ("image", "gif", "video") and (
            self._cover_pixmap is None
            or (self._cover_media_type == "video" and media_type in ("image", "gif"))
        )
        if should_try_cover and self.folder:
            rel_path = item.get("relative_path", item.get("filename", ""))
            pix = _load_cover_pixmap_for_item(
                self.folder,
                item.get("archive_key", rel_path),
                rel_path,
                media_type,
            )
            if pix and not pix.isNull():
                self._cover_pixmap = pix
                self._cover_media_type = media_type
        self.cover_canvas.set_cover(self._cover_pixmap, self._file_count, self._total_size)
        self._update_title_and_tooltip()

    def refresh_theme(self) -> None:
        self.cover_canvas.update()

    def set_selected(self, selected: bool) -> None:
        self.is_selected = selected
        self.cover_canvas.set_selected(selected)

    def is_hit_at(self, pos: QtCore.QPoint) -> bool:
        return _folder_card_hit_test(self, pos, self.cover_canvas, self.name_lbl)

    def _set_hover_state(self, hovered: bool) -> None:
        self.cover_canvas.set_hovered(hovered)
        if hasattr(self, "btn_settings"):
            self.btn_settings.setVisible(hovered)
        self.setCursor(
            QtCore.Qt.CursorShape.PointingHandCursor
            if hovered
            else QtCore.Qt.CursorShape.ArrowCursor
        )

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:
        self._set_hover_state(self.is_hit_at(event.position().toPoint()))
        super().enterEvent(event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        self._set_hover_state(self.is_hit_at(event.position().toPoint()))
        super().mouseMoveEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        self._set_hover_state(False)
        super().leaveEvent(event)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            if not self.is_hit_at(event.position().toPoint()):
                event.ignore()
                return
            is_ctrl = bool(event.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier)
            is_shift = bool(event.modifiers() & QtCore.Qt.KeyboardModifier.ShiftModifier)
            self.clicked.emit(self.subfolder_name, is_ctrl, is_shift)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            if not self.is_hit_at(event.position().toPoint()):
                event.ignore()
                return
            self.double_clicked.emit(self.subfolder_name)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event: QtGui.QContextMenuEvent) -> None:
        if not self.is_hit_at(event.pos()):
            event.ignore()
            return
        self.context_menu_requested.emit(self.subfolder_name, event.globalPos())
        event.accept()

    def dragEnterEvent(self, event: QtGui.QDragEnterEvent) -> None:
        if event.mimeData().hasFormat("application/x-gallerygrabber-items"):
            event.acceptProposedAction()
            self.cover_canvas.set_drag_over(True)

    def dragLeaveEvent(self, event: QtGui.QDragLeaveEvent) -> None:
        self.cover_canvas.set_drag_over(False)
        self.set_selected(self.is_selected)

    def dropEvent(self, event: QtGui.QDropEvent) -> None:
        self.cover_canvas.set_drag_over(False)
        self.set_selected(self.is_selected)
        if event.mimeData().hasFormat("application/x-gallerygrabber-items"):
            raw = event.mimeData().data("application/x-gallerygrabber-items").data()
            try:
                items = json.loads(raw.decode("utf-8"))
                self.items_dropped.emit(self.subfolder_name, items)
                event.acceptProposedAction()
            except Exception as e:
                print(f"[Drop] Erro: {e}")


class MediaCard(QtWidgets.QFrame):
    clicked = QtCore.Signal(dict, bool, bool)  # item, is_ctrl, is_shift
    double_clicked = QtCore.Signal(dict)
    context_menu_requested = QtCore.Signal(dict, QtCore.QPoint)
    favorite_toggled = QtCore.Signal(dict, bool)

    def __init__(self, item: dict, folder_root: Path, parent=None, card_width: int = 180):
        super().__init__(parent)
        self.item = item
        self.folder_root = Path(folder_root)
        self.card_width = card_width
        self._raw_pixmap: QtGui.QPixmap | None = None
        self._hovered: bool = False
        self.setObjectName("cardFrame")
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)

        self.is_selected = False
        self._clipboard_mode: str | None = None
        self.drag_start_pos: QtCore.QPoint | None = None
        self._defer_click_on_release: bool = False
        self.setup_ui()
        self.set_card_width(card_width)

    def setup_ui(self) -> None:
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        self.thumb_lbl = QtWidgets.QLabel(self)
        self.thumb_lbl.setObjectName("thumbPlaceholder")
        self.thumb_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)

        media_type = self.item.get("media_type", "image")
        if media_type == "video":
            self.thumb_lbl.setText("VÍDEO")
        elif media_type == "gif":
            self.thumb_lbl.setText("GIF")
        else:
            self.thumb_lbl.setText("IMAGEM")

        # Overlay container for unseen indicator dot & format pill badge
        overlay_layout = QtWidgets.QVBoxLayout(self.thumb_lbl)
        overlay_layout.setContentsMargins(6, 6, 6, 6)
        overlay_top = QtWidgets.QHBoxLayout()
        overlay_top.setSpacing(4)

        self.unseen_dot = QtWidgets.QLabel("", self.thumb_lbl)
        self.unseen_dot.setFixedSize(8, 8)
        self.unseen_dot.setStyleSheet(
            f"background-color: {get_accent_color()}; border-radius: 4px; border: 1px solid #FFFFFF;"
        )
        self.unseen_dot.setToolTip("Novo / Não visto")
        self.unseen_dot.setVisible(False)
        overlay_top.addWidget(self.unseen_dot, alignment=QtCore.Qt.AlignmentFlag.AlignTop | QtCore.Qt.AlignmentFlag.AlignLeft)

        self.btn_favorite = QtWidgets.QPushButton(self.thumb_lbl)
        self.btn_favorite.setFixedSize(22, 22)
        self.btn_favorite.setCheckable(True)
        self.btn_favorite.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_favorite.setStyleSheet(
            "QPushButton { background-color: rgba(20, 20, 22, 0.72); border: 1px solid rgba(255, 255, 255, 0.16); border-radius: 11px; padding: 0px; }"
            "QPushButton:hover { background-color: rgba(20, 20, 22, 0.92); }"
        )
        self.btn_favorite.setToolTip("Favoritar")
        self.btn_favorite.clicked.connect(self._on_favorite_clicked)
        self.set_favorite_visual(bool(self.item.get("is_favorite", 0)))
        overlay_top.addWidget(self.btn_favorite, alignment=QtCore.Qt.AlignmentFlag.AlignTop | QtCore.Qt.AlignmentFlag.AlignLeft)

        overlay_top.addStretch()

        ext_text = f".{self.item.get('extension', '').lstrip('.').upper()}"
        self.ext_badge = QtWidgets.QLabel(ext_text, self.thumb_lbl)
        self.ext_badge.setStyleSheet(
            "background-color: rgba(20, 20, 22, 0.78); color: #F5F5F7; "
            "border-radius: 4px; padding: 1px 5px; font-size: 9px; font-weight: 700;"
        )
        overlay_top.addWidget(self.ext_badge, alignment=QtCore.Qt.AlignmentFlag.AlignTop | QtCore.Qt.AlignmentFlag.AlignRight)

        overlay_layout.addLayout(overlay_top)
        overlay_layout.addStretch()

        self.clipboard_badge = QtWidgets.QLabel("", self.thumb_lbl)
        self.clipboard_badge.setVisible(False)
        self.clipboard_badge.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Fixed, QtWidgets.QSizePolicy.Policy.Fixed
        )
        overlay_layout.addWidget(
            self.clipboard_badge,
            alignment=QtCore.Qt.AlignmentFlag.AlignBottom | QtCore.Qt.AlignmentFlag.AlignLeft,
        )

        self._thumb_opacity_effect = QtWidgets.QGraphicsOpacityEffect(self.thumb_lbl)
        self._thumb_opacity_effect.setOpacity(1.0)
        self._thumb_opacity_effect.setEnabled(False)
        self.thumb_lbl.setGraphicsEffect(self._thumb_opacity_effect)

        layout.addWidget(self.thumb_lbl)

        filename = self.item.get("filename", "")
        self.name_lbl = QtWidgets.QLabel(filename, self)
        self.name_lbl.setObjectName("mediaTitle")
        self.name_lbl.setToolTip(filename)
        layout.addWidget(self.name_lbl)

        self.size_lbl = QtWidgets.QLabel(format_bytes(self.item.get("file_size", 0)), self)
        self.size_lbl.setObjectName("subMutedLabel")
        layout.addWidget(self.size_lbl)

    def set_card_width(self, card_width: int) -> None:
        clamped = max(120, min(360, int(card_width)))
        thumb_w = clamped - 16
        thumb_h = int(clamped * 0.74)
        if self.card_width != clamped or self.width() != clamped:
            self.card_width = clamped
            card_height = int(clamped * 1.16)
            self.setFixedSize(clamped, card_height)
            self.thumb_lbl.setFixedSize(thumb_w, thumb_h)
        fm = QtGui.QFontMetrics(self.name_lbl.font())
        self.name_lbl.setText(fm.elidedText(self.item.get("filename", ""), QtCore.Qt.TextElideMode.ElideRight, thumb_w))
        if self._raw_pixmap and not self._raw_pixmap.isNull():
            self._apply_scaled_pixmap()

    def _update_card_style(self) -> None:
        if self.is_selected:
            tint = "rgba(10, 132, 255, 0.16)" if is_dark_theme() else "rgba(0, 122, 255, 0.12)"
            self.setStyleSheet(
                f"QFrame#cardFrame {{ background-color: {tint}; border: 2px solid {get_accent_color()}; border-radius: 8px; }}"
            )
        elif self._clipboard_mode == "cut":
            self.setStyleSheet(
                "QFrame#cardFrame { border: 1px dashed rgba(245, 158, 11, 0.78); border-radius: 8px; }"
            )
        elif self._clipboard_mode == "copy":
            self.setStyleSheet(
                "QFrame#cardFrame { border: 1px dashed rgba(10, 132, 255, 0.65); border-radius: 8px; }"
            )
        else:
            self.setStyleSheet("")

    def set_clipboard_state(self, mode: str | None) -> None:
        norm = mode if mode in ("cut", "copy") else None
        self._clipboard_mode = norm
        if norm == "cut":
            self._thumb_opacity_effect.setEnabled(True)
            self._thumb_opacity_effect.setOpacity(0.45)
            self.clipboard_badge.setText("RECORTADO")
            self.clipboard_badge.setStyleSheet(
                "background-color: rgba(245, 158, 11, 0.92); color: #111827; "
                "border-radius: 4px; padding: 1px 6px; font-size: 9px; font-weight: 700;"
            )
            self.clipboard_badge.setVisible(True)
        elif norm == "copy":
            self._thumb_opacity_effect.setOpacity(1.0)
            self._thumb_opacity_effect.setEnabled(False)
            self.clipboard_badge.setText("COPIADO")
            self.clipboard_badge.setStyleSheet(
                "background-color: rgba(10, 132, 255, 0.92); color: #FFFFFF; "
                "border-radius: 4px; padding: 1px 6px; font-size: 9px; font-weight: 700;"
            )
            self.clipboard_badge.setVisible(True)
        else:
            self._thumb_opacity_effect.setOpacity(1.0)
            self._thumb_opacity_effect.setEnabled(False)
            self.clipboard_badge.setVisible(False)
        self._update_card_style()

    def set_selected(self, selected: bool) -> None:
        self.is_selected = selected
        self._update_card_style()

    def _apply_scaled_pixmap(self) -> None:
        if not self._raw_pixmap or self._raw_pixmap.isNull():
            return
        target_sz = self.thumb_lbl.size()
        pw, ph = self._raw_pixmap.width(), self._raw_pixmap.height()
        tw, th = target_sz.width(), target_sz.height()
        # Skip expensive UI-thread SmoothTransformation when worker/LRU already delivered target-sized bitmap
        if (
            tw > 0
            and th > 0
            and pw <= tw
            and ph <= th
            and (abs(pw - tw) <= 2 or abs(ph - th) <= 2)
        ):
            scaled = self._raw_pixmap
        else:
            scaled = self._raw_pixmap.scaled(
                target_sz,
                QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                QtCore.Qt.TransformationMode.SmoothTransformation,
            )
        self.thumb_lbl.setText("")
        self.thumb_lbl.setPixmap(scaled)

    def set_pixmap(self, pixmap: QtGui.QPixmap) -> None:
        self._raw_pixmap = pixmap
        self._apply_scaled_pixmap()

    def rebind(
        self,
        item: dict,
        folder_root: Path,
        card_width: int,
        *,
        is_selected: bool = False,
        clipboard_mode: str | None = None,
        cached_pixmap: QtGui.QPixmap | None = None,
    ) -> None:
        """Reuses an existing MediaCard widget for another media item during virtual viewport scrolling."""
        self.item = item
        self.folder_root = Path(folder_root)
        self._hovered = False
        self.drag_start_pos = None
        self._defer_click_on_release = False

        ext_text = f".{str(item.get('extension') or '').lstrip('.').upper()}"
        self.ext_badge.setText(ext_text)
        filename = str(item.get("filename") or "")
        self.name_lbl.setToolTip(filename)
        self.size_lbl.setText(format_bytes(item.get("file_size", 0)))
        self.unseen_dot.setVisible(False)
        self.set_favorite_visual(bool(item.get("is_favorite", 0)))

        if cached_pixmap is not None and not cached_pixmap.isNull():
            self._raw_pixmap = cached_pixmap
        else:
            self._raw_pixmap = None
            self.thumb_lbl.setPixmap(QtGui.QPixmap())
            mtype = item.get("media_type", "image")
            if mtype == "video":
                self.thumb_lbl.setText("VÍDEO")
            elif mtype == "gif":
                self.thumb_lbl.setText("GIF")
            else:
                self.thumb_lbl.setText("IMAGEM")

        self.set_card_width(card_width)
        self.is_selected = bool(is_selected)
        self.set_clipboard_state(clipboard_mode)

    def set_favorite_visual(self, is_fav: bool) -> None:
        self.item["is_favorite"] = 1 if is_fav else 0
        self.btn_favorite.blockSignals(True)
        self.btn_favorite.setChecked(is_fav)
        self.btn_favorite.setIcon(
            get_icon("star_filled", color="#FFD60A", size=12)
            if is_fav
            else get_icon("star", color="#E5E5EA", size=12)
        )
        self.btn_favorite.setToolTip("Remover dos Favoritos" if is_fav else "Favoritar")
        self.btn_favorite.setVisible(is_fav or self._hovered)
        self.btn_favorite.blockSignals(False)

    def _on_favorite_clicked(self) -> None:
        new_state = not bool(self.item.get("is_favorite", 0))
        self.set_favorite_visual(new_state)
        self.favorite_toggled.emit(self.item, new_state)

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:
        self._hovered = True
        self.btn_favorite.setVisible(True)
        super().enterEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        self._hovered = False
        self.btn_favorite.setVisible(bool(self.item.get("is_favorite", 0)))
        super().leaveEvent(event)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self.drag_start_pos = event.position().toPoint()
            is_ctrl = bool(event.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier)
            is_shift = bool(event.modifiers() & QtCore.Qt.KeyboardModifier.ShiftModifier)
            # If item is already selected and no modifier, defer single click to release so drag works
            if self.is_selected and not is_ctrl and not is_shift:
                self._defer_click_on_release = True
            else:
                self._defer_click_on_release = False
                self.clicked.emit(self.item, is_ctrl, is_shift)
            event.accept()
            return
        super().mousePressEvent(event)

    def contextMenuEvent(self, event: QtGui.QContextMenuEvent) -> None:
        self.context_menu_requested.emit(self.item, event.globalPos())
        event.accept()

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            is_ctrl = bool(event.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier)
            is_shift = bool(event.modifiers() & QtCore.Qt.KeyboardModifier.ShiftModifier)
            if self._defer_click_on_release and not is_ctrl and not is_shift and self.drag_start_pos is not None:
                if (event.position().toPoint() - self.drag_start_pos).manhattanLength() < QtWidgets.QApplication.startDragDistance():
                    self.clicked.emit(self.item, False, False)
            self._defer_click_on_release = False
            self.drag_start_pos = None
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if not (event.buttons() & QtCore.Qt.MouseButton.LeftButton) or not self.drag_start_pos:
            return

        if (event.position().toPoint() - self.drag_start_pos).manhattanLength() < QtWidgets.QApplication.startDragDistance():
            return

        # Start Drag: include all selected items
        drag = QtGui.QDrag(self)
        mime = QtCore.QMimeData()

        items_to_drag = [self.item]
        p = self.parent()
        while p:
            if hasattr(p, "get_selected_items"):
                selected = p.get_selected_items()
                if any(it.get("archive_key") == self.item.get("archive_key") for it in selected):
                    items_to_drag = selected
                break
            p = p.parent()

        mime.setData("application/x-gallerygrabber-items", json.dumps(items_to_drag).encode("utf-8"))
        drag.setMimeData(mime)
        drag.exec(QtCore.Qt.DropAction.MoveAction)

    def mouseDoubleClickEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self.double_clicked.emit(self.item)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class FolderExplorerWidget(QtWidgets.QWidget):
    folder_selected = QtCore.Signal(object)       # GalleryFolder
    folder_opened = QtCore.Signal(object)         # GalleryFolder
    folder_updated = QtCore.Signal(object)        # GalleryFolder
    media_item_selected = QtCore.Signal(dict)     # single item clicked
    media_item_opened = QtCore.Signal(list, int)  # items list, index
    subfolder_selected = QtCore.Signal(str)       # single subfolder clicked
    selection_cleared = QtCore.Signal()
    navigation_changed = QtCore.Signal(list)      # list of breadcrumbs labels
    gallery_rename_requested = QtCore.Signal(object)  # GalleryFolder
    gallery_delete_requested = QtCore.Signal(object)  # GalleryFolder
    gallery_delete_from_disk_requested = QtCore.Signal(object)  # GalleryFolder
    gallery_settings_requested = QtCore.Signal(object)  # GalleryFolder
    gallery_priority_changed = QtCore.Signal(object, str)  # GalleryFolder, priority
    download_requested = QtCore.Signal(object)          # GalleryFolder
    sync_tags_requested = QtCore.Signal(object)         # GalleryFolder
    folder_duplicates_requested = QtCore.Signal(object) # GalleryFolder
    folder_deselected = QtCore.Signal()
    add_folder_requested = QtCore.Signal()
    external_folders_dropped = QtCore.Signal(list)    # list[Path]
    external_files_dropped = QtCore.Signal(list)      # list[Path]
    library_refresh_requested = QtCore.Signal()
    open_library_dir_requested = QtCore.Signal()
    app_settings_requested = QtCore.Signal()
    duplicates_requested = QtCore.Signal()
    slideshow_requested = QtCore.Signal(list, str, int)  # items, order, interval_sec
    navigate_up_requested = QtCore.Signal()
    card_size_changed = QtCore.Signal(int)
    folder_card_size_changed = QtCore.Signal(int)

    def __init__(self, thread_pool: QtCore.QThreadPool, parent=None):
        super().__init__(parent)
        self.setObjectName("explorerCanvas")
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        self.setAcceptDrops(True)
        self.thread_pool = thread_pool
        self.clipboard = ClipboardManager.get_instance()

        self.current_folder: GalleryFolder | None = None
        self.current_rel_subfolder: str = ""       # e.g. "Favoritos"
        self._rendered_context: tuple[Path | None, str] = (None, "")
        self.view_mode: str = "real"
        self.current_search_query: str = ""
        self.last_clicked_key: str | None = None

        self.displayed_folders: list[GalleryFolder] = []
        self.folder_cards: list[FolderCard] = []
        self._folder_cover_cache: dict[tuple[Path, int, int], QtGui.QPixmap | None] = {}
        self._library_built_paths: list[Path] = []
        self._library_dirty: bool = True
        self._library_cols_built: int = 0
        self.selected_folder_paths: set[Path] = set()
        self._last_clicked_folder_path: Path | None = None
        self._slideshow_order: str = "current"
        self._slideshow_interval_sec: int = 5
        self._slideshow_basket: list[dict] = []
        self._slideshow_basket_keys: set[str] = set()
        self.add_folder_card: SkeletonFolderCard | None = None
        self.add_subfolder_card: SkeletonFolderCard | None = None
        self._compact_controls: bool = False
        self.displayed_items: list[dict] = []
        self.selected_archive_keys: set[str] = set()
        self.selected_subfolders: set[str] = set()
        self.media_cards: dict[str, MediaCard] = {}
        self._mounted_by_index: dict[int, MediaCard] = {}
        self._recycled_media_cards: list[MediaCard] = []
        self._visible_thumb_keys: set[str] = set()
        self._thumb_cache_pool = create_thumb_cache_thread_pool(self)
        self._thumb_lru: OrderedDict[tuple[Path, str, int, int], QtGui.QPixmap] = OrderedDict()
        self._thumb_lru_max: int = 450
        self.subfolder_cards: dict[str, RealSubfolderCard] = {}
        self.pending_thumbnails: set[str] = set()
        self.card_width: int = 180
        self.target_card_width: int = 180
        self._active_size_preset: str | None = "medium"
        self._use_trash: bool = True
        self.target_folder_card_width: int = FOLDER_CARD_WIDTH
        self._active_folder_size_preset: str | None = "medium"
        self._rendered_media_count: int = 0
        self._media_start_slot: int = 0
        self._thumb_cancel_event = threading.Event()
        self._rubber_band: QtWidgets.QRubberBand | None = None
        self._rb_origin: QtCore.QPoint | None = None
        self.empty_state_label: QtWidgets.QLabel | None = None
        self._active_archive_key_filter: set[str] | None = None
        self._active_archive_key_filter_label: str = ""
        self._sel_bar_anim: QtCore.QPropertyAnimation | None = None

        self._resize_timer = QtCore.QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(40)
        self._resize_timer.timeout.connect(self.realign_grid)

        self._visible_thumb_timer = QtCore.QTimer(self)
        self._visible_thumb_timer.setSingleShot(True)
        self._visible_thumb_timer.setInterval(25)
        self._visible_thumb_timer.timeout.connect(self._request_visible_thumbnails)

        self._thumb_paint_queue: deque[tuple[str, QtGui.QImage | str, tuple[Path, str, int, int] | None]] = deque()
        self._thumb_paint_timer = QtCore.QTimer(self)
        self._thumb_paint_timer.setInterval(16)
        self._thumb_paint_timer.timeout.connect(self._drain_thumb_paint_queue)

        self.setup_ui()

    @property
    def scroll(self) -> QtWidgets.QScrollArea:
        return self._folder_scroll if self.current_folder is not None else self._library_scroll

    @property
    def grid_container(self) -> QtWidgets.QWidget:
        return self._folder_container if self.current_folder is not None else self._library_container

    @property
    def _grid_outer_layout(self) -> QtWidgets.QVBoxLayout:
        return self._folder_outer_layout if self.current_folder is not None else self._library_outer_layout

    @property
    def flow_layout(self) -> QtWidgets.QGridLayout:
        return self._folder_flow_layout if self.current_folder is not None else self._library_flow_layout

    @property
    def selected_keys(self) -> set[str]:
        return self.selected_archive_keys

    def setup_ui(self) -> None:
        root_layout = QtWidgets.QVBoxLayout(self)
        root_layout.setContentsMargins(16, 12, 16, 0)
        root_layout.setSpacing(10)

        # Library Root Size Controls Bar (visible when browsing folders at home)
        self.library_size_bar = QtWidgets.QFrame(self)
        self.library_size_bar.setObjectName("controlsBar")
        self.library_size_bar.setFixedHeight(40)
        lib_bar_layout = QtWidgets.QHBoxLayout(self.library_size_bar)
        lib_bar_layout.setContentsMargins(12, 0, 12, 0)
        lib_bar_layout.setSpacing(6)

        self.lbl_library_size_hint = QtWidgets.QLabel("Pastas da Biblioteca", self.library_size_bar)
        self.lbl_library_size_hint.setObjectName("mutedLabel")
        lib_bar_layout.addWidget(self.lbl_library_size_hint)
        lib_bar_layout.addStretch()

        self.lbl_folder_size = QtWidgets.QLabel("Tamanho:", self.library_size_bar)
        self.lbl_folder_size.setObjectName("mutedLabel")
        lib_bar_layout.addWidget(self.lbl_folder_size)

        self.btn_folder_size_small = QtWidgets.QPushButton("P", self.library_size_bar)
        self.btn_folder_size_medium = QtWidgets.QPushButton("M", self.library_size_bar)
        self.btn_folder_size_large = QtWidgets.QPushButton("G", self.library_size_bar)
        self._folder_size_preset_buttons: dict[str, QtWidgets.QPushButton] = {
            "small": self.btn_folder_size_small,
            "medium": self.btn_folder_size_medium,
            "large": self.btn_folder_size_large,
        }
        folder_preset_tips = {
            "small": "Pastas Pequenas (atalho: Ctrl+Scroll)",
            "medium": "Pastas Médias (atalho: Ctrl+Scroll)",
            "large": "Pastas Grandes (atalho: Ctrl+Scroll)",
        }
        for key, btn in self._folder_size_preset_buttons.items():
            btn.setObjectName("sizePresetBtn")
            btn.setCheckable(True)
            btn.setChecked(key == "medium")
            btn.setFixedSize(30, 28)
            btn.setToolTip(folder_preset_tips[key])
            btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked=False, k=key: self.set_folder_size_preset(k))
            lib_bar_layout.addWidget(btn)

        self.library_size_bar.setVisible(False)
        root_layout.addWidget(self.library_size_bar)

        # In-Folder Navigation & Mode Controls Toolbar
        self.controls_bar = QtWidgets.QFrame(self)
        self.controls_bar.setObjectName("controlsBar")
        self.controls_bar.setFixedHeight(46)
        bar_layout = QtWidgets.QHBoxLayout(self.controls_bar)
        bar_layout.setContentsMargins(10, 0, 10, 0)
        bar_layout.setSpacing(8)

        # Sort Dropdown
        self.lbl_sort = QtWidgets.QLabel("Ordenar:", self.controls_bar)
        self.lbl_sort.setObjectName("mutedLabel")
        bar_layout.addWidget(self.lbl_sort)

        self.combo_sort = QtWidgets.QComboBox(self.controls_bar)
        self.combo_sort.setMinimumWidth(112)
        self.combo_sort.addItem("Mais Recente", "date_desc")
        self.combo_sort.addItem("Mais Antigo", "date_asc")
        self.combo_sort.addItem("Nome (A-Z)", "name_asc")
        self.combo_sort.addItem("Nome (Z-A)", "name_desc")
        self.combo_sort.addItem("Maior Tamanho", "size_desc")
        self.combo_sort.addItem("Menor Tamanho", "size_asc")
        self.combo_sort.addItem("Formato (A-Z)", "ext_asc")
        self.combo_sort.currentIndexChanged.connect(lambda: self.refresh())
        bar_layout.addWidget(self.combo_sort)

        # Filter Dropdown
        self.lbl_filter = QtWidgets.QLabel("Filtrar:", self.controls_bar)
        self.lbl_filter.setObjectName("mutedLabel")
        bar_layout.addWidget(self.lbl_filter)

        self.combo_filter_type = QtWidgets.QComboBox(self.controls_bar)
        self.combo_filter_type.setMinimumWidth(122)
        self.combo_filter_type.addItem("Todos os Formatos", "all")
        self.combo_filter_type.addItem("Imagens", "image")
        self.combo_filter_type.addItem("GIFs", "gif")
        self.combo_filter_type.addItem("Vídeos", "video")
        self.combo_filter_type.addItem("Favoritos", "favorites")
        self.combo_filter_type.currentIndexChanged.connect(lambda: self.refresh())
        bar_layout.addWidget(self.combo_filter_type)

        self.combo_filter_size = QtWidgets.QComboBox(self.controls_bar)
        self.combo_filter_size.setMinimumWidth(118)
        self.combo_filter_size.addItem("Qualquer tamanho", "all")
        self.combo_filter_size.addItem("< 1 MB", "lt1m")
        self.combo_filter_size.addItem("1–10 MB", "1_10m")
        self.combo_filter_size.addItem("> 10 MB", "gt10m")
        self.combo_filter_size.addItem("> 50 MB", "gt50m")
        self.combo_filter_size.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.combo_filter_size.setToolTip("Filtrar arquivos por tamanho em disco")
        self.combo_filter_size.currentIndexChanged.connect(lambda: self.refresh())
        bar_layout.addWidget(self.combo_filter_size)

        # Icon size presets (P / M / G) + hidden legacy zoom slider (zoom also via Ctrl+Scroll)
        self.lbl_size = QtWidgets.QLabel("Tamanho:", self.controls_bar)
        self.lbl_size.setObjectName("mutedLabel")
        bar_layout.addWidget(self.lbl_size)

        self.btn_size_small = QtWidgets.QPushButton("P", self.controls_bar)
        self.btn_size_medium = QtWidgets.QPushButton("M", self.controls_bar)
        self.btn_size_large = QtWidgets.QPushButton("G", self.controls_bar)
        self._size_preset_buttons: dict[str, QtWidgets.QPushButton] = {
            "small": self.btn_size_small,
            "medium": self.btn_size_medium,
            "large": self.btn_size_large,
        }
        preset_tips = {
            "small": "Ícones Pequenos (atalho: Ctrl+Scroll)",
            "medium": "Ícones Médios (atalho: Ctrl+Scroll)",
            "large": "Ícones Grandes (atalho: Ctrl+Scroll)",
        }
        for key, btn in self._size_preset_buttons.items():
            btn.setObjectName("sizePresetBtn")
            btn.setCheckable(True)
            btn.setChecked(key == "medium")
            btn.setFixedSize(30, 28)
            btn.setToolTip(preset_tips[key])
            btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked=False, k=key: self.set_size_preset(k))
            bar_layout.addWidget(btn)

        self.lbl_zoom = QtWidgets.QLabel(self.controls_bar)
        self.lbl_zoom.setPixmap(get_pixmap("zoom_in", size=15))
        self.lbl_zoom.setObjectName("mutedLabel")
        self.lbl_zoom.setVisible(False)

        self.slider_card_size = QtWidgets.QSlider(QtCore.Qt.Orientation.Horizontal, self.controls_bar)
        self.slider_card_size.setRange(120, 320)
        self.slider_card_size.setValue(self.card_width)
        self.slider_card_size.setFixedWidth(92)
        self.slider_card_size.setVisible(False)
        self.slider_card_size.valueChanged.connect(lambda v: self.set_card_size(v, from_preset=False))

        bar_layout.addStretch()

        # Quick folder download & settings triggers directly in the toolbar
        self.btn_folder_download = QtWidgets.QPushButton("Baixar", self.controls_bar)
        self.btn_folder_download.setIcon(get_icon("download", color="#FFFFFF"))
        self.btn_folder_download.setObjectName("primaryButton")
        self.btn_folder_download.setToolTip("Baixar conteúdos desta pasta")
        self.btn_folder_download.clicked.connect(
            lambda: self.current_folder and self.download_requested.emit(self.current_folder)
        )
        bar_layout.addWidget(self.btn_folder_download)

        self.btn_folder_settings = QtWidgets.QPushButton("Configurar", self.controls_bar)
        self.btn_folder_settings.setIcon(get_icon("settings"))
        self.btn_folder_settings.setToolTip("Configurações e links desta pasta")
        self.btn_folder_settings.clicked.connect(
            lambda: self.current_folder and self.gallery_settings_requested.emit(self.current_folder)
        )
        bar_layout.addWidget(self.btn_folder_settings)

        self.btn_folder_sync_tags = QtWidgets.QPushButton("Importar Tags", self.controls_bar)
        self.btn_folder_sync_tags.setIcon(get_icon("tag"))
        self.btn_folder_sync_tags.setToolTip(
            "Buscar e salvar tags em inglês dos sites para os arquivos já baixados"
        )
        self.btn_folder_sync_tags.clicked.connect(
            lambda: self.current_folder and self.sync_tags_requested.emit(self.current_folder)
        )
        bar_layout.addWidget(self.btn_folder_sync_tags)

        self.btn_folder_duplicates = QtWidgets.QPushButton("Duplicatas", self.controls_bar)
        self.btn_folder_duplicates.setIcon(get_icon("copy"))
        self.btn_folder_duplicates.setToolTip("Detectar mídias duplicadas nesta pasta")
        self.btn_folder_duplicates.clicked.connect(
            lambda: self.current_folder and self.folder_duplicates_requested.emit(self.current_folder)
        )
        bar_layout.addWidget(self.btn_folder_duplicates)

        # Action Buttons (New Subfolder replaced by SkeletonFolderCard; kept hidden for compatibility)
        self.btn_new_subfolder = QtWidgets.QPushButton("Nova Subpasta", self.controls_bar)
        self.btn_new_subfolder.setIcon(get_icon("folder_plus"))
        self.btn_new_subfolder.setToolTip("Criar Nova Subpasta")
        self.btn_new_subfolder.clicked.connect(self.prompt_create_subfolder)
        self.btn_new_subfolder.setVisible(False)
        bar_layout.addWidget(self.btn_new_subfolder)

        # Internal instances retained for clipboard actions
        self.btn_cut = QtWidgets.QPushButton(self)
        self.btn_cut.setVisible(False)
        self.btn_cut.clicked.connect(self.action_cut)
        self.btn_copy = QtWidgets.QPushButton(self)
        self.btn_copy.setVisible(False)
        self.btn_copy.clicked.connect(self.action_copy)
        self.btn_paste = QtWidgets.QPushButton(self)
        self.btn_paste.setVisible(False)
        self.btn_paste.clicked.connect(self.action_paste)

        self.btn_delete = QtWidgets.QPushButton("Excluir", self.controls_bar)
        self.btn_delete.setIcon(get_icon("trash", color="#FEF2F2"))
        self.btn_delete.setObjectName("dangerButton")
        self.btn_delete.setToolTip("Excluir Selecionados (Del)")
        self.btn_delete.clicked.connect(self.action_delete)
        bar_layout.addWidget(self.btn_delete)
        for ctrl in (
            self.combo_sort,
            self.combo_filter_type,
            self.slider_card_size,
            self.btn_folder_download,
            self.btn_folder_settings,
            self.btn_folder_sync_tags,
            self.btn_folder_duplicates,
            self.btn_new_subfolder,
            self.btn_delete,
        ):
            ctrl.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self._update_delete_button_state()

        self.controls_bar.setVisible(False)
        root_layout.addWidget(self.controls_bar)

        # Inline non-blocking clipboard status banner (Copy / Cut visual feedback like system file explorer)
        self.clipboard_banner = QtWidgets.QFrame(self)
        self.clipboard_banner.setObjectName("controlsBar")
        self.clipboard_banner.setFixedHeight(36)
        self.clipboard_banner.setVisible(False)
        cb_layout = QtWidgets.QHBoxLayout(self.clipboard_banner)
        cb_layout.setContentsMargins(12, 4, 12, 4)
        cb_layout.setSpacing(8)

        self.lbl_clipboard_icon = QtWidgets.QLabel(self.clipboard_banner)
        cb_layout.addWidget(self.lbl_clipboard_icon)

        self.lbl_clipboard_status = QtWidgets.QLabel("", self.clipboard_banner)
        self.lbl_clipboard_status.setObjectName("mediaTitle")
        cb_layout.addWidget(self.lbl_clipboard_status, stretch=1)

        self.btn_clipboard_paste = QtWidgets.QPushButton("Colar aqui", self.clipboard_banner)
        self.btn_clipboard_paste.setObjectName("ghostButton")
        self.btn_clipboard_paste.setIcon(get_icon("clipboard", size=13))
        self.btn_clipboard_paste.setFixedHeight(26)
        self.btn_clipboard_paste.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_clipboard_paste.clicked.connect(self.action_paste)
        cb_layout.addWidget(self.btn_clipboard_paste)

        self.btn_clipboard_clear = QtWidgets.QPushButton("Cancelar", self.clipboard_banner)
        self.btn_clipboard_clear.setObjectName("ghostButton")
        self.btn_clipboard_clear.setIcon(get_icon("close", size=13))
        self.btn_clipboard_clear.setFixedHeight(26)
        self.btn_clipboard_clear.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_clipboard_clear.clicked.connect(self.action_clear_clipboard)
        cb_layout.addWidget(self.btn_clipboard_clear)
        root_layout.addWidget(self.clipboard_banner)

        # Retroactive Tag-Filter Preview Banner (hidden by default)
        self._tag_filter_banner = QtWidgets.QFrame(self)
        self._tag_filter_banner.setObjectName("tagFilterBanner")
        self._tag_filter_banner.setVisible(False)
        tfb_layout = QtWidgets.QHBoxLayout(self._tag_filter_banner)
        tfb_layout.setContentsMargins(12, 6, 12, 6)
        tfb_layout.setSpacing(8)
        self._lbl_tag_filter_banner = QtWidgets.QLabel("", self._tag_filter_banner)
        self._lbl_tag_filter_banner.setWordWrap(True)
        tfb_layout.addWidget(self._lbl_tag_filter_banner, stretch=1)
        self._btn_clear_tag_filter_banner = QtWidgets.QPushButton("Limpar filtro", self._tag_filter_banner)
        self._btn_clear_tag_filter_banner.setObjectName("ghostButton")
        self._btn_clear_tag_filter_banner.setFixedHeight(26)
        self._btn_clear_tag_filter_banner.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self._btn_clear_tag_filter_banner.clicked.connect(self.clear_archive_key_filter)
        tfb_layout.addWidget(self._btn_clear_tag_filter_banner)
        root_layout.addWidget(self._tag_filter_banner)

        # Dual-page stack: Page 0 = persistent Library Home, Page 1 = virtualized Folder media grid
        self._view_stack = QtWidgets.QStackedWidget(self)

        self._library_scroll = QtWidgets.QScrollArea(self._view_stack)
        self._library_scroll.setObjectName("transparentScroll")
        self._library_scroll.setWidgetResizable(True)
        self._library_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self._library_scroll.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self._library_scroll.customContextMenuRequested.connect(self.show_context_menu)
        self._init_library_grid_container()
        self._library_scroll.viewport().installEventFilter(self)
        self._view_stack.addWidget(self._library_scroll)

        self._folder_scroll = QtWidgets.QScrollArea(self._view_stack)
        self._folder_scroll.setObjectName("transparentScroll")
        self._folder_scroll.setWidgetResizable(True)
        self._folder_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self._folder_scroll.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self._folder_scroll.customContextMenuRequested.connect(self.show_context_menu)
        self._init_folder_grid_container()
        self._folder_scroll.viewport().installEventFilter(self)
        self._folder_scroll.verticalScrollBar().valueChanged.connect(self._on_scroll_value_changed)
        self._view_stack.addWidget(self._folder_scroll)

        self._view_stack.setCurrentIndex(0)
        root_layout.addWidget(self._view_stack, stretch=1)

        # Floating Centered Selection & Ephemeral Slideshow Pill Island
        self.selection_bar = QtWidgets.QFrame(self)
        self.selection_bar.setObjectName("selectionActionBar")
        self.selection_bar.setFixedHeight(40)
        self.selection_bar.setVisible(False)
        sel_shadow = QtWidgets.QGraphicsDropShadowEffect(self.selection_bar)
        sel_shadow.setBlurRadius(22)
        sel_shadow.setOffset(0, 6)
        sel_shadow.setColor(QtGui.QColor(0, 0, 0, 130))
        self.selection_bar.setGraphicsEffect(sel_shadow)

        sel_layout = QtWidgets.QHBoxLayout(self.selection_bar)
        sel_layout.setContentsMargins(10, 0, 8, 0)
        sel_layout.setSpacing(6)

        self.lbl_selection_summary = QtWidgets.QLabel("", self.selection_bar)
        self.lbl_selection_summary.setObjectName("selectionSummaryPill")
        sel_layout.addWidget(self.lbl_selection_summary)

        sel_divider = QtWidgets.QFrame(self.selection_bar)
        sel_divider.setObjectName("headerDivider")
        sel_divider.setFixedSize(1, 18)
        sel_layout.addWidget(sel_divider)

        self.btn_sel_play = QtWidgets.QPushButton("Slideshow", self.selection_bar)
        self.btn_sel_play.setObjectName("selectionPrimaryBtn")
        self.btn_sel_play.setIcon(get_icon("play", color="#FFFFFF", size=13))
        self.btn_sel_play.setFixedHeight(28)
        self.btn_sel_play.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_sel_play.setToolTip("Reproduzir seleção em slideshow (imagens, GIFs e vídeos)")
        self.btn_sel_play.clicked.connect(lambda: self._play_current_selection())
        sel_layout.addWidget(self.btn_sel_play)

        self.btn_sel_shuffle = QtWidgets.QPushButton("Aleatório", self.selection_bar)
        self.btn_sel_shuffle.setObjectName("selectionGhostBtn")
        self.btn_sel_shuffle.setIcon(get_icon("shuffle", size=13))
        self.btn_sel_shuffle.setFixedHeight(28)
        self.btn_sel_shuffle.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_sel_shuffle.setToolTip("Reproduzir seleção em modo aleatório")
        self.btn_sel_shuffle.clicked.connect(lambda: self._play_current_selection(order_override="random"))
        sel_layout.addWidget(self.btn_sel_shuffle)

        self.btn_sel_options = QtWidgets.QPushButton("Opções", self.selection_bar)
        self.btn_sel_options.setObjectName("selectionGhostBtn")
        self.btn_sel_options.setIcon(get_icon("settings", size=13))
        self.btn_sel_options.setFixedHeight(28)
        self.btn_sel_options.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_sel_options.setToolTip("Escolher ordem e tempo por imagem")
        self.btn_sel_options.clicked.connect(self._show_selection_options_menu)
        sel_layout.addWidget(self.btn_sel_options)

        self.btn_sel_basket_add = QtWidgets.QPushButton("Juntar", self.selection_bar)
        self.btn_sel_basket_add.setObjectName("selectionGhostBtn")
        self.btn_sel_basket_add.setIcon(get_icon("plus", size=13))
        self.btn_sel_basket_add.setFixedHeight(28)
        self.btn_sel_basket_add.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_sel_basket_add.setToolTip("Juntar seleção na fila temporária para combinar com outras pastas")
        self.btn_sel_basket_add.clicked.connect(self.add_current_selection_to_basket)
        sel_layout.addWidget(self.btn_sel_basket_add)

        self.btn_sel_basket_play = QtWidgets.QPushButton("Tocar Fila (0)", self.selection_bar)
        self.btn_sel_basket_play.setObjectName("selectionGhostBtn")
        self.btn_sel_basket_play.setIcon(get_icon("layers", size=13))
        self.btn_sel_basket_play.setFixedHeight(28)
        self.btn_sel_basket_play.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_sel_basket_play.setToolTip("Reproduzir todos os itens reunidos na fila temporária")
        self.btn_sel_basket_play.setVisible(False)
        self.btn_sel_basket_play.clicked.connect(lambda: self.play_basket())
        sel_layout.addWidget(self.btn_sel_basket_play)

        self.btn_sel_clear = QtWidgets.QPushButton(self.selection_bar)
        self.btn_sel_clear.setObjectName("selectionCloseBtn")
        self.btn_sel_clear.setIcon(get_icon("close", size=13))
        self.btn_sel_clear.setFixedSize(26, 26)
        self.btn_sel_clear.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_sel_clear.setToolTip("Limpar seleção")
        self.btn_sel_clear.clicked.connect(self._on_selection_bar_clear_clicked)
        sel_layout.addWidget(self.btn_sel_clear)

    def set_view_mode(self, mode: str) -> None:
        self.view_mode = mode
        self.active_virtual_folder = None
        self.refresh()

    def set_sort_mode(self, sort_mode: str) -> None:
        idx = self.combo_sort.findData(sort_mode)
        if idx >= 0:
            self.combo_sort.setCurrentIndex(idx)
        else:
            self.refresh()

    def set_filter_type(self, filter_type: str) -> None:
        idx = self.combo_filter_type.findData(filter_type)
        if idx >= 0:
            self.combo_filter_type.setCurrentIndex(idx)
        else:
            self.refresh()

    def _grid_horizontal_spacing(self) -> int:
        h_sp = self.flow_layout.horizontalSpacing()
        if h_sp >= 0:
            return h_sp
        sp = self.flow_layout.spacing()
        return sp if sp >= 0 else 14

    def _compute_grid_metrics(self) -> tuple[int, int]:
        viewport_w = self.scroll.viewport().width()
        spacing = self._grid_horizontal_spacing()
        avail = viewport_w - 18
        target = max(120, min(320, int(self.target_card_width)))
        if viewport_w <= 0 or avail <= 240:
            return 4, target
        cols = max(1, (avail + spacing) // (target + spacing))
        fitted = max(120, min(360, (avail - (cols - 1) * spacing) // cols))
        return cols, fitted

    def _compute_folder_grid_metrics(self) -> tuple[int, int]:
        viewport_w = self.scroll.viewport().width()
        spacing = self._grid_horizontal_spacing()
        avail = viewport_w - 18
        target = max(150, min(360, int(self.target_folder_card_width)))
        if viewport_w <= 0 or avail <= 260:
            return 4, target
        cols = max(1, (avail + spacing) // (target + spacing))
        fitted = max(150, min(380, (avail - (cols - 1) * spacing) // cols))
        return cols, fitted

    def get_folder_columns_count(self) -> int:
        return self._compute_folder_grid_metrics()[0]

    def get_columns_count(self) -> int:
        cols, _fitted = self._compute_grid_metrics()
        return cols

    def set_folder_size_preset(self, preset_key: str) -> None:
        if preset_key not in FOLDER_SIZE_PRESETS:
            return
        self._active_folder_size_preset = preset_key
        if hasattr(self, "_folder_size_preset_buttons"):
            for k, btn in self._folder_size_preset_buttons.items():
                btn.blockSignals(True)
                btn.setChecked(k == preset_key)
                btn.blockSignals(False)
        self.set_folder_card_size(FOLDER_SIZE_PRESETS[preset_key], from_preset=True)

    def set_folder_card_size(self, width: int, from_preset: bool = False) -> None:
        clamped = max(150, min(360, int(width)))
        self.target_folder_card_width = clamped
        if not from_preset:
            matched_preset = next((k for k, v in FOLDER_SIZE_PRESETS.items() if v == clamped), None)
            self._active_folder_size_preset = matched_preset
            if hasattr(self, "_folder_size_preset_buttons"):
                for k, btn in self._folder_size_preset_buttons.items():
                    btn.blockSignals(True)
                    btn.setChecked(k == matched_preset)
                    btn.blockSignals(False)
        self.folder_card_size_changed.emit(clamped)
        if self.current_folder is None:
            self.realign_grid()

    def set_size_preset(self, preset_key: str) -> None:
        if preset_key not in ICON_SIZE_PRESETS:
            return
        self._active_size_preset = preset_key
        for k, btn in self._size_preset_buttons.items():
            btn.blockSignals(True)
            btn.setChecked(k == preset_key)
            btn.blockSignals(False)
        self.set_card_size(ICON_SIZE_PRESETS[preset_key], from_preset=True)

    def set_card_size(self, width: int, from_preset: bool = False, emit_signal: bool = True) -> None:
        clamped = max(120, min(320, int(width)))
        self.target_card_width = clamped
        if not from_preset:
            matched_preset = next((k for k, v in ICON_SIZE_PRESETS.items() if v == clamped), None)
            self._active_size_preset = matched_preset
            if hasattr(self, "_size_preset_buttons"):
                for k, btn in self._size_preset_buttons.items():
                    btn.blockSignals(True)
                    btn.setChecked(k == matched_preset)
                    btn.blockSignals(False)
        if hasattr(self, "slider_card_size") and self.slider_card_size.value() != clamped:
            self.slider_card_size.blockSignals(True)
            self.slider_card_size.setValue(clamped)
            self.slider_card_size.blockSignals(False)
        if emit_signal:
            self.card_size_changed.emit(clamped)
        if self.current_folder is not None:
            self.realign_grid()

    def _grid_vertical_spacing(self) -> int:
        v_sp = self.flow_layout.verticalSpacing()
        if v_sp >= 0:
            return v_sp
        sp = self.flow_layout.spacing()
        return sp if sp >= 0 else 14

    def _compute_rows_height(self, total_slots: int, sub_count: int, has_media: bool, cols: int) -> int:
        if total_slots <= 0 or cols <= 0:
            return 0
        total_rows = (total_slots + cols - 1) // cols
        spacing = self._grid_vertical_spacing()
        card_height = int(self.card_width * 1.16)
        if not has_media:
            sub_only_rows = total_rows
        elif sub_count <= 0:
            sub_only_rows = 0
        else:
            sub_only_rows = sub_count // cols
        media_rows = max(0, total_rows - sub_only_rows)
        sub_row_height = RealSubfolderCard.height_for_width(self.card_width)
        row0_extra = (
            max(0, card_height - sub_row_height)
            if (sub_only_rows >= 1 and getattr(self, "add_subfolder_card", None) is not None)
            else 0
        )
        return (sub_only_rows * sub_row_height) + row0_extra + (media_rows * card_height) + max(0, total_rows - 1) * spacing

    def _sub_only_rows_offset(self, cols: int) -> tuple[int, int, int]:
        sub_count = len(self.subfolder_cards) + (1 if self.add_subfolder_card else 0)
        if sub_count <= 0 or cols <= 0:
            return 0, 0, 0
        sub_only_rows = sub_count // cols
        sub_row_h = RealSubfolderCard.height_for_width(self.card_width)
        card_h = int(self.card_width * 1.16)
        row0_extra = (
            max(0, card_h - sub_row_h)
            if (sub_only_rows >= 1 and self.add_subfolder_card is not None)
            else 0
        )
        spacing = self._grid_vertical_spacing()
        sub_offset = sub_only_rows * (sub_row_h + spacing) + row0_extra
        return sub_count, sub_only_rows, sub_offset

    def _media_slot_geometry(self, media_idx: int, cols: int) -> tuple[int, int]:
        h_sp = self._grid_horizontal_spacing()
        v_sp = self._grid_vertical_spacing()
        card_h = int(self.card_width * 1.16)
        sub_count, sub_only_rows, sub_offset = self._sub_only_rows_offset(cols)
        slot_idx = sub_count + media_idx
        grid_row = slot_idx // cols
        grid_col = slot_idx % cols
        x = grid_col * (self.card_width + h_sp)
        y = sub_offset + ((grid_row - sub_only_rows) * (card_h + v_sp))
        return x, y

    def _compute_total_grid_height(self, cols: int | None = None) -> int:
        if not self.current_folder:
            return 0
        cols = max(1, cols or self.get_columns_count())
        sub_count = len(self.subfolder_cards) + (1 if self.add_subfolder_card else 0)
        media_count = len(self.displayed_items)
        return self._compute_rows_height(sub_count + media_count, sub_count, media_count > 0, cols)

    def _update_virtual_grid_height(self, cols: int | None = None) -> None:
        self._folder_container.setMinimumHeight(self._compute_total_grid_height(cols=cols))

    def _update_controls_bar_density(self) -> None:
        if not hasattr(self, "controls_bar"):
            return
        avail_w = self.controls_bar.width() or self.width()
        compact = self.isVisible() and avail_w > 0 and avail_w < 780
        self._compact_controls = compact
        if hasattr(self, "lbl_sort"):
            self.lbl_sort.setVisible(not compact)
        if hasattr(self, "lbl_filter"):
            self.lbl_filter.setVisible(not compact)
        if hasattr(self, "lbl_size"):
            self.lbl_size.setVisible(not compact)
        if hasattr(self, "btn_folder_download"):
            self.btn_folder_download.setText("" if compact else "Baixar")
        if hasattr(self, "btn_folder_settings"):
            self.btn_folder_settings.setText("" if compact else "Configurar")
        if hasattr(self, "btn_folder_sync_tags"):
            self.btn_folder_sync_tags.setText("" if compact else "Importar Tags")
        if hasattr(self, "btn_folder_duplicates"):
            self.btn_folder_duplicates.setText("" if compact else "Duplicatas")
        self._update_delete_button_state()

    def refresh_theme(self) -> None:
        self.btn_folder_download.setIcon(get_icon("download", color="#FFFFFF"))
        self.btn_folder_settings.setIcon(get_icon("settings"))
        self.btn_folder_sync_tags.setIcon(get_icon("tag"))
        self.btn_folder_duplicates.setIcon(get_icon("copy"))
        self.btn_new_subfolder.setIcon(get_icon("folder_plus"))
        self.btn_delete.setIcon(get_icon("trash", color="#FEF2F2"))
        self.lbl_zoom.setPixmap(get_pixmap("zoom_in", size=15))
        for card in self.folder_cards:
            card.cover_canvas.update()
        if self.add_folder_card:
            self.add_folder_card.cover_canvas.update()
        if self.add_subfolder_card:
            self.add_subfolder_card.cover_canvas.update()
        for scard in self.subfolder_cards.values():
            scard.refresh_theme()
        if hasattr(self, "btn_sel_play"):
            self.btn_sel_play.setIcon(get_icon("play", color="#FFFFFF", size=13))
            self.btn_sel_shuffle.setIcon(get_icon("shuffle", size=13))
            self.btn_sel_options.setIcon(get_icon("settings", size=13))
            self.btn_sel_basket_add.setIcon(get_icon("plus", size=13))
            self.btn_sel_basket_play.setIcon(get_icon("layers", size=13))
            self.btn_sel_clear.setIcon(get_icon("close", size=13))
        self.grid_container.update()

    def _init_library_grid_container(self) -> None:
        self._library_container = QtWidgets.QWidget()
        self._library_outer_layout = QtWidgets.QVBoxLayout(self._library_container)
        self._library_outer_layout.setContentsMargins(0, 0, 0, 14)
        self._library_outer_layout.setSpacing(12)

        self._library_flow_layout = QtWidgets.QGridLayout()
        self._library_flow_layout.setContentsMargins(0, 0, 0, 0)
        self._library_flow_layout.setSpacing(14)
        self._library_flow_layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop | QtCore.Qt.AlignmentFlag.AlignLeft)
        self._library_outer_layout.addLayout(self._library_flow_layout)

        self._library_scroll.setWidget(self._library_container)
        self._library_container.installEventFilter(self)

    def _init_folder_grid_container(self) -> None:
        self._folder_container = QtWidgets.QWidget()
        self._folder_outer_layout = QtWidgets.QVBoxLayout(self._folder_container)
        self._folder_outer_layout.setContentsMargins(0, 0, 0, 14)
        self._folder_outer_layout.setSpacing(12)

        self._folder_flow_layout = QtWidgets.QGridLayout()
        self._folder_flow_layout.setContentsMargins(0, 0, 0, 0)
        self._folder_flow_layout.setSpacing(14)
        self._folder_flow_layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop | QtCore.Qt.AlignmentFlag.AlignLeft)
        self._folder_outer_layout.addLayout(self._folder_flow_layout)

        self._folder_scroll.setWidget(self._folder_container)
        self._folder_container.installEventFilter(self)

    def invalidate_library_cache(self, folder: GalleryFolder | None = None) -> None:
        """Marks persistent Library Home dirty, or refreshes a single mounted FolderCard in place."""
        if folder is not None:
            target_path = folder.path.resolve()
            for fcard in self.folder_cards:
                if fcard.folder.path.resolve() == target_path:
                    fcard.refresh_stats_and_cover()
                    return
        self._library_dirty = True

    def _clear_empty_state_label(self) -> None:
        if self.empty_state_label is not None:
            self._grid_outer_layout.removeWidget(self.empty_state_label)
            self.empty_state_label.hide()
            self.empty_state_label.setParent(None)
            self.empty_state_label.deleteLater()
            self.empty_state_label = None

    def _show_empty_state_label(self, search_query: str | None = None) -> None:
        self._clear_empty_state_label()
        has_filters = bool(
            (search_query if search_query is not None else self.current_search_query)
            or self.combo_filter_type.currentData() != "all"
            or (hasattr(self, "combo_filter_size") and self.combo_filter_size.currentData() != "all")
        )
        empty_msg = (
            "Nenhum item encontrado para os filtros atuais."
            if has_filters
            else "Esta pasta ainda está vazia.\nClique em Configurar para adicionar links e Baixar."
        )
        self.empty_state_label = QtWidgets.QLabel(empty_msg, self.grid_container)
        self.empty_state_label.setObjectName("subtitleLabel")
        self.empty_state_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.empty_state_label.setWordWrap(True)
        self.empty_state_label.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Expanding,
        )
        self.empty_state_label.setMinimumHeight(180)
        self._grid_outer_layout.addWidget(self.empty_state_label, stretch=1)

    def _update_delete_button_state(self) -> None:
        if hasattr(self, "btn_delete"):
            count = len(self.selected_archive_keys) + len(self.selected_subfolders)
            self.btn_delete.setEnabled(count > 0)
            if self._compact_controls:
                self.btn_delete.setText(f"{count}" if count > 0 else "")
            else:
                self.btn_delete.setText(f"Excluir ({count})" if count > 0 else "Excluir")
        self._update_selection_action_bar()

    def get_selected_folders(self) -> list[GalleryFolder]:
        return [f for f in self.displayed_folders if f.path.resolve() in self.selected_folder_paths]

    def _has_active_selection(self) -> bool:
        if self.current_folder is None:
            return bool(self.selected_folder_paths)
        return bool(self.selected_archive_keys or self.selected_subfolders)

    def _position_selection_bar(self, animate: bool = False) -> None:
        if not hasattr(self, "selection_bar"):
            return
        self.selection_bar.adjustSize()
        avail_w = max(240, self.width() - 28)
        w = min(max(self.selection_bar.sizeHint().width(), 220), avail_w)
        h = 40
        x = max(14, (self.width() - w) // 2)
        y = max(8, self.height() - h - 14)

        if self._sel_bar_anim is not None:
            try:
                self._sel_bar_anim.stop()
                self._sel_bar_anim.deleteLater()
            except RuntimeError:
                pass
            self._sel_bar_anim = None

        self.selection_bar.setGeometry(x, y, w, h)
        self.selection_bar.raise_()

        if animate and self.width() > 0 and self.height() > 0:
            anim = QtCore.QPropertyAnimation(self.selection_bar, b"pos", self)
            anim.setDuration(140)
            anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
            anim.setStartValue(QtCore.QPoint(x, y + 8))
            anim.setEndValue(QtCore.QPoint(x, y))
            self._sel_bar_anim = anim
            anim.start()

    def _update_selection_action_bar(self) -> None:
        if not hasattr(self, "selection_bar"):
            return
        was_visible = self.selection_bar.isVisible()
        folder_cnt = len(self.selected_folder_paths) if self.current_folder is None else 0
        sub_cnt = len(self.selected_subfolders) if self.current_folder is not None else 0
        file_cnt = len(self.selected_archive_keys) if self.current_folder is not None else 0
        basket_cnt = len(self._slideshow_basket)

        has_sel = (folder_cnt + sub_cnt + file_cnt) > 0
        should_show = has_sel or basket_cnt > 0

        parts: list[str] = []
        if folder_cnt > 0:
            parts.append("1 pasta selecionada" if folder_cnt == 1 else f"{folder_cnt} pastas selecionadas")
        if sub_cnt > 0:
            parts.append("1 subpasta" if sub_cnt == 1 else f"{sub_cnt} subpastas")
        if file_cnt > 0:
            parts.append("1 arquivo" if file_cnt == 1 else f"{file_cnt} arquivos")
        if basket_cnt > 0:
            parts.append(f"Fila temporária: {basket_cnt}")
        self.lbl_selection_summary.setText(" · ".join(parts))

        self.btn_sel_basket_add.setVisible(has_sel)
        self.btn_sel_basket_play.setVisible(basket_cnt > 0)
        self.btn_sel_basket_play.setText(f"Tocar Fila ({basket_cnt})")
        self.btn_sel_play.setText("Slideshow" if has_sel else f"Reproduzir ({basket_cnt})")
        self.btn_sel_clear.setToolTip("Limpar seleção" if has_sel else "Limpar fila temporária")
        self.selection_bar.setVisible(should_show)
        if should_show:
            self._position_selection_bar(animate=not was_visible)

    def _collect_current_selection_items(self, order: str | None = None) -> list[dict]:
        eff_order = order or self._slideshow_order
        if self.current_folder is None:
            folders = self.get_selected_folders()
            return collect_slideshow_items(folders=folders, order=eff_order)
        selected_items = self.get_selected_items()
        selected_subs = [s for s in self.subfolder_cards.keys() if s in self.selected_subfolders]
        return collect_slideshow_items(
            folder=self.current_folder,
            rel_subfolder=self.current_rel_subfolder,
            subfolders=selected_subs,
            items=selected_items,
            order=eff_order,
        )

    def _play_current_selection(self, order_override: str | None = None) -> None:
        eff_order = order_override or self._slideshow_order
        if self._has_active_selection():
            items = self._collect_current_selection_items(order=eff_order)
            if not items:
                QtWidgets.QMessageBox.information(
                    self,
                    "Slideshow",
                    "Nenhuma mídia encontrada na seleção atual.",
                )
                return
            self.slideshow_requested.emit(items, eff_order, self._slideshow_interval_sec)
            return
        if self._slideshow_basket:
            self.play_basket(order_override=order_override)

    def add_items_to_basket(self, items: list[dict]) -> int:
        added = 0
        for it in items:
            key = it.get("abs_path")
            if not key or key in self._slideshow_basket_keys:
                continue
            self._slideshow_basket_keys.add(key)
            self._slideshow_basket.append(it)
            added += 1
        self._update_selection_action_bar()
        return added

    def add_current_selection_to_basket(self) -> int:
        items = self._collect_current_selection_items(order="current")
        added = self.add_items_to_basket(items)
        return added

    def clear_basket(self) -> None:
        self._slideshow_basket.clear()
        self._slideshow_basket_keys.clear()
        self._update_selection_action_bar()

    def play_basket(self, order_override: str | None = None) -> None:
        if not self._slideshow_basket:
            return
        eff_order = order_override or self._slideshow_order
        ordered = sort_slideshow_items(self._slideshow_basket, order=eff_order)
        self.slideshow_requested.emit(ordered, eff_order, self._slideshow_interval_sec)

    def _on_selection_bar_clear_clicked(self) -> None:
        if self._has_active_selection():
            if self.current_folder is None:
                self.select_folder_card(None)
                self.folder_deselected.emit()
                self.selection_cleared.emit()
            else:
                self.clear_selection()
        elif self._slideshow_basket:
            self.clear_basket()

    def _show_selection_options_menu(self) -> None:
        menu = create_styled_menu(self, "Opções de Slideshow")
        order_menu = create_styled_menu(menu, "Ordenação")
        menu.addMenu(order_menu)
        for key, label in SLIDESHOW_ORDER_OPTIONS:
            act = order_menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(self._slideshow_order == key)
            act.triggered.connect(lambda _c=False, k=key: setattr(self, "_slideshow_order", k))

        time_menu = create_styled_menu(menu, "Tempo por imagem")
        menu.addMenu(time_menu)
        for sec in SLIDESHOW_INTERVAL_PRESETS:
            act = time_menu.addAction(f"{sec} segundos")
            act.setCheckable(True)
            act.setChecked(self._slideshow_interval_sec == sec)
            act.triggered.connect(lambda _c=False, s=sec: setattr(self, "_slideshow_interval_sec", s))

        if self._slideshow_basket:
            menu.addSeparator()
            clear_b_act = menu.addAction(get_icon("trash"), f"Limpar Fila Temporária ({len(self._slideshow_basket)})")
            clear_b_act.triggered.connect(self.clear_basket)

        pos = self.btn_sel_options.mapToGlobal(QtCore.QPoint(0, -menu.sizeHint().height() - 6))
        menu.exec(pos)

    def _start_folder_slideshow(self, folder: GalleryFolder, order: str = "current") -> None:
        fpath = folder.path.resolve()
        if len(self.selected_folder_paths) > 1 and fpath in self.selected_folder_paths:
            target_folders = self.get_selected_folders()
        else:
            target_folders = [folder]
        items = collect_slideshow_items(folders=target_folders, order=order)
        if not items:
            QtWidgets.QMessageBox.information(
                self, "Slideshow", "Nenhuma mídia encontrada nas pastas selecionadas."
            )
            return
        self.slideshow_requested.emit(items, order, self._slideshow_interval_sec)

    def _add_folder_to_basket(self, folder: GalleryFolder) -> None:
        fpath = folder.path.resolve()
        if len(self.selected_folder_paths) > 1 and fpath in self.selected_folder_paths:
            target_folders = self.get_selected_folders()
        else:
            target_folders = [folder]
        items = collect_slideshow_items(folders=target_folders, order="current")
        self.add_items_to_basket(items)

    def select_folder_card(self, folder: GalleryFolder | None) -> None:
        if folder is None:
            self.selected_folder_paths.clear()
            self._last_clicked_folder_path = None
        else:
            resolved = folder.path.resolve()
            self.selected_folder_paths = {resolved}
            self._last_clicked_folder_path = resolved
        for card in self.folder_cards:
            card.set_selected(card.folder.path.resolve() in self.selected_folder_paths)
        self._update_selection_action_bar()

    def _on_folder_card_clicked(
        self, folder: GalleryFolder, is_ctrl: bool = False, is_shift: bool = False
    ) -> None:
        self.setFocus()
        fpath = folder.path.resolve()
        ordered_paths = [f.path.resolve() for f in self.displayed_folders]
        if is_shift and self._last_clicked_folder_path in ordered_paths and fpath in ordered_paths:
            start_idx = ordered_paths.index(self._last_clicked_folder_path)
            end_idx = ordered_paths.index(fpath)
            if start_idx > end_idx:
                start_idx, end_idx = end_idx, start_idx
            if not is_ctrl:
                self.selected_folder_paths.clear()
            for p in ordered_paths[start_idx : end_idx + 1]:
                self.selected_folder_paths.add(p)
        elif is_ctrl:
            if fpath in self.selected_folder_paths:
                self.selected_folder_paths.discard(fpath)
            else:
                self.selected_folder_paths.add(fpath)
                self._last_clicked_folder_path = fpath
        else:
            self.selected_folder_paths = {fpath}
            self._last_clicked_folder_path = fpath

        for card in self.folder_cards:
            card.set_selected(card.folder.path.resolve() in self.selected_folder_paths)

        if fpath in self.selected_folder_paths:
            self.folder_selected.emit(folder)
        elif not self.selected_folder_paths:
            self.folder_deselected.emit()
            self.selection_cleared.emit()
        self._update_selection_action_bar()

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        if self.current_folder is None:
            QtCore.QTimer.singleShot(0, self.realign_grid)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._update_controls_bar_density()
        self._resize_timer.start()
        if self.current_folder is not None and self.displayed_items:
            self._visible_thumb_timer.start()
        if hasattr(self, "selection_bar") and self.selection_bar.isVisible():
            self._position_selection_bar(animate=False)

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        self._thumb_cancel_event.set()
        self._thumb_cache_pool.waitForDone(500)
        super().closeEvent(event)

    def realign_grid(self) -> None:
        self._update_controls_bar_density()
        if not self.current_folder:
            cols, fitted_w = self._compute_folder_grid_metrics()
            self._library_cols_built = cols
            home_cards: list[QtWidgets.QWidget] = []
            if self.add_folder_card is not None:
                self.add_folder_card.set_folder_card_size(fitted_w)
                home_cards.append(self.add_folder_card)
            for fcard in self.folder_cards:
                fcard.set_card_size(fitted_w)
                home_cards.append(fcard)
            if not home_cards:
                return
            self._library_container.setUpdatesEnabled(False)
            try:
                for idx, card in enumerate(home_cards):
                    row = idx // cols
                    col = idx % cols
                    self._library_flow_layout.addWidget(card, row, col)
            finally:
                self._library_container.setUpdatesEnabled(True)
            return
        cols, fitted_w = self._compute_grid_metrics()
        self.card_width = fitted_w
        self._folder_container.setUpdatesEnabled(False)
        try:
            for scard in self.subfolder_cards.values():
                if scard.card_width != fitted_w:
                    scard.set_card_width(fitted_w)
            if self.add_subfolder_card is not None and self.add_subfolder_card.card_width != fitted_w:
                self.add_subfolder_card.set_card_width(fitted_w)
            slot_idx = 0
            if self.add_subfolder_card is not None:
                self._folder_flow_layout.addWidget(self.add_subfolder_card, slot_idx // cols, slot_idx % cols)
                slot_idx += 1
            for scard in self.subfolder_cards.values():
                self._folder_flow_layout.addWidget(scard, slot_idx // cols, slot_idx % cols)
                slot_idx += 1
        finally:
            self._folder_container.setUpdatesEnabled(True)
        self._update_virtual_grid_height(cols=cols)
        self._update_virtual_viewport(cols=cols, force_thumb_refresh=True)

    def _unmount_all_media_cards(self) -> None:
        """Hides and returns all mounted virtual media cards to the recycle pool in O(viewport_size)."""
        self.media_cards.clear()
        self._visible_thumb_keys.clear()
        self._rendered_media_count = 0
        if not self._mounted_by_index:
            return
        for card in self._mounted_by_index.values():
            card.hide()
            if len(self._recycled_media_cards) < 80:
                self._recycled_media_cards.append(card)
            else:
                card.setParent(None)
                card.deleteLater()
        self._mounted_by_index.clear()

    @staticmethod
    def _clear_layout_widgets(layout: QtWidgets.QLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def _clear_folder_page(self, preserve_selection: bool = False) -> None:
        self._thumb_cancel_event.set()
        self._thumb_cancel_event = threading.Event()
        self._visible_thumb_timer.stop()
        self._thumb_paint_timer.stop()
        self._thumb_paint_queue.clear()
        self.pending_thumbnails.clear()
        self._unmount_all_media_cards()
        self.subfolder_cards.clear()
        self.add_subfolder_card = None
        if self.empty_state_label is not None and self.empty_state_label.parentWidget() is self._folder_container:
            self._folder_outer_layout.removeWidget(self.empty_state_label)
            self.empty_state_label.hide()
            self.empty_state_label.setParent(None)
            self.empty_state_label.deleteLater()
            self.empty_state_label = None
        self._folder_container.setUpdatesEnabled(False)
        try:
            self._clear_layout_widgets(self._folder_flow_layout)
        finally:
            self._folder_container.setUpdatesEnabled(True)
        self._folder_container.setMinimumHeight(0)
        self._media_start_slot = 0
        if not preserve_selection:
            self.selected_archive_keys.clear()
            self.selected_subfolders.clear()
            self.last_clicked_key = None
        self._update_delete_button_state()

    def clear_grid(self, preserve_selection: bool = False) -> None:
        if self.current_folder is not None:
            self._clear_folder_page(preserve_selection=preserve_selection)
            return
        self._thumb_cancel_event.set()
        self._thumb_cancel_event = threading.Event()
        self._visible_thumb_timer.stop()
        self._thumb_paint_timer.stop()
        self._thumb_paint_queue.clear()
        self.pending_thumbnails.clear()
        self._unmount_all_media_cards()
        self.folder_cards.clear()
        self.add_folder_card = None
        self._library_built_paths = []
        self._library_dirty = True
        self._library_cols_built = 0
        if not preserve_selection:
            self.selected_archive_keys.clear()
            self.selected_subfolders.clear()
            self.selected_folder_paths.clear()
            self._last_clicked_folder_path = None
            self.last_clicked_key = None
        self._library_container.setUpdatesEnabled(False)
        try:
            self._clear_layout_widgets(self._library_flow_layout)
        finally:
            self._library_container.setUpdatesEnabled(True)
        self._update_delete_button_state()

    def show_folders(self, folders: list[GalleryFolder]) -> None:
        self._thumb_cancel_event.set()
        self._thumb_cancel_event = threading.Event()
        self._visible_thumb_timer.stop()
        self._thumb_paint_timer.stop()
        self._thumb_paint_queue.clear()
        self.pending_thumbnails.clear()
        self._unmount_all_media_cards()

        self.current_folder = None
        self.current_rel_subfolder = ""
        self._rendered_context = (None, "")
        self._active_archive_key_filter = None
        self._active_archive_key_filter_label = ""
        if hasattr(self, "_tag_filter_banner"):
            self._tag_filter_banner.setVisible(False)
        self.controls_bar.setVisible(False)
        if hasattr(self, "library_size_bar"):
            self.library_size_bar.setVisible(True)
        self.displayed_items = []
        self.displayed_folders = list(folders)
        self.selected_archive_keys.clear()
        self.selected_subfolders.clear()
        self.last_clicked_key = None
        if self._rubber_band is not None:
            self._rubber_band.hide()
        self._rb_origin = None

        self._view_stack.setCurrentIndex(0)

        new_paths = [f.path.resolve() for f in folders]
        cols, fitted_w = self._compute_folder_grid_metrics()

        # Instant O(1) return to Library Home when FolderCard set is unchanged
        if not self._library_dirty and self._library_built_paths == new_paths and self.add_folder_card is not None:
            self.selected_folder_paths.clear()
            self._last_clicked_folder_path = None
            for fcard in self.folder_cards:
                fcard.set_selected(False)
            self.selection_cleared.emit()
            self._update_delete_button_state()
            if cols != self._library_cols_built or fitted_w != self.add_folder_card.width():
                self.realign_grid()
            self._sync_clipboard_visuals()
            return

        self.clear_grid()
        self.displayed_folders = list(folders)
        self.selection_cleared.emit()

        cover_h = int(round(fitted_w * (FOLDER_COVER_HEIGHT / FOLDER_CARD_WIDTH)))
        card_h = cover_h + (FOLDER_CARD_HEIGHT - FOLDER_COVER_HEIGHT)
        self._library_container.setUpdatesEnabled(False)
        try:
            self.add_folder_card = SkeletonFolderCard(
                "Adicionar Pasta",
                icon_name="download",
                hint_text="Adicionar Pasta",
                card_width=fitted_w,
                card_height=card_h,
                canvas_height=cover_h,
                accept_folder_drops=True,
                show_title=False,
                parent=self._library_container,
            )
            self.add_folder_card.clicked.connect(self.add_folder_requested.emit)
            self.add_folder_card.external_folders_dropped.connect(self.external_folders_dropped.emit)
            self._library_flow_layout.addWidget(self.add_folder_card, 0, 0)

            for idx, f in enumerate(folders):
                slot_idx = idx + 1
                card = FolderCard(
                    f,
                    self._library_container,
                    card_width=fitted_w,
                    thread_pool=self.thread_pool,
                    cover_cache=self._folder_cover_cache,
                )
                card.clicked.connect(self._on_folder_card_clicked)
                card.double_clicked.connect(self.folder_opened.emit)
                card.rename_requested.connect(self.gallery_rename_requested.emit)
                card.delete_requested.connect(self.gallery_delete_requested.emit)
                card.delete_from_disk_requested.connect(self.gallery_delete_from_disk_requested.emit)
                card.settings_requested.connect(self.gallery_settings_requested.emit)
                card.priority_changed.connect(self.gallery_priority_changed.emit)
                card.download_requested.connect(self.download_requested.emit)
                card.sync_tags_requested.connect(self.sync_tags_requested.emit)
                card.duplicates_requested.connect(self.folder_duplicates_requested.emit)
                card.slideshow_requested.connect(self._start_folder_slideshow)
                card.add_to_slideshow_requested.connect(self._add_folder_to_basket)
                self.folder_cards.append(card)
                row = slot_idx // cols
                col = slot_idx % cols
                self._library_flow_layout.addWidget(card, row, col)
        finally:
            self._library_container.setUpdatesEnabled(True)
        self._library_built_paths = new_paths
        self._library_dirty = False
        self._library_cols_built = cols
        self._sync_clipboard_visuals()

    def set_archive_key_filter(self, archive_keys: list[str] | set[str] | None, label: str = "") -> None:
        if not archive_keys:
            self.clear_archive_key_filter()
            return
        self._active_archive_key_filter = {str(k) for k in archive_keys if k}
        self._active_archive_key_filter_label = label
        cnt = len(self._active_archive_key_filter)
        text = label or (
            tr("Exibindo 1 mídia correspondente ao filtro de tags")
            if cnt == 1
            else tr(f"Exibindo {cnt} mídias correspondentes ao filtro de tags")
        )
        if hasattr(self, "_lbl_tag_filter_banner"):
            self._lbl_tag_filter_banner.setText(text)
            self._tag_filter_banner.setVisible(True)
        if self.current_folder is not None:
            self.show_folder_contents(self.current_folder, sync_disk=False)

    def clear_archive_key_filter(self) -> None:
        had_filter = self._active_archive_key_filter is not None
        self._active_archive_key_filter = None
        self._active_archive_key_filter_label = ""
        if hasattr(self, "_tag_filter_banner"):
            self._tag_filter_banner.setVisible(False)
        if had_filter and self.current_folder is not None:
            self.show_folder_contents(self.current_folder, sync_disk=False)

    def show_folder_contents(self, folder: GalleryFolder, search_query: str | None = None, sync_disk: bool = False) -> None:
        prev_folder_path, prev_rel = self._rendered_context
        same_context = (prev_folder_path, prev_rel) == (folder.path, self.current_rel_subfolder)
        if prev_folder_path is not None and prev_folder_path != folder.path:
            self._active_archive_key_filter = None
            self._active_archive_key_filter_label = ""
            if hasattr(self, "_tag_filter_banner"):
                self._tag_filter_banner.setVisible(False)
        prev_scroll_val = self.scroll.verticalScrollBar().value() if same_context else 0

        cur_rel_clean = self.current_rel_subfolder.strip("/")
        prev_rel_clean = (prev_rel or "").strip("/")
        exited_subfolder: str | None = None
        if prev_folder_path == folder.path and prev_rel_clean != cur_rel_clean:
            if not cur_rel_clean and prev_rel_clean:
                exited_subfolder = prev_rel_clean.split("/")[0]
            elif cur_rel_clean and prev_rel_clean.startswith(cur_rel_clean + "/"):
                exited_subfolder = prev_rel_clean[len(cur_rel_clean) + 1 :].split("/")[0]

        self.current_folder = folder
        self._current_folder_resolved = folder.path.resolve()
        if search_query is not None:
            self.current_search_query = search_query

        if hasattr(self, "library_size_bar"):
            self.library_size_bar.setVisible(False)
        self.controls_bar.setVisible(True)
        self._update_controls_bar_density()
        self.btn_paste.setEnabled(self.clipboard.has_items())
        self._view_stack.setCurrentIndex(1)
        if not same_context:
            self._folder_scroll.verticalScrollBar().setValue(0)
        if self._rubber_band is not None:
            self._rubber_band.hide()
        self._rb_origin = None

        # Only sync physical disk files when explicitly requested
        if sync_disk:
            folder.db.sync_disk_files(folder.path)

        self.clear_grid(preserve_selection=same_context)
        cols, fitted_w = self._compute_grid_metrics()
        self.card_width = fitted_w
        slot_idx = 0

        # A) Render skeleton New Subfolder card first (at 0,0) + Real Subfolders at current level
        if self.view_mode == "real":
            card_h = int(self.card_width * 1.16)
            self.add_subfolder_card = SkeletonFolderCard(
                "Nova Subpasta",
                icon_name="download",
                hint_text="Nova Subpasta",
                card_width=self.card_width,
                card_height=card_h,
                canvas_height=card_h,
                accept_folder_drops=False,
                show_title=False,
                parent=self.grid_container,
            )
            self.add_subfolder_card.clicked.connect(self.prompt_create_subfolder)
            row = slot_idx // cols
            col = slot_idx % cols
            self.flow_layout.addWidget(self.add_subfolder_card, row, col)
            slot_idx += 1

        subdirs = get_physical_subdirectories(folder.path, self.current_rel_subfolder)
        summaries = self._fetch_subfolder_summaries(folder, self.current_rel_subfolder) if subdirs else {}
        for sname in sorted(subdirs, key=lambda s: s.lower()):
            summary = summaries.get(sname, {})
            scard = RealSubfolderCard(
                sname,
                self.grid_container,
                folder=folder,
                file_count=summary.get("count", 0),
                total_size=summary.get("size", 0),
                cover_item=summary.get("cover_item"),
                card_width=self.card_width,
            )
            if same_context and sname in self.selected_subfolders:
                scard.set_selected(True)
            scard.clicked.connect(self.on_subfolder_clicked)
            scard.double_clicked.connect(self.enter_real_subfolder)
            scard.context_menu_requested.connect(self.on_subfolder_context_menu)
            scard.items_dropped.connect(self.on_items_dropped_on_subfolder)
            row = slot_idx // cols
            col = slot_idx % cols
            self.flow_layout.addWidget(scard, row, col)
            self.subfolder_cards[sname] = scard
            slot_idx += 1

        if same_context:
            self.selected_subfolders &= set(self.subfolder_cards.keys())

        # B) Render Media Files at current level (or across whole folder when tag-filter preview is active)
        if self._active_archive_key_filter is not None:
            rows = folder.db.get_items(status="PRESENT")
            items = [dict(r) for r in rows if r["archive_key"] in self._active_archive_key_filter]
        else:
            rows = folder.db.get_items_at_level(self.current_rel_subfolder, status="PRESENT")
            items = [dict(r) for r in rows]

        # 1. Filter by Media Type (Todos, Imagens, GIFs, Vídeos, Favoritos, Não Vistos)
        filter_type = self.combo_filter_type.currentData() if hasattr(self, "combo_filter_type") else "all"
        if filter_type == "unseen":
            items = [it for it in items if not it.get("is_seen", 0)]
        elif filter_type == "favorites":
            items = [it for it in items if it.get("is_favorite", 0)]
        elif filter_type and filter_type != "all":
            items = [it for it in items if it.get("media_type") == filter_type]

        # 1b. Filter by File Size
        filter_size = self.combo_filter_size.currentData() if hasattr(self, "combo_filter_size") else "all"
        if filter_size == "lt1m":
            items = [it for it in items if int(it.get("file_size") or 0) < 1_048_576]
        elif filter_size == "1_10m":
            items = [it for it in items if 1_048_576 <= int(it.get("file_size") or 0) <= 10_485_760]
        elif filter_size == "gt10m":
            items = [it for it in items if int(it.get("file_size") or 0) > 10_485_760]
        elif filter_size == "gt50m":
            items = [it for it in items if int(it.get("file_size") or 0) > 52_428_800]

        # 2. Filter by Search Query (filename, extension, or tags)
        if self.current_search_query:
            q = self.current_search_query.lower().lstrip("#")
            items = [
                it for it in items
                if (
                    q in it.get("filename", "").lower()
                    or q in it.get("extension", "").lower()
                    or q in str(it.get("tags") or "").lower()
                )
            ]

        # 3. Sort Items
        sort_mode = self.combo_sort.currentData() if hasattr(self, "combo_sort") else "date_desc"
        if sort_mode == "date_asc":
            # Mais antigo primeiro
            items.sort(key=lambda it: (str(it.get("created_at") or ""), int(it.get("id") or 0)))
        elif sort_mode == "name_asc":
            # Nome A-Z
            items.sort(key=lambda it: it.get("filename", "").lower())
        elif sort_mode == "name_desc":
            # Nome Z-A
            items.sort(key=lambda it: it.get("filename", "").lower(), reverse=True)
        elif sort_mode == "size_desc":
            # Maior tamanho primeiro
            items.sort(key=lambda it: it.get("file_size", 0), reverse=True)
        elif sort_mode == "size_asc":
            # Menor tamanho primeiro
            items.sort(key=lambda it: it.get("file_size", 0))
        elif sort_mode == "ext_asc":
            # Formato/Extensão A-Z
            items.sort(key=lambda it: (it.get("extension", "").lower(), it.get("filename", "").lower()))
        else:
            # Mais recente primeiro
            items.sort(key=lambda it: (str(it.get("created_at") or ""), int(it.get("id") or 0)), reverse=True)

        if same_context:
            valid_keys = {it["archive_key"] for it in items}
            self.selected_archive_keys &= valid_keys
            if self.last_clicked_key not in valid_keys:
                self.last_clicked_key = None

        self.render_media_items(items, start_slot=slot_idx, cols=cols)
        if not subdirs and not items:
            self._show_empty_state_label(search_query)

        self._rendered_context = (folder.path, self.current_rel_subfolder)
        if not same_context:
            if exited_subfolder and exited_subfolder in self.subfolder_cards:
                self.on_subfolder_clicked(exited_subfolder, is_ctrl=False, is_shift=False)
            else:
                self.selection_cleared.emit()
        self._update_delete_button_state()
        if same_context and prev_scroll_val > 0:
            def _restore_scroll(v=prev_scroll_val):
                self._folder_scroll.verticalScrollBar().setValue(v)
                self._update_virtual_viewport()

            QtCore.QTimer.singleShot(0, _restore_scroll)
        self._sync_clipboard_visuals()
        self.update_breadcrumbs()

    def _open_media_item(self, item: dict) -> None:
        key = item.get("archive_key")
        idx = next(
            (i for i, it in enumerate(self.displayed_items) if it.get("archive_key") == key),
            0,
        )
        self.media_item_opened.emit(self.displayed_items, idx)

    def _create_media_card(self, item: dict) -> MediaCard:
        card = MediaCard(item, self.current_folder.path, self._folder_container, card_width=self.card_width)
        card.clicked.connect(self.on_media_clicked)
        card.double_clicked.connect(self._open_media_item)
        card.context_menu_requested.connect(self.on_media_context_menu)
        card.favorite_toggled.connect(self.on_media_favorite_toggled)
        return card

    def _get_lru_thumb(self, archive_key: str, tw: int, th: int) -> QtGui.QPixmap | None:
        folder_root = getattr(self, "_current_folder_resolved", None)
        if folder_root is None or not archive_key:
            return None
        key = (folder_root, archive_key, tw, th)
        pix = self._thumb_lru.get(key)
        if pix is not None and not pix.isNull():
            self._thumb_lru.move_to_end(key)
            return pix
        return None

    def _store_lru_thumb(self, archive_key: str, tw: int, th: int, pix: QtGui.QPixmap) -> None:
        folder_root = getattr(self, "_current_folder_resolved", None)
        if folder_root is None or not archive_key or pix.isNull():
            return
        key = (folder_root, archive_key, tw, th)
        self._thumb_lru[key] = pix
        self._thumb_lru.move_to_end(key)
        while len(self._thumb_lru) > self._thumb_lru_max:
            self._thumb_lru.popitem(last=False)

    def render_media_items(self, items: list[dict], start_slot: int = 0, cols: int | None = None) -> None:
        self.displayed_items = items
        self._media_start_slot = start_slot
        self._update_virtual_grid_height(cols=cols)
        self._update_virtual_viewport(cols=cols, force_thumb_refresh=True)

    def _render_next_media_batch(self, cols: int | None = None) -> None:
        self._update_virtual_viewport(cols=cols)

    def _update_virtual_viewport(self, cols: int | None = None, force_thumb_refresh: bool = False) -> None:
        """Mounts and recycles ONLY the MediaCards visible around the current scroll position."""
        if not self.current_folder:
            return
        total = len(self.displayed_items)
        if total <= 0:
            self._unmount_all_media_cards()
            return

        cols = max(1, cols or self.get_columns_count())
        h_sp = self._grid_horizontal_spacing()
        v_sp = self._grid_vertical_spacing()
        card_h = int(self.card_width * 1.16)
        row_h = max(1, card_h + v_sp)
        sub_count, sub_only_rows, sub_offset = self._sub_only_rows_offset(cols)

        vbar = self._folder_scroll.verticalScrollBar()
        scroll_y = vbar.value() if vbar is not None else 0
        raw_vp_h = self._folder_scroll.viewport().height()
        viewport_h = raw_vp_h if (self.isVisible() and raw_vp_h >= 100) else max(600, raw_vp_h or 600)

        vis_top = max(0, scroll_y - (row_h * 2))
        vis_bottom = scroll_y + viewport_h + (row_h * 3)

        first_grid_row = max(sub_only_rows, sub_only_rows + ((vis_top - sub_offset) // row_h))
        last_grid_row = max(first_grid_row, sub_only_rows + ((max(0, vis_bottom - sub_offset)) // row_h))
        vis_start = max(0, (first_grid_row * cols) - sub_count)
        vis_end = min(total, max(0, ((last_grid_row + 1) * cols) - sub_count))

        visible_range = range(vis_start, vis_end)
        self._visible_thumb_keys = {
            str(self.displayed_items[i].get("archive_key") or "")
            for i in visible_range
        }

        thumb_w = self.card_width - 16
        thumb_h = int(self.card_width * 0.74)

        self._folder_container.setUpdatesEnabled(False)
        try:
            # 1. Recycle cards outside viewport (or pointing to changed item at same index)
            for m_idx in list(self._mounted_by_index.keys()):
                if m_idx not in visible_range:
                    card = self._mounted_by_index.pop(m_idx)
                    old_key = str(card.item.get("archive_key") or "")
                    if self.media_cards.get(old_key) is card:
                        self.media_cards.pop(old_key, None)
                    card.hide()
                    if len(self._recycled_media_cards) < 80:
                        self._recycled_media_cards.append(card)
                    else:
                        card.setParent(None)
                        card.deleteLater()
                else:
                    card = self._mounted_by_index[m_idx]
                    expected_key = str(self.displayed_items[m_idx].get("archive_key") or "")
                    if str(card.item.get("archive_key") or "") != expected_key:
                        self._mounted_by_index.pop(m_idx)
                        old_key = str(card.item.get("archive_key") or "")
                        if self.media_cards.get(old_key) is card:
                            self.media_cards.pop(old_key, None)
                        card.hide()
                        if len(self._recycled_media_cards) < 80:
                            self._recycled_media_cards.append(card)
                        else:
                            card.setParent(None)
                            card.deleteLater()

            # 2. Mount/rebind & position cards in visible viewport
            for idx in visible_range:
                it = self.displayed_items[idx]
                akey = str(it.get("archive_key") or "")
                slot_idx = sub_count + idx
                x = (slot_idx % cols) * (self.card_width + h_sp)
                y = sub_offset + (((slot_idx // cols) - sub_only_rows) * row_h)

                existing = self._mounted_by_index.get(idx)
                if existing is not None:
                    if existing.card_width != self.card_width:
                        existing.set_card_width(self.card_width)
                        cached = self._get_lru_thumb(akey, thumb_w, thumb_h)
                        if cached is not None:
                            existing.set_pixmap(cached)
                    if existing.pos().x() != x or existing.pos().y() != y:
                        existing.move(x, y)
                    self.media_cards[akey] = existing
                    continue

                is_sel = akey in self.selected_archive_keys
                clip_mode = self._clipboard_mode_for_key(akey)
                cached = self._get_lru_thumb(akey, thumb_w, thumb_h)

                if self._recycled_media_cards:
                    card = self._recycled_media_cards.pop()
                    card.rebind(
                        it,
                        self.current_folder.path,
                        self.card_width,
                        is_selected=is_sel,
                        clipboard_mode=clip_mode,
                        cached_pixmap=cached,
                    )
                else:
                    card = self._create_media_card(it)
                    if is_sel:
                        card.set_selected(True)
                    if clip_mode is not None:
                        card.set_clipboard_state(clip_mode)
                    if cached is not None:
                        card.set_pixmap(cached)

                card.move(x, y)
                if not card.isVisible():
                    card.show()
                self._mounted_by_index[idx] = card
                self.media_cards[akey] = card
        finally:
            self._folder_container.setUpdatesEnabled(True)

        self._rendered_media_count = len(self._mounted_by_index)
        if force_thumb_refresh or scroll_y == 0:
            self._request_visible_thumbnails()
        else:
            self._visible_thumb_timer.start()

    def remove_media_items_from_grid(self, archive_keys: set[str]) -> int:
        """Incrementally removes deleted media cards without wiping or rebuilding surviving thumbnails."""
        clean_keys = {k for k in (archive_keys or ()) if k}
        if not clean_keys or not self.displayed_items:
            return 0

        new_items = [
            it for it in self.displayed_items
            if str(it.get("archive_key") or "") not in clean_keys
        ]
        removed_count = len(self.displayed_items) - len(new_items)
        if removed_count <= 0:
            return 0

        # Map surviving mounted cards by archive_key BEFORE clearing _mounted_by_index so widgets stay intact
        surviving_mounted: dict[str, MediaCard] = {}
        self._folder_container.setUpdatesEnabled(False)
        try:
            for card in list(self._mounted_by_index.values()):
                akey = str(card.item.get("archive_key") or "")
                if akey in clean_keys:
                    self.media_cards.pop(akey, None)
                    card.hide()
                    if len(self._recycled_media_cards) < 80:
                        self._recycled_media_cards.append(card)
                    else:
                        card.setParent(None)
                        card.deleteLater()
                else:
                    surviving_mounted[akey] = card
            self._mounted_by_index.clear()

            self.displayed_items = new_items
            self.selected_archive_keys -= clean_keys
            self.pending_thumbnails -= clean_keys
            if self.last_clicked_key in clean_keys:
                self.last_clicked_key = None

            # Re-seat surviving mounted cards at their shifted new indices so object identity & pixmaps stay untouched
            for idx, it in enumerate(self.displayed_items):
                akey = str(it.get("archive_key") or "")
                scard = surviving_mounted.pop(akey, None)
                if scard is not None:
                    self._mounted_by_index[idx] = scard

            cols = self.get_columns_count()
            self._update_virtual_grid_height(cols=cols)
        finally:
            self._folder_container.setUpdatesEnabled(True)

        self._update_virtual_viewport(cols=cols)
        if not self.displayed_items and not self.subfolder_cards:
            self._show_empty_state_label()
        self._update_delete_button_state()
        if not self.selected_archive_keys and not self.selected_subfolders:
            self.selection_cleared.emit()
        return removed_count

    def _rendered_grid_bottom(self, cols: int) -> int:
        return self._compute_total_grid_height(cols=cols)

    def _request_visible_thumbnails(self) -> None:
        if not self.current_folder or not self.displayed_items or not self._mounted_by_index:
            return
        # Prioritize from center/top of currently mounted viewport outward
        for idx in sorted(self._mounted_by_index.keys()):
            card = self._mounted_by_index[idx]
            if card._raw_pixmap is not None and not card._raw_pixmap.isNull():
                continue
            if 0 <= idx < len(self.displayed_items):
                self.request_thumbnail(self.displayed_items[idx])

    def _on_scroll_value_changed(self, _value: int) -> None:
        if not self.current_folder:
            return
        self._update_virtual_viewport()

    def _on_thumbnail_skipped(self, archive_key: str) -> None:
        self.pending_thumbnails.discard(archive_key)

    def _fetch_subfolder_summaries(self, folder: GalleryFolder, rel_subfolder: str) -> dict[str, dict]:
        summaries: dict[str, dict] = {}
        clean_current = rel_subfolder.strip("/\\").replace("\\", "/")
        prefix = f"{clean_current}/" if clean_current else ""
        try:
            with folder.db.get_connection() as conn:
                rows = conn.execute(
                    "SELECT archive_key, relative_path, media_type, file_size "
                    "FROM media_items WHERE status = 'PRESENT' ORDER BY id ASC"
                ).fetchall()
        except Exception:
            return summaries

        for row in rows:
            rel_path = str(row["relative_path"] or "").replace("\\", "/").lstrip("/")
            if prefix:
                if not rel_path.startswith(prefix):
                    continue
                remainder = rel_path[len(prefix):]
            else:
                remainder = rel_path
            if "/" not in remainder:
                continue
            child_name = remainder.split("/", 1)[0]
            if not child_name or child_name.startswith("."):
                continue

            entry = summaries.get(child_name)
            if entry is None:
                entry = {"count": 0, "size": 0, "cover_item": None}
                summaries[child_name] = entry

            entry["count"] += 1
            entry["size"] += int(row["file_size"] or 0)

            media_type = row["media_type"]
            if media_type in ("image", "gif", "video"):
                cur_cover = entry["cover_item"]
                if cur_cover is None or (
                    cur_cover["media_type"] == "video" and media_type in ("image", "gif")
                ):
                    entry["cover_item"] = {
                        "archive_key": row["archive_key"],
                        "relative_path": row["relative_path"],
                        "media_type": media_type,
                    }
        return summaries

    def _insert_live_subfolder_card(self, subfolder_name: str, initial_item: dict | None = None) -> None:
        if not self.current_folder:
            return
        if subfolder_name in self.subfolder_cards:
            if initial_item is not None:
                self.subfolder_cards[subfolder_name].update_live_item(initial_item)
            return
        init_count = 1 if initial_item else 0
        init_size = int(initial_item.get("file_size", 0) or 0) if initial_item else 0
        scard = RealSubfolderCard(
            subfolder_name,
            self.grid_container,
            folder=self.current_folder,
            file_count=init_count,
            total_size=init_size,
            cover_item=initial_item,
            card_width=self.card_width,
        )
        scard.clicked.connect(self.on_subfolder_clicked)
        scard.double_clicked.connect(self.enter_real_subfolder)
        scard.context_menu_requested.connect(self.on_subfolder_context_menu)
        scard.items_dropped.connect(self.on_items_dropped_on_subfolder)
        self.subfolder_cards[subfolder_name] = scard
        self.subfolder_cards = dict(sorted(self.subfolder_cards.items(), key=lambda kv: kv[0].lower()))
        self._media_start_slot = len(self.subfolder_cards) + (1 if self.add_subfolder_card else 0)
        self.realign_grid()

    def add_single_media_item(self, item: dict) -> None:
        """
        Incrementally appends a single downloaded media item without wiping or recreating the grid.
        """
        if not self.current_folder:
            return

        archive_key = item.get("archive_key")
        if not archive_key or archive_key in self.media_cards:
            return

        # Check if item belongs to current subfolder level
        rel_path = item.get("relative_path", item.get("filename", ""))
        clean_current = self.current_rel_subfolder.strip("/\\").replace("\\", "/")
        parent_dir = str(Path(rel_path).parent).replace("\\", "/").strip("/")
        if parent_dir == ".":
            parent_dir = ""
        if parent_dir != clean_current:
            child_name = ""
            if not clean_current and parent_dir:
                child_name = parent_dir.split("/")[0]
            elif clean_current and parent_dir.startswith(clean_current + "/"):
                child_name = parent_dir[len(clean_current) + 1 :].split("/")[0]
            if child_name and not child_name.startswith("."):
                self._insert_live_subfolder_card(child_name, initial_item=item)
            return

        # Check filter
        filter_type = self.combo_filter_type.currentData() if hasattr(self, "combo_filter_type") else "all"
        if filter_type == "unseen":
            if item.get("is_seen", 0):
                return
        elif filter_type and filter_type != "all" and item.get("media_type") != filter_type:
            return

        if self.current_search_query:
            q = self.current_search_query.lower()
            if q not in item.get("filename", "").lower() and q not in item.get("extension", "").lower():
                return

        if any(it.get("archive_key") == archive_key for it in self.displayed_items):
            return

        idx = len(self.displayed_items)
        self.displayed_items.append(item)
        self._clear_empty_state_label()
        self._update_virtual_grid_height()
        self._update_virtual_viewport()

    def request_thumbnail(self, item: dict) -> None:
        if not self.current_folder:
            return
        archive_key = str(item.get("archive_key") or "")
        if not archive_key:
            return

        thumb_w = self.card_width - 16
        thumb_h = int(self.card_width * 0.74)
        cached = self._get_lru_thumb(archive_key, thumb_w, thumb_h)
        if cached is not None:
            card = self.media_cards.get(archive_key)
            if card is not None and (card._raw_pixmap is None or card._raw_pixmap.isNull()):
                card.set_pixmap(cached)
            return

        if archive_key in self.pending_thumbnails:
            return
        self.pending_thumbnails.add(archive_key)

        rel_path = item.get("relative_path", item.get("filename", ""))
        media_file = self.current_folder.path / rel_path
        thumb_name = get_thumb_filename(archive_key, media_file.name)
        thumb_path = self.current_folder.thumbs_dir / thumb_name
        is_cached_on_disk = thumb_path.exists()

        worker = ThumbnailWorker(
            archive_key,
            media_file,
            self.current_folder.thumbs_dir,
            cancel_event=self._thumb_cancel_event,
            target_size=QtCore.QSize(thumb_w, thumb_h),
            should_skip=lambda k=archive_key: k not in self._visible_thumb_keys,
        )
        worker.signals.image_ready.connect(self.on_thumbnail_image_ready)
        worker.signals.skipped.connect(self._on_thumbnail_skipped)
        target_pool = self._thumb_cache_pool if is_cached_on_disk else self.thread_pool
        target_pool.start(worker)

    def _enqueue_thumb_paint(self, archive_key: str, payload: QtGui.QImage | str) -> None:
        if archive_key not in self.media_cards or self.current_folder is None:
            return
        thumb_w = self.card_width - 16
        thumb_h = int(self.card_width * 0.74)
        folder_root = getattr(self, "_current_folder_resolved", None)
        lru_key = (folder_root, archive_key, thumb_w, thumb_h) if folder_root is not None else None
        self._thumb_paint_queue.append((archive_key, payload, lru_key))
        if not self._thumb_paint_timer.isActive():
            self._thumb_paint_timer.start()

    def _drain_thumb_paint_queue(self) -> None:
        t0 = time.monotonic()
        painted = 0
        while painted < 8 and self._thumb_paint_queue:
            if painted > 0 and (time.monotonic() - t0) >= 0.007:
                break
            archive_key, payload, lru_key = self._thumb_paint_queue.popleft()
            card = self.media_cards.get(archive_key)
            if card is None or (card._raw_pixmap is not None and not card._raw_pixmap.isNull()):
                continue
            pix = (
                QtGui.QPixmap.fromImage(payload)
                if isinstance(payload, QtGui.QImage)
                else QtGui.QPixmap(payload)
            )
            if not pix.isNull():
                if lru_key is not None and lru_key[0] == getattr(self, "_current_folder_resolved", None):
                    self._store_lru_thumb(archive_key, lru_key[2], lru_key[3], pix)
                card.set_pixmap(pix)
                painted += 1
        if not self._thumb_paint_queue:
            self._thumb_paint_timer.stop()

    def on_thumbnail_image_ready(self, archive_key: str, image: QtGui.QImage) -> None:
        if not image.isNull():
            self._enqueue_thumb_paint(archive_key, image)

    def on_thumbnail_ready(self, archive_key: str, thumb_path: str) -> None:
        self._enqueue_thumb_paint(archive_key, thumb_path)

    # --- Navigation & Breadcrumbs ---
    def enter_real_subfolder(self, subfolder_name: str) -> None:
        if not self.current_rel_subfolder:
            self.current_rel_subfolder = subfolder_name
        else:
            self.current_rel_subfolder = f"{self.current_rel_subfolder}/{subfolder_name}"
        self.refresh()

    def update_breadcrumbs(self) -> None:
        if not self.current_folder:
            self.navigation_changed.emit([])
            return

        crumbs = [self.current_folder.title]
        if self.current_rel_subfolder:
            crumbs.extend(self.current_rel_subfolder.split("/"))

        self.navigation_changed.emit(crumbs)

    def navigate_up(self) -> None:
        if self.current_rel_subfolder:
            parts = self.current_rel_subfolder.split("/")
            parts.pop()
            self.current_rel_subfolder = "/".join(parts)
            self.refresh()

    def refresh(self, sync_disk: bool = False) -> None:
        if self.current_folder:
            self.show_folder_contents(self.current_folder, search_query=None, sync_disk=sync_disk)

    # --- Selection Handling ---
    def on_subfolder_clicked(self, name: str, is_ctrl: bool = False, is_shift: bool = False) -> None:
        self.setFocus()
        if is_ctrl:
            if name in self.selected_subfolders:
                self.selected_subfolders.remove(name)
                if name in self.subfolder_cards:
                    self.subfolder_cards[name].set_selected(False)
            else:
                self.selected_subfolders.add(name)
                if name in self.subfolder_cards:
                    self.subfolder_cards[name].set_selected(True)
        else:
            # Deselect media cards
            for k in list(self.selected_archive_keys):
                if k in self.media_cards:
                    self.media_cards[k].set_selected(False)
            self.selected_archive_keys.clear()

            # Deselect other subfolders
            for s in list(self.selected_subfolders):
                if s in self.subfolder_cards:
                    self.subfolder_cards[s].set_selected(False)
            self.selected_subfolders = {name}
            if name in self.subfolder_cards:
                self.subfolder_cards[name].set_selected(True)
        if name in self.selected_subfolders:
            self.subfolder_selected.emit(name)
        self._update_delete_button_state()

    def on_subfolder_context_menu(self, name: str, global_pos: QtCore.QPoint) -> None:
        if name not in self.selected_subfolders:
            self.on_subfolder_clicked(name, is_ctrl=False, is_shift=False)

        menu = create_styled_menu(self)
        open_act = menu.addAction(get_icon("folder"), "Abrir Subpasta")
        play_act = menu.addAction(get_icon("play"), "Reproduzir em Slideshow")
        shuffle_act = menu.addAction(get_icon("shuffle"), "Slideshow Aleatório")
        basket_act = menu.addAction(get_icon("plus"), "Juntar ao Slideshow")
        menu.addSeparator()
        rename_sub_act = None
        if len(self.selected_subfolders) == 1:
            rename_sub_act = menu.addAction(get_icon("edit"), "Renomear Subpasta (F2)")
        sub_cnt = len(self.selected_subfolders)
        del_sub_label = f"Excluir {sub_cnt} Subpastas (Del)" if sub_cnt > 1 else "Excluir Subpasta (Del)"
        del_act = menu.addAction(get_icon("trash"), del_sub_label)

        chosen = menu.exec(global_pos)
        if chosen == open_act:
            self.enter_real_subfolder(name)
        elif chosen == play_act:
            self._play_current_selection(order_override="current")
        elif chosen == shuffle_act:
            self._play_current_selection(order_override="random")
        elif chosen == basket_act:
            self.add_current_selection_to_basket()
        elif rename_sub_act is not None and chosen == rename_sub_act:
            self.action_rename_subfolder(name)
        elif chosen == del_act:
            targets = sorted(self.selected_subfolders) if len(self.selected_subfolders) > 1 else [name]
            self.action_delete_subfolders(targets)

    def action_delete_subfolders(self, names: list[str]) -> None:
        if not names or not self.current_folder:
            return

        count = len(names)
        names_str = ", ".join(f"'{n}'" for n in names)
        if count == 1:
            text = (
                f"Deseja excluir a subpasta {names_str} e todos os arquivos dentro dela?\n"
                "Os arquivos físicos serão removidos do diretório e marcados para não serem rebaixados."
            )
        else:
            text = (
                f"Deseja excluir as {count} subpastas ({names_str}) e todos os arquivos dentro delas?\n"
                "Os arquivos físicos serão removidos do diretório e marcados para não serem rebaixados."
            )

        confirm = QtWidgets.QMessageBox.question(
            self,
            "Confirmar Exclusão de Subpasta",
            text,
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.Yes,
        )
        if confirm == QtWidgets.QMessageBox.StandardButton.Yes:
            for name in names:
                sub_rel = f"{self.current_rel_subfolder}/{name}".strip("/")
                try:
                    delete_real_subfolder(self.current_folder, sub_rel, use_trash=self._use_trash)
                except Exception as e:
                    QtWidgets.QMessageBox.critical(self, "Erro ao excluir", f"Falha ao excluir {name}:\n{e}")
            self.selected_subfolders.clear()
            self.refresh()
            self.folder_updated.emit(self.current_folder)

    def action_rename_subfolder(self, name: str) -> None:
        if not self.current_folder or self.view_mode != "real":
            return
        new_name, ok = QtWidgets.QInputDialog.getText(
            self, "Renomear Subpasta", "Novo nome da subpasta:", text=name
        )
        if not ok or not new_name.strip() or new_name.strip() == name:
            return
        sub_rel = f"{self.current_rel_subfolder}/{name}".strip("/")
        try:
            rename_real_subfolder(self.current_folder, sub_rel, new_name.strip())
            self.selected_subfolders.discard(name)
            self.refresh()
            self.folder_updated.emit(self.current_folder)
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "Erro ao renomear", str(exc))

    def action_rename_media(self, item: dict) -> None:
        if not self.current_folder:
            return
        cur_name = str(item.get("filename") or "")
        new_name, ok = QtWidgets.QInputDialog.getText(
            self, "Renomear Arquivo", "Novo nome do arquivo:", text=cur_name
        )
        if not ok or not new_name.strip() or new_name.strip() == cur_name:
            return
        try:
            rename_media_item(self.current_folder, item, new_name.strip())
            self.refresh()
            self.folder_updated.emit(self.current_folder)
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, "Erro ao renomear", str(exc))

    def on_media_clicked(self, item: dict, is_ctrl: bool, is_shift: bool) -> None:
        self.setFocus()
        key = item["archive_key"]
        if is_shift and self.last_clicked_key:
            # Range selection
            keys = [it["archive_key"] for it in self.displayed_items]
            try:
                start_idx = keys.index(self.last_clicked_key)
                end_idx = keys.index(key)
                if start_idx > end_idx:
                    start_idx, end_idx = end_idx, start_idx

                if not is_ctrl:
                    for k in list(self.selected_archive_keys):
                        if k in self.media_cards:
                            self.media_cards[k].set_selected(False)
                    self.selected_archive_keys.clear()

                for k in keys[start_idx:end_idx + 1]:
                    self.selected_archive_keys.add(k)
                    if k in self.media_cards:
                        self.media_cards[k].set_selected(True)
            except ValueError:
                self.selected_archive_keys.add(key)
                if key in self.media_cards:
                    self.media_cards[key].set_selected(True)
        elif is_ctrl:
            if key in self.selected_archive_keys:
                self.selected_archive_keys.remove(key)
                if key in self.media_cards:
                    self.media_cards[key].set_selected(False)
            else:
                self.selected_archive_keys.add(key)
                if key in self.media_cards:
                    self.media_cards[key].set_selected(True)
            self.last_clicked_key = key
        else:
            # Single selection: clear previous
            for k in list(self.selected_archive_keys):
                if k in self.media_cards:
                    self.media_cards[k].set_selected(False)
            for s in list(self.selected_subfolders):
                if s in self.subfolder_cards:
                    self.subfolder_cards[s].set_selected(False)
            self.selected_subfolders.clear()
            self.selected_archive_keys = {key}
            if key in self.media_cards:
                self.media_cards[key].set_selected(True)
            self.last_clicked_key = key
        if key in self.selected_archive_keys:
            self.media_item_selected.emit(item)
        self._update_delete_button_state()

    def select_all(self) -> None:
        if self.current_folder is None:
            self.selected_folder_paths = {f.path.resolve() for f in self.displayed_folders}
            for card in self.folder_cards:
                card.set_selected(True)
            self._update_selection_action_bar()
            return
        self.selected_archive_keys = {it["archive_key"] for it in self.displayed_items}
        for card in self.media_cards.values():
            card.set_selected(True)
        if self.view_mode == "real":
            self.selected_subfolders = set(self.subfolder_cards.keys())
            for scard in self.subfolder_cards.values():
                scard.set_selected(True)
        self._update_delete_button_state()

    def clear_selection(self) -> None:
        had_folders = bool(self.selected_folder_paths)
        for card in self.folder_cards:
            card.set_selected(False)
        for card in self.media_cards.values():
            card.set_selected(False)
        for scard in self.subfolder_cards.values():
            scard.set_selected(False)
        self.selected_folder_paths.clear()
        self._last_clicked_folder_path = None
        self.selected_archive_keys.clear()
        self.selected_subfolders.clear()
        if had_folders:
            self.folder_deselected.emit()
        self.selection_cleared.emit()
        self._update_delete_button_state()

    @staticmethod
    def _step_grid_index(
        cur_idx: int, total: int, cols: int, key: QtCore.Qt.Key
    ) -> int | None:
        if total <= 0:
            return None
        if cur_idx < 0:
            return total - 1 if key == QtCore.Qt.Key.Key_End else 0
        if key == QtCore.Qt.Key.Key_Left:
            return max(0, cur_idx - 1)
        if key == QtCore.Qt.Key.Key_Right:
            return min(total - 1, cur_idx + 1)
        if key == QtCore.Qt.Key.Key_Up:
            return max(0, cur_idx - cols)
        if key == QtCore.Qt.Key.Key_Down:
            return min(total - 1, cur_idx + cols)
        if key == QtCore.Qt.Key.Key_Home:
            return 0
        if key == QtCore.Qt.Key.Key_End:
            return total - 1
        return None

    def _navigate_selection_by_key(self, key: QtCore.Qt.Key, shift_held: bool = False) -> bool:
        """Moves grid selection with Arrow/Home/End keys like a system file explorer."""
        if self.current_folder is None:
            total = len(self.displayed_folders)
            if total <= 0:
                return False
            cols = max(1, self.get_folder_columns_count())
            ordered_paths = [f.path.resolve() for f in self.displayed_folders]
            cur_idx = -1
            if self._last_clicked_folder_path in ordered_paths:
                cur_idx = ordered_paths.index(self._last_clicked_folder_path)
            elif self.selected_folder_paths:
                for i, p in enumerate(ordered_paths):
                    if p in self.selected_folder_paths:
                        cur_idx = i
                        break
            target = self._step_grid_index(cur_idx, total, cols, key)
            if target is None:
                return False

            self._on_folder_card_clicked(
                self.displayed_folders[target], is_ctrl=False, is_shift=shift_held
            )
            if 0 <= target < len(self.folder_cards):
                self.scroll.ensureWidgetVisible(self.folder_cards[target], 20, 40)
            return True

        sub_names = list(self.subfolder_cards.keys())
        sub_count = len(sub_names)
        total = sub_count + len(self.displayed_items)
        if total <= 0:
            return False

        cols = max(1, self.get_columns_count())
        cur_idx = -1
        if self.last_clicked_key:
            for i, it in enumerate(self.displayed_items):
                if it.get("archive_key") == self.last_clicked_key:
                    cur_idx = sub_count + i
                    break
        if cur_idx < 0 and self.selected_archive_keys:
            for i, it in enumerate(self.displayed_items):
                if it.get("archive_key") in self.selected_archive_keys:
                    cur_idx = sub_count + i
                    break
        if cur_idx < 0 and self.selected_subfolders:
            for i, sname in enumerate(sub_names):
                if sname in self.selected_subfolders:
                    cur_idx = i
                    break

        target = self._step_grid_index(cur_idx, total, cols, key)
        if target is None:
            return False

        if target < sub_count:
            sname = sub_names[target]
            self.on_subfolder_clicked(sname, is_ctrl=False, is_shift=False)
            self.scroll.ensureWidgetVisible(self.subfolder_cards[sname], 20, 40)
        else:
            m_idx = target - sub_count
            card_h = int(self.card_width * 1.16)
            _x, card_y = self._media_slot_geometry(m_idx, cols)
            vbar = self._folder_scroll.verticalScrollBar()
            if vbar is not None:
                vp_h = self._folder_scroll.viewport().height() or 600
                cur_y = vbar.value()
                if card_y < cur_y:
                    vbar.setValue(max(0, card_y - 20))
                elif card_y + card_h > cur_y + vp_h:
                    vbar.setValue(max(0, card_y + card_h - vp_h + 20))
            self._update_virtual_viewport(cols=cols)
            item = self.displayed_items[m_idx]
            self.on_media_clicked(item, is_ctrl=False, is_shift=shift_held)
            mcard = self.media_cards.get(item.get("archive_key", ""))
            if mcard is not None:
                self._folder_scroll.ensureWidgetVisible(mcard, 20, 40)
        return True

    def get_selected_items(self) -> list[dict]:
        return [it for it in self.displayed_items if it["archive_key"] in self.selected_archive_keys]

    # --- Actions: Subfolder, Cut, Copy, Paste, Delete ---
    def prompt_create_subfolder(self) -> None:
        if not self.current_folder or self.view_mode != "real":
            return
        name, ok = QtWidgets.QInputDialog.getText(
            self, "Nova Subpasta", "Nome da subpasta:"
        )
        if ok and name.strip():
            try:
                create_real_subfolder(self.current_folder, self.current_rel_subfolder, name.strip())
                self.refresh()
            except Exception as e:
                QtWidgets.QMessageBox.critical(self, "Erro", str(e))

    def _clipboard_mode_for_key(self, archive_key: str) -> str | None:
        if (
            not self.clipboard.has_items()
            or self.current_folder is None
            or self.clipboard.source_folder is None
        ):
            return None
        try:
            same_folder = self.current_folder.path.resolve() == self.clipboard.source_folder.path.resolve()
        except OSError:
            same_folder = False
        if not same_folder:
            return None
        clip_keys = {str(it.get("archive_key") or "") for it in self.clipboard.items}
        return self.clipboard.mode if str(archive_key) in clip_keys else None

    def _sync_clipboard_visuals(self) -> None:
        has_clip = self.clipboard.has_items()
        self.btn_paste.setEnabled(has_clip)
        if not has_clip:
            self.clipboard_banner.setVisible(False)
            for card in self.media_cards.values():
                card.set_clipboard_state(None)
            return

        mode = self.clipboard.mode
        count = len(self.clipboard.items)
        noun = "arquivo" if count == 1 else "arquivos"
        if mode == "cut":
            self.lbl_clipboard_icon.setPixmap(get_pixmap("scissors", color="#F59E0B", size=14))
            self.lbl_clipboard_status.setText(
                f"{count} {noun} recortado(s) — abra o destino e use Ctrl+V para mover"
            )
            self.btn_clipboard_paste.setText("Mover para cá")
        else:
            self.lbl_clipboard_icon.setPixmap(get_pixmap("copy", color=get_accent_color(), size=14))
            self.lbl_clipboard_status.setText(
                f"{count} {noun} copiado(s) — abra o destino e use Ctrl+V para colar"
            )
            self.btn_clipboard_paste.setText("Colar aqui")

        self.btn_clipboard_paste.setEnabled(self.current_folder is not None)
        self.clipboard_banner.setVisible(True)

        same_folder = False
        if self.current_folder is not None and self.clipboard.source_folder is not None:
            try:
                same_folder = self.current_folder.path.resolve() == self.clipboard.source_folder.path.resolve()
            except OSError:
                same_folder = False
        clip_keys = {str(it.get("archive_key") or "") for it in self.clipboard.items} if same_folder else set()
        for akey, card in self.media_cards.items():
            card.set_clipboard_state(mode if akey in clip_keys else None)

    def action_clear_clipboard(self) -> None:
        self.clipboard.clear()
        self._sync_clipboard_visuals()

    def action_cut(self) -> None:
        items = self.get_selected_items()
        if items and self.current_folder:
            self.clipboard.set_cut(items, self.current_folder)
            self._sync_clipboard_visuals()

    def action_copy(self) -> None:
        items = self.get_selected_items()
        if items and self.current_folder:
            self.clipboard.set_copy(items, self.current_folder)
            self._sync_clipboard_visuals()

    def action_paste(self) -> None:
        if not self.current_folder or not self.clipboard.has_items():
            return
        execute_paste(self.current_folder, self.current_rel_subfolder)
        self._sync_clipboard_visuals()
        self.refresh()
        self.folder_updated.emit(self.current_folder)

    def action_delete(self) -> None:
        items = self.get_selected_items()
        subs = list(self.selected_subfolders)

        if not items and not subs:
            return
        if not self.current_folder:
            return

        if subs and not items:
            self.action_delete_subfolders(subs)
            return

        if items and not subs:
            confirm = QtWidgets.QMessageBox.question(
                self,
                "Confirmar Exclusão",
                f"Deseja excluir {len(items)} arquivo(s)?\n"
                "Os arquivos serão apagados do disco e marcados para não serem rebaixados automaticamente.",
                QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
                QtWidgets.QMessageBox.StandardButton.Yes,
            )
            if confirm == QtWidgets.QMessageBox.StandardButton.Yes:
                delete_media_items(self.current_folder, items, use_trash=self._use_trash)
                self.remove_media_items_from_grid(
                    {str(it.get("archive_key") or "") for it in items}
                )
                self.folder_updated.emit(self.current_folder)
            return

        # Both items and subfolders are selected
        confirm = QtWidgets.QMessageBox.question(
            self,
            "Confirmar Exclusão Múltipla",
            f"Deseja excluir {len(subs)} subpasta(s) e {len(items)} arquivo(s)?\n"
            "Os arquivos físicos serão apagados do disco e marcados para não serem rebaixados automaticamente.",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.Yes,
        )
        if confirm == QtWidgets.QMessageBox.StandardButton.Yes:
            for name in subs:
                sub_rel = f"{self.current_rel_subfolder}/{name}".strip("/")
                try:
                    delete_real_subfolder(self.current_folder, sub_rel, use_trash=self._use_trash)
                except Exception as e:
                    print(f"[Delete] Erro ao excluir subpasta {name}: {e}")
            self.selected_subfolders.clear()
            delete_media_items(self.current_folder, items, use_trash=self._use_trash)
            self.refresh()
            self.folder_updated.emit(self.current_folder)

    def on_items_dropped_on_subfolder(self, target_subfolder: str, dropped_items: list) -> None:
        if not self.current_folder:
            return
        target_path = f"{self.current_rel_subfolder}/{target_subfolder}".strip("/")
        move_media_items(self.current_folder, dropped_items, target_path)
        self.refresh()
        self.folder_updated.emit(self.current_folder)

    def on_media_favorite_toggled(self, item: dict, is_fav: bool) -> None:
        if not self.current_folder:
            return
        key = item.get("archive_key")
        if key:
            self.current_folder.db.set_favorite(key, is_fav)
        item["is_favorite"] = 1 if is_fav else 0
        self.folder_updated.emit(self.current_folder)

    def prompt_edit_tags(self, items: list[dict]) -> None:
        if not self.current_folder or not items:
            return
        initial = ", ".join(normalize_tags(items[0].get("tags", ""))) if len(items) == 1 else ""
        label = (
            f"Tags para '{items[0].get('filename', '')}' (separadas por vírgula):"
            if len(items) == 1
            else f"Adicionar tags a {len(items)} itens (separadas por vírgula):"
        )
        text, ok = QtWidgets.QInputDialog.getText(self, "Editar Tags", label, text=initial)
        if not ok:
            return
        for it in items:
            key = it.get("archive_key")
            if not key:
                continue
            if len(items) == 1:
                updated = self.current_folder.db.set_tags(key, text)
            else:
                updated = self.current_folder.db.add_tags(key, text)
            it["tags"] = ",".join(updated)
        self.folder_updated.emit(self.current_folder)

    # --- Context Menus ---
    def on_media_context_menu(self, item: dict, global_pos: QtCore.QPoint) -> None:
        if item["archive_key"] not in self.selected_archive_keys:
            self.on_media_clicked(item, is_ctrl=False, is_shift=False)

        selected = self.get_selected_items() or [item]
        is_fav = bool(item.get("is_favorite", 0))

        menu = create_styled_menu(self)
        open_act = menu.addAction(get_icon("image"), "Abrir no Visualizador")
        play_act = menu.addAction(get_icon("play"), "Reproduzir em Slideshow")
        shuffle_act = menu.addAction(get_icon("shuffle"), "Slideshow Aleatório")
        basket_act = menu.addAction(get_icon("plus"), "Juntar ao Slideshow")
        menu.addSeparator()
        fav_act = menu.addAction(
            get_icon("star_filled", color="#FFD60A") if is_fav else get_icon("star"),
            "Remover dos Favoritos" if is_fav else "Favoritar",
        )
        tags_act = menu.addAction(get_icon("tag"), "Editar Tags...")
        rename_act = None
        if len(selected) == 1:
            rename_act = menu.addAction(get_icon("edit"), "Renomear (F2)")
        menu.addSeparator()
        cut_act = menu.addAction(get_icon("scissors"), "Cortar (Ctrl+X)")
        copy_act = menu.addAction(get_icon("copy"), "Copiar (Ctrl+C)")
        menu.addSeparator()
        del_act = menu.addAction(get_icon("trash"), "Excluir (Del)")

        chosen = menu.exec(global_pos)
        if chosen == open_act:
            idx = next((i for i, x in enumerate(self.displayed_items) if x["archive_key"] == item["archive_key"]), 0)
            self.media_item_opened.emit(self.displayed_items, idx)
        elif chosen == play_act:
            self._play_current_selection(order_override="current")
        elif chosen == shuffle_act:
            self._play_current_selection(order_override="random")
        elif chosen == basket_act:
            self.add_current_selection_to_basket()
        elif chosen == fav_act:
            new_state = not is_fav
            for it in selected:
                self.on_media_favorite_toggled(it, new_state)
                card = self.media_cards.get(it.get("archive_key"))
                if card is not None:
                    card.set_favorite_visual(new_state)
        elif chosen == tags_act:
            self.prompt_edit_tags(selected)
        elif rename_act is not None and chosen == rename_act:
            self.action_rename_media(selected[0])
        elif chosen == cut_act:
            self.action_cut()
        elif chosen == copy_act:
            self.action_copy()
        elif chosen == del_act:
            self.action_delete()

    def _open_current_dir_in_system(self) -> None:
        if not self.current_folder:
            return
        root = self.current_folder.path.resolve()
        target = (root / self.current_rel_subfolder).resolve() if self.current_rel_subfolder else root
        if target.is_dir() and (target == root or root in target.parents):
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(target)))

    def _build_context_menu(self) -> QtWidgets.QMenu:
        menu = create_styled_menu(self)
        if not self.current_folder:
            add_act = menu.addAction(get_icon("folder_plus"), "Adicionar Pasta")
            add_act.triggered.connect(self.add_folder_requested.emit)
            refresh_act = menu.addAction(get_icon("refresh"), "Atualizar Biblioteca")
            refresh_act.triggered.connect(self.library_refresh_requested.emit)
            dup_act = menu.addAction(get_icon("copy"), "Encontrar Duplicatas...")
            dup_act.triggered.connect(self.duplicates_requested.emit)
            size_menu = create_styled_menu(menu, "Tamanho das Pastas")
            menu.addMenu(size_menu)
            for preset_key, label in (("small", "Pequeno"), ("medium", "Médio"), ("large", "Grande")):
                act = size_menu.addAction(label)
                act.setCheckable(True)
                act.setChecked(self._active_folder_size_preset == preset_key)
                act.triggered.connect(lambda _c=False, k=preset_key: self.set_folder_size_preset(k))
            menu.addSeparator()
            open_sys_act = menu.addAction(get_icon("folder"), "Abrir Pasta da Biblioteca no Sistema")
            open_sys_act.triggered.connect(self.open_library_dir_requested.emit)
            cfg_act = menu.addAction(get_icon("settings"), "Configurações do App")
            cfg_act.triggered.connect(self.app_settings_requested.emit)
            return menu

        if self.view_mode == "real":
            new_sub_act = menu.addAction(get_icon("folder_plus"), "Nova Subpasta")
            new_sub_act.triggered.connect(self.prompt_create_subfolder)

        paste_act = menu.addAction(get_icon("clipboard"), "Colar (Ctrl+V)")
        paste_act.setEnabled(self.clipboard.has_items())
        paste_act.triggered.connect(self.action_paste)
        menu.addSeparator()

        dl_act = menu.addAction(get_icon("download"), "Baixar / Sincronizar Pasta")
        dl_act.triggered.connect(lambda: self.current_folder and self.download_requested.emit(self.current_folder))
        tags_act = menu.addAction(get_icon("tag"), "Importar Tags dos Sites")
        tags_act.triggered.connect(lambda: self.current_folder and self.sync_tags_requested.emit(self.current_folder))
        cfg_act = menu.addAction(get_icon("settings"), "Configurações da Pasta")
        cfg_act.triggered.connect(lambda: self.current_folder and self.gallery_settings_requested.emit(self.current_folder))
        open_dir_act = menu.addAction(get_icon("folder"), "Abrir no Gerenciador de Arquivos")
        open_dir_act.triggered.connect(self._open_current_dir_in_system)
        menu.addSeparator()

        sort_menu = create_styled_menu(menu, "Ordenar por")
        menu.addMenu(sort_menu)
        cur_sort = self.combo_sort.currentData() if hasattr(self, "combo_sort") else "date_desc"
        for i in range(self.combo_sort.count()):
            label = self.combo_sort.itemText(i)
            key = self.combo_sort.itemData(i)
            act = sort_menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(key == cur_sort)
            act.triggered.connect(lambda _c=False, k=key: self.set_sort_mode(k))

        size_menu = create_styled_menu(menu, "Tamanho dos Ícones")
        menu.addMenu(size_menu)
        for preset_key, label in (("small", "Pequeno"), ("medium", "Médio"), ("large", "Grande")):
            act = size_menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(self._active_size_preset == preset_key)
            act.triggered.connect(lambda _c=False, k=preset_key: self.set_size_preset(k))

        menu.addSeparator()
        dup_act = menu.addAction(get_icon("copy"), "Encontrar Duplicatas...")
        dup_act.triggered.connect(self.duplicates_requested.emit)
        sel_all_act = menu.addAction("Selecionar Tudo (Ctrl+A)")
        sel_all_act.triggered.connect(self.select_all)
        refresh_act = menu.addAction(get_icon("refresh"), "Atualizar")
        refresh_act.triggered.connect(lambda: self.refresh(sync_disk=True))
        return menu

    def show_context_menu(self, pos: QtCore.QPoint) -> None:
        grid_pos = self.grid_container.mapFrom(self.scroll, pos)
        if self._is_inside_any_card(grid_pos):
            return
        menu = self._build_context_menu()
        menu.exec(self.scroll.mapToGlobal(pos))

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        key = event.key()
        mods = event.modifiers()
        if event.matches(QtGui.QKeySequence.StandardKey.Copy):
            self.action_copy()
        elif event.matches(QtGui.QKeySequence.StandardKey.Cut):
            self.action_cut()
        elif event.matches(QtGui.QKeySequence.StandardKey.Paste):
            self.action_paste()
        elif event.matches(QtGui.QKeySequence.StandardKey.SelectAll):
            self.select_all()
        elif key == QtCore.Qt.Key.Key_Delete:
            if self.current_folder is None:
                selected_folders = self.get_selected_folders()
                if selected_folders:
                    self.gallery_delete_requested.emit(selected_folders[0])
            else:
                self.action_delete()
        elif key == QtCore.Qt.Key.Key_Backspace:
            if self.current_folder is not None:
                self.navigate_up_requested.emit()
                event.accept()
                return
            super().keyPressEvent(event)
        elif key == QtCore.Qt.Key.Key_Escape:
            if self._has_active_selection():
                self.clear_selection()
                event.accept()
                return
            if self.current_folder is not None:
                event.accept()
                return
            super().keyPressEvent(event)
        elif (
            key in (
                QtCore.Qt.Key.Key_Left,
                QtCore.Qt.Key.Key_Right,
                QtCore.Qt.Key.Key_Up,
                QtCore.Qt.Key.Key_Down,
                QtCore.Qt.Key.Key_Home,
                QtCore.Qt.Key.Key_End,
            )
            and not (mods & QtCore.Qt.KeyboardModifier.AltModifier)
        ):
            if self._navigate_selection_by_key(
                key, shift_held=bool(mods & QtCore.Qt.KeyboardModifier.ShiftModifier)
            ):
                event.accept()
                return
            super().keyPressEvent(event)
        elif key in (QtCore.Qt.Key.Key_Return, QtCore.Qt.Key.Key_Enter):
            if self.current_folder is None:
                selected_folders = self.get_selected_folders()
                if selected_folders:
                    self.folder_opened.emit(selected_folders[0])
                    event.accept()
                    return
            elif self.selected_subfolders:
                first_sub = next(iter(self.selected_subfolders))
                self.enter_real_subfolder(first_sub)
                return
            else:
                selected = self.get_selected_items()
                if selected:
                    idx = self.displayed_items.index(selected[0])
                    self.media_item_opened.emit(self.displayed_items, idx)
                    return
            super().keyPressEvent(event)
        elif key == QtCore.Qt.Key.Key_F2:
            if self.current_folder is None:
                selected_folders = self.get_selected_folders()
                if selected_folders:
                    self.gallery_rename_requested.emit(selected_folders[0])
                    event.accept()
                    return
            elif len(self.selected_subfolders) == 1 and not self.selected_archive_keys:
                self.action_rename_subfolder(next(iter(self.selected_subfolders)))
                event.accept()
                return
            elif len(self.selected_archive_keys) == 1 and not self.selected_subfolders:
                selected_items = self.get_selected_items()
                if selected_items:
                    self.action_rename_media(selected_items[0])
                    event.accept()
                    return
            super().keyPressEvent(event)
        elif key == QtCore.Qt.Key.Key_Space:
            selected = self.get_selected_items()
            if selected:
                idx = self.displayed_items.index(selected[0])
                self.media_item_opened.emit(self.displayed_items, idx)
                event.accept()
                return
            super().keyPressEvent(event)
        else:
            super().keyPressEvent(event)

    @staticmethod
    def _extract_external_media_paths(mime: QtCore.QMimeData, limit: int | None = None) -> list[Path]:
        if not mime or mime.hasFormat("application/x-gallerygrabber-items") or not mime.hasUrls():
            return []
        paths: list[Path] = []
        urls = mime.urls()[:limit] if limit is not None else mime.urls()
        for url in urls:
            if not url.isLocalFile():
                continue
            p = Path(url.toLocalFile())
            if p.is_dir() or (p.is_file() and p.suffix.lower() in ALL_SUPPORTED_EXTS):
                paths.append(p)
        return paths

    def dragEnterEvent(self, event: QtGui.QDragEnterEvent) -> None:
        if self.current_folder is None:
            if SkeletonFolderCard._extract_dir_paths(event.mimeData()):
                event.acceptProposedAction()
                return
        elif self._extract_external_media_paths(event.mimeData(), limit=25):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event: QtGui.QDropEvent) -> None:
        if self.current_folder is None:
            dirs = SkeletonFolderCard._extract_dir_paths(event.mimeData())
            if dirs:
                event.acceptProposedAction()
                self.external_folders_dropped.emit(dirs)
                return
        else:
            paths = self._extract_external_media_paths(event.mimeData())
            if paths:
                event.acceptProposedAction()
                self.external_files_dropped.emit(paths)
                return
        super().dropEvent(event)

    def _is_inside_any_card(self, pos: QtCore.QPoint) -> bool:
        w = self.grid_container.childAt(pos)
        while w is not None and w is not self.grid_container:
            if isinstance(w, MediaCard):
                return True
            if isinstance(w, (RealSubfolderCard, FolderCard, SkeletonFolderCard)):
                return w.is_hit_at(w.mapFrom(self.grid_container, pos))
            w = w.parentWidget()
        if self.add_folder_card and self.add_folder_card.isVisible() and self.add_folder_card.geometry().contains(pos):
            return self.add_folder_card.is_hit_at(self.add_folder_card.mapFrom(self.grid_container, pos))
        if self.add_subfolder_card and self.add_subfolder_card.isVisible() and self.add_subfolder_card.geometry().contains(pos):
            return self.add_subfolder_card.is_hit_at(self.add_subfolder_card.mapFrom(self.grid_container, pos))
        for fcard in self.folder_cards:
            if fcard.isVisible() and fcard.geometry().contains(pos):
                return fcard.is_hit_at(fcard.mapFrom(self.grid_container, pos))
        for card in self.media_cards.values():
            if card.isVisible() and card.geometry().contains(pos):
                return True
        for scard in self.subfolder_cards.values():
            if scard.isVisible() and scard.geometry().contains(pos):
                return scard.is_hit_at(scard.mapFrom(self.grid_container, pos))
        return False

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:
        etype = event.type()
        if (
            etype == QtCore.QEvent.Type.Wheel
            and isinstance(event, QtGui.QWheelEvent)
            and watched in (self.grid_container, self.scroll.viewport())
            and bool(event.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier)
        ):
            delta = event.angleDelta().y() or event.pixelDelta().y()
            if delta != 0:
                if self.current_folder is None:
                    step = 20 if delta > 0 else -20
                    self.set_folder_card_size(self.target_folder_card_width + step, from_preset=False)
                else:
                    step = 16 if delta > 0 else -16
                    self.set_card_size(self.target_card_width + step, from_preset=False)
                return True
        if watched is self.grid_container:
            if self.current_folder is None:
                if etype == QtCore.QEvent.Type.MouseButtonPress and isinstance(event, QtGui.QMouseEvent):
                    if event.button() == QtCore.Qt.MouseButton.LeftButton:
                        pos = event.position().toPoint()
                        if not self._is_inside_any_card(pos):
                            self._rb_origin = pos
                            if self._rubber_band is None or self._rubber_band.parentWidget() is not self.grid_container:
                                if self._rubber_band is not None:
                                    self._rubber_band.deleteLater()
                                self._rubber_band = QtWidgets.QRubberBand(
                                    QtWidgets.QRubberBand.Shape.Rectangle,
                                    self.grid_container,
                                )
                            self._rubber_band.setGeometry(QtCore.QRect(self._rb_origin, QtCore.QSize()))
                            self._rubber_band.show()
                            is_ctrl = bool(event.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier)
                            if not is_ctrl:
                                self.select_folder_card(None)
                                self.folder_deselected.emit()
                                self.selection_cleared.emit()
                            return True
                elif etype == QtCore.QEvent.Type.MouseMove and isinstance(event, QtGui.QMouseEvent):
                    if self._rb_origin is not None and self._rubber_band is not None:
                        rect = QtCore.QRect(self._rb_origin, event.position().toPoint()).normalized()
                        self._rubber_band.setGeometry(rect)
                        is_ctrl = bool(event.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier)
                        for fcard in self.folder_cards:
                            fpath = fcard.folder.path.resolve()
                            if fcard.geometry().intersects(rect):
                                self.selected_folder_paths.add(fpath)
                                fcard.set_selected(True)
                            elif not is_ctrl and fpath in self.selected_folder_paths:
                                self.selected_folder_paths.discard(fpath)
                                fcard.set_selected(False)
                        self._update_selection_action_bar()
                        return True
                elif etype == QtCore.QEvent.Type.MouseButtonRelease and isinstance(event, QtGui.QMouseEvent):
                    if event.button() == QtCore.Qt.MouseButton.LeftButton and self._rb_origin is not None:
                        if self._rubber_band is not None:
                            self._rubber_band.hide()
                        self._rb_origin = None
                        self._update_selection_action_bar()
                        return True
                return super().eventFilter(watched, event)
            if etype == QtCore.QEvent.Type.MouseButtonPress and isinstance(event, QtGui.QMouseEvent):
                if event.button() == QtCore.Qt.MouseButton.LeftButton:
                    pos = event.position().toPoint()
                    if not self._is_inside_any_card(pos):
                        self._rb_origin = pos
                        if self._rubber_band is None or self._rubber_band.parentWidget() is not self.grid_container:
                            if self._rubber_band is not None:
                                self._rubber_band.deleteLater()
                            self._rubber_band = QtWidgets.QRubberBand(
                                QtWidgets.QRubberBand.Shape.Rectangle,
                                self.grid_container,
                            )
                        self._rubber_band.setGeometry(QtCore.QRect(self._rb_origin, QtCore.QSize()))
                        self._rubber_band.show()
                        is_ctrl = bool(event.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier)
                        if not is_ctrl:
                            self.clear_selection()
                        return True
            elif etype == QtCore.QEvent.Type.MouseMove and isinstance(event, QtGui.QMouseEvent):
                if self._rb_origin is not None and self._rubber_band is not None:
                    rect = QtCore.QRect(self._rb_origin, event.position().toPoint()).normalized()
                    self._rubber_band.setGeometry(rect)
                    is_ctrl = bool(event.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier)
                    for key, card in self.media_cards.items():
                        hits = card.geometry().intersects(rect)
                        if hits:
                            self.selected_archive_keys.add(key)
                            card.set_selected(True)
                        elif not is_ctrl and key in self.selected_archive_keys:
                            self.selected_archive_keys.discard(key)
                            card.set_selected(False)
                    for name, scard in self.subfolder_cards.items():
                        hits = scard.geometry().intersects(rect)
                        if hits:
                            self.selected_subfolders.add(name)
                            scard.set_selected(True)
                        elif not is_ctrl and name in self.selected_subfolders:
                            self.selected_subfolders.discard(name)
                            scard.set_selected(False)
                    self._update_delete_button_state()
                    return True
            elif etype == QtCore.QEvent.Type.MouseButtonRelease and isinstance(event, QtGui.QMouseEvent):
                if event.button() == QtCore.Qt.MouseButton.LeftButton and self._rb_origin is not None:
                    if self._rubber_band is not None:
                        self._rubber_band.hide()
                    self._rb_origin = None
                    return True
        return super().eventFilter(watched, event)

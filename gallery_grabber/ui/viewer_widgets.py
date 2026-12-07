"""
Modular UI widgets for MediaViewerDialog:
- SeekableVideoSlider with hover time/frame tooltip
- ViewerOsdToast for translucent VLC-style feedback
- ViewerInfoDrawer for Windows Photos-style metadata & quick actions
- ViewerFilmstrip for bottom thumbnail strip navigation
"""

import html
from pathlib import Path
from typing import Callable
import urllib.parse
from PySide6 import QtCore, QtGui, QtWidgets
from gallery_grabber.core.database import normalize_tags
from gallery_grabber.core.thumbnails import get_thumb_filename
from gallery_grabber.ui.icons import get_icon


def _format_size(size: int) -> str:
    val = max(0, int(size or 0))
    if val < 1024:
        return f"{val} B"
    if val < 1024 * 1024:
        return f"{val / 1024:.1f} KB"
    if val < 1024 * 1024 * 1024:
        return f"{val / (1024 * 1024):.1f} MB"
    return f"{val / (1024 * 1024 * 1024):.2f} GB"


class SeekableVideoSlider(QtWidgets.QSlider):
    """Horizontal timeline slider supporting click-to-seek, scrubbing, and responsive fixed-height hover badge."""

    seek_requested = QtCore.Signal(int)

    def __init__(
        self,
        orientation: QtCore.Qt.Orientation = QtCore.Qt.Orientation.Horizontal,
        parent=None,
        hover_formatter: Callable[[int], str] | None = None,
    ):
        super().__init__(orientation, parent)
        self.hover_formatter = hover_formatter
        self._hover_badge: QtWidgets.QLabel | None = None
        self.setFixedHeight(22)
        self.setMouseTracking(True)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_Hover, True)
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)

    def _pos_to_value(self, x: float) -> int:
        if self.maximum() <= self.minimum():
            return self.minimum()

        opt = QtWidgets.QStyleOptionSlider()
        self.initStyleOption(opt)
        groove = self.style().subControlRect(
            QtWidgets.QStyle.ComplexControl.CC_Slider,
            opt,
            QtWidgets.QStyle.SubControl.SC_SliderGroove,
            self,
        )
        handle = self.style().subControlRect(
            QtWidgets.QStyle.ComplexControl.CC_Slider,
            opt,
            QtWidgets.QStyle.SubControl.SC_SliderHandle,
            self,
        )

        if groove.isValid() and groove.width() > 0:
            if handle.isValid() and groove.width() > handle.width():
                slider_length = handle.width()
                slider_min = groove.x()
                slider_max = groove.right() - slider_length + 1
                span = max(1, slider_max - slider_min)
                pos = int(round(x)) - (slider_length // 2) - slider_min
            else:
                span = max(1, groove.width())
                pos = int(round(x)) - groove.x()
            clamped_pos = max(0, min(span, pos))
            return QtWidgets.QStyle.sliderValueFromPosition(
                self.minimum(),
                self.maximum(),
                clamped_pos,
                span,
                opt.upsideDown,
            )

        span = max(1, self.width())
        clamped_x = max(0, min(span, int(round(x))))
        return QtWidgets.QStyle.sliderValueFromPosition(
            self.minimum(), self.maximum(), clamped_x, span, opt.upsideDown
        )

    def format_hover_value(self, value: int) -> str | None:
        if self.hover_formatter is None or self.maximum() <= self.minimum():
            return None
        return self.hover_formatter(int(value))

    def _ensure_hover_badge(self) -> QtWidgets.QLabel | None:
        host = self.window()
        if host is None:
            return None
        if self._hover_badge is None or self._hover_badge.parent() is not host:
            badge = QtWidgets.QLabel(host)
            badge.setObjectName("viewerSliderBadge")
            badge.setWindowFlags(
                QtCore.Qt.WindowType.ToolTip
                | QtCore.Qt.WindowType.FramelessWindowHint
                | QtCore.Qt.WindowType.WindowDoesNotAcceptFocus
                | QtCore.Qt.WindowType.WindowTransparentForInput
            )
            badge.setAttribute(QtCore.Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            badge.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            badge.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
            badge.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            badge.setVisible(False)
            self._hover_badge = badge
        return self._hover_badge

    def _hide_hover_badge(self) -> None:
        if self._hover_badge is not None:
            self._hover_badge.hide()

    def _show_hover_badge(self, local_x: float) -> None:
        val = self._pos_to_value(local_x)
        txt = self.format_hover_value(val)
        if not txt:
            self._hide_hover_badge()
            return
        badge = self._ensure_hover_badge()
        if badge is None:
            return
        badge.setText(txt)
        badge.adjustSize()
        slider_top_left = self.mapToGlobal(QtCore.QPoint(0, 0))
        y = slider_top_left.y() - badge.height() - 6
        raw_x = slider_top_left.x() + int(round(local_x)) - (badge.width() // 2)
        min_x = slider_top_left.x()
        max_x = max(min_x, slider_top_left.x() + self.width() - badge.width())
        x = max(min_x, min(max_x, raw_x))
        badge.move(x, y)
        badge.show()
        badge.raise_()

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:
        self._show_hover_badge(event.position().x())
        super().enterEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        if not self.isSliderDown():
            self._hide_hover_badge()
        super().leaveEvent(event)

    def hideEvent(self, event: QtGui.QHideEvent) -> None:
        self._hide_hover_badge()
        super().hideEvent(event)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self.setSliderDown(True)
            val = self._pos_to_value(event.position().x())
            self.setValue(val)
            self.seek_requested.emit(val)
            self._show_hover_badge(event.position().x())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.buttons() & QtCore.Qt.MouseButton.LeftButton:
            val = self._pos_to_value(event.position().x())
            self.setValue(val)
            self.seek_requested.emit(val)
            self._show_hover_badge(event.position().x())
            event.accept()
            return
        self._show_hover_badge(event.position().x())
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            val = self._pos_to_value(event.position().x())
            self.setValue(val)
            self.seek_requested.emit(val)
            self.setSliderDown(False)
            if not self.rect().contains(event.position().toPoint()):
                self._hide_hover_badge()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class ViewerOsdToast(QtWidgets.QLabel):
    """Translucent VLC-style OSD badge overlaid on top-right of the media canvas."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("viewerOsd")
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.setVisible(False)
        self._hide_timer = QtCore.QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self.hide)

    def show_message(self, text: str, duration_ms: int = 1400) -> None:
        self.setText(text)
        self.adjustSize()
        self.setVisible(True)
        self.raise_()
        self._hide_timer.start(max(300, int(duration_ms)))


class ViewerInfoDrawer(QtWidgets.QFrame):
    """Collapsible right-side metadata and quick actions panel (Windows Photos style)."""

    copy_requested = QtCore.Signal()
    reveal_requested = QtCore.Signal()
    delete_requested = QtCore.Signal()
    edit_tags_requested = QtCore.Signal()
    tag_clicked = QtCore.Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("viewerInfoDrawer")
        self.setFixedWidth(264)
        self.setVisible(False)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        header = QtWidgets.QLabel("Informações da Mídia", self)
        header.setObjectName("sectionTitleLabel")
        layout.addWidget(header)

        scroll = QtWidgets.QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        body = QtWidgets.QWidget(scroll)
        body.setStyleSheet("background: transparent;")
        form = QtWidgets.QVBoxLayout(body)
        form.setContentsMargins(0, 0, 4, 0)
        form.setSpacing(8)

        self._fields: dict[str, QtWidgets.QLabel] = {}
        for key, title in (
            ("name", "Arquivo"),
            ("type", "Formato / Tipo"),
            ("resolution", "Dimensões"),
            ("size", "Tamanho em disco"),
            ("path", "Local na pasta"),
            ("favorite", "Favorito"),
            ("tags", "Tags"),
            ("source", "URL de origem"),
        ):
            cap = QtWidgets.QLabel(title, body)
            cap.setObjectName("subMutedLabel")
            val = QtWidgets.QLabel("—", body)
            val.setWordWrap(True)
            if key == "tags":
                val.setTextInteractionFlags(
                    QtCore.Qt.TextInteractionFlag.LinksAccessibleByMouse
                    | QtCore.Qt.TextInteractionFlag.TextSelectableByMouse
                )
                val.setOpenExternalLinks(False)
                val.linkActivated.connect(lambda href: self.tag_clicked.emit(urllib.parse.unquote(href)))
            else:
                val.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
            form.addWidget(cap)
            form.addWidget(val)
            self._fields[key] = val

        form.addStretch(1)
        scroll.setWidget(body)
        layout.addWidget(scroll, stretch=1)

        actions_box = QtWidgets.QVBoxLayout()
        actions_box.setSpacing(6)

        self.btn_copy = QtWidgets.QPushButton("Copiar Mídia (Ctrl+C)", self)
        self.btn_copy.setIcon(get_icon("copy", size=14))
        self.btn_copy.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_copy.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_copy.clicked.connect(self.copy_requested.emit)
        actions_box.addWidget(self.btn_copy)

        self.btn_edit_tags = QtWidgets.QPushButton("Editar Tags (T)", self)
        self.btn_edit_tags.setIcon(get_icon("tag", size=14))
        self.btn_edit_tags.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_edit_tags.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_edit_tags.clicked.connect(self.edit_tags_requested.emit)
        actions_box.addWidget(self.btn_edit_tags)

        self.btn_reveal = QtWidgets.QPushButton("Abrir na Pasta", self)
        self.btn_reveal.setIcon(get_icon("folder", size=14))
        self.btn_reveal.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_reveal.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_reveal.clicked.connect(self.reveal_requested.emit)
        actions_box.addWidget(self.btn_reveal)

        self.btn_delete = QtWidgets.QPushButton("Excluir Mídia (Del)", self)
        self.btn_delete.setObjectName("dangerButton")
        self.btn_delete.setIcon(get_icon("trash", color="#FFFFFF", size=14))
        self.btn_delete.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_delete.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_delete.clicked.connect(self.delete_requested.emit)
        actions_box.addWidget(self.btn_delete)

        layout.addLayout(actions_box)

    def set_item_info(
        self,
        item: dict,
        file_path: Path,
        resolution: tuple[int, int] | None = None,
    ) -> None:
        filename = item.get("filename", file_path.name)
        ext = str(item.get("extension", file_path.suffix)).lstrip(".").upper() or "—"
        mtype = str(item.get("media_type", "image")).upper()
        fsize = int(item.get("file_size") or 0)
        if fsize <= 0 and file_path.exists():
            try:
                fsize = file_path.stat().st_size
            except OSError:
                fsize = 0

        res_text = f"{resolution[0]} × {resolution[1]} px" if resolution and resolution[0] > 0 else "—"
        tags_list = normalize_tags(item.get("tags", ""))
        src_url = str(item.get("source_url") or "").strip() or "—"

        self._fields["name"].setText(filename or "—")
        self._fields["type"].setText(f"{mtype} (.{ext})")
        self._fields["resolution"].setText(res_text)
        self._fields["size"].setText(_format_size(fsize))
        self._fields["path"].setText(item.get("relative_path") or filename or "—")
        self._fields["favorite"].setText("Sim ★" if item.get("is_favorite", 0) else "Não")
        if tags_list:
            links = [
                f'<a href="{urllib.parse.quote(t)}" style="color: #0A84FF; text-decoration: none;">#{html.escape(t)}</a>'
                for t in tags_list
            ]
            self._fields["tags"].setTextFormat(QtCore.Qt.TextFormat.RichText)
            self._fields["tags"].setText("  ".join(links))
        else:
            self._fields["tags"].setTextFormat(QtCore.Qt.TextFormat.PlainText)
            self._fields["tags"].setText("Sem tags")
        self._fields["source"].setText(src_url)


class ViewerFilmstrip(QtWidgets.QFrame):
    """Collapsible horizontal thumbnail strip for quick jumping across folder items."""

    item_selected = QtCore.Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("viewerFilmstrip")
        self.setFixedHeight(78)
        self.setVisible(False)

        outer = QtWidgets.QHBoxLayout(self)
        outer.setContentsMargins(8, 6, 8, 6)
        outer.setSpacing(0)

        self.scroll = QtWidgets.QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.scroll.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.scroll.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)

        self._container = QtWidgets.QWidget(self.scroll)
        self._container.setStyleSheet("background: transparent;")
        self._layout = QtWidgets.QHBoxLayout(self._container)
        self._layout.setContentsMargins(4, 2, 4, 2)
        self._layout.setSpacing(6)
        self._layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter)
        self.scroll.setWidget(self._container)
        outer.addWidget(self.scroll)

        self._buttons: list[QtWidgets.QPushButton] = []
        self._loaded_indices: set[int] = set()
        self._items: list[dict] = []
        self._folder_root: Path | None = None
        self._current_index: int = -1
        self._built: bool = False

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        self._ensure_built()
        if 0 <= self._current_index < len(self._buttons):
            self.set_current_index(self._current_index)

    def _clear_buttons(self) -> None:
        self._loaded_indices.clear()
        self._buttons.clear()
        self._built = False
        while self._layout.count():
            it = self._layout.takeAt(0)
            w = it.widget()
            if w:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def _ensure_built(self) -> None:
        if self._built or not self._items:
            return
        self._built = True
        for idx, item in enumerate(self._items):
            btn = QtWidgets.QPushButton(self._container)
            btn.setObjectName("viewerFilmstripItem")
            btn.setFixedSize(56, 56)
            btn.setIconSize(QtCore.QSize(48, 48))
            btn.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
            btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(item.get("filename", ""))
            btn.setProperty("selected", False)
            btn.clicked.connect(lambda _chk=False, i=idx: self.item_selected.emit(i))
            self._layout.addWidget(btn)
            self._buttons.append(btn)

    def set_items(self, items: list[dict], folder_root: Path) -> None:
        self._items = list(items)
        self._folder_root = Path(folder_root).resolve()
        self._current_index = -1
        self._clear_buttons()
        if not self.isHidden():
            self._ensure_built()

    def _load_thumb(self, idx: int) -> None:
        if idx in self._loaded_indices or not (0 <= idx < len(self._buttons)):
            return
        self._loaded_indices.add(idx)
        item = self._items[idx]
        btn = self._buttons[idx]
        item_root = item.get("_folder_root") or self._folder_root
        rel = item.get("relative_path", item.get("filename", ""))
        archive_key = str(item.get("archive_key") or "")

        if item_root is not None and archive_key:
            thumb_name = get_thumb_filename(archive_key, Path(rel).name)
            thumb_path = Path(item_root) / ".gallery" / "thumbs" / thumb_name
            if thumb_path.is_file():
                pix = QtGui.QPixmap(str(thumb_path))
                if not pix.isNull():
                    btn.setIcon(QtGui.QIcon(pix))
                    return

        if item.get("media_type") == "video":
            btn.setIcon(get_icon("video", size=22))
            return
        raw_abs = item.get("abs_path")
        if raw_abs:
            path = Path(raw_abs).resolve()
        else:
            if item_root is None:
                return
            path = (Path(item_root) / rel).resolve()
        if not path.exists():
            return
        reader = QtGui.QImageReader(str(path))
        reader.setAutoTransform(True)
        orig = reader.size()
        if orig.isValid() and orig.width() > 0 and orig.height() > 0:
            reader.setScaledSize(orig.scaled(48, 48, QtCore.Qt.AspectRatioMode.KeepAspectRatio))
        else:
            reader.setScaledSize(QtCore.QSize(48, 48))
        img = reader.read()
        if not img.isNull():
            btn.setIcon(QtGui.QIcon(QtGui.QPixmap.fromImage(img)))

    def set_current_index(self, index: int) -> None:
        if not self._items or not (0 <= index < len(self._items)):
            return
        prev = self._current_index
        self._current_index = index
        if self.isHidden():
            return
        self._ensure_built()
        if not (0 <= index < len(self._buttons)):
            return
        for idx in {prev, index}:
            if 0 <= idx < len(self._buttons):
                btn = self._buttons[idx]
                btn.setProperty("selected", idx == index)
                btn.style().unpolish(btn)
                btn.style().polish(btn)

        start = max(0, index - 6)
        end = min(len(self._buttons), index + 7)
        for idx in range(start, end):
            self._load_thumb(idx)

        self.scroll.ensureWidgetVisible(self._buttons[index], 60, 10)

"""
Secondary workspace views for GalleryGrabber's multi-view Eagle/Apple Photos layout:
- FeedViewWidget (chronological recent downloads across all folders)
- FavoritesViewWidget (live curated view for starred media and custom tags + duplicate trigger)
- GlobalSearchViewWidget (cross-gallery search by filename, extension, tag, folder, favorite/unseen)
- QueueViewWidget (global activity stream & active job stop control)
"""

from __future__ import annotations

from collections import deque
from datetime import datetime
from pathlib import Path
import threading
from PySide6 import QtCore, QtGui, QtWidgets

from gallery_grabber.core.database import normalize_tags
from gallery_grabber.core.operations import delete_media_items
from gallery_grabber.core.slideshow import enrich_item_for_slideshow
from gallery_grabber.core.tags import item_matches_search_query
from gallery_grabber.core.thumbnails import (
    ThumbnailWorker,
    create_thumbnail_thread_pool,
    get_thumb_filename,
)
from gallery_grabber.ui.icons import get_icon, get_pixmap
from gallery_grabber.ui.inspector import format_bytes
from gallery_grabber.ui.theme import create_styled_menu, get_accent_color, is_dark_theme

FEED_BATCH_SIZE = 60
VIEW_SIZE_PRESETS: dict[str, int] = {
    "small": 144,
    "medium": 192,
    "large": 256,
}


class _FeedCard(QtWidgets.QFrame):
    """Clickable media card used across Novidades, Favoritos, and Busca Global."""

    clicked = QtCore.Signal()
    selection_clicked = QtCore.Signal(bool, bool)  # is_ctrl, is_shift
    favorite_toggled = QtCore.Signal(object, dict, bool)
    context_menu_requested = QtCore.Signal(object, dict, QtCore.QPoint)

    def __init__(self, folder, item: dict, card_width: int = 184, parent=None):
        super().__init__(parent)
        self._folder = folder
        self._item = item
        self._hovered = False
        self.is_selected = False
        self._raw_pixmap = self._load_preview_pixmap(folder, item)
        self.card_width = card_width
        self.setObjectName("cardFrame")
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        self.thumb_lbl = QtWidgets.QLabel(self)
        self.thumb_lbl.setObjectName("thumbPlaceholder")
        self.thumb_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)

        thumb_overlay = QtWidgets.QVBoxLayout(self.thumb_lbl)
        thumb_overlay.setContentsMargins(6, 6, 6, 6)
        top_row = QtWidgets.QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)

        self.btn_favorite = QtWidgets.QPushButton(self.thumb_lbl)
        self.btn_favorite.setFixedSize(22, 22)
        self.btn_favorite.setCheckable(True)
        self.btn_favorite.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_favorite.setStyleSheet(
            "QPushButton { background-color: rgba(20, 20, 22, 0.72); border: 1px solid rgba(255, 255, 255, 0.16); border-radius: 11px; padding: 0px; }"
            "QPushButton:hover { background-color: rgba(20, 20, 22, 0.92); }"
        )
        self.btn_favorite.clicked.connect(self._on_favorite_clicked)
        self.set_favorite_visual(bool(self._item.get("is_favorite", 0)))
        top_row.addWidget(self.btn_favorite)

        top_row.addStretch()
        ext = str(item.get("extension") or "").lstrip(".").upper()
        self.ext_badge = QtWidgets.QLabel(f".{ext}" if ext else "", self.thumb_lbl)
        self.ext_badge.setStyleSheet(
            "background-color: rgba(20, 20, 22, 0.78); color: #F5F5F7; "
            "border-radius: 4px; padding: 1px 5px; font-size: 9px; font-weight: 700;"
        )
        self.ext_badge.setVisible(bool(ext))
        top_row.addWidget(self.ext_badge)
        thumb_overlay.addLayout(top_row)
        thumb_overlay.addStretch()

        layout.addWidget(self.thumb_lbl)

        self.title_lbl = QtWidgets.QLabel("", self)
        self.title_lbl.setObjectName("mediaTitle")
        fname = item.get("filename", "")
        tags_str = ", ".join(normalize_tags(item.get("tags", "")))
        tip = f"{folder.title} / {fname}" + (f"\nTags: {tags_str}" if tags_str else "")
        self.title_lbl.setToolTip(tip)
        layout.addWidget(self.title_lbl)

        meta_row = QtWidgets.QHBoxLayout()
        meta_row.setContentsMargins(0, 0, 0, 0)
        meta_row.setSpacing(4)
        self.sub_icon = QtWidgets.QLabel(self)
        self.sub_icon.setFixedSize(12, 12)
        self.sub_icon.setPixmap(get_pixmap("folder", size=11))
        meta_row.addWidget(self.sub_icon)

        self.sub_lbl = QtWidgets.QLabel("", self)
        self.sub_lbl.setObjectName("subMutedLabel")
        self.sub_lbl.setToolTip(f"Pasta: {folder.title}" + (f" · Tags: {tags_str}" if tags_str else ""))
        meta_row.addWidget(self.sub_lbl, stretch=1)
        layout.addLayout(meta_row)

        self.set_card_width(card_width)

    def set_favorite_visual(self, is_fav: bool) -> None:
        self._item["is_favorite"] = 1 if is_fav else 0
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
        new_state = not bool(self._item.get("is_favorite", 0))
        self._folder.db.set_favorite(self._item.get("archive_key", ""), new_state)
        self.set_favorite_visual(new_state)
        self.favorite_toggled.emit(self._folder, self._item, new_state)

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:
        self._hovered = True
        self.btn_favorite.setVisible(True)
        super().enterEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        self._hovered = False
        self.btn_favorite.setVisible(bool(self._item.get("is_favorite", 0)))
        super().leaveEvent(event)

    def _apply_raw_pixmap(self) -> None:
        thumb_w = self.thumb_lbl.width() or max(124, self.card_width - 16)
        thumb_h = self.thumb_lbl.height() or max(96, int(self.card_width * 0.80))
        if self._raw_pixmap is not None and not self._raw_pixmap.isNull():
            scaled = self._raw_pixmap.scaled(
                thumb_w,
                thumb_h,
                QtCore.Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                QtCore.Qt.TransformationMode.SmoothTransformation,
            )
            self.thumb_lbl.setText("")
            self.thumb_lbl.setPixmap(scaled)
        else:
            media_type = self._item.get("media_type", "image")
            self.thumb_lbl.setPixmap(QtGui.QPixmap())
            self.thumb_lbl.setText("VÍDEO" if media_type == "video" else ("GIF" if media_type == "gif" else "IMAGEM"))

    def needs_thumbnail(self) -> bool:
        return self._raw_pixmap is None or self._raw_pixmap.isNull()

    def set_thumbnail_pixmap(self, pixmap: QtGui.QPixmap) -> None:
        if pixmap and not pixmap.isNull():
            self._raw_pixmap = pixmap
            self._apply_raw_pixmap()

    def set_thumbnail_image(self, image: QtGui.QImage) -> None:
        if image and not image.isNull():
            self.set_thumbnail_pixmap(QtGui.QPixmap.fromImage(image))

    def set_card_width(self, card_width: int) -> None:
        w = max(120, min(360, int(card_width)))
        self.card_width = w
        h = int(w * 1.15)
        thumb_w = w - 16
        thumb_h = int(w * 0.80)
        self.setFixedSize(w, h)
        self.thumb_lbl.setFixedSize(thumb_w, thumb_h)
        self._apply_raw_pixmap()

        fm = self.fontMetrics()
        fname = self._item.get("filename", "")
        self.title_lbl.setText(fm.elidedText(fname, QtCore.Qt.TextElideMode.ElideMiddle, thumb_w))
        size_bytes = int(self._item.get("file_size", 0) or 0)
        meta_text = f"{self._folder.title} · {format_bytes(size_bytes)}" if size_bytes > 0 else self._folder.title
        self.sub_lbl.setText(fm.elidedText(meta_text, QtCore.Qt.TextElideMode.ElideRight, max(40, thumb_w - 16)))

    @staticmethod
    def _load_preview_pixmap(folder, item: dict) -> QtGui.QPixmap | None:
        archive_key = item.get("archive_key", "")
        rel_path = item.get("relative_path", item.get("filename", ""))
        thumb_name = get_thumb_filename(archive_key, Path(rel_path).name)
        thumb_path = folder.thumbs_dir / thumb_name
        if thumb_path.is_file():
            pix = QtGui.QPixmap(str(thumb_path))
            if not pix.isNull():
                return pix
        return None

    def set_selected(self, selected: bool) -> None:
        self.is_selected = bool(selected)
        if self.is_selected:
            tint = "rgba(10, 132, 255, 0.16)" if is_dark_theme() else "rgba(0, 122, 255, 0.12)"
            self.setStyleSheet(
                f"QFrame#cardFrame {{ background-color: {tint}; border: 2px solid {get_accent_color()}; border-radius: 8px; }}"
            )
        else:
            self.setStyleSheet("")

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            mods = event.modifiers()
            is_ctrl = bool(mods & QtCore.Qt.KeyboardModifier.ControlModifier)
            is_shift = bool(mods & QtCore.Qt.KeyboardModifier.ShiftModifier)
            if is_ctrl or is_shift:
                self.selection_clicked.emit(is_ctrl, is_shift)
            else:
                self.clicked.emit()
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event: QtGui.QContextMenuEvent) -> None:
        self.context_menu_requested.emit(self._folder, self._item, event.globalPos())
        event.accept()


class _MultiColMediaView(QtWidgets.QWidget):
    """Shared responsive multi-column card grid container for secondary workspace views."""

    media_opened = QtCore.Signal(object, list, int)  # folder, folder_items, index_in_folder
    favorite_changed = QtCore.Signal()
    slideshow_requested = QtCore.Signal(list, str)   # enriched items, order
    folder_open_requested = QtCore.Signal(object)    # GalleryFolder
    card_size_changed = QtCore.Signal(int)

    def __init__(self, parent=None, thread_pool: QtCore.QThreadPool | None = None):
        super().__init__(parent)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        self.thread_pool = thread_pool or create_thumbnail_thread_pool(self)
        self.target_card_width: int = 184
        self._active_size_preset: str | None = "medium"
        self._size_preset_buttons: dict[str, QtWidgets.QPushButton] = {}
        self._use_trash: bool = True
        self.selected_keys: set[tuple[Path, str]] = set()
        self._last_selected_key: tuple[Path, str] | None = None
        self._folders: list = []
        self._entries: list[tuple[object, dict]] = []
        self._folder_items_cache: dict[Path, list[dict]] = {}
        self._folder_item_pos_cache: dict[Path, dict[str, int]] = {}
        self._load_generation: int = 0
        self._pending_query_callbacks: dict[int, object] = {}
        self._rendered_count: int = 0
        self._cards: list[_FeedCard] = []
        self._cards_by_key: dict[tuple[Path, str], _FeedCard] = {}
        self._pending_thumbs: set[tuple[Path, str]] = set()
        self._inflight_workers: dict[tuple[Path, str], ThumbnailWorker] = {}
        self._thumb_cancel_event = threading.Event()

        self._thumb_paint_queue: deque[tuple[tuple[Path, str], QtGui.QImage | str]] = deque()
        self._thumb_paint_timer = QtCore.QTimer(self)
        self._thumb_paint_timer.setInterval(16)
        self._thumb_paint_timer.timeout.connect(self._drain_thumb_paint_queue)

        self._visible_thumb_timer = QtCore.QTimer(self)
        self._visible_thumb_timer.setSingleShot(True)
        self._visible_thumb_timer.setInterval(30)
        self._visible_thumb_timer.timeout.connect(self._request_visible_thumbnails)

        self._resize_timer = QtCore.QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(40)
        self._resize_timer.timeout.connect(self._realign_grid)

    def cancel_pending_thumbnails(self) -> None:
        self._thumb_cancel_event.set()
        self._thumb_cancel_event = threading.Event()
        self._visible_thumb_timer.stop()
        self._thumb_paint_timer.stop()
        self._thumb_paint_queue.clear()
        self._pending_thumbs.clear()
        self._inflight_workers.clear()

    def hideEvent(self, event: QtGui.QHideEvent) -> None:
        self.cancel_pending_thumbnails()
        super().hideEvent(event)

    def _init_scroll_area(self, parent_layout: QtWidgets.QVBoxLayout) -> None:
        self.scroll = QtWidgets.QScrollArea(self)
        self.scroll.setObjectName("transparentScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.scroll.verticalScrollBar().valueChanged.connect(self._on_scroll_changed)

        self._grid_container = QtWidgets.QWidget(self.scroll)
        self._grid = QtWidgets.QGridLayout(self._grid_container)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(14)
        self._grid.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop | QtCore.Qt.AlignmentFlag.AlignLeft)
        self.scroll.setWidget(self._grid_container)
        self.scroll.viewport().installEventFilter(self)
        self._grid_container.installEventFilter(self)
        parent_layout.addWidget(self.scroll, stretch=1)

    def _add_size_preset_controls(
        self,
        target_layout: QtWidgets.QHBoxLayout,
        parent: QtWidgets.QWidget,
    ) -> None:
        """Adds compact P / M / G card size buttons to the view header bar."""
        tips = {
            "small": "Cards Pequenos (atalho: Ctrl+Scroll)",
            "medium": "Cards Médios (atalho: Ctrl+Scroll)",
            "large": "Cards Grandes (atalho: Ctrl+Scroll)",
        }
        labels = {"small": "P", "medium": "M", "large": "G"}
        self._size_preset_buttons = {}
        for key in ("small", "medium", "large"):
            btn = QtWidgets.QPushButton(labels[key], parent)
            btn.setObjectName("sizePresetBtn")
            btn.setCheckable(True)
            btn.setChecked(self._active_size_preset == key)
            btn.setFixedSize(30, 28)
            btn.setToolTip(tips[key])
            btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, k=key: self.set_size_preset(k))
            target_layout.addWidget(btn)
            self._size_preset_buttons[key] = btn

    def set_size_preset(self, preset_key: str) -> None:
        if preset_key not in VIEW_SIZE_PRESETS:
            return
        self._active_size_preset = preset_key
        for k, btn in self._size_preset_buttons.items():
            btn.blockSignals(True)
            btn.setChecked(k == preset_key)
            btn.blockSignals(False)
        self.set_card_size(VIEW_SIZE_PRESETS[preset_key], from_preset=True)

    def set_card_size(
        self, width: int, from_preset: bool = False, emit_signal: bool = True
    ) -> None:
        clamped = max(120, min(320, int(width)))
        self.target_card_width = clamped
        if not from_preset:
            matched = next((k for k, v in VIEW_SIZE_PRESETS.items() if v == clamped), None)
            self._active_size_preset = matched
            for k, btn in self._size_preset_buttons.items():
                btn.blockSignals(True)
                btn.setChecked(k == matched)
                btn.blockSignals(False)
        if emit_signal:
            self.card_size_changed.emit(clamped)
        self._realign_grid()

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:
        if (
            event.type() == QtCore.QEvent.Type.Wheel
            and isinstance(event, QtGui.QWheelEvent)
            and watched in (self.scroll.viewport(), self._grid_container)
            and bool(event.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier)
        ):
            delta = event.angleDelta().y() or event.pixelDelta().y()
            if delta != 0:
                step = 18 if delta > 0 else -18
                self.set_card_size(self.target_card_width + step, from_preset=False)
                return True
        return super().eventFilter(watched, event)

    def _on_scroll_changed(self, value: int) -> None:
        if self._cards:
            self._visible_thumb_timer.start()
        if self._rendered_count >= len(self._entries):
            return
        sb = self.scroll.verticalScrollBar()
        if sb.maximum() <= 0 or value >= sb.maximum() - 280:
            self._render_next_batch()

    def _emit_slideshow(self, order: str = "current") -> None:
        if not self._entries:
            return
        enriched = [
            enrich_item_for_slideshow(item, folder=folder)
            for folder, item in self._entries
        ]
        if enriched:
            self.slideshow_requested.emit(enriched, order)

    def _update_slideshow_buttons(self) -> None:
        has_items = bool(self._entries)
        for btn_name in ("btn_slideshow", "btn_slideshow_shuffle"):
            btn = getattr(self, btn_name, None)
            if btn is not None:
                btn.setEnabled(has_items)

    def _compute_feed_metrics(self) -> tuple[int, int]:
        spacing = self._grid.horizontalSpacing()
        if spacing < 0:
            spacing = 14
        target = max(120, min(320, int(self.target_card_width)))
        vp_w = self.scroll.viewport().width()
        avail = vp_w if vp_w >= 260 else max(self.width() - 32, 0)
        if avail <= 260:
            return 4, target
        cols = max(1, (avail + spacing) // (target + spacing))
        fitted = max(120, min(360, (avail - (cols - 1) * spacing) // cols))
        return cols, fitted

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        QtCore.QTimer.singleShot(0, self._realign_grid)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._resize_timer.start()

    def _realign_grid(self) -> None:
        if not self._cards:
            return
        cols, fitted_w = self._compute_feed_metrics()
        for idx, card in enumerate(self._cards):
            if card.card_width != fitted_w:
                card.set_card_width(fitted_w)
            self._grid.addWidget(card, idx // cols, idx % cols)
        self._visible_thumb_timer.start()

    def _clear_grid(self) -> None:
        self.cancel_pending_thumbnails()
        self.selected_keys.clear()
        self._last_selected_key = None
        self._cards.clear()
        self._cards_by_key.clear()
        self._rendered_count = 0
        while self._grid.count():
            it = self._grid.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()

    def _enqueue_thumb_paint(self, card_key: tuple[Path, str], payload: QtGui.QImage | str) -> None:
        card = self._cards_by_key.get(card_key)
        if card is None or not card.needs_thumbnail():
            return
        self._thumb_paint_queue.append((card_key, payload))
        if not self._thumb_paint_timer.isActive():
            self._thumb_paint_timer.start()

    def _drain_thumb_paint_queue(self) -> None:
        batch = 8
        while batch > 0 and self._thumb_paint_queue:
            card_key, payload = self._thumb_paint_queue.popleft()
            card = self._cards_by_key.get(card_key)
            if card is None or not card.needs_thumbnail():
                continue
            if isinstance(payload, QtGui.QImage):
                if not payload.isNull():
                    card.set_thumbnail_image(payload)
                    batch -= 1
            else:
                pix = QtGui.QPixmap(payload)
                if not pix.isNull():
                    card.set_thumbnail_pixmap(pix)
                    batch -= 1
        if not self._thumb_paint_queue:
            self._thumb_paint_timer.stop()

    @QtCore.Slot(str, QtGui.QImage)
    def _on_worker_image_ready(self, archive_key: str, image: QtGui.QImage) -> None:
        if image.isNull():
            return
        for ck in [k for k in self._cards_by_key if k[1] == archive_key]:
            self._enqueue_thumb_paint(ck, image)

    @QtCore.Slot(str, str)
    def _on_worker_finished(self, archive_key: str, _thumb_path: str) -> None:
        for ck in [k for k in list(self._inflight_workers.keys()) if k[1] == archive_key]:
            self._inflight_workers.pop(ck, None)

    def _request_visible_thumbnails(self) -> None:
        if not self._cards or not hasattr(self, "scroll"):
            return
        cols, fitted_w = self._compute_feed_metrics()
        spacing = self._grid.verticalSpacing()
        if spacing < 0:
            spacing = 14
        row_h = max(1, int(fitted_w * 1.15) + spacing)
        vbar = self.scroll.verticalScrollBar()
        scroll_y = vbar.value() if vbar is not None else 0
        viewport_h = self.scroll.viewport().height() or 600
        y_min = max(0, scroll_y - viewport_h)
        y_max = scroll_y + (viewport_h * 2)

        first_row = y_min // row_h
        last_row = max(first_row, y_max // row_h)
        first_idx = max(0, first_row * cols)
        last_idx = min(len(self._cards), (last_row + 1) * cols)

        for idx in range(first_idx, last_idx):
            card = self._cards[idx]
            if not card.needs_thumbnail():
                continue
            folder = card._folder
            item = card._item
            akey = str(item.get("archive_key") or "")
            if not akey:
                continue
            card_key = (folder.path, akey)
            if card_key in self._pending_thumbs:
                continue
            self._pending_thumbs.add(card_key)

            rel_path = item.get("relative_path", item.get("filename", ""))
            media_file = folder.path / rel_path
            thumb_name = get_thumb_filename(akey, media_file.name)
            thumb_path = folder.thumbs_dir / thumb_name
            if thumb_path.is_file():
                self._enqueue_thumb_paint(card_key, str(thumb_path))
                continue
            if not media_file.is_file():
                continue

            worker = ThumbnailWorker(
                akey,
                media_file,
                folder.thumbs_dir,
                cancel_event=self._thumb_cancel_event,
            )
            worker.signals.image_ready.connect(self._on_worker_image_ready)
            worker.signals.finished.connect(self._on_worker_finished)
            self._inflight_workers[card_key] = worker
            self.thread_pool.start(worker)

    def _render_next_batch(self, batch_size: int = FEED_BATCH_SIZE) -> int:
        if self._rendered_count >= len(self._entries):
            return 0
        cols, fitted_w = self._compute_feed_metrics()
        start = self._rendered_count
        end = min(len(self._entries), start + max(1, int(batch_size)))
        self._grid_container.setUpdatesEnabled(False)
        try:
            for idx in range(start, end):
                folder, item = self._entries[idx]
                card = _FeedCard(folder, item, card_width=fitted_w, parent=self._grid_container)
                all_folder_items = self._folder_items_cache.get(folder.path, [item])
                key = str(item.get("archive_key") or "")
                pos_in_folder = self._folder_item_pos_cache.get(folder.path, {}).get(key, 0)
                card.clicked.connect(
                    lambda f=folder, lst=all_folder_items, i=pos_in_folder: self.media_opened.emit(f, lst, i)
                )
                if key:
                    card.selection_clicked.connect(
                        lambda is_c, is_s, f=folder, it=item: self._on_card_selection_clicked(f, it, is_c, is_s)
                    )
                card.favorite_toggled.connect(lambda _f, _it, _st: self.favorite_changed.emit())
                card.context_menu_requested.connect(self._on_card_context_menu)
                self._cards.append(card)
                if key:
                    ck = (folder.path, key)
                    self._cards_by_key[ck] = card
                    if ck in self.selected_keys:
                        card.set_selected(True)
                self._grid.addWidget(card, idx // cols, idx % cols)
            self._rendered_count = end
        finally:
            self._grid_container.setUpdatesEnabled(True)
        self._visible_thumb_timer.start()
        return end - start

    def _render_entries(
        self,
        entries: list[tuple[object, dict]],
        folder_items_cache: dict[Path, list[dict]],
        empty_icon: str,
        empty_title: str,
        empty_desc: str,
    ) -> None:
        self._clear_grid()
        self._entries = entries
        self._folder_items_cache = folder_items_cache
        self._folder_item_pos_cache = {
            fpath: {
                str(fi.get("archive_key") or ""): i
                for i, fi in enumerate(flist)
                if fi.get("archive_key")
            }
            for fpath, flist in folder_items_cache.items()
        }
        self._update_slideshow_buttons()

        if not entries:
            empty_card = QtWidgets.QFrame(self._grid_container)
            empty_card.setObjectName("emptyViewCard")
            empty_card.setFixedSize(420, 176)
            ec_layout = QtWidgets.QVBoxLayout(empty_card)
            ec_layout.setContentsMargins(24, 24, 24, 24)
            ec_layout.setSpacing(8)
            ec_layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)

            icon_lbl = QtWidgets.QLabel(empty_card)
            icon_lbl.setPixmap(get_pixmap(empty_icon, color=get_accent_color(), size=32))
            icon_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            ec_layout.addWidget(icon_lbl)

            t_lbl = QtWidgets.QLabel(empty_title, empty_card)
            t_lbl.setObjectName("cardTitle")
            t_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            ec_layout.addWidget(t_lbl)

            d_lbl = QtWidgets.QLabel(empty_desc, empty_card)
            d_lbl.setObjectName("subMutedLabel")
            d_lbl.setWordWrap(True)
            d_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            ec_layout.addWidget(d_lbl)

            self._grid.addWidget(empty_card, 0, 0)
            return

        self._render_next_batch()

    def clear_selection(self) -> None:
        self.selected_keys.clear()
        self._last_selected_key = None
        for card in self._cards:
            if card.is_selected:
                card.set_selected(False)

    def select_all(self) -> None:
        self.selected_keys = {
            (f.path, str(it.get("archive_key") or ""))
            for f, it in self._entries
            if it.get("archive_key")
        }
        for ck, card in self._cards_by_key.items():
            card.set_selected(ck in self.selected_keys)

    def _selected_entries(self) -> list[tuple[object, dict]]:
        if not self.selected_keys:
            return []
        return [
            (f, it)
            for f, it in self._entries
            if (f.path, str(it.get("archive_key") or "")) in self.selected_keys
        ]

    def _on_card_selection_clicked(
        self, folder, item: dict, is_ctrl: bool = False, is_shift: bool = False
    ) -> None:
        self.setFocus()
        key = str(item.get("archive_key") or "")
        if not key:
            return
        ck = (folder.path, key)
        ordered = [
            (f.path, str(it.get("archive_key") or ""))
            for f, it in self._entries
            if it.get("archive_key")
        ]
        if is_shift and self._last_selected_key in ordered and ck in ordered:
            s_idx = ordered.index(self._last_selected_key)
            e_idx = ordered.index(ck)
            if s_idx > e_idx:
                s_idx, e_idx = e_idx, s_idx
            if not is_ctrl:
                self.selected_keys.clear()
            for target_k in ordered[s_idx : e_idx + 1]:
                self.selected_keys.add(target_k)
        elif is_ctrl:
            if ck in self.selected_keys:
                self.selected_keys.discard(ck)
            else:
                self.selected_keys.add(ck)
                self._last_selected_key = ck
        else:
            self.selected_keys = {ck}
            self._last_selected_key = ck

        for k_card, card in self._cards_by_key.items():
            card.set_selected(k_card in self.selected_keys)

    def _delete_selected_entries(self) -> None:
        selected = self._selected_entries()
        if not selected:
            return
        confirm = QtWidgets.QMessageBox.question(
            self,
            "Confirmar Exclusão",
            f"Deseja excluir {len(selected)} arquivo(s) selecionado(s)?\n"
            "Os arquivos serão removidos e marcados para não serem baixados novamente.",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.Yes,
        )
        if confirm != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        by_folder: dict[object, list[dict]] = {}
        for folder, item in selected:
            by_folder.setdefault(folder, []).append(item)
        for folder, items in by_folder.items():
            delete_media_items(folder, items, use_trash=self._use_trash)
        self.selected_keys.clear()
        self.favorite_changed.emit()

    def _prompt_batch_tags(self, selected: list[tuple[object, dict]]) -> None:
        if not selected:
            return
        sample_tags = ", ".join(normalize_tags(selected[0][1].get("tags", "")))
        text, ok = QtWidgets.QInputDialog.getText(
            self,
            "Editar Tags em Lote",
            f"Definir tags para {len(selected)} itens (separadas por vírgula):",
            text=sample_tags,
        )
        if not ok:
            return
        for folder, item in selected:
            k = str(item.get("archive_key") or "")
            if k:
                updated = folder.db.set_tags(k, text)
                item["tags"] = ",".join(updated)
        self.favorite_changed.emit()

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        if event.matches(QtGui.QKeySequence.StandardKey.SelectAll):
            self.select_all()
            event.accept()
            return
        if event.key() == QtCore.Qt.Key.Key_Delete and self.selected_keys:
            self._delete_selected_entries()
            event.accept()
            return
        if event.key() == QtCore.Qt.Key.Key_Escape and self.selected_keys:
            self.clear_selection()
            event.accept()
            return
        super().keyPressEvent(event)

    def _prompt_edit_item_tags(self, folder, item: dict) -> None:
        key = str(item.get("archive_key") or "")
        if not key:
            return
        cur_tags = ", ".join(normalize_tags(item.get("tags", "")))
        text, ok = QtWidgets.QInputDialog.getText(
            self,
            "Editar Tags",
            f"Tags para '{item.get('filename', '')}' (separadas por vírgula):",
            text=cur_tags,
        )
        if not ok:
            return
        updated = folder.db.set_tags(key, text)
        item["tags"] = ",".join(updated)
        self.favorite_changed.emit()

    def _delete_single_item(self, folder, item: dict) -> None:
        confirm = QtWidgets.QMessageBox.question(
            self,
            "Confirmar Exclusão",
            f"Deseja excluir '{item.get('filename', '')}'?\n"
            "O arquivo será removido e marcado para não ser baixado novamente.",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.Yes,
        )
        if confirm != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        delete_media_items(folder, [item], use_trash=self._use_trash)
        self.favorite_changed.emit()

    def _on_card_context_menu(self, folder, item: dict, global_pos: QtCore.QPoint) -> None:
        key = str(item.get("archive_key") or "")
        ck = (folder.path, key)
        selected_entries = self._selected_entries() if (ck in self.selected_keys and len(self.selected_keys) > 1) else []
        if selected_entries:
            cnt = len(selected_entries)
            menu = create_styled_menu(self)
            play_sel_act = menu.addAction(get_icon("play"), f"Slideshow dos {cnt} Selecionados")
            fav_sel_act = menu.addAction(get_icon("star_filled", color="#FFD60A"), f"Favoritar {cnt} Selecionados")
            unfav_sel_act = menu.addAction(get_icon("star"), f"Remover {cnt} dos Favoritos")
            tags_sel_act = menu.addAction(get_icon("tag"), f"Editar Tags em Lote ({cnt})...")
            menu.addSeparator()
            del_sel_act = menu.addAction(get_icon("trash"), f"Excluir {cnt} Selecionados (Del)")

            chosen = menu.exec(global_pos)
            if chosen == play_sel_act:
                enriched = [enrich_item_for_slideshow(it, folder=f) for f, it in selected_entries]
                self.slideshow_requested.emit(enriched, "current")
            elif chosen in (fav_sel_act, unfav_sel_act):
                new_state = chosen == fav_sel_act
                for f, it in selected_entries:
                    k = str(it.get("archive_key") or "")
                    if k:
                        f.db.set_favorite(k, new_state)
                        it["is_favorite"] = 1 if new_state else 0
                self.favorite_changed.emit()
            elif chosen == tags_sel_act:
                self._prompt_batch_tags(selected_entries)
            elif chosen == del_sel_act:
                self._delete_selected_entries()
            return

        all_folder_items = self._folder_items_cache.get(folder.path, [item])
        pos_in_folder = next(
            (i for i, fi in enumerate(all_folder_items) if str(fi.get("archive_key") or "") == key),
            0,
        )
        is_fav = bool(item.get("is_favorite", 0))
        rel = item.get("relative_path", item.get("filename", ""))
        media_path = (Path(folder.path) / rel).resolve()

        menu = create_styled_menu(self)
        open_act = menu.addAction(get_icon("image"), "Abrir no Visualizador")
        open_folder_act = menu.addAction(get_icon("folder"), "Abrir Pasta na Biblioteca")
        reveal_act = menu.addAction(get_icon("external_link"), "Mostrar no Gerenciador de Arquivos")
        menu.addSeparator()
        fav_act = menu.addAction(
            get_icon("star_filled", color="#FFD60A") if is_fav else get_icon("star"),
            "Remover dos Favoritos" if is_fav else "Favoritar",
        )
        tags_act = menu.addAction(get_icon("tag"), "Editar Tags...")
        menu.addSeparator()
        del_act = menu.addAction(get_icon("trash"), "Excluir")

        chosen = menu.exec(global_pos)
        if chosen == open_act:
            self.media_opened.emit(folder, all_folder_items, pos_in_folder)
        elif chosen == open_folder_act:
            self.folder_open_requested.emit(folder)
        elif chosen == reveal_act:
            target_dir = media_path.parent if media_path.exists() else Path(folder.path)
            if target_dir.is_dir():
                QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(target_dir)))
        elif chosen == fav_act:
            card = self._cards_by_key.get((folder.path, key))
            if card is not None:
                card._on_favorite_clicked()
            else:
                new_state = not is_fav
                folder.db.set_favorite(key, new_state)
                item["is_favorite"] = 1 if new_state else 0
                self.favorite_changed.emit()
        elif chosen == tags_act:
            self._prompt_edit_item_tags(folder, item)
        elif chosen == del_act:
            self._delete_single_item(folder, item)


    def _start_async_query(self, query_fn, on_ready) -> None:
        self._load_generation += 1
        gen = self._load_generation
        self._pending_query_callbacks[gen] = on_ready
        signals = _ViewQuerySignals()
        signals.finished.connect(
            self._on_async_query_finished,
            QtCore.Qt.ConnectionType.QueuedConnection,
        )
        worker = _ViewQueryWorker(gen, query_fn, signals)
        self.thread_pool.start(worker)

    @QtCore.Slot(int, object)
    def _on_async_query_finished(self, gen: int, payload: object) -> None:
        cb = self._pending_query_callbacks.pop(gen, None)
        if gen != self._load_generation or cb is None:
            return
        cb(payload)


class _ViewQuerySignals(QtCore.QObject):
    finished = QtCore.Signal(int, object)


class _ViewQueryWorker(QtCore.QRunnable):
    def __init__(self, generation: int, fn, signals: _ViewQuerySignals):
        super().__init__()
        self.generation = generation
        self.fn = fn
        self.signals = signals

    def run(self) -> None:
        try:
            result = self.fn()
        except Exception:
            result = None
        try:
            self.signals.finished.emit(self.generation, result)
        except RuntimeError:
            pass


class FeedViewWidget(_MultiColMediaView):
    """Chronological feed of the most recently downloaded media across all galleries."""

    def __init__(self, parent=None, thread_pool: QtCore.QThreadPool | None = None):
        super().__init__(parent, thread_pool=thread_pool)
        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 0)
        layout.setSpacing(12)

        header = QtWidgets.QFrame(self)
        header.setObjectName("viewHeaderBar")
        h_layout = QtWidgets.QHBoxLayout(header)
        h_layout.setContentsMargins(14, 10, 14, 10)
        h_layout.setSpacing(10)

        title_col = QtWidgets.QVBoxLayout()
        title_col.setSpacing(2)
        lbl_title = QtWidgets.QLabel("Novidades", header)
        lbl_title.setObjectName("sectionTitle")
        self.lbl_subtitle = QtWidgets.QLabel("Últimos arquivos baixados em todas as suas galerias", header)
        self.lbl_subtitle.setObjectName("subMutedLabel")
        title_col.addWidget(lbl_title)
        title_col.addWidget(self.lbl_subtitle)
        h_layout.addLayout(title_col, stretch=1)

        self.btn_only_unseen = QtWidgets.QPushButton("Não vistos", header)
        self.btn_only_unseen.setObjectName("filterTabBtn")
        self.btn_only_unseen.setCheckable(True)
        self.btn_only_unseen.setIcon(get_icon("eye", size=15))
        self.btn_only_unseen.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_only_unseen.toggled.connect(lambda _c: self.refresh())
        h_layout.addWidget(self.btn_only_unseen)

        self._add_size_preset_controls(h_layout, header)

        self.btn_refresh = QtWidgets.QPushButton("Atualizar", header)
        self.btn_refresh.setIcon(get_icon("refresh", size=15))
        self.btn_refresh.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_refresh.clicked.connect(lambda: self.refresh())
        h_layout.addWidget(self.btn_refresh)

        self.btn_slideshow = QtWidgets.QPushButton("Slideshow", header)
        self.btn_slideshow.setObjectName("primaryButton")
        self.btn_slideshow.setIcon(get_icon("play", color="#FFFFFF", size=14))
        self.btn_slideshow.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_slideshow.setEnabled(False)
        self.btn_slideshow.clicked.connect(lambda: self._emit_slideshow("current"))
        h_layout.addWidget(self.btn_slideshow)

        self.btn_slideshow_shuffle = QtWidgets.QPushButton(header)
        self.btn_slideshow_shuffle.setObjectName("iconButton")
        self.btn_slideshow_shuffle.setIcon(get_icon("shuffle", size=15))
        self.btn_slideshow_shuffle.setFixedSize(32, 32)
        self.btn_slideshow_shuffle.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_slideshow_shuffle.setToolTip("Slideshow aleatório")
        self.btn_slideshow_shuffle.setEnabled(False)
        self.btn_slideshow_shuffle.clicked.connect(lambda: self._emit_slideshow("random"))
        h_layout.addWidget(self.btn_slideshow_shuffle)

        layout.addWidget(header)

        self.tag_chips_scroll = QtWidgets.QScrollArea(self)
        self.tag_chips_scroll.setWidgetResizable(True)
        self.tag_chips_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.tag_chips_scroll.setFixedHeight(36)
        self.tag_chips_scroll.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tag_chips_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.tag_chips_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.tag_chips_container = QtWidgets.QWidget(self.tag_chips_scroll)
        self.tag_chips_container.setStyleSheet("background: transparent;")
        self.tag_chips_layout = QtWidgets.QHBoxLayout(self.tag_chips_container)
        self.tag_chips_layout.setContentsMargins(0, 2, 0, 2)
        self.tag_chips_layout.setSpacing(6)
        self.tag_chips_layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter)
        self.tag_chips_scroll.setWidget(self.tag_chips_container)
        self.tag_chips_scroll.setVisible(False)
        layout.addWidget(self.tag_chips_scroll)

        self._init_scroll_area(layout)

    def _toggle_tag_in_query(self, tag: str) -> None:
        token = f"#{tag.lstrip('#')}"
        parts = [p for p in self._query.split() if p]
        low_parts = [p.lower() for p in parts]
        if token.lower() in low_parts:
            idx = low_parts.index(token.lower())
            parts.pop(idx)
        else:
            parts.append(token)
        self.search_edit.setText(" ".join(parts))
        self.setFocus()

    def _rebuild_tag_chips(self, tag_counts: dict[str, int]) -> None:
        while self.tag_chips_layout.count():
            child = self.tag_chips_layout.takeAt(0)
            w = child.widget()
            if w is not None:
                w.deleteLater()

        if not tag_counts:
            self.tag_chips_scroll.setVisible(False)
            return

        top_tags = sorted(tag_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:40]
        active_tokens = {p.lower() for p in self._query.split() if p}
        for tag, count in top_tags:
            btn = QtWidgets.QPushButton(f"#{tag} ({count})", self.tag_chips_container)
            btn.setObjectName("filterTabBtn")
            btn.setCheckable(True)
            btn.setChecked(f"#{tag}".lower() in active_tokens)
            btn.setFixedHeight(26)
            btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, t=tag: self._toggle_tag_in_query(t))
            self.tag_chips_layout.addWidget(btn)

        self.tag_chips_layout.addStretch(1)
        self.tag_chips_scroll.setVisible(True)

    @staticmethod
    def _collect_feed_data(folders: list, only_unseen: bool) -> tuple[list[tuple[object, dict]], dict[Path, list[dict]]]:
        collected: list[tuple[object, dict]] = []
        folder_items_cache: dict[Path, list[dict]] = {}
        for folder in folders:
            try:
                if hasattr(folder.db, "get_recent_items"):
                    rows = [dict(r) for r in folder.db.get_recent_items(limit=80, only_unseen=only_unseen)]
                else:
                    rows = [dict(r) for r in folder.db.get_items(status="PRESENT")]
                    if only_unseen:
                        rows = [r for r in rows if not r.get("is_seen", 0)]
            except Exception:
                continue
            folder_items_cache[folder.path] = rows
            for row in rows:
                collected.append((folder, row))
        collected.sort(
            key=lambda pair: (str(pair[1].get("created_at") or ""), int(pair[1].get("id") or 0)),
            reverse=True,
        )
        return collected[:80], folder_items_cache

    def _apply_feed_data(self, payload) -> None:
        if not payload:
            return
        entries, folder_items_cache = payload
        count = len(entries)
        self.lbl_subtitle.setText(
            "0 itens recentes encontrados"
            if count == 0
            else ("1 item recente" if count == 1 else f"{count} itens recentes")
        )
        self._render_entries(
            entries,
            folder_items_cache,
            empty_icon="sparkles",
            empty_title="Nenhuma novidade para mostrar",
            empty_desc="Baixe conteúdos em suas pastas para acompanhar as últimas atualizações aqui.",
        )

    def refresh(self, folders: list | None = None) -> None:
        if folders is not None:
            self._folders = list(folders)
        self._load_generation += 1
        only_unseen = self.btn_only_unseen.isChecked()
        payload = self._collect_feed_data(self._folders, only_unseen)
        self._apply_feed_data(payload)

    def refresh_async(self, folders: list | None = None) -> None:
        if folders is not None:
            self._folders = list(folders)
        snapshot = list(self._folders)
        only_unseen = self.btn_only_unseen.isChecked()
        self.lbl_subtitle.setText("Carregando novidades...")
        self._start_async_query(
            lambda: self._collect_feed_data(snapshot, only_unseen),
            self._apply_feed_data,
        )

    def refresh_theme(self) -> None:
        self.btn_only_unseen.setIcon(get_icon("eye", size=15))
        self.btn_refresh.setIcon(get_icon("refresh", size=15))
        self.btn_slideshow.setIcon(get_icon("play", color="#FFFFFF", size=14))
        self.btn_slideshow_shuffle.setIcon(get_icon("shuffle", size=15))


class FavoritesViewWidget(_MultiColMediaView):
    """Curated grid displaying favorited media and tag-filtered collections across all folders."""

    duplicates_requested = QtCore.Signal()

    def __init__(self, parent=None, thread_pool: QtCore.QThreadPool | None = None):
        super().__init__(parent, thread_pool=thread_pool)
        self._active_tag: str = ""
        self._tag_buttons: list[QtWidgets.QPushButton] = []
        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 0)
        layout.setSpacing(10)

        header = QtWidgets.QFrame(self)
        header.setObjectName("viewHeaderBar")
        h_layout = QtWidgets.QHBoxLayout(header)
        h_layout.setContentsMargins(14, 10, 14, 10)
        h_layout.setSpacing(10)

        title_col = QtWidgets.QVBoxLayout()
        title_col.setSpacing(2)
        lbl_title = QtWidgets.QLabel("Favoritos & Tags", header)
        lbl_title.setObjectName("sectionTitle")
        self.lbl_subtitle = QtWidgets.QLabel("0 itens favoritos", header)
        self.lbl_subtitle.setObjectName("subMutedLabel")
        title_col.addWidget(lbl_title)
        title_col.addWidget(self.lbl_subtitle)
        h_layout.addLayout(title_col, stretch=1)

        self.search_filter = QtWidgets.QLineEdit(header)
        self.search_filter.setFixedWidth(210)
        self.search_filter.setPlaceholderText("Filtrar favoritos ou tags...")
        self.search_filter.setClearButtonEnabled(True)
        self.search_filter.textChanged.connect(lambda _t: self.refresh())
        h_layout.addWidget(self.search_filter)

        self.btn_duplicates = QtWidgets.QPushButton("Duplicatas", header)
        self.btn_duplicates.setIcon(get_icon("copy", size=15))
        self.btn_duplicates.setToolTip("Detectar mídias idênticas ou visualmente semelhantes")
        self.btn_duplicates.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_duplicates.clicked.connect(self.duplicates_requested.emit)
        h_layout.addWidget(self.btn_duplicates)

        self._add_size_preset_controls(h_layout, header)

        self.btn_refresh = QtWidgets.QPushButton("Atualizar", header)
        self.btn_refresh.setIcon(get_icon("refresh", size=15))
        self.btn_refresh.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_refresh.clicked.connect(lambda: self.refresh())
        h_layout.addWidget(self.btn_refresh)

        self.btn_slideshow = QtWidgets.QPushButton("Slideshow", header)
        self.btn_slideshow.setObjectName("primaryButton")
        self.btn_slideshow.setIcon(get_icon("play", color="#FFFFFF", size=14))
        self.btn_slideshow.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_slideshow.setEnabled(False)
        self.btn_slideshow.clicked.connect(lambda: self._emit_slideshow("current"))
        h_layout.addWidget(self.btn_slideshow)

        self.btn_slideshow_shuffle = QtWidgets.QPushButton(header)
        self.btn_slideshow_shuffle.setObjectName("iconButton")
        self.btn_slideshow_shuffle.setIcon(get_icon("shuffle", size=15))
        self.btn_slideshow_shuffle.setFixedSize(32, 32)
        self.btn_slideshow_shuffle.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_slideshow_shuffle.setToolTip("Slideshow aleatório")
        self.btn_slideshow_shuffle.setEnabled(False)
        self.btn_slideshow_shuffle.clicked.connect(lambda: self._emit_slideshow("random"))
        h_layout.addWidget(self.btn_slideshow_shuffle)
        layout.addWidget(header)

        # Tag filter chips bar
        self.tags_bar = QtWidgets.QWidget(self)
        self.tags_layout = QtWidgets.QHBoxLayout(self.tags_bar)
        self.tags_layout.setContentsMargins(2, 0, 2, 0)
        self.tags_layout.setSpacing(6)
        self.tags_layout.addStretch()
        layout.addWidget(self.tags_bar)

        self._init_scroll_area(layout)

    def _rebuild_tag_chips(self, tag_counts: dict[str, int]) -> None:
        self._tag_buttons.clear()
        while self.tags_layout.count():
            it = self.tags_layout.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()

        chips: list[tuple[str, str]] = [("", "Todos Favoritos")]
        top_tags = sorted(tag_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:14]
        for tag, cnt in top_tags:
            chips.append((tag, f"#{tag} ({cnt})"))

        if self._active_tag and self._active_tag not in tag_counts:
            self._active_tag = ""

        for tag_key, label in chips:
            btn = QtWidgets.QPushButton(label, self.tags_bar)
            btn.setObjectName("filterTabBtn")
            btn.setCheckable(True)
            btn.setChecked(self._active_tag == tag_key)
            btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, tk=tag_key: self._select_tag(tk))
            self.tags_layout.addWidget(btn)
            self._tag_buttons.append(btn)
        self.tags_layout.addStretch()

    def _select_tag(self, tag: str) -> None:
        self._active_tag = tag
        self.refresh()

    @staticmethod
    def _collect_favorites_data(
        folders: list, q: str, active_tag: str
    ) -> tuple[list[tuple[object, dict]], dict[Path, list[dict]], dict[str, int]]:
        tag_counts: dict[str, int] = {}
        collected: list[tuple[object, dict]] = []
        folder_items_cache: dict[Path, list[dict]] = {}

        for folder in folders:
            try:
                rows = [dict(r) for r in folder.db.get_items(status="PRESENT")]
            except Exception:
                continue
            folder_items_cache[folder.path] = rows
            for row in rows:
                item_tags = normalize_tags(row.get("tags", ""))
                for t in item_tags:
                    tag_counts[t] = tag_counts.get(t, 0) + 1

                if active_tag:
                    if active_tag not in item_tags:
                        continue
                else:
                    if not row.get("is_favorite", 0):
                        continue

                if q:
                    fname = str(row.get("filename") or "").lower()
                    tags_joined = ",".join(item_tags)
                    ftitle = folder.title.lower()
                    if q not in fname and q not in tags_joined and q not in ftitle:
                        continue

                collected.append((folder, row))

        collected.sort(
            key=lambda pair: (str(pair[1].get("updated_at") or ""), int(pair[1].get("id") or 0)),
            reverse=True,
        )
        return collected, folder_items_cache, tag_counts

    def _apply_favorites_data(self, payload) -> None:
        if not payload:
            return
        collected, folder_items_cache, tag_counts = payload
        q = self.search_filter.text().strip().lower().lstrip("#")
        self._rebuild_tag_chips(tag_counts)
        count = len(collected)
        if self._active_tag:
            self.lbl_subtitle.setText(f"{count} item(ns) com a tag #{self._active_tag}")
        else:
            self.lbl_subtitle.setText("1 item favorito" if count == 1 else f"{count} itens favoritos")

        self._render_entries(
            collected,
            folder_items_cache,
            empty_icon="star",
            empty_title="Nenhum favorito encontrado" if (q or self._active_tag) else "Nenhum favorito ainda",
            empty_desc="Clique na estrela (ou pressione F no visualizador) e adicione tags nas suas mídias favoritas.",
        )

    def refresh(self, folders: list | None = None) -> None:
        if folders is not None:
            self._folders = list(folders)
        self._load_generation += 1
        q = self.search_filter.text().strip().lower().lstrip("#")
        payload = self._collect_favorites_data(self._folders, q, self._active_tag)
        self._apply_favorites_data(payload)

    def refresh_async(self, folders: list | None = None) -> None:
        if folders is not None:
            self._folders = list(folders)
        snapshot = list(self._folders)
        q = self.search_filter.text().strip().lower().lstrip("#")
        active_tag = self._active_tag
        self.lbl_subtitle.setText("Carregando favoritos...")
        self._start_async_query(
            lambda: self._collect_favorites_data(snapshot, q, active_tag),
            self._apply_favorites_data,
        )

    def refresh_theme(self) -> None:
        self.btn_duplicates.setIcon(get_icon("copy", size=15))
        self.btn_refresh.setIcon(get_icon("refresh", size=15))
        self.btn_slideshow.setIcon(get_icon("play", color="#FFFFFF", size=14))
        self.btn_slideshow_shuffle.setIcon(get_icon("shuffle", size=15))


class GlobalSearchViewWidget(_MultiColMediaView):
    """Cross-gallery search workspace filtering by filename, extension, tag, folder, favorite, or unseen."""

    def __init__(self, parent=None, thread_pool: QtCore.QThreadPool | None = None):
        super().__init__(parent, thread_pool=thread_pool)
        self._query: str = ""
        self._user_editing: bool = False
        self._search_debounce_timer = QtCore.QTimer(self)
        self._search_debounce_timer.setSingleShot(True)
        self._search_debounce_timer.setInterval(180)
        self._search_debounce_timer.timeout.connect(self.refresh)
        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 0)
        layout.setSpacing(12)

        header = QtWidgets.QFrame(self)
        header.setObjectName("viewHeaderBar")
        h_layout = QtWidgets.QHBoxLayout(header)
        h_layout.setContentsMargins(14, 10, 14, 10)
        h_layout.setSpacing(8)

        title_col = QtWidgets.QVBoxLayout()
        title_col.setSpacing(2)
        lbl_title = QtWidgets.QLabel("Tags & Busca Global", header)
        lbl_title.setObjectName("sectionTitle")
        self.lbl_subtitle = QtWidgets.QLabel("Pesquise em todas as suas galerias", header)
        self.lbl_subtitle.setObjectName("subMutedLabel")
        title_col.addWidget(lbl_title)
        title_col.addWidget(self.lbl_subtitle)
        h_layout.addLayout(title_col, stretch=1)

        self.search_edit = QtWidgets.QLineEdit(header)
        self.search_edit.setMinimumWidth(240)
        self.search_edit.setPlaceholderText("#tag1 #tag2 -excluir, nome ou pasta...")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textEdited.connect(lambda _t: setattr(self, "_user_editing", True))
        self.search_edit.textChanged.connect(self._on_local_query_changed)
        self.search_edit.returnPressed.connect(self._flush_search_debounce)
        h_layout.addWidget(self.search_edit)

        self.combo_type = QtWidgets.QComboBox(header)
        self.combo_type.addItem("Todos", "all")
        self.combo_type.addItem("Imagens", "image")
        self.combo_type.addItem("GIFs", "gif")
        self.combo_type.addItem("Vídeos", "video")
        self.combo_type.currentIndexChanged.connect(lambda _i: self.refresh())
        h_layout.addWidget(self.combo_type)

        self.btn_only_favorites = QtWidgets.QPushButton("Favoritos", header)
        self.btn_only_favorites.setObjectName("filterTabBtn")
        self.btn_only_favorites.setCheckable(True)
        self.btn_only_favorites.setIcon(get_icon("star", size=14))
        self.btn_only_favorites.toggled.connect(lambda _c: self.refresh())
        h_layout.addWidget(self.btn_only_favorites)

        self.btn_only_unseen = QtWidgets.QPushButton("Não vistos", header)
        self.btn_only_unseen.setObjectName("filterTabBtn")
        self.btn_only_unseen.setCheckable(True)
        self.btn_only_unseen.setIcon(get_icon("eye", size=14))
        self.btn_only_unseen.toggled.connect(lambda _c: self.refresh())
        h_layout.addWidget(self.btn_only_unseen)

        self._add_size_preset_controls(h_layout, header)

        self.btn_slideshow = QtWidgets.QPushButton("Slideshow", header)
        self.btn_slideshow.setObjectName("primaryButton")
        self.btn_slideshow.setIcon(get_icon("play", color="#FFFFFF", size=14))
        self.btn_slideshow.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_slideshow.setEnabled(False)
        self.btn_slideshow.clicked.connect(lambda: self._emit_slideshow("current"))
        h_layout.addWidget(self.btn_slideshow)

        self.btn_slideshow_shuffle = QtWidgets.QPushButton(header)
        self.btn_slideshow_shuffle.setObjectName("iconButton")
        self.btn_slideshow_shuffle.setIcon(get_icon("shuffle", size=15))
        self.btn_slideshow_shuffle.setFixedSize(32, 32)
        self.btn_slideshow_shuffle.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_slideshow_shuffle.setToolTip("Slideshow aleatório")
        self.btn_slideshow_shuffle.setEnabled(False)
        self.btn_slideshow_shuffle.clicked.connect(lambda: self._emit_slideshow("random"))
        h_layout.addWidget(self.btn_slideshow_shuffle)

        layout.addWidget(header)

        self.tag_chips_scroll = QtWidgets.QScrollArea(self)
        self.tag_chips_scroll.setWidgetResizable(True)
        self.tag_chips_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.tag_chips_scroll.setFixedHeight(36)
        self.tag_chips_scroll.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tag_chips_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.tag_chips_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.tag_chips_container = QtWidgets.QWidget(self.tag_chips_scroll)
        self.tag_chips_container.setStyleSheet("background: transparent;")
        self.tag_chips_layout = QtWidgets.QHBoxLayout(self.tag_chips_container)
        self.tag_chips_layout.setContentsMargins(0, 2, 0, 2)
        self.tag_chips_layout.setSpacing(6)
        self.tag_chips_layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter)
        self.tag_chips_scroll.setWidget(self.tag_chips_container)
        self.tag_chips_scroll.setVisible(False)
        layout.addWidget(self.tag_chips_scroll)

        self._init_scroll_area(layout)

    def _toggle_tag_in_query(self, tag: str) -> None:
        token = f"#{tag.lstrip('#')}"
        parts = [p for p in self._query.split() if p]
        low_parts = [p.lower() for p in parts]
        if token.lower() in low_parts:
            idx = low_parts.index(token.lower())
            parts.pop(idx)
        else:
            parts.append(token)
        self.search_edit.setText(" ".join(parts))
        self.setFocus()

    def _rebuild_tag_chips(self, tag_counts: dict[str, int]) -> None:
        while self.tag_chips_layout.count():
            child = self.tag_chips_layout.takeAt(0)
            w = child.widget()
            if w is not None:
                w.deleteLater()

        if not tag_counts:
            self.tag_chips_scroll.setVisible(False)
            return

        top_tags = sorted(tag_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:40]
        active_tokens = {p.lower() for p in self._query.split() if p}
        for tag, count in top_tags:
            btn = QtWidgets.QPushButton(f"#{tag} ({count})", self.tag_chips_container)
            btn.setObjectName("filterTabBtn")
            btn.setCheckable(True)
            btn.setChecked(f"#{tag}".lower() in active_tokens)
            btn.setFixedHeight(26)
            btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, t=tag: self._toggle_tag_in_query(t))
            self.tag_chips_layout.addWidget(btn)

        self.tag_chips_layout.addStretch(1)
        self.tag_chips_scroll.setVisible(True)

    def _on_local_query_changed(self, text: str) -> None:
        self._query = text.strip()
        if self._user_editing:
            self._user_editing = False
            self._search_debounce_timer.start()
        else:
            self._search_debounce_timer.stop()
            self.refresh()

    def _flush_search_debounce(self) -> None:
        self._user_editing = False
        self._search_debounce_timer.stop()
        self._query = self.search_edit.text().strip()
        self.refresh()

    def search(self, folders: list, query: str) -> None:
        self._folders = list(folders)
        self._user_editing = False
        self._search_debounce_timer.stop()
        self._query = (query or "").strip()
        self.search_edit.blockSignals(True)
        self.search_edit.setText(self._query)
        self.search_edit.blockSignals(False)
        self.refresh()

    def search_async(self, folders: list, query: str) -> None:
        self._folders = list(folders)
        self._user_editing = False
        self._search_debounce_timer.stop()
        self._query = (query or "").strip()
        self.search_edit.blockSignals(True)
        self.search_edit.setText(self._query)
        self.search_edit.blockSignals(False)
        self.refresh_async()

    @staticmethod
    def _collect_search_data(
        folders: list, query: str, mtype: str, only_fav: bool, only_unseen: bool
    ) -> tuple[list[tuple[object, dict]], dict[Path, list[dict]], dict[str, int]]:
        matches: list[tuple[object, dict]] = []
        folder_items_cache: dict[Path, list[dict]] = {}
        tag_counts: dict[str, int] = {}

        for folder in folders:
            try:
                rows = [dict(r) for r in folder.db.get_items(status="PRESENT")]
            except Exception:
                continue
            folder_items_cache[folder.path] = rows
            ftitle = folder.title.lower()
            for row in rows:
                for t in normalize_tags(row.get("tags", "")):
                    tag_counts[t] = tag_counts.get(t, 0) + 1
                if only_fav and not row.get("is_favorite", 0):
                    continue
                if only_unseen and row.get("is_seen", 0):
                    continue
                if mtype and mtype != "all" and row.get("media_type") != mtype:
                    continue
                if query and not item_matches_search_query(row, ftitle, query):
                    continue
                matches.append((folder, row))

        matches.sort(
            key=lambda pair: (str(pair[1].get("created_at") or ""), int(pair[1].get("id") or 0)),
            reverse=True,
        )
        return matches, folder_items_cache, tag_counts

    def _apply_search_data(self, payload) -> None:
        if not payload:
            return
        matches, folder_items_cache, tag_counts = payload
        self._rebuild_tag_chips(tag_counts)
        if self._query:
            self.lbl_subtitle.setText(f'{len(matches)} resultado(s) para "{self._query}"')
        else:
            self.lbl_subtitle.setText(
                f"{len(matches)} mídia(s) • Clique em uma tag abaixo ou digite #tag1 #tag2 -excluir"
            )
        self._render_entries(
            matches,
            folder_items_cache,
            empty_icon="search",
            empty_title="Nenhum resultado encontrado",
            empty_desc="Tente outro termo, nome de pasta, extensão ou #tag.",
        )

    def refresh(self, folders: list | None = None) -> None:
        if folders is not None:
            self._folders = list(folders)
        self._load_generation += 1
        mtype = self.combo_type.currentData()
        only_fav = self.btn_only_favorites.isChecked()
        only_unseen = self.btn_only_unseen.isChecked()
        payload = self._collect_search_data(self._folders, self._query, mtype, only_fav, only_unseen)
        self._apply_search_data(payload)

    def refresh_async(self, folders: list | None = None) -> None:
        if folders is not None:
            self._folders = list(folders)
        snapshot = list(self._folders)
        query = self._query
        mtype = self.combo_type.currentData()
        only_fav = self.btn_only_favorites.isChecked()
        only_unseen = self.btn_only_unseen.isChecked()
        self.lbl_subtitle.setText("Pesquisando nas galerias...")
        self._start_async_query(
            lambda: self._collect_search_data(snapshot, query, mtype, only_fav, only_unseen),
            self._apply_search_data,
        )

    def refresh_theme(self) -> None:
        self.btn_only_favorites.setIcon(get_icon("star", size=14))
        self.btn_only_unseen.setIcon(get_icon("eye", size=14))
        self.btn_slideshow.setIcon(get_icon("play", color="#FFFFFF", size=14))
        self.btn_slideshow_shuffle.setIcon(get_icon("shuffle", size=15))


class QueueViewWidget(QtWidgets.QWidget):
    """Global download & verification activity view with multi-folder queue controls and live CMD log."""

    stop_requested = QtCore.Signal()
    pause_toggled = QtCore.Signal(bool)
    move_job_requested = QtCore.Signal(str, int)
    cancel_job_requested = QtCore.Signal(str)
    clear_finished_requested = QtCore.Signal()

    _STATUS_LABELS = {
        "queued": ("Na Fila", "badge"),
        "running": ("Baixando", "badgeOnline"),
        "paused": ("Pausado", "badgeWarning"),
        "rate_limited": ("Aguardando Limite", "badgeWarning"),
        "done": ("Concluído", "badgeValid"),
        "failed": ("Falhou", "badgeExpired"),
        "cancelled": ("Cancelado", "badge"),
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self._is_active = False
        self._job_rows: list[QtWidgets.QFrame] = []
        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 8)
        layout.setSpacing(12)

        header = QtWidgets.QFrame(self)
        header.setObjectName("viewHeaderBar")
        h_layout = QtWidgets.QHBoxLayout(header)
        h_layout.setContentsMargins(14, 10, 14, 10)
        h_layout.setSpacing(8)

        title_col = QtWidgets.QVBoxLayout()
        title_col.setSpacing(2)
        lbl_title = QtWidgets.QLabel("Fila & Atividades", header)
        lbl_title.setObjectName("sectionTitle")
        self.lbl_status = QtWidgets.QLabel("Status: Ocioso", header)
        self.lbl_status.setObjectName("statusSuccess")
        title_col.addWidget(lbl_title)
        title_col.addWidget(self.lbl_status)
        h_layout.addLayout(title_col, stretch=1)

        self.btn_pause_resume = QtWidgets.QPushButton("Pausar Fila", header)
        self.btn_pause_resume.setIcon(get_icon("pause", size=14))
        self.btn_pause_resume.setCheckable(True)
        self.btn_pause_resume.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_pause_resume.toggled.connect(self._on_pause_toggled)
        h_layout.addWidget(self.btn_pause_resume)

        self.btn_clear_done = QtWidgets.QPushButton("Limpar Concluídos", header)
        self.btn_clear_done.setIcon(get_icon("check_circle", size=14))
        self.btn_clear_done.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_clear_done.setEnabled(False)
        self.btn_clear_done.clicked.connect(self.clear_finished_requested.emit)
        h_layout.addWidget(self.btn_clear_done)

        self.btn_stop = QtWidgets.QPushButton("Parar Tarefa", header)
        self.btn_stop.setObjectName("dangerButton")
        self.btn_stop.setIcon(get_icon("stop", color="#FFFFFF", size=14))
        self.btn_stop.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_stop.setVisible(False)
        self.btn_stop.clicked.connect(self.stop_requested.emit)
        h_layout.addWidget(self.btn_stop)

        self.btn_clear = QtWidgets.QPushButton("Limpar Log", header)
        self.btn_clear.setIcon(get_icon("trash", size=14))
        self.btn_clear.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        h_layout.addWidget(self.btn_clear)

        layout.addWidget(header)

        splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Vertical, self)
        splitter.setHandleWidth(6)

        # Top pane: Active & Pending Jobs Queue
        self.jobs_scroll = QtWidgets.QScrollArea(splitter)
        self.jobs_scroll.setObjectName("transparentScroll")
        self.jobs_scroll.setWidgetResizable(True)
        self.jobs_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)

        self._jobs_container = QtWidgets.QWidget(self.jobs_scroll)
        self._jobs_layout = QtWidgets.QVBoxLayout(self._jobs_container)
        self._jobs_layout.setContentsMargins(0, 0, 0, 0)
        self._jobs_layout.setSpacing(8)
        self._jobs_layout.addStretch()
        self.jobs_scroll.setWidget(self._jobs_container)
        splitter.addWidget(self.jobs_scroll)

        # Bottom pane: CMD Log Stream
        self.log_view = QtWidgets.QPlainTextEdit(splitter)
        self.log_view.setObjectName("cmdConsole")
        self.log_view.setReadOnly(True)
        self.log_view.setPlaceholderText("Nenhum download ou verificação em andamento no momento.")
        splitter.addWidget(self.log_view)

        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([240, 260])
        layout.addWidget(splitter, stretch=1)

        self.btn_clear.clicked.connect(self.log_view.clear)
        self.set_jobs([], is_paused=False)

    def _on_pause_toggled(self, checked: bool) -> None:
        self.btn_pause_resume.setText("Retomar Fila" if checked else "Pausar Fila")
        self.btn_pause_resume.setIcon(get_icon("play" if checked else "pause", size=14))
        self.pause_toggled.emit(checked)

    def set_jobs(self, jobs: list, is_paused: bool = False) -> None:
        self.btn_pause_resume.blockSignals(True)
        self.btn_pause_resume.setChecked(bool(is_paused))
        self.btn_pause_resume.setText("Retomar Fila" if is_paused else "Pausar Fila")
        self.btn_pause_resume.setIcon(get_icon("play" if is_paused else "pause", size=14))
        self.btn_pause_resume.blockSignals(False)

        self._job_rows.clear()
        while self._jobs_layout.count() > 1:
            it = self._jobs_layout.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()

        has_finished = False
        if not jobs:
            empty_lbl = QtWidgets.QLabel(
                "Fila vazia — clique em Baixar em qualquer pasta para enfileirar downloads.",
                self._jobs_container,
            )
            empty_lbl.setObjectName("subMutedLabel")
            empty_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            empty_lbl.setMinimumHeight(64)
            self._jobs_layout.insertWidget(0, empty_lbl)
            self.btn_clear_done.setEnabled(False)
            return

        for job in jobs:
            if job.status in ("done", "failed", "cancelled"):
                has_finished = True
            row = QtWidgets.QFrame(self._jobs_container)
            row.setObjectName("cardFrame")
            r_layout = QtWidgets.QHBoxLayout(row)
            r_layout.setContentsMargins(12, 8, 12, 8)
            r_layout.setSpacing(10)

            badge_text, badge_obj = self._STATUS_LABELS.get(job.status, (job.status, "badge"))
            status_badge = QtWidgets.QLabel(badge_text, row)
            status_badge.setObjectName(badge_obj)
            r_layout.addWidget(status_badge)

            info_col = QtWidgets.QVBoxLayout()
            info_col.setSpacing(1)
            title_lbl = QtWidgets.QLabel(job.folder.title, row)
            title_lbl.setObjectName("mediaTitle")
            meta_parts = [job.source_label]
            if job.domain:
                meta_parts.append(job.domain)
            meta_parts.append(f"{job.downloaded_count} baixado(s)")
            meta_lbl = QtWidgets.QLabel(" · ".join(meta_parts), row)
            meta_lbl.setObjectName("subMutedLabel")
            info_col.addWidget(title_lbl)
            info_col.addWidget(meta_lbl)
            r_layout.addLayout(info_col, stretch=1)

            is_pending = job.status in ("queued", "paused", "rate_limited")
            is_cancellable = is_pending or job.status == "running"

            if is_pending:
                btn_up = QtWidgets.QPushButton(row)
                btn_up.setIcon(get_icon("chevron_up", size=13))
                btn_up.setObjectName("iconButton")
                btn_up.setFixedSize(26, 26)
                btn_up.setToolTip("Mover para cima na fila")
                btn_up.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
                btn_up.clicked.connect(lambda _c=False, jid=job.job_id: self.move_job_requested.emit(jid, -1))
                r_layout.addWidget(btn_up)

                btn_down = QtWidgets.QPushButton(row)
                btn_down.setIcon(get_icon("chevron_down", size=13))
                btn_down.setObjectName("iconButton")
                btn_down.setFixedSize(26, 26)
                btn_down.setToolTip("Mover para baixo na fila")
                btn_down.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
                btn_down.clicked.connect(lambda _c=False, jid=job.job_id: self.move_job_requested.emit(jid, 1))
                r_layout.addWidget(btn_down)

            if is_cancellable:
                btn_cancel = QtWidgets.QPushButton(row)
                btn_cancel.setIcon(get_icon("close", size=13))
                btn_cancel.setObjectName("iconButton")
                btn_cancel.setFixedSize(26, 26)
                btn_cancel.setToolTip("Cancelar tarefa")
                btn_cancel.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
                btn_cancel.clicked.connect(lambda _c=False, jid=job.job_id: self.cancel_job_requested.emit(jid))
                r_layout.addWidget(btn_cancel)

            self._jobs_layout.insertWidget(self._jobs_layout.count() - 1, row)
            self._job_rows.append(row)

        self.btn_clear_done.setEnabled(has_finished)

    def set_status(self, text: str, active: bool = False) -> None:
        from gallery_grabber.core.i18n import tr

        self._is_active = active
        self.lbl_status.setText(tr(text))
        self.lbl_status.setObjectName("statusWarning" if active else "statusSuccess")
        self.lbl_status.style().unpolish(self.lbl_status)
        self.lbl_status.style().polish(self.lbl_status)
        self.btn_stop.setVisible(active)

    def append_log(self, text: str) -> None:
        from gallery_grabber.core.i18n import tr

        clean = tr((text or "").strip())
        if not clean:
            return
        now_str = datetime.now().strftime("%H:%M:%S")
        self.log_view.appendPlainText(f"[{now_str}] {clean}")
        sb = self.log_view.verticalScrollBar()
        sb.setValue(sb.maximum())

    def refresh_theme(self) -> None:
        paused = self.btn_pause_resume.isChecked()
        self.btn_pause_resume.setIcon(get_icon("play" if paused else "pause", size=14))
        self.btn_clear_done.setIcon(get_icon("check_circle", size=14))
        self.btn_stop.setIcon(get_icon("stop", color="#FFFFFF", size=14))
        self.btn_clear.setIcon(get_icon("trash", size=14))

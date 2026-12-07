"""
Selection and Decision Dialog with remote thumbnails for GalleryGrabber.
Provides:
- "Baixar Todos Agora" vs "Selecionar Quais Baixar";
- Thumbnail previews loaded asynchronously via secure ThumbnailFetcher;
- Badge for previously deleted items ([Previamente Deletado]);
- 'Ignorar permanentemente os itens desmarcados' persistence option.
"""

from pathlib import Path
import threading
from PySide6 import QtCore, QtGui, QtWidgets

from gallery_grabber.core.auth import build_cookie_header_for_url
from gallery_grabber.core.thumbnail_fetcher import RemoteThumbnailWorker
from gallery_grabber.ui.icons import get_icon
from gallery_grabber.ui.dialog_chrome import setup_frameless_dialog_surface, run_non_modal_dialog


class SelectionItemWidget(QtWidgets.QFrame):
    toggled = QtCore.Signal()

    def __init__(
        self,
        item: dict,
        cache_dir: Path | None = None,
        cookies_file: Path | None = None,
        cancel_event: threading.Event | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.item = item
        self.cache_dir = cache_dir
        self.cookies_file = cookies_file
        self.cancel_event = cancel_event

        self.setObjectName("selectionItem")

        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(12)

        # Checkbox
        self.check_box = QtWidgets.QCheckBox(self)
        self.check_box.setChecked(True)
        self.check_box.toggled.connect(lambda: self.toggled.emit())
        layout.addWidget(self.check_box)

        # Thumbnail Label
        self.thumb_label = QtWidgets.QLabel(self)
        self.thumb_label.setObjectName("thumbPlaceholder")
        self.thumb_label.setFixedSize(90, 70)
        self.thumb_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.thumb_label.setText("Carregando...")
        layout.addWidget(self.thumb_label)

        # Info Layout
        info_layout = QtWidgets.QVBoxLayout()
        info_layout.setSpacing(4)

        # Filename
        fn = item.get("filename", "")
        self.lbl_name = QtWidgets.QLabel(fn, self)
        self.lbl_name.setObjectName("cardTitle")
        self.lbl_name.setToolTip(fn)
        info_layout.addWidget(self.lbl_name)

        # Badges row
        badges_layout = QtWidgets.QHBoxLayout()
        badges_layout.setSpacing(6)

        ext = item.get("extension", "").upper()
        if ext:
            if not ext.startswith("."):
                ext = f".{ext}"
            lbl_ext = QtWidgets.QLabel(ext, self)
            lbl_ext.setObjectName("badge")
            badges_layout.addWidget(lbl_ext)

        if item.get("is_previously_deleted"):
            lbl_del = QtWidgets.QLabel("Excluído anteriormente", self)
            lbl_del.setObjectName("badgeWarning")
            badges_layout.addWidget(lbl_del)

        src = item.get("source_url", "")
        if src:
            lbl_src = QtWidgets.QLabel(src, self)
            lbl_src.setObjectName("subMutedLabel")
            lbl_src.setToolTip(src)
            badges_layout.addWidget(lbl_src, stretch=1)
        else:
            badges_layout.addStretch()

        info_layout.addLayout(badges_layout)
        layout.addLayout(info_layout, stretch=1)

        self._worker: RemoteThumbnailWorker | None = None
        # Asynchronously fetch thumbnail
        self._load_thumbnail()

    def _load_thumbnail(self) -> None:
        thumb_url = self.item.get("thumbnail_url")
        if not thumb_url:
            ext = self.item.get("extension", "").lower()
            if ext in ("zip", "rar", "7z", "tar", "gz", ".zip", ".rar", ".7z"):
                self.thumb_label.setText("ARQUIVO")
            elif ext in ("mp4", "webm", "mkv", "mov", ".mp4", ".webm", ".mkv", ".mov"):
                self.thumb_label.setText("VÍDEO")
            elif ext in ("gif", ".gif"):
                self.thumb_label.setText("GIF")
            else:
                self.thumb_label.setText("Sem prévia")
            return

        headers = dict(self.item.get("headers") or {})
        if self.cookies_file:
            cookie_hdr = build_cookie_header_for_url(self.cookies_file, thumb_url)
            if cookie_hdr:
                headers.setdefault("Cookie", cookie_hdr)

        self._worker = RemoteThumbnailWorker(
            url=thumb_url,
            referer=self.item.get("source_url", ""),
            headers=headers,
            cache_dir=self.cache_dir,
            max_size=(90, 70),
            cancel_event=self.cancel_event,
        )
        self._worker.signals.finished.connect(self._on_thumb_ready)
        self._worker.signals.failed.connect(self._on_thumb_failed)
        QtCore.QThreadPool.globalInstance().start(self._worker)

    def _on_thumb_ready(self, url: str, image: QtGui.QImage) -> None:
        self.thumb_label.setText("")
        self.thumb_label.setPixmap(QtGui.QPixmap.fromImage(image))

    def _on_thumb_failed(self, url: str, error: str) -> None:
        ext = self.item.get("extension", "").lower()
        if ext in (".mp4", ".webm", ".mkv", ".mov", "mp4", "webm", "mkv", "mov"):
            self.thumb_label.setText("VÍDEO")
        elif ext in (".gif", "gif"):
            self.thumb_label.setText("GIF")
        elif ext in (".zip", ".rar", ".7z", "zip", "rar", "7z"):
            self.thumb_label.setText("ARQUIVO")
        else:
            self.thumb_label.setText("IMAGEM")

    def is_checked(self) -> bool:
        return self.check_box.isChecked()

    def set_checked(self, checked: bool) -> None:
        self.check_box.setChecked(checked)


class SelectionDialog(QtWidgets.QDialog):
    """
    Dialog displaying the found items with preview thumbnails,
    allowing single/bulk selection, instant 'Baixar Todos', and ignoring unselected items.
    """
    def __init__(self, items: list[dict], folder_path: Path, cookies_file: Path | None = None, parent=None):
        super().__init__(parent)
        self.items = items
        self.folder_path = Path(folder_path)
        self.cookies_file = cookies_file
        self.cache_dir = self.folder_path / ".gallery" / "thumbs" / "remote"

        # Global selection state tracked across all items (even unrendered ones)
        self.selected_indices: set[int] = set(range(len(self.items)))
        self.filtered_indices: list[int] = list(range(len(self.items)))
        self.rendered_count: int = 0
        self.batch_size: int = 60
        self.item_widgets: list[SelectionItemWidget] = []
        self._stretch_item: QtWidgets.QSpacerItem | None = None
        self._thumb_cancel_event = threading.Event()

        self.setWindowTitle("Itens Disponíveis para Download")
        self.resize(750, 580)
        self.setMinimumSize(600, 450)

        self.dialog_header, surface_layout = setup_frameless_dialog_surface(
            self, "Itens Disponíveis para Download", show_maximize=True
        )

        content_widget = QtWidgets.QWidget(self)
        layout = QtWidgets.QVBoxLayout(content_widget)
        layout.setContentsMargins(20, 16, 20, 20)
        layout.setSpacing(12)
        surface_layout.addWidget(content_widget, stretch=1)

        # Top Header Summary
        header_layout = QtWidgets.QHBoxLayout()
        header_text_layout = QtWidgets.QVBoxLayout()
        header_text_layout.setSpacing(4)

        sub_lbl = QtWidgets.QLabel(
            f"Foram encontrados {len(items)} arquivos disponíveis nos links da pasta.", self
        )
        sub_lbl.setObjectName("subtitleLabel")
        header_text_layout.addWidget(sub_lbl)

        header_layout.addLayout(header_text_layout, stretch=1)

        # Quick 'Baixar Todos Agora' button (retained internally for API compatibility)
        self.btn_download_all = QtWidgets.QPushButton(f"Baixar Todos Agora ({len(items)})", self)
        self.btn_download_all.setObjectName("primaryBtn")
        self.btn_download_all.clicked.connect(self._on_download_all_clicked)
        self.btn_download_all.setVisible(False)

        layout.addLayout(header_layout)

        # Controls & Filter Bar
        ctrl_layout = QtWidgets.QHBoxLayout()
        ctrl_layout.setSpacing(8)

        self.filter_input = QtWidgets.QLineEdit(self)
        self.filter_input.setPlaceholderText("Filtrar por nome do arquivo...")
        self.filter_input.setClearButtonEnabled(True)
        self.filter_input.textChanged.connect(self._filter_items)
        ctrl_layout.addWidget(self.filter_input, stretch=1)

        self.btn_select_all = QtWidgets.QPushButton("Marcar Todos", self)
        self.btn_select_all.setIcon(get_icon("check_square"))
        self.btn_select_all.setObjectName("secondaryBtn")
        self.btn_select_all.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_select_all.clicked.connect(lambda: self._set_all_selected(True))
        ctrl_layout.addWidget(self.btn_select_all)

        self.btn_deselect_all = QtWidgets.QPushButton("Desmarcar Todos", self)
        self.btn_deselect_all.setIcon(get_icon("square"))
        self.btn_deselect_all.setObjectName("secondaryBtn")
        self.btn_deselect_all.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_deselect_all.clicked.connect(lambda: self._set_all_selected(False))
        ctrl_layout.addWidget(self.btn_deselect_all)

        layout.addLayout(ctrl_layout)

        # Items Scroll Area
        self.scroll_area = QtWidgets.QScrollArea(self)
        self.scroll_area.setWidgetResizable(True)
        self.scroll_widget = QtWidgets.QWidget()
        self.items_layout = QtWidgets.QVBoxLayout(self.scroll_widget)
        self.items_layout.setContentsMargins(8, 8, 8, 8)
        self.items_layout.setSpacing(6)

        # Connect scrollbar for lazy loading
        self.scroll_area.verticalScrollBar().valueChanged.connect(self._on_scroll)

        # Load initial batch and reserve virtual height for full list
        self._load_next_batch()
        self._update_virtual_scroll_height()

        self.scroll_area.setWidget(self.scroll_widget)
        layout.addWidget(self.scroll_area, stretch=1)

        # Bottom Bar: Options & Action Buttons
        bottom_layout = QtWidgets.QHBoxLayout()
        bottom_layout.setSpacing(12)

        self.check_ignore_unselected = QtWidgets.QCheckBox(
            "Ignorar permanentemente os itens desmarcados", self
        )
        self.check_ignore_unselected.setChecked(False)
        self.check_ignore_unselected.setToolTip(
            "Se ativado, os itens que você deixar desmarcados serão marcados como deletados no banco de dados,\n"
            "para que não apareçam novamente em verificações futuras."
        )
        bottom_layout.addWidget(self.check_ignore_unselected)

        bottom_layout.addStretch()

        initial_selected = len(self.selected_indices)
        self.lbl_selected_counter = QtWidgets.QLabel(
            f"Selecionados: {initial_selected} de {len(items)}", self
        )
        self.lbl_selected_counter.setObjectName("mutedLabel")
        bottom_layout.addWidget(self.lbl_selected_counter)

        self.btn_cancel = QtWidgets.QPushButton("Cancelar", self)
        self.btn_cancel.setObjectName("secondaryBtn")
        self.btn_cancel.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_cancel.clicked.connect(self.reject)
        bottom_layout.addWidget(self.btn_cancel)

        self.btn_download_selected = QtWidgets.QPushButton(
            f"Baixar Selecionados ({initial_selected})", self
        )
        self.btn_download_selected.setIcon(get_icon("download", color="#FFFFFF"))
        self.btn_download_selected.setObjectName("primaryBtn")
        self.btn_download_selected.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_download_selected.clicked.connect(self.accept)
        bottom_layout.addWidget(self.btn_download_selected)

        layout.addLayout(bottom_layout)

    def _row_pitch(self) -> int:
        spacing = self.items_layout.spacing() if self.items_layout.spacing() >= 0 else 6
        item_h = self.item_widgets[0].sizeHint().height() if self.item_widgets else 90
        return max(90, item_h) + spacing

    def _update_virtual_scroll_height(self) -> None:
        count = len(self.filtered_indices)
        if count <= 0:
            self.scroll_widget.setMinimumHeight(0)
            return
        row_pitch = self._row_pitch()
        margins = self.items_layout.contentsMargins()
        spacing = self.items_layout.spacing() if self.items_layout.spacing() >= 0 else 6
        total_h = count * row_pitch - spacing + margins.top() + margins.bottom()
        self.scroll_widget.setMinimumHeight(max(0, total_h))

    def _on_scroll(self, value: int) -> None:
        if self.rendered_count >= len(self.filtered_indices):
            return
        vbar = self.scroll_area.verticalScrollBar()
        row_pitch = self._row_pitch()
        rendered_bottom = self.rendered_count * row_pitch
        viewport_h = self.scroll_area.viewport().height() or 500
        if vbar.maximum() <= 0 or value + viewport_h + 400 >= rendered_bottom or value >= vbar.maximum() - 400:
            self._load_next_batch()
            if (
                self.isVisible()
                and self.rendered_count < len(self.filtered_indices)
                and (
                    self.scroll_area.verticalScrollBar().value() + viewport_h + 400 >= self.rendered_count * row_pitch
                    or self.scroll_area.verticalScrollBar().value() >= vbar.maximum() - 400
                )
            ):
                QtCore.QTimer.singleShot(
                    0, lambda: self._on_scroll(self.scroll_area.verticalScrollBar().value())
                )

    def _load_next_batch(self) -> None:
        if self.rendered_count >= len(self.filtered_indices):
            return

        # Remove trailing stretch
        if self._stretch_item is not None:
            self.items_layout.removeItem(self._stretch_item)
            self._stretch_item = None

        target_count = min(self.rendered_count + self.batch_size, len(self.filtered_indices))
        for i in range(self.rendered_count, target_count):
            item_idx = self.filtered_indices[i]
            it = self.items[item_idx]
            row_widget = SelectionItemWidget(
                it,
                cache_dir=self.cache_dir,
                cookies_file=self.cookies_file,
                cancel_event=self._thumb_cancel_event,
                parent=self.scroll_widget,
            )
            row_widget.item_index = item_idx
            row_widget.set_checked(item_idx in self.selected_indices)
            row_widget.toggled.connect(lambda w=row_widget: self._on_item_toggled(w))
            self.item_widgets.append(row_widget)
            self.items_layout.addWidget(row_widget)

        self.rendered_count = target_count
        self._stretch_item = QtWidgets.QSpacerItem(
            20, 40, QtWidgets.QSizePolicy.Policy.Minimum, QtWidgets.QSizePolicy.Policy.Expanding
        )
        self.items_layout.addItem(self._stretch_item)

    def _on_item_toggled(self, widget: SelectionItemWidget) -> None:
        if widget.is_checked():
            self.selected_indices.add(widget.item_index)
        else:
            self.selected_indices.discard(widget.item_index)
        self._update_counter()

    def _filter_items(self, text: str) -> None:
        query = text.strip().lower()
        if len(self.items) <= self.batch_size and self.rendered_count == len(self.items):
            self.filtered_indices = [
                i for i, it in enumerate(self.items)
                if not query or query in it.get("filename", "").lower()
            ]
            for w in self.item_widgets:
                fn = w.item.get("filename", "").lower()
                w.setVisible(not query or query in fn)
            self._update_virtual_scroll_height()
            return

        if not query:
            self.filtered_indices = list(range(len(self.items)))
        else:
            self.filtered_indices = [
                i for i, it in enumerate(self.items)
                if query in it.get("filename", "").lower()
            ]

        self._clear_rendered_widgets()
        self.rendered_count = 0
        self._load_next_batch()
        self._update_virtual_scroll_height()

    def _clear_rendered_widgets(self) -> None:
        self._thumb_cancel_event.set()
        self._thumb_cancel_event = threading.Event()
        for w in self.item_widgets:
            w.hide()
            w.deleteLater()
        self.item_widgets.clear()
        while self.items_layout.count():
            item = self.items_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._stretch_item = None

    def _set_all_selected(self, selected: bool) -> None:
        if selected:
            self.selected_indices.update(self.filtered_indices)
        else:
            self.selected_indices.difference_update(self.filtered_indices)

        for w in self.item_widgets:
            if hasattr(w, "item_index"):
                w.set_checked(w.item_index in self.selected_indices)
            else:
                w.set_checked(selected)
        self._update_counter()

    def _update_counter(self) -> None:
        selected_count = len(self.selected_indices)
        self.lbl_selected_counter.setText(f"Selecionados: {selected_count} de {len(self.items)}")
        self.btn_download_selected.setText(f"Baixar Selecionados ({selected_count})")
        self.btn_download_selected.setEnabled(selected_count > 0)

    def _on_download_all_clicked(self) -> None:
        self.selected_indices = set(range(len(self.items)))
        self.accept()

    def reject(self) -> None:
        self._thumb_cancel_event.set()
        super().reject()

    def accept(self) -> None:
        self._thumb_cancel_event.set()
        super().accept()

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        self._thumb_cancel_event.set()
        super().closeEvent(event)

    def exec(self) -> int:
        return run_non_modal_dialog(self)

    def get_result(self) -> dict:
        selected = [it for i, it in enumerate(self.items) if i in self.selected_indices]
        unselected = [it for i, it in enumerate(self.items) if i not in self.selected_indices]
        return {
            "selected_items": selected,
            "unselected_items": unselected,
            "ignore_unselected": self.check_ignore_unselected.isChecked()
        }

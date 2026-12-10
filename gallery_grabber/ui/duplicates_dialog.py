"""
Visual & exact duplicate detector dialog allowing batch review, comparison, and safe removal.
"""

from __future__ import annotations

import threading
from pathlib import Path
from PySide6 import QtCore, QtGui, QtWidgets

from gallery_grabber.core.duplicates import find_duplicates, safe_read_scaled_qimage
from gallery_grabber.core.operations import delete_media_items
from gallery_grabber.core.slideshow import enrich_item_for_slideshow
from gallery_grabber.core.thumbnails import (
    ThumbnailWorker,
    create_thumbnail_thread_pool,
    get_thumb_filename,
)
from gallery_grabber.ui.dialog_chrome import setup_frameless_dialog_surface, run_non_modal_dialog
from gallery_grabber.ui.icons import get_icon, get_pixmap
from gallery_grabber.ui.inspector import format_bytes
from gallery_grabber.ui.media_viewer import MediaViewerDialog
from gallery_grabber.ui.theme import get_accent_color


def _round_preview_pixmap(
    pix: QtGui.QPixmap,
    width: int = 192,
    height: int = 156,
    radius: int = 8,
) -> QtGui.QPixmap:
    """Center-crops and rounds corners of a preview thumbnail for crisp duplicate cards."""
    scaled = pix.scaled(
        width,
        height,
        QtCore.Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        QtCore.Qt.TransformationMode.SmoothTransformation,
    )
    sx = max(0, (scaled.width() - width) // 2)
    sy = max(0, (scaled.height() - height) // 2)
    cropped = scaled.copy(sx, sy, width, height)

    out = QtGui.QPixmap(width, height)
    out.fill(QtCore.Qt.GlobalColor.transparent)
    painter = QtGui.QPainter(out)
    painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform)
    path = QtGui.QPainterPath()
    path.addRoundedRect(QtCore.QRectF(0, 0, width, height), radius, radius)
    painter.setClipPath(path)
    painter.drawPixmap(0, 0, cropped)
    painter.end()
    return out


def _round_square_pixmap(pix: QtGui.QPixmap, size: int = 56, radius: int = 8) -> QtGui.QPixmap:
    return _round_preview_pixmap(pix, width=size, height=size, radius=radius)


def _make_keep_pill(parent=None) -> QtWidgets.QLabel:
    badge = QtWidgets.QLabel("Manter", parent)
    badge.setObjectName("badgeValid")
    badge.setFixedHeight(20)
    badge.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
    badge.setSizePolicy(QtWidgets.QSizePolicy.Policy.Fixed, QtWidgets.QSizePolicy.Policy.Fixed)
    badge.setStyleSheet("padding: 0px 8px; border-radius: 10px; font-size: 11px; font-weight: 600;")
    return badge


def _entry_key(folder, item: dict) -> tuple[str, str]:
    rel = item.get("relative_path", item.get("filename", ""))
    akey = str(item.get("archive_key") or rel)
    return str(getattr(folder, "path", folder)), akey


def _load_preview_pixmap(folder, item: dict, max_dim: int = 96) -> QtGui.QPixmap | None:
    archive_key = item.get("archive_key", "")
    rel = item.get("relative_path", item.get("filename", ""))
    thumb_path = folder.thumbs_dir / get_thumb_filename(archive_key, Path(rel).name)
    if thumb_path.is_file() and (max_dim <= 280 or item.get("media_type") == "video"):
        pix = QtGui.QPixmap(str(thumb_path))
        if not pix.isNull():
            return pix

    media_path = folder.path / rel
    if media_path.is_file() and item.get("media_type") != "video":
        img, _w, _h = safe_read_scaled_qimage(
            media_path,
            QtCore.QSize(max_dim, max_dim),
            keep_aspect=True,
        )
        if img is not None and not img.isNull():
            return QtGui.QPixmap.fromImage(img)

    if thumb_path.is_file():
        pix = QtGui.QPixmap(str(thumb_path))
        if not pix.isNull():
            return pix
    return None


def _build_group_viewer_items(group: dict) -> list[dict]:
    """Converts duplicate group entries into enriched items compatible with MediaViewerDialog."""
    return [
        enrich_item_for_slideshow(entry["item"], folder=entry["folder"])
        for entry in group.get("items", [])
    ]


def _resolve_config_from_parent(parent):
    cur = parent
    while cur is not None:
        cfg = getattr(cur, "config", None) or getattr(cur, "_config", None)
        if cfg is not None:
            return cfg
        cur = cur.parent() if callable(getattr(cur, "parent", None)) else None
    return None


def _open_group_media_viewer(group: dict, start_index: int = 0, parent=None) -> None:
    """Opens the clicked duplicate entry in MediaViewerDialog with all group items loaded."""
    entries = group.get("items", [])
    if not entries:
        return
    items = _build_group_viewer_items(group)
    idx = max(0, min(int(start_index), len(items) - 1))
    target_folder = entries[idx]["folder"]
    viewer = MediaViewerDialog(
        items,
        idx,
        Path(target_folder.path),
        parent=parent,
        folder_db=getattr(target_folder, "db", None),
        config=_resolve_config_from_parent(parent),
    )
    try:
        viewer.exec()
    finally:
        if hasattr(viewer, "deleteLater"):
            viewer.deleteLater()
        if parent is not None and parent.isVisible():
            parent.raise_()
            parent.activateWindow()


_RETIRED_SCAN_WORKERS: set[QtCore.QThread] = set()


class _DuplicateScanWorker(QtCore.QThread):
    """Runs duplicate detection off the UI thread with progress and cancellation support."""

    progress_updated = QtCore.Signal(int, int, str)
    scan_finished = QtCore.Signal(list, bool)

    def __init__(
        self,
        folders: list,
        max_hamming: int = 5,
        include_visual: bool = True,
        media_type_filter: str = "all",
        parent=None,
    ):
        super().__init__(parent)
        self._folders = list(folders)
        self._max_hamming = int(max_hamming)
        self._include_visual = bool(include_visual)
        self._media_type_filter = (media_type_filter or "all").strip().lower()
        self._cancel_event = threading.Event()

    def request_cancel(self) -> None:
        self._cancel_event.set()

    def run(self) -> None:
        groups = find_duplicates(
            self._folders,
            max_hamming=self._max_hamming,
            include_visual=self._include_visual,
            include_video_visual=True,
            cancel_check=self._cancel_event.is_set,
            progress_callback=self.progress_updated.emit,
            media_type_filter=self._media_type_filter,
        )
        self.scan_finished.emit(groups, self._cancel_event.is_set())


class _ClickableThumbLabel(QtWidgets.QLabel):
    """Thumbnail label that emits clicked when pressed to open side-by-side comparison."""

    clicked = QtCore.Signal()

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)


class _AsyncThumbController(QtCore.QObject):
    """Generates missing video/image thumbnails asynchronously and updates duplicate cards."""

    def __init__(self, parent=None, thread_pool: QtCore.QThreadPool | None = None):
        super().__init__(parent)
        self._pool = thread_pool or create_thumbnail_thread_pool(self)
        self._cancel_event = threading.Event()
        self._targets: dict[str, list[tuple[_ClickableThumbLabel, int, int, bool]]] = {}
        self._inflight: dict[tuple[Path, str], ThumbnailWorker] = {}

    def cancel_all(self) -> None:
        self._cancel_event.set()
        self._cancel_event = threading.Event()
        self._targets.clear()
        self._inflight.clear()

    def request(
        self,
        folder,
        item: dict,
        label: _ClickableThumbLabel,
        width: int = 192,
        height: int = 156,
        crop_fill: bool = True,
    ) -> None:
        rel = item.get("relative_path", item.get("filename", ""))
        media_path = Path(folder.path) / rel
        akey = str(item.get("archive_key") or rel)
        if not akey or not media_path.is_file():
            return
        self._targets.setdefault(akey, []).append((label, width, height, crop_fill))
        inflight_key = (Path(folder.thumbs_dir).resolve(), akey)
        if inflight_key in self._inflight:
            return
        worker = ThumbnailWorker(
            akey,
            media_path,
            folder.thumbs_dir,
            cancel_event=self._cancel_event,
        )
        worker.signals.image_ready.connect(self._on_image_ready)
        worker.signals.finished.connect(self._on_finished)
        self._inflight[inflight_key] = worker
        self._pool.start(worker)

    def _apply_pixmap_to_targets(self, archive_key: str, pix: QtGui.QPixmap) -> None:
        if pix.isNull():
            return
        targets = self._targets.pop(archive_key, [])
        for lbl, w, h, crop_fill in targets:
            try:
                lbl.setText("")
                if crop_fill:
                    lbl.setPixmap(_round_preview_pixmap(pix, width=w, height=h, radius=8))
                else:
                    lbl.setPixmap(
                        pix.scaled(
                            w,
                            h,
                            QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                            QtCore.Qt.TransformationMode.SmoothTransformation,
                        )
                    )
            except RuntimeError:
                pass

    @QtCore.Slot(str, QtGui.QImage)
    def _on_image_ready(self, archive_key: str, image: QtGui.QImage) -> None:
        if self._cancel_event.is_set() or image.isNull():
            return
        self._apply_pixmap_to_targets(archive_key, QtGui.QPixmap.fromImage(image))

    @QtCore.Slot(str, str)
    def _on_finished(self, archive_key: str, thumb_path: str) -> None:
        for k in [key for key in self._inflight if key[1] == archive_key]:
            if not thumb_path or k[0] == Path(thumb_path).parent.resolve():
                self._inflight.pop(k, None)
        if self._cancel_event.is_set():
            return
        if archive_key in self._targets and thumb_path:
            p = Path(thumb_path)
            if p.is_file():
                pix = QtGui.QPixmap(str(p))
                if not pix.isNull():
                    self._apply_pixmap_to_targets(archive_key, pix)
        if not any(k[1] == archive_key for k in self._inflight):
            self._targets.pop(archive_key, None)


class _GroupCompareDialog(QtWidgets.QDialog):
    """Side-by-side comparison dialog for inspecting duplicate candidates in high detail."""

    def __init__(
        self,
        group: dict,
        checkbox_map: dict[tuple[str, str], QtWidgets.QCheckBox],
        parent=None,
        open_media_callback=None,
        thread_pool: QtCore.QThreadPool | None = None,
    ):
        super().__init__(parent)
        self._group = group
        self._checkbox_map = checkbox_map
        self._open_media_callback = open_media_callback or _open_group_media_viewer
        self._thumb_loader = _AsyncThumbController(parent=self, thread_pool=thread_pool)
        self.setWindowTitle("Comparar Duplicatas — GalleryGrabber")
        self.resize(840, 540)
        self.setMinimumSize(560, 440)
        self._setup_ui()

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        self._thumb_loader.cancel_all()
        super().closeEvent(event)

    def reject(self) -> None:
        self._thumb_loader.cancel_all()
        super().reject()

    def exec(self) -> int:
        return run_non_modal_dialog(self)

    def _setup_ui(self) -> None:
        _hdr, surface_layout = setup_frameless_dialog_surface(self, "Comparar Duplicatas")

        scroll = QtWidgets.QScrollArea(self)
        scroll.setObjectName("transparentScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)

        container = QtWidgets.QWidget(scroll)
        row_layout = QtWidgets.QHBoxLayout(container)
        row_layout.setContentsMargins(18, 16, 18, 16)
        row_layout.setSpacing(14)

        for entry_idx, entry in enumerate(self._group.get("items", [])):
            folder = entry["folder"]
            item = entry["item"]
            key = _entry_key(folder, item)
            main_chk = self._checkbox_map.get(key)
            is_video = item.get("media_type") == "video"

            card = QtWidgets.QFrame(container)
            card.setObjectName("cardFrame")
            card.setMinimumWidth(260)
            c_layout = QtWidgets.QVBoxLayout(card)
            c_layout.setContentsMargins(12, 12, 12, 12)
            c_layout.setSpacing(8)

            preview_lbl = _ClickableThumbLabel(card)
            preview_lbl.setFixedSize(260, 260)
            preview_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            preview_lbl.setObjectName("thumbPlaceholder")
            preview_lbl.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            preview_lbl.setToolTip(
                "Clique para reproduzir o vídeo" if is_video else "Clique para abrir em tamanho real"
            )
            preview_lbl.clicked.connect(
                lambda i=entry_idx: self._open_media_callback(self._group, i, self)
            )
            pix = _load_preview_pixmap(folder, item, max_dim=320)
            if pix is not None:
                preview_lbl.setPixmap(
                    pix.scaled(
                        260,
                        260,
                        QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                        QtCore.Qt.TransformationMode.SmoothTransformation,
                    )
                )
            else:
                preview_lbl.setText("VÍDEO" if is_video else "Sem prévia")
                self._thumb_loader.request(
                    folder,
                    item,
                    preview_lbl,
                    width=260,
                    height=260,
                    crop_fill=False,
                )
            c_layout.addWidget(preview_lbl, alignment=QtCore.Qt.AlignmentFlag.AlignCenter)

            name_row = QtWidgets.QHBoxLayout()
            name_row.setContentsMargins(0, 0, 0, 0)
            name_row.setSpacing(6)
            name_lbl = QtWidgets.QLabel(item.get("filename", ""), card)
            name_lbl.setObjectName("mediaTitle")
            name_lbl.setWordWrap(True)
            name_row.addWidget(name_lbl, stretch=1)
            if entry.get("keep_recommended", False):
                name_row.addWidget(_make_keep_pill(card))
            c_layout.addLayout(name_row)

            res = f"{entry['width']}×{entry['height']} · " if entry["width"] > 0 and entry["height"] > 0 else ""
            meta_lbl = QtWidgets.QLabel(
                f"{folder.title} · {res}{format_bytes(entry['file_size'])}",
                card,
            )
            meta_lbl.setObjectName("subMutedLabel")
            c_layout.addWidget(meta_lbl)

            btn_open = QtWidgets.QPushButton(
                "Reproduzir Vídeo" if is_video else "Abrir Mídia",
                card,
            )
            btn_open.setObjectName("ghostButton")
            btn_open.setFixedHeight(30)
            btn_open.setIcon(get_icon("play" if is_video else "eye", size=14))
            btn_open.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            btn_open.clicked.connect(
                lambda _c=False, i=entry_idx: self._open_media_callback(self._group, i, self)
            )
            c_layout.addWidget(btn_open)

            if main_chk is not None:
                is_checked = main_chk.isChecked()
            else:
                is_checked = not entry.get("keep_recommended", False)

            chk = QtWidgets.QCheckBox("Marcar para excluir", card)
            chk.setChecked(is_checked)
            if main_chk is not None:
                chk.toggled.connect(main_chk.setChecked)
            c_layout.addWidget(chk)

            row_layout.addWidget(card)

        row_layout.addStretch()
        scroll.setWidget(container)
        surface_layout.addWidget(scroll, stretch=1)

        footer = QtWidgets.QFrame(self)
        footer.setObjectName("statusStrip")
        footer.setFixedHeight(50)
        f_layout = QtWidgets.QHBoxLayout(footer)
        f_layout.setContentsMargins(18, 8, 18, 8)
        f_layout.addStretch()
        btn_close = QtWidgets.QPushButton("Fechar", footer)
        btn_close.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        btn_close.clicked.connect(self.close)
        f_layout.addWidget(btn_close)
        surface_layout.addWidget(footer)


class DuplicatesDialog(QtWidgets.QDialog):
    """Modal/non-modal dialog for detecting exact & perceptual duplicates across galleries."""

    duplicates_deleted = QtCore.Signal(int)

    def __init__(self, folders: list, parent=None, target_folder=None, use_trash: bool = True):
        super().__init__(parent)
        self._use_trash = bool(use_trash)
        self._all_folders = list(folders)
        if target_folder is not None and all(
            getattr(f, "path", None) != getattr(target_folder, "path", None)
            for f in self._all_folders
        ):
            self._all_folders.insert(0, target_folder)
        self._target_folder = target_folder
        self._folders: list = [target_folder] if target_folder is not None else list(self._all_folders)

        self._all_groups: list[dict] = []
        self._groups: list[dict] = []
        self._scanned_media_type: str = "all"
        self._checkboxes: list[tuple[QtWidgets.QCheckBox, object, dict]] = []
        self._checkbox_map: dict[tuple[str, str], QtWidgets.QCheckBox] = {}
        self._entry_rows: list[tuple[dict, QtWidgets.QCheckBox, QtWidgets.QLabel]] = []
        self._entry_cards: dict[int, QtWidgets.QFrame] = {}
        self._scanning: bool = False
        self._scan_completed: bool = False
        self._scan_worker: _DuplicateScanWorker | None = None
        self._render_generation: int = 0
        self._pending_render_groups: list[dict] = []
        self._render_cursor: int = 0
        self._render_cancelled: bool = False
        pool = getattr(parent, "thread_pool", None)
        self._thumb_loader = _AsyncThumbController(parent=self, thread_pool=pool)

        self.setWindowTitle("Detector de Duplicatas — GalleryGrabber")
        self.resize(980, 700)
        self.setMinimumSize(720, 520)
        self._setup_ui()
        if self._target_folder is not None:
            QtCore.QTimer.singleShot(0, self._run_initial_scan)
        else:
            self.lbl_status.setText("Escolha o escopo e clique em Escanear para procurar duplicatas.")

    def _run_initial_scan(self) -> None:
        if not self._scan_completed and not self._scanning:
            self.start_scan()

    def exec(self) -> int:
        return run_non_modal_dialog(self)

    def _stop_worker_if_running(self) -> None:
        self._render_generation += 1
        self._pending_render_groups.clear()
        self._render_cursor = 0
        worker = self._scan_worker
        self._scan_worker = None
        self._scanning = False
        if worker is None:
            return
        try:
            worker.progress_updated.disconnect(self._on_scan_progress)
        except (RuntimeError, TypeError):
            pass
        try:
            worker.scan_finished.disconnect(self._on_worker_finished)
        except (RuntimeError, TypeError):
            pass
        worker.request_cancel()
        if worker.isRunning():
            worker.setParent(None)
            _RETIRED_SCAN_WORKERS.add(worker)

            def _cleanup_retired(w=worker) -> None:
                _RETIRED_SCAN_WORKERS.discard(w)
                w.deleteLater()

            worker.finished.connect(_cleanup_retired)
        else:
            worker.deleteLater()

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        self._thumb_loader.cancel_all()
        self._stop_worker_if_running()
        super().closeEvent(event)

    def reject(self) -> None:
        self._thumb_loader.cancel_all()
        self._stop_worker_if_running()
        super().reject()

    def _setup_ui(self) -> None:
        _hdr, surface_layout = setup_frameless_dialog_surface(self, "Detector de Duplicatas")

        top_bar = QtWidgets.QFrame(self)
        top_bar.setObjectName("dialogHeroFrame")
        top_outer = QtWidgets.QVBoxLayout(top_bar)
        top_outer.setContentsMargins(20, 12, 20, 12)
        top_outer.setSpacing(10)

        top_row = QtWidgets.QHBoxLayout()
        top_row.setSpacing(10)

        icon_lbl = QtWidgets.QLabel(top_bar)
        icon_lbl.setPixmap(get_pixmap("copy", color=get_accent_color(), size=22))
        top_row.addWidget(icon_lbl)

        title_col = QtWidgets.QVBoxLayout()
        title_col.setSpacing(2)
        lbl_t = QtWidgets.QLabel("Detector de Duplicatas", top_bar)
        lbl_t.setObjectName("cardTitle")
        self.lbl_status = QtWidgets.QLabel("Pronto para escanear suas galerias.", top_bar)
        self.lbl_status.setObjectName("subMutedLabel")
        title_col.addWidget(lbl_t)
        title_col.addWidget(self.lbl_status)
        top_row.addLayout(title_col, stretch=1)

        self.btn_scan = QtWidgets.QPushButton("Escanear", top_bar)
        self.btn_scan.setObjectName("primaryButton")
        self.btn_scan.setIcon(get_icon("refresh", color="#FFFFFF", size=15))
        self.btn_scan.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_scan.clicked.connect(self.start_scan)
        top_row.addWidget(self.btn_scan)

        top_outer.addLayout(top_row)

        filter_row = QtWidgets.QHBoxLayout()
        filter_row.setSpacing(8)

        lbl_scope = QtWidgets.QLabel("Escopo:", top_bar)
        lbl_scope.setObjectName("mutedLabel")
        filter_row.addWidget(lbl_scope)

        self.combo_scope = QtWidgets.QComboBox(top_bar)
        total_cnt = len(self._all_folders)
        scope_label = (
            "Toda a Biblioteca (1 pasta)"
            if total_cnt == 1
            else f"Toda a Biblioteca ({total_cnt} pastas)"
        )
        self.combo_scope.addItem(scope_label, None)
        target_idx = 0
        for idx, folder in enumerate(self._all_folders, start=1):
            self.combo_scope.addItem(folder.title, folder)
            if (
                self._target_folder is not None
                and getattr(folder, "path", None) == getattr(self._target_folder, "path", None)
            ):
                target_idx = idx
        self.combo_scope.setCurrentIndex(target_idx)
        self.combo_scope.currentIndexChanged.connect(self._on_scope_changed)
        self.combo_scope.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        filter_row.addWidget(self.combo_scope, stretch=1)

        lbl_mode = QtWidgets.QLabel("Modo:", top_bar)
        lbl_mode.setObjectName("mutedLabel")
        filter_row.addWidget(lbl_mode)

        self.combo_mode = QtWidgets.QComboBox(top_bar)
        self.combo_mode.addItem("Exatas + Visuais", True)
        self.combo_mode.addItem("Apenas Exatas", False)
        self.combo_mode.currentIndexChanged.connect(self._on_mode_changed)
        self.combo_mode.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        filter_row.addWidget(self.combo_mode)

        lbl_sens = QtWidgets.QLabel("Sensibilidade:", top_bar)
        lbl_sens.setObjectName("mutedLabel")
        filter_row.addWidget(lbl_sens)

        self.combo_sensitivity = QtWidgets.QComboBox(top_bar)
        self.combo_sensitivity.addItem("Estrito (2)", 2)
        self.combo_sensitivity.addItem("Padrão (5)", 5)
        self.combo_sensitivity.addItem("Amplo (8)", 8)
        self.combo_sensitivity.setCurrentIndex(1)
        self.combo_sensitivity.setToolTip(
            "Estrito: quase idênticas · Padrão: redimensionadas/comprimidas · Amplo: variações maiores"
        )
        self.combo_sensitivity.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        filter_row.addWidget(self.combo_sensitivity)

        lbl_type = QtWidgets.QLabel("Tipo:", top_bar)
        lbl_type.setObjectName("mutedLabel")
        filter_row.addWidget(lbl_type)

        self.combo_media_type = QtWidgets.QComboBox(top_bar)
        self.combo_media_type.addItem("Todos", "all")
        self.combo_media_type.addItem("Imagens", "image")
        self.combo_media_type.addItem("Vídeos", "video")
        self.combo_media_type.addItem("GIFs", "gif")
        self.combo_media_type.currentIndexChanged.connect(self._on_media_type_changed)
        self.combo_media_type.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        filter_row.addWidget(self.combo_media_type)

        top_outer.addLayout(filter_row)
        surface_layout.addWidget(top_bar)

        # Collapsible Progress Row (for non-blocking QThread scan)
        self._progress_bar_frame = QtWidgets.QFrame(self)
        self._progress_bar_frame.setObjectName("statusStrip")
        self._progress_bar_frame.setVisible(False)
        p_layout = QtWidgets.QHBoxLayout(self._progress_bar_frame)
        p_layout.setContentsMargins(20, 6, 20, 6)
        p_layout.setSpacing(10)

        self.progress_bar = QtWidgets.QProgressBar(self._progress_bar_frame)
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setFixedHeight(16)
        p_layout.addWidget(self.progress_bar, stretch=1)

        self.btn_cancel = QtWidgets.QPushButton("Cancelar", self._progress_bar_frame)
        self.btn_cancel.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_cancel.clicked.connect(self.cancel_scan)
        p_layout.addWidget(self.btn_cancel)
        surface_layout.addWidget(self._progress_bar_frame)

        # Quick Selection Rules Bar (visible when duplicate groups exist)
        self._selection_tools_bar = QtWidgets.QFrame(self)
        self._selection_tools_bar.setObjectName("controlsBar")
        self._selection_tools_bar.setVisible(False)
        s_layout = QtWidgets.QHBoxLayout(self._selection_tools_bar)
        s_layout.setContentsMargins(20, 6, 20, 6)
        s_layout.setSpacing(8)

        lbl_rule = QtWidgets.QLabel("Manter automaticamente:", self._selection_tools_bar)
        lbl_rule.setObjectName("mutedLabel")
        s_layout.addWidget(lbl_rule)

        self.combo_keep_rule = QtWidgets.QComboBox(self._selection_tools_bar)
        self.combo_keep_rule.addItem("Maior resolução / tamanho", "best")
        self.combo_keep_rule.addItem("Mais antigo", "oldest")
        self.combo_keep_rule.addItem("Mais recente", "newest")
        self.combo_keep_rule.currentIndexChanged.connect(
            lambda: self.apply_keep_rule(str(self.combo_keep_rule.currentData() or "best"))
        )
        self.combo_keep_rule.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        s_layout.addWidget(self.combo_keep_rule)

        s_layout.addStretch()

        self.btn_uncheck_all = QtWidgets.QPushButton("Desmarcar tudo", self._selection_tools_bar)
        self.btn_uncheck_all.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_uncheck_all.clicked.connect(self.uncheck_all)
        s_layout.addWidget(self.btn_uncheck_all)

        surface_layout.addWidget(self._selection_tools_bar)

        self.scroll = QtWidgets.QScrollArea(self)
        self.scroll.setObjectName("transparentScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)

        self._list_container = QtWidgets.QWidget(self.scroll)
        self._list_layout = QtWidgets.QVBoxLayout(self._list_container)
        self._list_layout.setContentsMargins(20, 14, 20, 14)
        self._list_layout.setSpacing(12)
        self._list_layout.addStretch()
        self.scroll.setWidget(self._list_container)
        surface_layout.addWidget(self.scroll, stretch=1)

        footer = QtWidgets.QFrame(self)
        footer.setObjectName("statusStrip")
        footer.setFixedHeight(54)
        f_layout = QtWidgets.QHBoxLayout(footer)
        f_layout.setContentsMargins(20, 8, 20, 8)
        f_layout.setSpacing(10)

        self.lbl_hint = QtWidgets.QLabel(
            "Clique na miniatura ou em Abrir/Reproduzir para assistir vídeos e comparar em tela cheia.",
            footer,
        )
        self.lbl_hint.setObjectName("subMutedLabel")
        f_layout.addWidget(self.lbl_hint, stretch=1)

        btn_close = QtWidgets.QPushButton("Fechar", footer)
        btn_close.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        btn_close.clicked.connect(self.close)
        f_layout.addWidget(btn_close)

        self.btn_delete_selected = QtWidgets.QPushButton("Excluir Selecionadas (0)", footer)
        self.btn_delete_selected.setObjectName("dangerButton")
        self.btn_delete_selected.setIcon(get_icon("trash", color="#FFFFFF", size=14))
        self.btn_delete_selected.setEnabled(False)
        self.btn_delete_selected.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_delete_selected.clicked.connect(self._confirm_and_delete_checked)
        f_layout.addWidget(self.btn_delete_selected)

        surface_layout.addWidget(footer)

    def _sync_scope_folders(self) -> None:
        idx = self.combo_scope.currentIndex()
        if 1 <= idx <= len(self._all_folders):
            self._folders = [self._all_folders[idx - 1]]
            return
        chosen = self.combo_scope.currentData()
        self._folders = [chosen] if chosen is not None else list(self._all_folders)

    def _on_scope_changed(self) -> None:
        was_scanning = self._scanning
        self._sync_scope_folders()
        if was_scanning:
            self._stop_worker_if_running()
            self.start_scan()
        elif self._scan_completed:
            self.start_scan()

    def _on_mode_changed(self) -> None:
        self.combo_sensitivity.setEnabled(bool(self.combo_mode.currentData()))

    def _current_max_hamming(self) -> int:
        val = self.combo_sensitivity.currentData()
        return int(val) if val is not None else 5

    def _current_media_type(self) -> str:
        val = self.combo_media_type.currentData()
        return str(val or "all").strip().lower()

    @staticmethod
    def _filter_groups_by_type(groups: list[dict], media_type: str) -> list[dict]:
        norm = (media_type or "all").strip().lower()
        if norm not in ("image", "video", "gif"):
            return list(groups)
        filtered: list[dict] = []
        for grp in groups:
            matching = [
                entry for entry in grp.get("items", [])
                if str(entry.get("item", {}).get("media_type") or "").lower() == norm
            ]
            if len(matching) >= 2:
                filtered.append({"reason": grp["reason"], "items": matching})
        return filtered

    def _on_media_type_changed(self) -> None:
        if not self._scan_completed or self._scanning:
            return
        mtype = self._current_media_type()
        if self._scanned_media_type == "all" or mtype == self._scanned_media_type:
            self._clear_groups_ui()
            self._groups = self._filter_groups_by_type(self._all_groups, mtype)
            self._render_groups(cancelled=False, synchronous=False)
        else:
            self.start_scan()

    def _set_scan_controls_enabled(self, enabled: bool) -> None:
        self.btn_scan.setEnabled(enabled)
        self.combo_mode.setEnabled(enabled)
        self.combo_sensitivity.setEnabled(enabled and bool(self.combo_mode.currentData()))
        self.combo_media_type.setEnabled(enabled)

    def _clear_groups_ui(self) -> None:
        self._thumb_loader.cancel_all()
        self._checkboxes.clear()
        self._checkbox_map.clear()
        self._entry_rows.clear()
        self._entry_cards.clear()
        self._selection_tools_bar.setVisible(False)
        while self._list_layout.count() > 1:
            it = self._list_layout.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()

    @staticmethod
    def _load_thumb(folder, item: dict) -> QtGui.QPixmap | None:
        return _load_preview_pixmap(folder, item, max_dim=260)

    def start_scan(self) -> None:
        if self._scanning:
            return
        self._render_generation += 1
        self._pending_render_groups.clear()
        self._render_cursor = 0
        self._sync_scope_folders()
        self._scanning = True
        self._clear_groups_ui()
        self._set_scan_controls_enabled(False)
        self._progress_bar_frame.setVisible(True)
        self.progress_bar.setRange(0, 0)
        self.lbl_status.setText("Analisando arquivos e hashes visuais...")

        worker = _DuplicateScanWorker(
            self._folders,
            max_hamming=self._current_max_hamming(),
            include_visual=bool(self.combo_mode.currentData()),
            media_type_filter=self._current_media_type(),
            parent=None,
        )
        worker.progress_updated.connect(self._on_scan_progress)
        worker.scan_finished.connect(self._on_worker_finished)
        self._scan_worker = worker
        worker.start()

    def cancel_scan(self) -> None:
        had_active = (
            self._scanning
            or self._scan_worker is not None
            or bool(self._pending_render_groups)
        )
        if not had_active:
            return
        self._stop_worker_if_running()
        self._scan_completed = True
        self._progress_bar_frame.setVisible(False)
        self._set_scan_controls_enabled(True)
        if not self._groups and not self._entry_rows:
            self._render_groups(cancelled=True, synchronous=True)
        else:
            self.lbl_status.setText("Escaneamento cancelado")

    def _on_scan_progress(self, done: int, total: int, message: str) -> None:
        sender = self.sender()
        if self._scan_worker is None or (sender is not None and sender is not self._scan_worker):
            return
        if total > 0:
            self.progress_bar.setRange(0, total)
            self.progress_bar.setValue(min(done, total))
        else:
            self.progress_bar.setRange(0, 0)
        if message:
            self.lbl_status.setText(message)

    def _on_worker_finished(self, groups: list, cancelled: bool) -> None:
        sender = self.sender()
        if sender is not None and sender is not self._scan_worker:
            return
        worker = self._scan_worker
        self._scan_worker = None
        if worker is not None:
            worker.wait(500)
            worker.deleteLater()
        self._scanning = False
        self._scan_completed = True
        self._scanned_media_type = self._current_media_type()
        self._all_groups = list(groups)
        self._groups = self._filter_groups_by_type(self._all_groups, self._scanned_media_type)
        self._render_groups(cancelled=cancelled, synchronous=False)

    def scan_now(self) -> list[dict]:
        """Synchronously scans the selected scope and renders results (also used by tests)."""
        self._stop_worker_if_running()
        self._sync_scope_folders()
        self._scanning = True
        mtype = self._current_media_type()
        try:
            self._clear_groups_ui()
            include_visual = bool(self.combo_mode.currentData())
            self.lbl_status.setText("Analisando arquivos e hashes visuais...")
            raw_groups = find_duplicates(
                self._folders,
                max_hamming=self._current_max_hamming(),
                include_visual=include_visual,
                include_video_visual=True,
                media_type_filter=mtype,
            )
            self._scanned_media_type = mtype
            self._all_groups = list(raw_groups)
            self._groups = self._filter_groups_by_type(self._all_groups, mtype)
            self._scan_completed = True
        finally:
            self._scanning = False
            self._progress_bar_frame.setVisible(False)
            self._set_scan_controls_enabled(True)

        self._render_groups(cancelled=False, synchronous=True)
        return self._groups

    def open_media_item(self, group: dict, entry_index: int = 0) -> None:
        _open_group_media_viewer(group, entry_index, parent=self)

    def _open_group_compare(self, group: dict) -> None:
        dlg = _GroupCompareDialog(
            group,
            self._checkbox_map,
            parent=self,
            open_media_callback=lambda g, i, p: _open_group_media_viewer(g, i, parent=p),
            thread_pool=self._thumb_loader._pool,
        )
        dlg.exec()

    @staticmethod
    def _style_dup_item_card(
        item_card: QtWidgets.QFrame, is_checked: bool, is_keep: bool
    ) -> None:
        if is_checked:
            item_card.setStyleSheet(
                "QFrame#dupItemCard { background-color: rgba(239, 68, 68, 0.08); "
                "border: 1px solid rgba(239, 68, 68, 0.55); border-radius: 10px; }"
                "QFrame#dupItemCard:hover { border: 1px solid rgba(239, 68, 68, 0.85); }"
            )
        elif is_keep:
            item_card.setStyleSheet(
                "QFrame#dupItemCard { background-color: rgba(34, 197, 94, 0.07); "
                "border: 1px solid rgba(34, 197, 94, 0.45); border-radius: 10px; }"
                "QFrame#dupItemCard:hover { border: 1px solid rgba(34, 197, 94, 0.78); }"
            )
        else:
            item_card.setStyleSheet(
                "QFrame#dupItemCard { background-color: rgba(128, 128, 128, 18); "
                "border: 1px solid rgba(128, 128, 128, 45); border-radius: 10px; }"
                "QFrame#dupItemCard:hover { border: 1px solid rgba(128, 128, 128, 95); }"
            )

    def _build_group_card(self, g_idx: int, grp: dict) -> QtWidgets.QFrame:
        reason_labels = {
            "exact": "Cópias idênticas",
            "visual": "Imagens visualmente semelhantes",
            "visual_video": "Vídeos visualmente semelhantes",
        }
        card = QtWidgets.QFrame(self._list_container)
        card.setObjectName("cardFrame")
        c_layout = QtWidgets.QVBoxLayout(card)
        c_layout.setContentsMargins(14, 12, 14, 12)
        c_layout.setSpacing(10)

        hdr_row = QtWidgets.QHBoxLayout()
        hdr_row.setContentsMargins(2, 0, 2, 0)
        hdr_row.setSpacing(8)
        reason_txt = reason_labels.get(grp["reason"], "Visualmente semelhantes")
        hdr_lbl = QtWidgets.QLabel(
            f"Grupo {g_idx + 1} · {reason_txt} ({len(grp['items'])} arquivos)",
            card,
        )
        hdr_lbl.setObjectName("sectionTitle")
        hdr_row.addWidget(hdr_lbl, stretch=1)

        btn_compare = QtWidgets.QPushButton("Comparar", card)
        btn_compare.setObjectName("ghostButton")
        btn_compare.setFixedHeight(28)
        btn_compare.setIcon(get_icon("eye", size=14))
        btn_compare.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        btn_compare.clicked.connect(lambda _c=False, g=grp: self._open_group_compare(g))
        hdr_row.addWidget(btn_compare)
        c_layout.addLayout(hdr_row)

        divider = QtWidgets.QFrame(card)
        divider.setObjectName("sectionDivider")
        c_layout.addWidget(divider)

        grid_widget = QtWidgets.QWidget(card)
        grid_layout = QtWidgets.QGridLayout(grid_widget)
        grid_layout.setContentsMargins(0, 0, 0, 0)
        grid_layout.setSpacing(12)
        cols = max(2, min(4, (max(720, self.width()) - 96) // 228))

        for entry_idx, entry in enumerate(grp["items"]):
            folder = entry["folder"]
            item = entry["item"]
            is_video = item.get("media_type") == "video"
            is_keep = bool(entry["keep_recommended"])
            is_checked = not is_keep

            item_card = QtWidgets.QFrame(grid_widget)
            item_card.setObjectName("dupItemCard")
            item_card.setFixedWidth(212)
            ic_layout = QtWidgets.QVBoxLayout(item_card)
            ic_layout.setContentsMargins(10, 10, 10, 10)
            ic_layout.setSpacing(7)

            thumb_lbl = _ClickableThumbLabel(item_card)
            thumb_lbl.setFixedSize(192, 156)
            thumb_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            thumb_lbl.setObjectName("thumbPlaceholder")
            thumb_lbl.setStyleSheet("border-radius: 8px;")
            thumb_lbl.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            thumb_lbl.setToolTip(
                "Clique para reproduzir vídeo" if is_video else "Clique para abrir mídia"
            )
            thumb_lbl.clicked.connect(
                lambda g=grp, i=entry_idx: self.open_media_item(g, i)
            )

            # Extension badge overlay inside preview
            t_overlay = QtWidgets.QVBoxLayout(thumb_lbl)
            t_overlay.setContentsMargins(6, 6, 6, 6)
            ext_txt = f".{str(item.get('extension') or '').lstrip('.').upper()}"
            if ext_txt != ".":
                ext_lbl = QtWidgets.QLabel(ext_txt, thumb_lbl)
                ext_lbl.setStyleSheet(
                    "background-color: rgba(20, 20, 22, 0.80); color: #F5F5F7; "
                    "border-radius: 4px; padding: 1px 6px; font-size: 9px; font-weight: 700;"
                )
                ext_lbl.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                t_overlay.addWidget(
                    ext_lbl,
                    alignment=QtCore.Qt.AlignmentFlag.AlignTop | QtCore.Qt.AlignmentFlag.AlignRight,
                )
            t_overlay.addStretch()

            pix = self._load_thumb(folder, item)
            if pix is not None:
                thumb_lbl.setPixmap(_round_preview_pixmap(pix, width=192, height=156, radius=8))
            else:
                thumb_lbl.setText("VÍDEO" if is_video else "Sem prévia")
                self._thumb_loader.request(
                    folder,
                    item,
                    thumb_lbl,
                    width=192,
                    height=156,
                    crop_fill=True,
                )
            ic_layout.addWidget(thumb_lbl, alignment=QtCore.Qt.AlignmentFlag.AlignCenter)

            name_row = QtWidgets.QHBoxLayout()
            name_row.setContentsMargins(0, 0, 0, 0)
            name_row.setSpacing(6)
            fname = item.get("filename", "")
            elided_name = self.fontMetrics().elidedText(
                fname, QtCore.Qt.TextElideMode.ElideMiddle, 130 if is_keep else 190
            )
            name_lbl = QtWidgets.QLabel(elided_name, item_card)
            name_lbl.setObjectName("mediaTitle")
            name_lbl.setToolTip(fname)
            name_row.addWidget(name_lbl, stretch=1)

            keep_badge = _make_keep_pill(item_card)
            keep_badge.setVisible(is_keep)
            name_row.addWidget(keep_badge)
            ic_layout.addLayout(name_row)

            res = f"{entry['width']}×{entry['height']} · " if entry["width"] > 0 and entry["height"] > 0 else ""
            meta_txt = f"{folder.title} · {res}{format_bytes(entry['file_size'])}"
            elided_meta = self.fontMetrics().elidedText(
                meta_txt, QtCore.Qt.TextElideMode.ElideRight, 192
            )
            sub_lbl = QtWidgets.QLabel(elided_meta, item_card)
            sub_lbl.setObjectName("subMutedLabel")
            sub_lbl.setToolTip(meta_txt)
            ic_layout.addWidget(sub_lbl)

            actions_row = QtWidgets.QHBoxLayout()
            actions_row.setContentsMargins(0, 2, 0, 0)
            actions_row.setSpacing(6)

            chk = QtWidgets.QCheckBox("Excluir", item_card)
            chk.setChecked(is_checked)
            chk.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)

            def _on_chk_toggled(_checked: bool, g=grp) -> None:
                self._sync_group_keep_visuals(g)
                self._update_selected_count()

            chk.toggled.connect(_on_chk_toggled)
            actions_row.addWidget(chk)
            actions_row.addStretch()

            self._checkboxes.append((chk, folder, item))
            self._checkbox_map[_entry_key(folder, item)] = chk

            btn_open_media = QtWidgets.QPushButton(
                "Reproduzir" if is_video else "Abrir",
                item_card,
            )
            btn_open_media.setObjectName("ghostButton")
            btn_open_media.setFixedHeight(26)
            btn_open_media.setIcon(get_icon("play" if is_video else "eye", size=13))
            btn_open_media.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            btn_open_media.setToolTip(
                "Reproduzir vídeo e alternar entre as duplicatas do grupo"
                if is_video
                else "Abrir mídia e alternar entre as duplicatas do grupo"
            )
            btn_open_media.clicked.connect(
                lambda _c=False, g=grp, i=entry_idx: self.open_media_item(g, i)
            )
            actions_row.addWidget(btn_open_media)
            ic_layout.addLayout(actions_row)

            self._style_dup_item_card(item_card, is_checked, is_keep)
            self._entry_rows.append((entry, chk, keep_badge))
            self._entry_cards[id(entry)] = item_card

            row_idx = entry_idx // cols
            col_idx = entry_idx % cols
            grid_layout.addWidget(item_card, row_idx, col_idx)

        grid_layout.setColumnStretch(cols, 1)
        c_layout.addWidget(grid_widget)
        return card

    def _finalize_groups_render(self, cancelled: bool = False) -> None:
        self._pending_render_groups.clear()
        self._progress_bar_frame.setVisible(False)
        self._set_scan_controls_enabled(True)
        self._selection_tools_bar.setVisible(bool(self._groups))
        self._selection_tools_bar.setEnabled(bool(self._groups))
        self.apply_keep_rule(str(self.combo_keep_rule.currentData() or "best"))
        if cancelled:
            self.lbl_status.setText(
                f"Escaneamento cancelado ({len(self._groups)} grupo(s) exibido(s))"
            )
        else:
            self.lbl_status.setText(f"{len(self._groups)} grupo(s) de duplicatas encontrado(s)")
        self._update_selected_count()

    def _render_next_group_batch(self, generation: int) -> None:
        if generation != self._render_generation or not self._pending_render_groups:
            return
        total = len(self._pending_render_groups)
        end = min(total, self._render_cursor + 12)
        for idx in range(self._render_cursor, end):
            card = self._build_group_card(idx, self._pending_render_groups[idx])
            self._list_layout.insertWidget(self._list_layout.count() - 1, card)
        self._render_cursor = end
        self.progress_bar.setRange(0, total)
        self.progress_bar.setValue(end)
        self.lbl_status.setText(f"Exibindo resultados ({end}/{total} grupos)...")
        if end < total:
            QtCore.QTimer.singleShot(0, lambda g=generation: self._render_next_group_batch(g))
        else:
            self._finalize_groups_render(cancelled=self._render_cancelled)

    def _render_groups(self, cancelled: bool = False, synchronous: bool = False) -> None:
        self._render_generation += 1
        gen = self._render_generation
        self._pending_render_groups.clear()
        self._render_cursor = 0
        self._render_cancelled = bool(cancelled)

        if not self._groups:
            self._progress_bar_frame.setVisible(False)
            self._set_scan_controls_enabled(True)
            empty_card = QtWidgets.QFrame(self._list_container)
            empty_card.setObjectName("cardFrame")
            ec_layout = QtWidgets.QVBoxLayout(empty_card)
            ec_layout.setContentsMargins(20, 24, 20, 24)
            ec_layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            empty_msg = (
                "Escaneamento cancelado."
                if cancelled
                else "Nenhuma mídia duplicada encontrada no escopo selecionado."
            )
            lbl = QtWidgets.QLabel(empty_msg, empty_card)
            lbl.setObjectName("mutedLabel")
            ec_layout.addWidget(lbl)
            self._list_layout.insertWidget(0, empty_card)
            self.lbl_status.setText(
                "Escaneamento cancelado" if cancelled else "0 grupos de duplicatas encontrados"
            )
            self._update_selected_count()
            return

        if synchronous or len(self._groups) <= 12:
            for g_idx, grp in enumerate(self._groups):
                card = self._build_group_card(g_idx, grp)
                self._list_layout.insertWidget(self._list_layout.count() - 1, card)
            self._finalize_groups_render(cancelled=cancelled)
            return

        self._selection_tools_bar.setVisible(True)
        self._selection_tools_bar.setEnabled(False)
        self.btn_delete_selected.setEnabled(False)
        self._pending_render_groups = list(self._groups)
        self._progress_bar_frame.setVisible(True)
        self.progress_bar.setRange(0, len(self._pending_render_groups))
        self.progress_bar.setValue(0)
        self.lbl_status.setText(
            f"Exibindo resultados (0/{len(self._pending_render_groups)} grupos)..."
        )
        QtCore.QTimer.singleShot(0, lambda g=gen: self._render_next_group_batch(g))

    def _sync_group_keep_visuals(self, group: dict) -> None:
        row_lookup: dict[int, tuple[QtWidgets.QCheckBox, QtWidgets.QLabel]] = {
            id(entry): (chk, badge) for entry, chk, badge in self._entry_rows
        }
        items = group.get("items", [])
        any_checked = any(
            row_lookup[id(entry)][0].isChecked()
            for entry in items
            if id(entry) in row_lookup
        )
        for entry in items:
            pair = row_lookup.get(id(entry))
            if pair is None:
                continue
            chk, badge = pair
            is_checked = chk.isChecked()
            show_keep = any_checked and not is_checked
            entry["keep_recommended"] = show_keep
            badge.setVisible(show_keep)
            ic = self._entry_cards.get(id(entry))
            if ic is not None:
                self._style_dup_item_card(ic, is_checked, show_keep)

    def apply_keep_rule(self, rule: str) -> None:
        """Selects which entry to keep in each group according to 'best', 'oldest', or 'newest'."""
        row_lookup: dict[int, tuple[QtWidgets.QCheckBox, QtWidgets.QLabel]] = {
            id(entry): (chk, badge) for entry, chk, badge in self._entry_rows
        }
        for grp in self._groups:
            items = grp.get("items", [])
            if not items:
                continue
            if rule == "oldest":
                keeper = min(
                    items,
                    key=lambda e: (
                        float(e.get("mtime") or 0.0) or float("inf"),
                        str(e.get("created_at") or ""),
                    ),
                )
            elif rule == "newest":
                keeper = max(
                    items,
                    key=lambda e: (
                        float(e.get("mtime") or 0.0),
                        str(e.get("created_at") or ""),
                    ),
                )
            else:
                keeper = max(
                    items,
                    key=lambda e: (int(e.get("width", 0)) * int(e.get("height", 0)), int(e.get("file_size", 0))),
                )

            for entry in items:
                is_keep = entry is keeper
                pair = row_lookup.get(id(entry))
                if pair is not None:
                    chk, _badge = pair
                    chk.blockSignals(True)
                    chk.setChecked(not is_keep)
                    chk.blockSignals(False)
            self._sync_group_keep_visuals(grp)
        self._update_selected_count()

    def uncheck_all(self) -> None:
        for chk, _f, _it in self._checkboxes:
            chk.blockSignals(True)
            chk.setChecked(False)
            chk.blockSignals(False)
        for grp in self._groups:
            self._sync_group_keep_visuals(grp)
        self._update_selected_count()

    def _update_selected_count(self) -> None:
        selected = sum(1 for chk, _f, _it in self._checkboxes if chk.isChecked())
        self.btn_delete_selected.setText(f"Excluir Selecionadas ({selected})")
        self.btn_delete_selected.setEnabled(selected > 0 and not self._pending_render_groups)

    def _build_delete_confirm_box(self, selected: int) -> tuple[QtWidgets.QMessageBox, QtWidgets.QCheckBox]:
        msg = QtWidgets.QMessageBox(self)
        msg.setIcon(QtWidgets.QMessageBox.Icon.Question)
        msg.setWindowTitle("Confirmar Exclusão")
        msg.setText(
            f"Deseja excluir {selected} arquivo(s) duplicado(s) selecionado(s)?"
            if self._use_trash
            else f"Deseja excluir permanentemente {selected} arquivo(s) duplicado(s) selecionado(s)?"
        )
        msg.setInformativeText(
            "Marque a opção abaixo para impedir que os arquivos excluídos sejam baixados novamente em futuras sincronizações."
        )
        chk_ignore = QtWidgets.QCheckBox("Marcar para não baixar novamente", msg)
        chk_ignore.setChecked(True)
        msg.setCheckBox(chk_ignore)
        msg.setStandardButtons(
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No
        )
        msg.setDefaultButton(QtWidgets.QMessageBox.StandardButton.Yes)
        return msg, chk_ignore

    def _confirm_and_delete_checked(self) -> int:
        selected = sum(1 for chk, _f, _it in self._checkboxes if chk.isChecked())
        if selected <= 0:
            return 0
        msg, chk_ignore = self._build_delete_confirm_box(selected)
        ans = msg.exec()
        if ans != QtWidgets.QMessageBox.StandardButton.Yes:
            return 0
        return self.delete_checked_duplicates(mark_ignored=chk_ignore.isChecked())

    def delete_checked_duplicates(self, mark_ignored: bool = True) -> int:
        by_folder: dict[object, list[dict]] = {}
        seen_per_folder: dict[int, set[tuple[str, str]]] = {}
        for chk, folder, item in self._checkboxes:
            if chk.isChecked():
                fid = id(folder)
                dedup_key = (
                    str(item.get("archive_key") or ""),
                    str(item.get("relative_path") or item.get("filename") or ""),
                )
                seen = seen_per_folder.setdefault(fid, set())
                if dedup_key in seen:
                    continue
                seen.add(dedup_key)
                by_folder.setdefault(folder, []).append(item)

        if not by_folder:
            return 0

        removed = 0
        for folder, items in by_folder.items():
            delete_media_items(
                folder,
                items,
                use_trash=self._use_trash,
                mark_ignored=mark_ignored,
            )
            removed += len(items)

        self.duplicates_deleted.emit(removed)
        self.scan_now()
        return removed

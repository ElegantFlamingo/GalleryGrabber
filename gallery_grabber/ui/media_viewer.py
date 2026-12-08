"""
Integrated Media Viewer (Lightbox) supporting Images (zoom/pan/rotate/flip/slideshow),
GIFs (QMovie frame/speed/loop controls), and Videos (QMediaPlayer + VLC-style controls).
"""

from collections import OrderedDict
from pathlib import Path
from PySide6 import QtCore, QtGui, QtWidgets, QtMultimedia, QtMultimediaWidgets
from gallery_grabber.core.database import normalize_tags
from gallery_grabber.core.operations import safe_remove_path
from gallery_grabber.core.security import validate_path_containment
from gallery_grabber.core.slideshow import (
    SLIDESHOW_INTERVAL_PRESETS,
    SlideshowOrderManager,
    resolve_item_abs_path,
)
from gallery_grabber.ui.icons import get_icon
from gallery_grabber.ui.theme import create_styled_menu
from gallery_grabber.ui.dialog_chrome import install_outside_click_dismiss, run_non_modal_dialog
from gallery_grabber.ui.viewer_widgets import (
    SeekableVideoSlider,
    ViewerFilmstrip,
    ViewerInfoDrawer,
    ViewerOsdToast,
)

__all__ = ["MediaViewerDialog", "SeekableVideoSlider", "ZoomableGraphicsView"]


def _format_ms_time(ms: int) -> str:
    sec = max(0, int(ms) // 1000)
    return f"{sec // 60:02d}:{sec % 60:02d}"


def _make_bar_divider(parent: QtWidgets.QWidget) -> QtWidgets.QFrame:
    div = QtWidgets.QFrame(parent)
    div.setObjectName("viewerBarDivider")
    div.setFixedSize(1, 20)
    return div


class _PrefetchSignals(QtCore.QObject):
    ready = QtCore.Signal(str, QtGui.QImage)


class _ImagePrefetchTask(QtCore.QRunnable):
    """Decodes the next image item in the background so viewer navigation feels instant."""

    def __init__(self, path: Path):
        super().__init__()
        self._path = Path(path)
        self.signals = _PrefetchSignals()

    @QtCore.Slot()
    def run(self) -> None:
        try:
            if not self._path.is_file():
                return
            reader = QtGui.QImageReader(str(self._path))
            reader.setAutoTransform(True)
            alloc_mb = QtGui.QImageReader.allocationLimit()
            sz = reader.size()
            if (
                alloc_mb > 0
                and sz.isValid()
                and sz.width() > 0
                and sz.height() > 0
                and (sz.width() * sz.height() * 4) > (alloc_mb * 1024 * 1024)
            ):
                return
            img = reader.read()
            if not img.isNull():
                self.signals.ready.emit(str(self._path), img)
        except Exception:
            pass


class ZoomableGraphicsView(QtWidgets.QGraphicsView):
    """Zoomable, pannable, rotatable and flippable image canvas for MediaViewerDialog."""

    zoom_changed = QtCore.Signal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setRenderHints(
            QtGui.QPainter.RenderHint.Antialiasing
            | QtGui.QPainter.RenderHint.SmoothPixmapTransform
        )
        self.setDragMode(QtWidgets.QGraphicsView.DragMode.ScrollHandDrag)
        self.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setTransformationAnchor(QtWidgets.QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QtWidgets.QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setStyleSheet("background: transparent; border: none;")

        self.scene = QtWidgets.QGraphicsScene(self)
        self.setScene(self.scene)
        self.pixmap_item: QtWidgets.QGraphicsPixmapItem | None = None
        self._raw_source_image: QtGui.QImage | None = None
        self._source_image: QtGui.QImage | None = None
        self._full_pixmap: QtGui.QPixmap | None = None
        self._using_fit_pixmap: bool = False
        self._zoom: float = 1.0
        self._fit_scale: float = 1.0
        self._rotation_deg: int = 0
        self._flipped_h: bool = False

    def set_image(self, image: QtGui.QImage) -> None:
        self._raw_source_image = image if (image and not image.isNull()) else None
        self._rotation_deg = 0
        self._flipped_h = False
        if self._raw_source_image is None:
            return
        self.set_pixmap(
            QtGui.QPixmap.fromImage(self._raw_source_image),
            _keep_source_image=True,
            _explicit_source=self._raw_source_image,
        )

    def _rebuild_transformed_image(self) -> None:
        if self._raw_source_image is None:
            return
        tf = QtGui.QTransform()
        if self._flipped_h:
            tf.scale(-1.0, 1.0)
        if self._rotation_deg % 360 != 0:
            tf.rotate(self._rotation_deg % 360)
        transformed = self._raw_source_image.transformed(
            tf, QtCore.Qt.TransformationMode.SmoothTransformation
        )
        self.set_pixmap(
            QtGui.QPixmap.fromImage(transformed),
            _keep_source_image=True,
            _explicit_source=transformed,
        )

    def rotate_by(self, degrees: int) -> int:
        self._rotation_deg = (self._rotation_deg + int(degrees)) % 360
        self._rebuild_transformed_image()
        return self._rotation_deg

    def toggle_flip_horizontal(self) -> bool:
        self._flipped_h = not self._flipped_h
        self._rebuild_transformed_image()
        return self._flipped_h

    def set_pixmap(
        self,
        pixmap: QtGui.QPixmap,
        _keep_source_image: bool = False,
        _explicit_source: QtGui.QImage | None = None,
    ) -> None:
        if not _keep_source_image:
            self._source_image = None
        elif _explicit_source is not None:
            self._source_image = _explicit_source
        else:
            self._source_image = pixmap.toImage() if self._raw_source_image is not None else None
        self._full_pixmap = pixmap
        self._using_fit_pixmap = False
        self.scene.clear()
        self.resetTransform()
        self._zoom = 1.0
        self._fit_scale = 1.0
        self.pixmap_item = self.scene.addPixmap(pixmap)
        self.pixmap_item.setTransformationMode(QtCore.Qt.TransformationMode.SmoothTransformation)
        self.scene.setSceneRect(QtCore.QRectF(pixmap.rect()))
        if self.viewport().width() > 100 and self.viewport().height() > 100:
            self.fit_in_view()
        else:
            self.zoom_changed.emit(self.effective_pixel_scale())

    def _compute_fit_scale(self) -> float:
        if not self._full_pixmap:
            return 1.0
        pw = max(1, self._full_pixmap.width())
        ph = max(1, self._full_pixmap.height())
        vw = max(1, self.viewport().width())
        vh = max(1, self.viewport().height())
        return min(vw / pw, vh / ph)

    def effective_pixel_scale(self) -> float:
        if not self._full_pixmap:
            return 1.0
        if self._using_fit_pixmap:
            return max(0.05, self._compute_fit_scale())
        return max(0.05, float(self.transform().m11() or 1.0))

    def _restore_full_pixmap_with_fit(self) -> None:
        if not self.pixmap_item or not self._full_pixmap:
            return
        self.pixmap_item.setPixmap(self._full_pixmap)
        self.pixmap_item.setTransformationMode(QtCore.Qt.TransformationMode.SmoothTransformation)
        self.scene.setSceneRect(QtCore.QRectF(self._full_pixmap.rect()))
        self.resetTransform()
        self.fitInView(self.scene.sceneRect(), QtCore.Qt.AspectRatioMode.KeepAspectRatio)
        self._fit_scale = max(0.05, float(self.transform().m11() or 1.0))
        self._using_fit_pixmap = False

    def fit_in_view(self) -> None:
        if not self.pixmap_item or not self._full_pixmap:
            return
        self._zoom = 1.0
        vw = self.viewport().width()
        vh = self.viewport().height()
        dpr = max(1.0, float(self.devicePixelRatioF() or 1.0))
        if (
            self._source_image is not None
            and vw > 50
            and vh > 50
            and (self._source_image.width() > int(vw * dpr) or self._source_image.height() > int(vh * dpr))
        ):
            target_w = max(1, int(round(vw * dpr)))
            target_h = max(1, int(round(vh * dpr)))
            scaled_img = self._source_image.scaled(
                target_w,
                target_h,
                QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                QtCore.Qt.TransformationMode.SmoothTransformation,
            )
            fit_pix = QtGui.QPixmap.fromImage(scaled_img)
            fit_pix.setDevicePixelRatio(dpr)
            self.pixmap_item.setPixmap(fit_pix)
            self.pixmap_item.setTransformationMode(QtCore.Qt.TransformationMode.SmoothTransformation)
            self.scene.setSceneRect(QtCore.QRectF(0, 0, fit_pix.width() / dpr, fit_pix.height() / dpr))
            self.resetTransform()
            self._fit_scale = self._compute_fit_scale()
            self._using_fit_pixmap = True
        else:
            self._restore_full_pixmap_with_fit()
        self.zoom_changed.emit(self.effective_pixel_scale())

    def set_actual_size(self) -> None:
        if not self.pixmap_item or not self._full_pixmap:
            return
        if self._using_fit_pixmap:
            self._restore_full_pixmap_with_fit()
        self.resetTransform()
        self.centerOn(self.scene.sceneRect().center())
        self._zoom = 1.0 / max(0.05, self._fit_scale)
        self.zoom_changed.emit(self.effective_pixel_scale())

    def set_native_zoom(self, scale: float) -> None:
        if not self.pixmap_item or not self._full_pixmap:
            return
        if self._using_fit_pixmap:
            self._restore_full_pixmap_with_fit()
        clamped = max(0.1, min(10.0, float(scale)))
        self.resetTransform()
        self.scale(clamped, clamped)
        self._zoom = clamped / max(0.05, self._fit_scale)
        self.zoom_changed.emit(self.effective_pixel_scale())

    def _apply_zoom_factor(self, zoom_factor: float) -> None:
        if not self.pixmap_item:
            return
        if self._using_fit_pixmap:
            self._restore_full_pixmap_with_fit()
        candidate = self._zoom * zoom_factor
        if 0.1 <= candidate <= 20.0:
            self._zoom = candidate
            self.scale(zoom_factor, zoom_factor)
            self.zoom_changed.emit(self.effective_pixel_scale())

    def zoom_in(self) -> None:
        self._apply_zoom_factor(1.25)

    def zoom_out(self) -> None:
        self._apply_zoom_factor(1.0 / 1.25)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        if self.pixmap_item and abs(self._zoom - 1.0) < 0.05:
            self.fit_in_view()

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:
        if not self.pixmap_item:
            return
        zoom_in_factor = 1.25
        zoom_factor = zoom_in_factor if event.angleDelta().y() > 0 else (1.0 / zoom_in_factor)
        self._apply_zoom_factor(zoom_factor)

    def mouseDoubleClickEvent(self, event: QtGui.QMouseEvent) -> None:
        self.fit_in_view()


class MediaViewerDialog(QtWidgets.QDialog):
    tag_search_requested = QtCore.Signal(str)

    def __init__(
        self,
        items: list[dict],
        current_index: int,
        folder_root: Path,
        parent=None,
        folder_db=None,
        config=None,
        autoplay_slideshow: bool = False,
        slideshow_shuffle: bool = False,
        slideshow_repeat: bool = True,
        slideshow_interval_sec: int | None = None,
    ):
        super().__init__(parent)
        self.items = items
        self.current_index = current_index
        self.folder_root = Path(folder_root).resolve()
        self.folder_db = folder_db
        self._config = config if config is not None else getattr(parent, "config", None)
        self.curation_changed: bool = False
        self._has_multiple_folders: bool = self._detect_multiple_folders()

        self.setWindowTitle("Visualizador de Mídia — GalleryGrabber")
        self.setObjectName("framelessDialog")
        self.setWindowFlags(self.windowFlags() | QtCore.Qt.WindowType.FramelessWindowHint)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setModal(False)
        self.setWindowModality(QtCore.Qt.WindowModality.NonModal)
        self.setMinimumSize(520, 420)
        self.resize(1120, 760)
        install_outside_click_dismiss(self)

        self.player: QtMultimedia.QMediaPlayer | None = None
        self.audio_output: QtMultimedia.QAudioOutput | None = None
        self.video_widget: QtMultimediaWidgets.QVideoWidget | None = None
        self.video_fallback_widget: QtWidgets.QWidget | None = None
        self.current_movie: QtGui.QMovie | None = None
        self._video_initialized: bool = False
        self._video_available: bool = False
        self._current_file_path: Path | None = None
        self._current_resolution: tuple[int, int] | None = None
        self._volume: float = float(self._config.player_volume) if self._config is not None else 1.0
        self._muted: bool = bool(self._config.player_muted) if self._config is not None else False
        self._playback_rate: float = 1.0
        self._loop_enabled: bool = True
        self._was_playing_before_scrub: bool = False
        self._gif_paused: bool = False
        self._slideshow_active: bool = False
        if slideshow_interval_sec is not None:
            self._slideshow_interval_sec = max(1, min(120, int(slideshow_interval_sec)))
        elif self._config is not None and hasattr(self._config, "slideshow_interval_sec"):
            self._slideshow_interval_sec = int(self._config.slideshow_interval_sec)
        else:
            self._slideshow_interval_sec = 5
        self._order_mgr = SlideshowOrderManager(
            len(self.items),
            shuffle=bool(slideshow_shuffle),
            repeat=bool(slideshow_repeat),
        )
        self._gif_loop_completed: bool = False
        self._gif_min_elapsed: bool = False
        self._last_gif_frame: int = -1
        self._ab_start_ms: int | None = None
        self._ab_end_ms: int | None = None
        self._video_aspect_expand: bool = False
        self._is_fullscreen: bool = False
        self._host_prev_fullscreen: bool = False
        self._host_prev_maximized: bool = False
        self._top_bar_drag_pos: QtCore.QPoint | None = None
        self._app_filter_installed: bool = False
        self._prefetch_cache: OrderedDict[str, QtGui.QImage] = OrderedDict()
        self._prefetch_inflight: set[str] = set()
        self._prefetch_tasks: dict[str, _ImagePrefetchTask] = {}
        self._prefetch_pool = QtCore.QThreadPool(self)
        self._prefetch_pool.setMaxThreadCount(1)

        self._slideshow_timer = QtCore.QTimer(self)
        self._slideshow_timer.setSingleShot(True)
        self._slideshow_timer.setInterval(self._slideshow_interval_sec * 1000)
        self._slideshow_timer.timeout.connect(self._on_slideshow_timer_timeout)

        self._gif_safety_timer = QtCore.QTimer(self)
        self._gif_safety_timer.setSingleShot(True)
        self._gif_safety_timer.timeout.connect(self._on_gif_safety_timeout)

        self._inactivity_timer = QtCore.QTimer(self)
        self._inactivity_timer.setSingleShot(True)
        self._inactivity_timer.setInterval(2500)
        self._inactivity_timer.timeout.connect(self._on_video_inactivity_timeout)

        self.setup_ui()
        self.set_volume(self._volume, persist=False)
        self._setup_shortcuts()
        self._sync_slideshow_controls()
        self.load_current_item()
        if autoplay_slideshow and self.items:
            self.toggle_slideshow(True)

    def _detect_multiple_folders(self) -> bool:
        roots = {
            str(Path(it["_folder_root"]).resolve())
            for it in self.items
            if it.get("_folder_root")
        }
        return len(roots) > 1

    def _item_folder_root(self, item: dict | None = None) -> Path:
        if item and item.get("_folder_root"):
            return Path(item["_folder_root"]).resolve()
        return self.folder_root

    def _item_folder_db(self, item: dict | None = None):
        if item and item.get("_folder_db") is not None:
            return item["_folder_db"]
        return self.folder_db

    def _resolve_item_path(self, item: dict) -> Path:
        resolved = resolve_item_abs_path(item, self.folder_root)
        if resolved is not None:
            return resolved
        filename = item.get("filename", "")
        rel_path = item.get("relative_path", filename)
        return (self._item_folder_root(item) / rel_path).resolve()

    def setup_ui(self) -> None:
        outer_layout = QtWidgets.QVBoxLayout(self)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)
        outer_layout.setSizeConstraint(QtWidgets.QLayout.SizeConstraint.SetNoConstraint)

        surface = QtWidgets.QFrame(self)
        surface.setObjectName("dialogSurface")
        outer_layout.addWidget(surface)

        main_layout = QtWidgets.QVBoxLayout(surface)
        main_layout.setContentsMargins(1, 1, 1, 1)
        main_layout.setSpacing(0)

        # Top Bar Overlay — 3 clear zones: Context | Nav & Curation | Panels & Window
        self.top_bar = QtWidgets.QFrame(self)
        self.top_bar.setObjectName("dialogHeaderBar")
        self.top_bar.setFixedHeight(46)
        self.top_bar.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored,
            QtWidgets.QSizePolicy.Policy.Fixed,
        )
        top_layout = QtWidgets.QHBoxLayout(self.top_bar)
        top_layout.setContentsMargins(14, 0, 10, 0)
        top_layout.setSpacing(6)

        self.title_label = QtWidgets.QLabel(self)
        self.title_label.setObjectName("dialogTitleLabel")
        self.title_label.setMinimumWidth(0)
        self.title_label.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Preferred,
        )
        top_layout.addWidget(self.title_label, stretch=1)

        self.badge_type = QtWidgets.QLabel(self)
        self.badge_type.setObjectName("badge")
        top_layout.addWidget(self.badge_type)

        self.counter_label = QtWidgets.QLabel(self)
        self.counter_label.setObjectName("mutedLabel")
        self.counter_label.setStyleSheet("margin: 0 4px;")
        top_layout.addWidget(self.counter_label)

        top_layout.addWidget(_make_bar_divider(self.top_bar))

        self.btn_prev = QtWidgets.QPushButton(self)
        self.btn_prev.setIcon(get_icon("arrow_left", size=15))
        self.btn_prev.setObjectName("iconButton")
        self.btn_prev.setFixedSize(30, 30)
        self.btn_prev.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_prev.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_prev.setToolTip("Mídia anterior (Seta para a esquerda)")
        self.btn_prev.clicked.connect(self.prev_item)
        top_layout.addWidget(self.btn_prev)

        self.btn_next = QtWidgets.QPushButton(self)
        self.btn_next.setIcon(get_icon("arrow_right", size=15))
        self.btn_next.setObjectName("iconButton")
        self.btn_next.setFixedSize(30, 30)
        self.btn_next.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_next.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_next.setToolTip("Próxima mídia (Seta para a direita)")
        self.btn_next.clicked.connect(self.next_item)
        top_layout.addWidget(self.btn_next)

        self.btn_top_slideshow = QtWidgets.QPushButton(self)
        self.btn_top_slideshow.setIcon(get_icon("play", size=14))
        self.btn_top_slideshow.setObjectName("iconButton")
        self.btn_top_slideshow.setFixedSize(30, 30)
        self.btn_top_slideshow.setCheckable(True)
        self.btn_top_slideshow.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_top_slideshow.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_top_slideshow.setToolTip("Slideshow misto (F5)")
        self.btn_top_slideshow.clicked.connect(lambda chk: self.toggle_slideshow(chk))
        top_layout.addWidget(self.btn_top_slideshow)

        self.btn_shuffle = QtWidgets.QPushButton(self)
        self.btn_shuffle.setIcon(get_icon("shuffle", size=14))
        self.btn_shuffle.setObjectName("iconButton")
        self.btn_shuffle.setFixedSize(30, 30)
        self.btn_shuffle.setCheckable(True)
        self.btn_shuffle.setChecked(self._order_mgr.shuffle)
        self.btn_shuffle.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_shuffle.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_shuffle.setToolTip("Modo Aleatório (S)")
        self.btn_shuffle.clicked.connect(lambda chk: self.toggle_shuffle(chk))
        top_layout.addWidget(self.btn_shuffle)

        self.btn_slideshow_repeat = QtWidgets.QPushButton(self)
        self.btn_slideshow_repeat.setIcon(get_icon("repeat", size=14))
        self.btn_slideshow_repeat.setObjectName("iconButton")
        self.btn_slideshow_repeat.setFixedSize(30, 30)
        self.btn_slideshow_repeat.setCheckable(True)
        self.btn_slideshow_repeat.setChecked(self._order_mgr.repeat)
        self.btn_slideshow_repeat.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_slideshow_repeat.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_slideshow_repeat.setToolTip("Repetir Slideshow (R)")
        self.btn_slideshow_repeat.clicked.connect(lambda chk: self.toggle_slideshow_repeat(chk))
        top_layout.addWidget(self.btn_slideshow_repeat)

        self.btn_slideshow_interval = QtWidgets.QPushButton(f"{self._slideshow_interval_sec}s", self)
        self.btn_slideshow_interval.setObjectName("viewerPillBtn")
        self.btn_slideshow_interval.setFixedHeight(26)
        self.btn_slideshow_interval.setMinimumWidth(36)
        self.btn_slideshow_interval.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_slideshow_interval.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_slideshow_interval.setToolTip("Tempo de exibição das imagens no slideshow")
        self.btn_slideshow_interval.clicked.connect(self._show_slideshow_interval_menu)
        top_layout.addWidget(self.btn_slideshow_interval)

        top_layout.addWidget(_make_bar_divider(self.top_bar))

        self.btn_favorite = QtWidgets.QPushButton(self)
        self.btn_favorite.setObjectName("iconButton")
        self.btn_favorite.setFixedSize(30, 30)
        self.btn_favorite.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_favorite.setCheckable(True)
        self.btn_favorite.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_favorite.setToolTip("Favoritar (F)")
        self.btn_favorite.clicked.connect(self.toggle_current_favorite)
        top_layout.addWidget(self.btn_favorite)

        self.btn_tags = QtWidgets.QPushButton("Tags", self)
        self.btn_tags.setIcon(get_icon("tag", size=14))
        self.btn_tags.setFixedHeight(30)
        self.btn_tags.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_tags.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_tags.setToolTip("Editar Tags (T)")
        self.btn_tags.clicked.connect(self.edit_current_tags)
        top_layout.addWidget(self.btn_tags)

        top_layout.addWidget(_make_bar_divider(self.top_bar))

        self.btn_filmstrip = QtWidgets.QPushButton(self)
        self.btn_filmstrip.setIcon(get_icon("film", size=14))
        self.btn_filmstrip.setObjectName("iconButton")
        self.btn_filmstrip.setFixedSize(30, 30)
        self.btn_filmstrip.setCheckable(True)
        self.btn_filmstrip.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_filmstrip.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_filmstrip.setToolTip("Faixa de miniaturas (B)")
        self.btn_filmstrip.clicked.connect(self.toggle_filmstrip)
        top_layout.addWidget(self.btn_filmstrip)

        self.btn_info = QtWidgets.QPushButton(self)
        self.btn_info.setIcon(get_icon("info", size=14))
        self.btn_info.setObjectName("iconButton")
        self.btn_info.setFixedSize(30, 30)
        self.btn_info.setCheckable(True)
        self.btn_info.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_info.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_info.setToolTip("Informações da mídia (I)")
        self.btn_info.clicked.connect(self.toggle_info_drawer)
        top_layout.addWidget(self.btn_info)

        top_layout.addWidget(_make_bar_divider(self.top_bar))

        self.btn_win_max = QtWidgets.QPushButton(self)
        self.btn_win_max.setIcon(get_icon("maximize", size=13))
        self.btn_win_max.setObjectName("winControlBtn")
        self.btn_win_max.setFixedSize(28, 28)
        self.btn_win_max.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_win_max.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_win_max.setToolTip("Maximizar / Restaurar")
        self.btn_win_max.clicked.connect(self._toggle_maximize)
        top_layout.addWidget(self.btn_win_max)

        close_btn = QtWidgets.QPushButton(self)
        close_btn.setIcon(get_icon("close", size=14))
        close_btn.setObjectName("winCloseBtn")
        close_btn.setFixedSize(28, 28)
        close_btn.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        close_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        close_btn.setToolTip("Fechar (Esc)")
        close_btn.clicked.connect(self.close)
        top_layout.addWidget(close_btn)

        self.top_bar.installEventFilter(self)
        main_layout.addWidget(self.top_bar)

        # Immersive Viewer Canvas Area (Stack + Info Drawer)
        self.content_area = QtWidgets.QFrame(surface)
        self.content_area.setObjectName("viewerCanvas")
        content_layout = QtWidgets.QHBoxLayout(self.content_area)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)

        self.stack = QtWidgets.QStackedWidget(self.content_area)
        self.stack.setMinimumWidth(0)
        self.stack.setMouseTracking(True)
        self.stack.installEventFilter(self)
        content_layout.addWidget(self.stack, stretch=1)

        # Floating Canvas Overlays (Nav pills & VLC OSD)
        self.nav_prev_overlay = QtWidgets.QPushButton(self.stack)
        self.nav_prev_overlay.setObjectName("viewerNavOverlay")
        self.nav_prev_overlay.setIcon(get_icon("arrow_left", size=18))
        self.nav_prev_overlay.setFixedSize(38, 38)
        self.nav_prev_overlay.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.nav_prev_overlay.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.nav_prev_overlay.setToolTip("Mídia anterior")
        self.nav_prev_overlay.clicked.connect(self.prev_item)

        self.nav_next_overlay = QtWidgets.QPushButton(self.stack)
        self.nav_next_overlay.setObjectName("viewerNavOverlay")
        self.nav_next_overlay.setIcon(get_icon("arrow_right", size=18))
        self.nav_next_overlay.setFixedSize(38, 38)
        self.nav_next_overlay.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.nav_next_overlay.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.nav_next_overlay.setToolTip("Próxima mídia")
        self.nav_next_overlay.clicked.connect(self.next_item)

        self.osd = ViewerOsdToast(self.stack)

        # Right-side Metadata Drawer
        self.info_drawer = ViewerInfoDrawer(self.content_area)
        self.info_drawer.copy_requested.connect(self.copy_current_media)
        self.info_drawer.edit_tags_requested.connect(self.edit_current_tags)
        self.info_drawer.tag_clicked.connect(self._on_drawer_tag_clicked)
        self.info_drawer.reveal_requested.connect(self.reveal_current_in_file_manager)
        self.info_drawer.delete_requested.connect(lambda: self.delete_current_item(confirm=True))
        content_layout.addWidget(self.info_drawer)

        main_layout.addWidget(self.content_area, stretch=1)

        # View 0: Image Container (Canvas + Windows Photos floating toolbar)
        self.image_container = QtWidgets.QWidget(self.stack)
        img_layout = QtWidgets.QVBoxLayout(self.image_container)
        img_layout.setContentsMargins(0, 0, 0, 0)
        img_layout.setSpacing(0)

        self.image_view = ZoomableGraphicsView(self.image_container)
        self.image_view.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.image_view.zoom_changed.connect(self._on_image_zoom_changed)
        img_layout.addWidget(self.image_view, stretch=1)

        img_bar_wrap = QtWidgets.QWidget(self.image_container)
        img_bar_wrap.setStyleSheet("background: transparent;")
        img_bar_outer = QtWidgets.QHBoxLayout(img_bar_wrap)
        img_bar_outer.setContentsMargins(16, 4, 16, 12)
        img_bar_outer.addStretch(1)

        self.image_controls = QtWidgets.QFrame(img_bar_wrap)
        self.image_controls.setObjectName("viewerFloatingBar")
        self.image_controls.setFixedHeight(44)
        self.image_controls.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Maximum,
            QtWidgets.QSizePolicy.Policy.Fixed,
        )
        ic_layout = QtWidgets.QHBoxLayout(self.image_controls)
        ic_layout.setContentsMargins(10, 0, 10, 0)
        ic_layout.setSpacing(4)

        self.btn_zoom_out = QtWidgets.QPushButton(self.image_controls)
        self.btn_zoom_out.setIcon(get_icon("zoom_out", size=15))
        self.btn_zoom_out.setObjectName("iconButton")
        self.btn_zoom_out.setFixedSize(28, 28)
        self.btn_zoom_out.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_zoom_out.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_zoom_out.setToolTip("Diminuir zoom (Ctrl+-)")
        self.btn_zoom_out.clicked.connect(self.image_view.zoom_out)
        ic_layout.addWidget(self.btn_zoom_out)

        self.zoom_slider = QtWidgets.QSlider(QtCore.Qt.Orientation.Horizontal, self.image_controls)
        self.zoom_slider.setObjectName("viewerTimelineSlider")
        self.zoom_slider.setRange(10, 500)
        self.zoom_slider.setValue(100)
        self.zoom_slider.setFixedWidth(96)
        self.zoom_slider.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.zoom_slider.valueChanged.connect(self._on_zoom_slider_changed)
        ic_layout.addWidget(self.zoom_slider)

        self.btn_zoom_in = QtWidgets.QPushButton(self.image_controls)
        self.btn_zoom_in.setIcon(get_icon("zoom_in", size=15))
        self.btn_zoom_in.setObjectName("iconButton")
        self.btn_zoom_in.setFixedSize(28, 28)
        self.btn_zoom_in.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_zoom_in.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_zoom_in.setToolTip("Aumentar zoom (Ctrl++)")
        self.btn_zoom_in.clicked.connect(self.image_view.zoom_in)
        ic_layout.addWidget(self.btn_zoom_in)

        self.zoom_pct_btn = QtWidgets.QPushButton("100%", self.image_controls)
        self.zoom_pct_btn.setObjectName("viewerPillBtn")
        self.zoom_pct_btn.setFixedHeight(26)
        self.zoom_pct_btn.setMinimumWidth(46)
        self.zoom_pct_btn.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.zoom_pct_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.zoom_pct_btn.setToolTip("Alternar entre 1:1 (100%) e Ajustar à tela")
        self.zoom_pct_btn.clicked.connect(self._toggle_actual_or_fit)
        self.zoom_pct_label = self.zoom_pct_btn
        ic_layout.addWidget(self.zoom_pct_btn)

        self.fit_btn = QtWidgets.QPushButton(self.image_controls)
        self.fit_btn.setIcon(get_icon("zoom_fit", size=14))
        self.fit_btn.setObjectName("iconButton")
        self.fit_btn.setFixedSize(28, 28)
        self.fit_btn.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.fit_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.fit_btn.setToolTip("Ajustar à tela (Ctrl+0)")
        self.fit_btn.clicked.connect(self.fit_zoom)
        ic_layout.addWidget(self.fit_btn)

        ic_layout.addWidget(_make_bar_divider(self.image_controls))

        self.btn_rotate_left = QtWidgets.QPushButton(self.image_controls)
        self.btn_rotate_left.setIcon(get_icon("rotate_ccw", size=15))
        self.btn_rotate_left.setObjectName("iconButton")
        self.btn_rotate_left.setFixedSize(28, 28)
        self.btn_rotate_left.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_rotate_left.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_rotate_left.setToolTip("Girar 90° à esquerda (Alt+R)")
        self.btn_rotate_left.clicked.connect(lambda: self.rotate_image(-90))
        ic_layout.addWidget(self.btn_rotate_left)

        self.btn_rotate_right = QtWidgets.QPushButton(self.image_controls)
        self.btn_rotate_right.setIcon(get_icon("rotate_cw", size=15))
        self.btn_rotate_right.setObjectName("iconButton")
        self.btn_rotate_right.setFixedSize(28, 28)
        self.btn_rotate_right.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_rotate_right.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_rotate_right.setToolTip("Girar 90° à direita (Ctrl+R)")
        self.btn_rotate_right.clicked.connect(lambda: self.rotate_image(90))
        ic_layout.addWidget(self.btn_rotate_right)

        self.btn_flip_h = QtWidgets.QPushButton(self.image_controls)
        self.btn_flip_h.setIcon(get_icon("flip_h", size=15))
        self.btn_flip_h.setObjectName("iconButton")
        self.btn_flip_h.setFixedSize(28, 28)
        self.btn_flip_h.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_flip_h.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_flip_h.setToolTip("Espelhar horizontalmente (H)")
        self.btn_flip_h.clicked.connect(self.flip_image_horizontal)
        ic_layout.addWidget(self.btn_flip_h)

        ic_layout.addWidget(_make_bar_divider(self.image_controls))

        self.btn_slideshow = QtWidgets.QPushButton(self.image_controls)
        self.btn_slideshow.setIcon(get_icon("play", size=14))
        self.btn_slideshow.setObjectName("iconButton")
        self.btn_slideshow.setFixedSize(28, 28)
        self.btn_slideshow.setCheckable(True)
        self.btn_slideshow.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_slideshow.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_slideshow.setToolTip("Apresentação de slides (F5)")
        self.btn_slideshow.clicked.connect(lambda chk: self.toggle_slideshow(chk))
        ic_layout.addWidget(self.btn_slideshow)

        self.btn_img_copy = QtWidgets.QPushButton(self.image_controls)
        self.btn_img_copy.setIcon(get_icon("copy", size=14))
        self.btn_img_copy.setObjectName("iconButton")
        self.btn_img_copy.setFixedSize(28, 28)
        self.btn_img_copy.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_img_copy.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_img_copy.setToolTip("Copiar imagem (Ctrl+C)")
        self.btn_img_copy.clicked.connect(self.copy_current_media)
        ic_layout.addWidget(self.btn_img_copy)

        self.btn_fullscreen_img = QtWidgets.QPushButton(self.image_controls)
        self.btn_fullscreen_img.setIcon(get_icon("maximize_2", size=14))
        self.btn_fullscreen_img.setObjectName("iconButton")
        self.btn_fullscreen_img.setFixedSize(28, 28)
        self.btn_fullscreen_img.setCheckable(True)
        self.btn_fullscreen_img.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_fullscreen_img.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_fullscreen_img.setToolTip("Tela cheia (F11)")
        self.btn_fullscreen_img.clicked.connect(self.toggle_fullscreen)
        ic_layout.addWidget(self.btn_fullscreen_img)

        img_bar_outer.addWidget(self.image_controls)
        img_bar_outer.addStretch(1)
        img_layout.addWidget(img_bar_wrap)
        self.stack.addWidget(self.image_container)

        # View 1: GIF (QLabel with QMovie + 2-row Floating Controls Bar)
        self.gif_container = QtWidgets.QWidget(self.stack)
        gif_layout = QtWidgets.QVBoxLayout(self.gif_container)
        gif_layout.setContentsMargins(0, 0, 0, 0)
        gif_layout.setSpacing(0)
        self.gif_label = QtWidgets.QLabel(self.gif_container)
        self.gif_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.gif_label.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.gif_label.installEventFilter(self)
        gif_layout.addWidget(self.gif_label, stretch=1, alignment=QtCore.Qt.AlignmentFlag.AlignCenter)

        self.gif_bar_wrap = QtWidgets.QWidget(self.gif_container)
        self.gif_bar_wrap.setFixedHeight(90)
        self.gif_bar_wrap.setStyleSheet("background: transparent;")
        gif_bar_outer = QtWidgets.QHBoxLayout(self.gif_bar_wrap)
        gif_bar_outer.setContentsMargins(16, 2, 16, 12)

        self.gif_controls = QtWidgets.QFrame(self.gif_bar_wrap)
        self.gif_controls.setObjectName("viewerFloatingBar")
        self.gif_controls.setFixedHeight(76)
        gif_ctrl_vbox = QtWidgets.QVBoxLayout(self.gif_controls)
        gif_ctrl_vbox.setContentsMargins(14, 8, 14, 8)
        gif_ctrl_vbox.setSpacing(4)

        gif_row1 = QtWidgets.QHBoxLayout()
        gif_row1.setSpacing(10)
        self.gif_slider = SeekableVideoSlider(
            QtCore.Qt.Orientation.Horizontal,
            self.gif_controls,
            hover_formatter=lambda v: f"Frame {v + 1}",
        )
        self.gif_slider.setObjectName("viewerTimelineSlider")
        self.gif_slider.setRange(0, 0)
        self.gif_slider.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.gif_slider.seek_requested.connect(self.seek_gif_frame)
        gif_row1.addWidget(self.gif_slider, stretch=1)

        self.gif_frame_label = QtWidgets.QLabel("1 / 1", self.gif_controls)
        self.gif_frame_label.setObjectName("subMutedLabel")
        gif_row1.addWidget(self.gif_frame_label)
        gif_ctrl_vbox.addLayout(gif_row1)

        gif_row2 = QtWidgets.QHBoxLayout()
        gif_row2.setSpacing(6)

        self.gif_play_btn = QtWidgets.QPushButton(self.gif_controls)
        self.gif_play_btn.setObjectName("viewerPrimaryPlayBtn")
        self.gif_play_btn.setIcon(get_icon("pause", color="#FFFFFF", size=14))
        self.gif_play_btn.setFixedSize(32, 32)
        self.gif_play_btn.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.gif_play_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.gif_play_btn.setToolTip("Pausar (Espaço)")
        self.gif_play_btn.clicked.connect(self.toggle_gif_play_pause)
        gif_row2.addWidget(self.gif_play_btn)

        self.gif_btn_prev_frame = QtWidgets.QPushButton("-1f", self.gif_controls)
        self.gif_btn_prev_frame.setObjectName("viewerPillBtn")
        self.gif_btn_prev_frame.setFixedHeight(28)
        self.gif_btn_prev_frame.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.gif_btn_prev_frame.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.gif_btn_prev_frame.setToolTip("Frame anterior (,)")
        self.gif_btn_prev_frame.clicked.connect(lambda: self.step_gif_frame(-1))
        gif_row2.addWidget(self.gif_btn_prev_frame)

        self.gif_btn_next_frame = QtWidgets.QPushButton("+1f", self.gif_controls)
        self.gif_btn_next_frame.setObjectName("viewerPillBtn")
        self.gif_btn_next_frame.setFixedHeight(28)
        self.gif_btn_next_frame.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.gif_btn_next_frame.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.gif_btn_next_frame.setToolTip("Próximo frame (.)")
        self.gif_btn_next_frame.clicked.connect(lambda: self.step_gif_frame(1))
        gif_row2.addWidget(self.gif_btn_next_frame)

        gif_row2.addStretch(1)

        self.gif_btn_speed = QtWidgets.QPushButton("1x", self.gif_controls)
        self.gif_btn_speed.setObjectName("viewerPillBtn")
        self.gif_btn_speed.setFixedSize(44, 28)
        self.gif_btn_speed.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.gif_btn_speed.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.gif_btn_speed.setToolTip("Velocidade de reprodução ([ / ])")
        self.gif_btn_speed.clicked.connect(self.cycle_playback_rate)
        gif_row2.addWidget(self.gif_btn_speed)

        self.gif_btn_loop = QtWidgets.QPushButton(self.gif_controls)
        self.gif_btn_loop.setIcon(get_icon("repeat", size=15))
        self.gif_btn_loop.setObjectName("iconButton")
        self.gif_btn_loop.setFixedSize(28, 28)
        self.gif_btn_loop.setCheckable(True)
        self.gif_btn_loop.setChecked(True)
        self.gif_btn_loop.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.gif_btn_loop.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.gif_btn_loop.setToolTip("Repetir GIF (L)")
        self.gif_btn_loop.toggled.connect(self.set_loop_enabled)
        gif_row2.addWidget(self.gif_btn_loop)

        self.btn_fullscreen_gif = QtWidgets.QPushButton(self.gif_controls)
        self.btn_fullscreen_gif.setIcon(get_icon("maximize_2", size=14))
        self.btn_fullscreen_gif.setObjectName("iconButton")
        self.btn_fullscreen_gif.setFixedSize(28, 28)
        self.btn_fullscreen_gif.setCheckable(True)
        self.btn_fullscreen_gif.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_fullscreen_gif.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_fullscreen_gif.setToolTip("Tela cheia (F11)")
        self.btn_fullscreen_gif.clicked.connect(self.toggle_fullscreen)
        gif_row2.addWidget(self.btn_fullscreen_gif)

        gif_ctrl_vbox.addLayout(gif_row2)

        gif_bar_outer.addWidget(self.gif_controls)
        gif_layout.addWidget(self.gif_bar_wrap)
        self.stack.addWidget(self.gif_container)

        # View 2: Video Player container (Lazy initialized + 2-row YouTube/VLC controls)
        self.video_container = QtWidgets.QWidget(self.stack)
        self.video_container.setMouseTracking(True)
        video_layout = QtWidgets.QVBoxLayout(self.video_container)
        video_layout.setContentsMargins(0, 0, 0, 0)
        video_layout.setSpacing(0)

        self.video_display_stack = QtWidgets.QStackedWidget(self.video_container)
        self.video_display_stack.setMouseTracking(True)
        video_layout.addWidget(self.video_display_stack, stretch=1)

        self.vid_bar_wrap = QtWidgets.QWidget(self.video_container)
        self.vid_bar_wrap.setFixedHeight(90)
        self.vid_bar_wrap.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Ignored,
            QtWidgets.QSizePolicy.Policy.Fixed,
        )
        self.vid_bar_wrap.setMouseTracking(True)
        self.vid_bar_wrap.setStyleSheet("background: transparent;")
        vid_bar_outer = QtWidgets.QHBoxLayout(self.vid_bar_wrap)
        vid_bar_outer.setContentsMargins(16, 2, 16, 12)

        self.video_controls = QtWidgets.QFrame(self.vid_bar_wrap)
        self.video_controls.setMouseTracking(True)
        self.video_controls.setObjectName("viewerFloatingBar")
        self.video_controls.setFixedHeight(76)
        vid_ctrl_vbox = QtWidgets.QVBoxLayout(self.video_controls)
        vid_ctrl_vbox.setContentsMargins(14, 8, 14, 8)
        vid_ctrl_vbox.setSpacing(4)

        vid_row1 = QtWidgets.QHBoxLayout()
        vid_row1.setSpacing(10)

        self.time_current_label = QtWidgets.QLabel("00:00", self.video_controls)
        self.time_current_label.setObjectName("subMutedLabel")
        self.time_current_label.setFixedWidth(40)
        self.time_label = self.time_current_label
        vid_row1.addWidget(self.time_current_label)

        self.time_slider = SeekableVideoSlider(
            QtCore.Qt.Orientation.Horizontal,
            self.video_controls,
            hover_formatter=_format_ms_time,
        )
        self.time_slider.setObjectName("viewerTimelineSlider")
        self.time_slider.setRange(0, 0)
        self.time_slider.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.time_slider.sliderPressed.connect(self._on_scrub_started)
        self.time_slider.seek_requested.connect(self.set_position)
        self.time_slider.sliderReleased.connect(self._on_scrub_finished)
        vid_row1.addWidget(self.time_slider, stretch=1)

        self.time_total_label = QtWidgets.QLabel("00:00", self.video_controls)
        self.time_total_label.setObjectName("subMutedLabel")
        self.time_total_label.setFixedWidth(40)
        self.time_total_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
        vid_row1.addWidget(self.time_total_label)

        vid_ctrl_vbox.addLayout(vid_row1)

        controls_layout = QtWidgets.QHBoxLayout()
        controls_layout.setSpacing(6)

        self.play_btn = QtWidgets.QPushButton(self.video_controls)
        self.play_btn.setObjectName("viewerPrimaryPlayBtn")
        self.play_btn.setIcon(get_icon("play", color="#FFFFFF", size=14))
        self.play_btn.setFixedSize(32, 32)
        self.play_btn.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.play_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.play_btn.setToolTip("Reproduzir (Espaço)")
        self.play_btn.clicked.connect(self.toggle_play_pause)
        controls_layout.addWidget(self.play_btn)

        self.btn_seek_back = QtWidgets.QPushButton("-10s", self.video_controls)
        self.btn_seek_back.setObjectName("viewerPillBtn")
        self.btn_seek_back.setFixedHeight(28)
        self.btn_seek_back.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_seek_back.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_seek_back.setToolTip("Voltar 10s (Ctrl+Esquerda: 15s)")
        self.btn_seek_back.clicked.connect(lambda: self.seek_relative(-10000))
        controls_layout.addWidget(self.btn_seek_back)

        self.btn_seek_fwd = QtWidgets.QPushButton("+10s", self.video_controls)
        self.btn_seek_fwd.setObjectName("viewerPillBtn")
        self.btn_seek_fwd.setFixedHeight(28)
        self.btn_seek_fwd.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_seek_fwd.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_seek_fwd.setToolTip("Avançar 10s (Ctrl+Direita: 15s)")
        self.btn_seek_fwd.clicked.connect(lambda: self.seek_relative(10000))
        controls_layout.addWidget(self.btn_seek_fwd)

        controls_layout.addWidget(_make_bar_divider(self.video_controls))

        self.btn_mute = QtWidgets.QPushButton(self.video_controls)
        self.btn_mute.setIcon(get_icon("volume_on", size=15))
        self.btn_mute.setObjectName("iconButton")
        self.btn_mute.setFixedSize(28, 28)
        self.btn_mute.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_mute.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_mute.setToolTip("Silenciar / Ativar áudio (M)")
        self.btn_mute.clicked.connect(self.toggle_mute)
        controls_layout.addWidget(self.btn_mute)

        self.volume_slider = QtWidgets.QSlider(QtCore.Qt.Orientation.Horizontal, self.video_controls)
        self.volume_slider.setObjectName("viewerTimelineSlider")
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(100)
        self.volume_slider.setFixedWidth(74)
        self.volume_slider.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.volume_slider.setToolTip("Volume (Setas Cima / Baixo ou Scroll no vídeo)")
        self.volume_slider.valueChanged.connect(self._on_volume_slider_changed)
        controls_layout.addWidget(self.volume_slider)

        self.volume_label = QtWidgets.QLabel("100%", self.video_controls)
        self.volume_label.setObjectName("subMutedLabel")
        self.volume_label.setFixedWidth(34)
        controls_layout.addWidget(self.volume_label)

        controls_layout.addStretch(1)

        self.btn_speed = QtWidgets.QPushButton("1x", self.video_controls)
        self.btn_speed.setObjectName("viewerPillBtn")
        self.btn_speed.setFixedSize(44, 28)
        self.btn_speed.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_speed.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_speed.setToolTip("Velocidade de reprodução ([ / ])")
        self.btn_speed.clicked.connect(self.cycle_playback_rate)
        controls_layout.addWidget(self.btn_speed)

        self.btn_loop = QtWidgets.QPushButton(self.video_controls)
        self.btn_loop.setIcon(get_icon("repeat", size=15))
        self.btn_loop.setObjectName("iconButton")
        self.btn_loop.setFixedSize(28, 28)
        self.btn_loop.setCheckable(True)
        self.btn_loop.setChecked(True)
        self.btn_loop.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_loop.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_loop.setToolTip("Repetir vídeo (L)")
        self.btn_loop.toggled.connect(self.set_loop_enabled)
        controls_layout.addWidget(self.btn_loop)

        self.btn_ab_loop = QtWidgets.QPushButton("A–B", self.video_controls)
        self.btn_ab_loop.setObjectName("viewerPillBtn")
        self.btn_ab_loop.setFixedHeight(28)
        self.btn_ab_loop.setCheckable(True)
        self.btn_ab_loop.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_ab_loop.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_ab_loop.setToolTip("Loop de trecho A–B (A)")
        self.btn_ab_loop.clicked.connect(self.cycle_ab_loop)
        controls_layout.addWidget(self.btn_ab_loop)

        self.btn_snapshot = QtWidgets.QPushButton(self.video_controls)
        self.btn_snapshot.setIcon(get_icon("camera", size=14))
        self.btn_snapshot.setObjectName("iconButton")
        self.btn_snapshot.setFixedSize(28, 28)
        self.btn_snapshot.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_snapshot.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_snapshot.setToolTip("Capturar frame — Snapshot (Shift+S)")
        self.btn_snapshot.clicked.connect(self.capture_video_snapshot)
        controls_layout.addWidget(self.btn_snapshot)

        self.btn_aspect = QtWidgets.QPushButton(self.video_controls)
        self.btn_aspect.setIcon(get_icon("aspect", size=14))
        self.btn_aspect.setObjectName("iconButton")
        self.btn_aspect.setFixedSize(28, 28)
        self.btn_aspect.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_aspect.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_aspect.setToolTip("Proporção: Ajustar / Preencher (V)")
        self.btn_aspect.clicked.connect(self.cycle_video_aspect_mode)
        controls_layout.addWidget(self.btn_aspect)

        self.btn_video_more = QtWidgets.QPushButton(self.video_controls)
        self.btn_video_more.setIcon(get_icon("more_horizontal", size=15))
        self.btn_video_more.setObjectName("iconButton")
        self.btn_video_more.setFixedSize(28, 28)
        self.btn_video_more.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_video_more.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_video_more.setToolTip("Mais opções de vídeo")
        self.btn_video_more.clicked.connect(self._show_video_more_menu)
        controls_layout.addWidget(self.btn_video_more)

        self.btn_fullscreen = QtWidgets.QPushButton(self.video_controls)
        self.btn_fullscreen.setIcon(get_icon("maximize_2", size=14))
        self.btn_fullscreen.setObjectName("iconButton")
        self.btn_fullscreen.setFixedSize(28, 28)
        self.btn_fullscreen.setCheckable(True)
        self.btn_fullscreen.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_fullscreen.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_fullscreen.setToolTip("Tela cheia (F11)")
        self.btn_fullscreen.clicked.connect(self.toggle_fullscreen)
        controls_layout.addWidget(self.btn_fullscreen)

        vid_ctrl_vbox.addLayout(controls_layout)

        vid_bar_outer.addWidget(self.video_controls)
        video_layout.addWidget(self.vid_bar_wrap)
        self.stack.addWidget(self.video_container)

        # Bottom Filmstrip Drawer
        self.filmstrip = ViewerFilmstrip(surface)
        self.filmstrip.item_selected.connect(self._on_filmstrip_selected)
        self.filmstrip.set_items(self.items, self.folder_root)
        main_layout.addWidget(self.filmstrip)

    @staticmethod
    def _has_multimedia_backend() -> bool:
        """Check if QtMultimedia backend plugins (e.g. FFmpeg) exist in Qt library paths."""
        try:
            for p in QtCore.QCoreApplication.libraryPaths():
                m_dir = Path(p) / "multimedia"
                if m_dir.is_dir() and any(
                    f.suffix in {".so", ".dll", ".dylib"} for f in m_dir.iterdir()
                ):
                    return True
        except Exception:
            pass
        return False

    def _ensure_video_player(self) -> bool:
        """Lazily initialize QMediaPlayer and QVideoWidget if backends are present."""
        if self._video_initialized:
            return self._video_available

        self._video_initialized = True
        if not self._has_multimedia_backend():
            self._video_available = False
            self._setup_video_fallback("Backend de mídia não encontrado.")
            return False

        try:
            self.video_widget = QtMultimediaWidgets.QVideoWidget(self.video_container)
            self.video_widget.setMouseTracking(True)
            self.video_widget.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            self.video_widget.installEventFilter(self)
            self.video_display_stack.insertWidget(0, self.video_widget)

            self.player = QtMultimedia.QMediaPlayer(self)
            if not self.player.isAvailable():
                self._video_available = False
                self.player = None
                self._setup_video_fallback("QMediaPlayer indisponível.")
                return False

            self.audio_output = QtMultimedia.QAudioOutput(self)
            self.audio_output.setVolume(self._volume)
            self.audio_output.setMuted(self._muted)
            self.player.setAudioOutput(self.audio_output)
            self.player.setVideoOutput(self.video_widget)
            self.player.setLoops(
                QtMultimedia.QMediaPlayer.Loops.Once
                if self._slideshow_active or not self._loop_enabled
                else QtMultimedia.QMediaPlayer.Loops.Infinite
            )
            self.player.setPlaybackRate(self._playback_rate)

            self.player.positionChanged.connect(self.on_position_changed)
            self.player.durationChanged.connect(self.on_duration_changed)
            self.player.playbackStateChanged.connect(self.on_playback_state_changed)
            self.player.mediaStatusChanged.connect(self._on_video_media_status_changed)

            self._video_available = True
            return True
        except Exception as e:
            self._video_available = False
            self.player = None
            self.video_widget = None
            self._setup_video_fallback(str(e))
            return False

    def _setup_video_fallback(self, reason: str = "") -> None:
        if self.video_fallback_widget:
            return

        self.video_fallback_widget = QtWidgets.QWidget(self.video_container)
        fb_layout = QtWidgets.QVBoxLayout(self.video_fallback_widget)
        fb_layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        fb_layout.setSpacing(14)

        icon_lbl = QtWidgets.QLabel(self.video_fallback_widget)
        from gallery_grabber.ui.icons import get_pixmap
        from gallery_grabber.ui.theme import get_accent_color
        icon_lbl.setPixmap(get_pixmap("video", color=get_accent_color(), size=52))
        icon_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        fb_layout.addWidget(icon_lbl)

        title_lbl = QtWidgets.QLabel("Reprodução de Vídeo", self.video_fallback_widget)
        title_lbl.setObjectName("titleLabel")
        title_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        fb_layout.addWidget(title_lbl)

        desc_lbl = QtWidgets.QLabel(
            "O backend interno de vídeo (QtMultimedia / FFmpeg) não está ativo neste ambiente.\n"
            "Você pode reproduzir este arquivo diretamente no reprodutor padrão do seu sistema.",
            self.video_fallback_widget,
        )
        desc_lbl.setObjectName("subtitleLabel")
        desc_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        fb_layout.addWidget(desc_lbl)

        open_ext_btn = QtWidgets.QPushButton("Abrir no Reprodutor do Sistema", self.video_fallback_widget)
        open_ext_btn.setIcon(get_icon("external_link", color="#FFFFFF"))
        open_ext_btn.setObjectName("primaryButton")
        open_ext_btn.setFixedHeight(38)
        open_ext_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        open_ext_btn.clicked.connect(self.open_current_in_system_player)
        fb_layout.addWidget(open_ext_btn, alignment=QtCore.Qt.AlignmentFlag.AlignCenter)

        self.video_display_stack.addWidget(self.video_fallback_widget)

    def open_current_in_system_player(self) -> None:
        if self._current_file_path and self._current_file_path.exists():
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(self._current_file_path)))

    def show_osd(self, text: str, duration_ms: int = 1400) -> None:
        if not hasattr(self, "osd"):
            return
        self.osd.show_message(text, duration_ms=duration_ms)
        self._position_overlays()

    def _position_overlays(self) -> None:
        if not hasattr(self, "stack"):
            return
        sw = self.stack.width()
        sh = self.stack.height()
        if sw <= 80 or sh <= 80:
            return
        mid_y = max(12, (sh - 38) // 2)
        if hasattr(self, "nav_prev_overlay"):
            self.nav_prev_overlay.move(14, mid_y)
            self.nav_prev_overlay.raise_()
        if hasattr(self, "nav_next_overlay"):
            self.nav_next_overlay.move(sw - 52, mid_y)
            self.nav_next_overlay.raise_()
        if hasattr(self, "osd") and self.osd.isVisible():
            self.osd.adjustSize()
            self.osd.move(max(12, sw - self.osd.width() - 16), 14)
            self.osd.raise_()

    def load_current_item(self) -> None:
        if not self.items or self.current_index < 0 or self.current_index >= len(self.items):
            return

        # Reset transient playback/A-B/slideshow timers
        self._slideshow_timer.stop()
        self._gif_safety_timer.stop()
        self._gif_loop_completed = False
        self._gif_min_elapsed = False
        self._last_gif_frame = -1
        self._was_playing_before_scrub = False
        self._clear_ab_loop(silent=True)
        self._inactivity_timer.stop()
        if hasattr(self, "time_slider"):
            self.time_slider.setSliderDown(False)
        if self.player:
            self.player.stop()
        if self.current_movie:
            self.current_movie.stop()
            self.current_movie = None

        item = self.items[self.current_index]
        filename = item.get("filename", "")
        file_path = self._resolve_item_path(item)
        media_type = item.get("media_type", "image")
        self._current_file_path = file_path
        self._current_resolution = None

        self._sync_item_header()
        if hasattr(self, "filmstrip"):
            self.filmstrip.set_current_index(self.current_index)

        if not file_path.exists():
            self._full_title_text = f"{filename} (Arquivo não encontrado no disco)"
            self._update_elided_title()
            self._sync_info_drawer()
            if self._slideshow_active:
                self._arm_slideshow_for_current_item()
            return

        if media_type == "video":
            self.stack.setCurrentIndex(2)
            if self._ensure_video_player():
                self.video_display_stack.setCurrentWidget(self.video_widget)
                self.video_controls.show()
                self.player.setSource(QtCore.QUrl.fromLocalFile(str(file_path)))
                self.player.setLoops(
                    QtMultimedia.QMediaPlayer.Loops.Once
                    if self._slideshow_active or not self._loop_enabled
                    else QtMultimedia.QMediaPlayer.Loops.Infinite
                )
                self.player.setPlaybackRate(self._playback_rate)
                self.player.play()
                self._inactivity_timer.start()
            else:
                self.video_display_stack.setCurrentWidget(self.video_fallback_widget)
                self.video_controls.hide()
        elif media_type == "gif":
            self.stack.setCurrentIndex(1)
            self._gif_paused = False
            self.current_movie = QtGui.QMovie(str(file_path))
            self.current_movie.setCacheMode(QtGui.QMovie.CacheMode.CacheAll)
            self.gif_label.setScaledContents(True)
            cw = max(400, self.width() - 80)
            ch = max(260, self.height() - 180)
            self.current_movie.jumpToFrame(0)
            orig = self.current_movie.currentImage().size()
            if orig.isValid() and not orig.isEmpty():
                self._current_resolution = (orig.width(), orig.height())
                scaled = orig.scaled(cw, ch, QtCore.Qt.AspectRatioMode.KeepAspectRatio)
                self.gif_label.setFixedSize(scaled)
            else:
                self.gif_label.setMinimumSize(300, 200)
            self.gif_label.setMovie(self.current_movie)
            self.current_movie.setSpeed(int(round(self._playback_rate * 100)))
            self.current_movie.frameChanged.connect(self._on_gif_frame_changed)
            self._sync_gif_controls_state(0)
            self.current_movie.start()
        else:
            self.stack.setCurrentIndex(0)
            key_path = str(file_path)
            img = self._prefetch_cache.pop(key_path, None)
            if img is None or img.isNull():
                reader = QtGui.QImageReader(str(file_path))
                reader.setAutoTransform(True)
                img = reader.read()
            if img is not None and not img.isNull():
                self._current_resolution = (img.width(), img.height())
                self.image_view.set_image(img)
                if self.image_view.viewport().width() <= 100 or self.image_view.viewport().height() <= 100:
                    QtCore.QTimer.singleShot(0, self.fit_zoom)

        self._sync_info_drawer()
        self._position_overlays()
        self._schedule_next_prefetch()
        if self._slideshow_active:
            self._arm_slideshow_for_current_item()

    def _peek_next_index(self) -> int | None:
        n = len(self.items)
        if n <= 1:
            return None
        if self._order_mgr.shuffle:
            pool = getattr(self._order_mgr, "_pool", ())
            skip_idx = getattr(self._order_mgr, "_skip_idx", None)
            for idx in reversed(pool):
                if idx != self.current_index and idx != skip_idx and 0 <= idx < n:
                    return idx
            return None
        if self.current_index < n - 1:
            return self.current_index + 1
        if self._order_mgr.repeat:
            return 0
        return None

    def _schedule_next_prefetch(self) -> None:
        nxt_idx = self._peek_next_index()
        if nxt_idx is None or not (0 <= nxt_idx < len(self.items)):
            return
        nxt_item = self.items[nxt_idx]
        if nxt_item.get("media_type", "image") != "image":
            return
        nxt_path = self._resolve_item_path(nxt_item)
        key_path = str(nxt_path)
        if key_path in self._prefetch_cache or key_path in self._prefetch_inflight or not nxt_path.is_file():
            return
        self._prefetch_inflight.add(key_path)
        task = _ImagePrefetchTask(nxt_path)
        task.signals.ready.connect(self._on_prefetch_ready)
        self._prefetch_tasks[key_path] = task
        self._prefetch_pool.start(task)

    @QtCore.Slot(str, QtGui.QImage)
    def _on_prefetch_ready(self, path_str: str, image: QtGui.QImage) -> None:
        self._prefetch_inflight.discard(path_str)
        self._prefetch_tasks.pop(path_str, None)
        if image.isNull():
            return
        self._prefetch_cache[path_str] = image
        self._prefetch_cache.move_to_end(path_str)
        while len(self._prefetch_cache) > 3:
            self._prefetch_cache.popitem(last=False)

    def _sync_item_header(self) -> None:
        if not self.items or not (0 <= self.current_index < len(self.items)):
            return
        item = self.items[self.current_index]
        filename = item.get("filename", "")
        media_type = item.get("media_type", "image")
        folder_title = item.get("_folder_title", "")
        if self._has_multiple_folders and folder_title:
            self._full_title_text = f"{folder_title} · {filename}"
        else:
            self._full_title_text = filename
        self._update_elided_title()
        self.badge_type.setText(f".{item.get('extension', '').lstrip('.').upper()}")
        self.counter_label.setText(f"{self.current_index + 1} de {len(self.items)}")
        if hasattr(self, "fit_btn"):
            self.fit_btn.setVisible(media_type == "image")
        can_prev = self._order_mgr.can_go_prev(self.current_index)
        can_next = (
            self._order_mgr.can_go_next(self.current_index)
            if self._order_mgr.shuffle
            else (self.current_index < len(self.items) - 1)
        )
        if hasattr(self, "btn_prev") and hasattr(self, "btn_next"):
            self.btn_prev.setEnabled(can_prev)
            self.btn_next.setEnabled(can_next)
        if hasattr(self, "nav_prev_overlay") and hasattr(self, "nav_next_overlay"):
            show_nav = len(self.items) > 1 and media_type != "video"
            self.nav_prev_overlay.setVisible(show_nav)
            self.nav_next_overlay.setVisible(show_nav)
            self.nav_prev_overlay.setEnabled(show_nav and can_prev)
            self.nav_next_overlay.setEnabled(show_nav and can_next)
        self._sync_curation_buttons()

    def _sync_info_drawer(self) -> None:
        if (
            hasattr(self, "info_drawer")
            and not self.info_drawer.isHidden()
            and self._current_file_path is not None
            and 0 <= self.current_index < len(self.items)
        ):
            self.info_drawer.set_item_info(
                self.items[self.current_index],
                self._current_file_path,
                resolution=self._current_resolution,
            )

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        if not self._app_filter_installed:
            app = QtWidgets.QApplication.instance()
            if app is not None:
                app.installEventFilter(self)
                self._app_filter_installed = True
        self._update_responsive_bars()
        self._position_overlays()
        QtCore.QTimer.singleShot(30, self.fit_zoom)
        QtCore.QTimer.singleShot(100, self.fit_zoom)

    def _update_elided_title(self) -> None:
        raw = getattr(self, "_full_title_text", self.title_label.text())
        self.title_label.setToolTip(raw)
        avail = max(100, self.title_label.width() or 240)
        fm = QtGui.QFontMetrics(self.title_label.font())
        self.title_label.setText(fm.elidedText(raw, QtCore.Qt.TextElideMode.ElideMiddle, avail))

    def _update_responsive_bars(self) -> None:
        w = self.width()
        is_wide = w >= 960
        is_compact = w < 700

        if hasattr(self, "zoom_slider"):
            self.zoom_slider.setVisible(not is_compact)
        if hasattr(self, "volume_slider"):
            self.volume_slider.setVisible(not is_compact)
        if hasattr(self, "volume_label"):
            self.volume_label.setVisible(is_wide)
        if hasattr(self, "btn_slideshow_interval"):
            self.btn_slideshow_interval.setVisible(not is_compact)
        if hasattr(self, "btn_slideshow_repeat"):
            self.btn_slideshow_repeat.setVisible(not is_compact)
        for btn_name in ("btn_ab_loop", "btn_snapshot", "btn_aspect"):
            btn = getattr(self, btn_name, None)
            if btn is not None:
                btn.setVisible(is_wide)
        self._sync_curation_buttons()

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._update_responsive_bars()
        self._update_elided_title()
        self._position_overlays()
        if self.stack.currentIndex() == 0 and abs(self.image_view._zoom - 1.0) < 0.1:
            QtCore.QTimer.singleShot(0, self.fit_zoom)

    def _toggle_actual_or_fit(self) -> None:
        if self.stack.currentIndex() != 0:
            return
        if abs(self.image_view.effective_pixel_scale() - 1.0) < 0.03:
            self.fit_zoom()
            self.show_osd("Ajustado à tela")
        else:
            self.set_actual_size()

    # --- Windows Photos style image actions ---

    def fit_zoom(self) -> None:
        if self.stack.currentIndex() == 0:
            self.image_view.fit_in_view()

    def set_actual_size(self) -> None:
        if self.stack.currentIndex() == 0:
            self.image_view.set_actual_size()
            self.show_osd("Zoom: 1:1 (100%)")

    def _on_image_zoom_changed(self, native_scale: float) -> None:
        pct = max(10, min(500, int(round(native_scale * 100))))
        if hasattr(self, "zoom_pct_label"):
            self.zoom_pct_label.setText(f"{int(round(native_scale * 100))}%")
        if hasattr(self, "zoom_slider"):
            self.zoom_slider.blockSignals(True)
            self.zoom_slider.setValue(pct)
            self.zoom_slider.blockSignals(False)

    def _on_zoom_slider_changed(self, value: int) -> None:
        if self.stack.currentIndex() == 0:
            self.image_view.set_native_zoom(value / 100.0)

    def rotate_image(self, degrees: int = 90) -> None:
        if self.stack.currentIndex() != 0:
            return
        deg = self.image_view.rotate_by(degrees)
        if self.image_view._source_image is not None:
            self._current_resolution = (
                self.image_view._source_image.width(),
                self.image_view._source_image.height(),
            )
            self._sync_info_drawer()
        self.show_osd(f"Rotação: {deg}°")

    def flip_image_horizontal(self) -> None:
        if self.stack.currentIndex() != 0:
            return
        flipped = self.image_view.toggle_flip_horizontal()
        self.show_osd("Espelhado" if flipped else "Orientação normal")

    def _sync_slideshow_controls(self) -> None:
        for btn_name in ("btn_slideshow", "btn_top_slideshow"):
            btn = getattr(self, btn_name, None)
            if btn is not None:
                btn.blockSignals(True)
                btn.setChecked(self._slideshow_active)
                btn.setIcon(get_icon("pause" if self._slideshow_active else "play", size=14))
                btn.blockSignals(False)
        if hasattr(self, "btn_shuffle"):
            self.btn_shuffle.blockSignals(True)
            self.btn_shuffle.setChecked(self._order_mgr.shuffle)
            self.btn_shuffle.blockSignals(False)
        if hasattr(self, "btn_slideshow_repeat"):
            self.btn_slideshow_repeat.blockSignals(True)
            self.btn_slideshow_repeat.setChecked(self._order_mgr.repeat)
            self.btn_slideshow_repeat.blockSignals(False)
        if hasattr(self, "btn_slideshow_interval"):
            self.btn_slideshow_interval.setText(f"{self._slideshow_interval_sec}s")

    def _arm_slideshow_for_current_item(self) -> None:
        self._slideshow_timer.stop()
        self._gif_safety_timer.stop()
        self._gif_loop_completed = False
        self._gif_min_elapsed = False
        if not self._slideshow_active or not self.items or not (0 <= self.current_index < len(self.items)):
            return

        item = self.items[self.current_index]
        media_type = item.get("media_type", "image")
        file_path = self._resolve_item_path(item)
        interval_ms = self._slideshow_interval_sec * 1000

        if not file_path.exists():
            self._slideshow_timer.start(800)
            return

        if media_type == "video":
            if self._video_available and self.player:
                # Ensure video plays once and triggers EndOfMedia instead of looping endlessly
                self.player.setLoops(QtMultimedia.QMediaPlayer.Loops.Once)
                if self.player.playbackState() != QtMultimedia.QMediaPlayer.PlaybackState.PlayingState:
                    self.player.play()
            else:
                self._slideshow_timer.start(interval_ms)
        elif media_type == "gif":
            self._slideshow_timer.start(interval_ms)
            self._gif_safety_timer.start(max(interval_ms, 15000))
        else:
            self._slideshow_timer.start(interval_ms)

    def _on_slideshow_timer_timeout(self) -> None:
        if not self._slideshow_active or not self.items:
            return
        cur_type = self.items[self.current_index].get("media_type", "image")
        if cur_type == "gif":
            self._gif_min_elapsed = True
            self._maybe_advance_gif_slideshow()
            return
        self._advance_slideshow()

    def _on_gif_safety_timeout(self) -> None:
        if self._slideshow_active and self.items:
            self._gif_loop_completed = True
            self._gif_min_elapsed = True
            self._advance_slideshow()

    def _on_video_media_status_changed(self, status) -> None:
        if status == QtMultimedia.QMediaPlayer.MediaStatus.EndOfMedia and self._slideshow_active:
            self._advance_slideshow()

    def _maybe_advance_gif_slideshow(self) -> None:
        if not self._slideshow_active:
            return
        if self._gif_loop_completed and self._gif_min_elapsed:
            self._gif_safety_timer.stop()
            self._advance_slideshow()

    def toggle_slideshow(self, enabled: bool | None = None) -> None:
        target = (not self._slideshow_active) if enabled is None else bool(enabled)
        self._slideshow_active = target
        self._sync_slideshow_controls()
        if self._slideshow_active:
            self._arm_slideshow_for_current_item()
            self.show_osd(f"Slideshow ativado ({self._slideshow_interval_sec}s)")
        else:
            self._slideshow_timer.stop()
            self._gif_safety_timer.stop()
            if self.player:
                self.player.setLoops(
                    QtMultimedia.QMediaPlayer.Loops.Infinite
                    if self._loop_enabled
                    else QtMultimedia.QMediaPlayer.Loops.Once
                )
            self.show_osd("Slideshow pausado")

    def toggle_shuffle(self, enabled: bool | None = None) -> None:
        target = (not self._order_mgr.shuffle) if enabled is None else bool(enabled)
        self._order_mgr.set_shuffle(target, current_idx=self.current_index)
        self._sync_slideshow_controls()
        self._sync_item_header()
        self.show_osd("Modo aleatório ativado" if target else "Ordem sequencial")

    def toggle_slideshow_repeat(self, enabled: bool | None = None) -> None:
        target = (not self._order_mgr.repeat) if enabled is None else bool(enabled)
        self._order_mgr.set_repeat(target)
        self._sync_slideshow_controls()
        self._sync_item_header()
        self.show_osd("Repetir playlist: Sim" if target else "Repetir playlist: Não")

    def set_slideshow_interval(self, seconds: int) -> None:
        clean = max(1, min(120, int(seconds)))
        self._slideshow_interval_sec = clean
        self._slideshow_timer.setInterval(clean * 1000)
        if self._config is not None:
            self._config.slideshow_interval_sec = clean
        self._sync_slideshow_controls()
        if self._slideshow_active:
            self._arm_slideshow_for_current_item()
        self.show_osd(f"Intervalo de imagem: {clean}s")

    def _show_slideshow_interval_menu(self) -> None:
        menu = create_styled_menu(self, "Tempo por imagem")
        for sec in SLIDESHOW_INTERVAL_PRESETS:
            act = menu.addAction(f"{sec} segundos")
            act.setCheckable(True)
            act.setChecked(sec == self._slideshow_interval_sec)
            act.triggered.connect(lambda _c=False, s=sec: self.set_slideshow_interval(s))
        pos = self.btn_slideshow_interval.mapToGlobal(
            QtCore.QPoint(0, self.btn_slideshow_interval.height() + 4)
        )
        menu.exec(pos)

    def _advance_slideshow(self) -> None:
        if not self._slideshow_active or not self.items:
            return
        nxt = self._order_mgr.next_index(self.current_index)
        if nxt is None:
            self.toggle_slideshow(False)
            self.show_osd("Slideshow concluído")
            return
        self.current_index = nxt
        self.load_current_item()

    def toggle_info_drawer(self, enabled: bool | None = None) -> None:
        if not hasattr(self, "info_drawer"):
            return
        target = self.info_drawer.isHidden() if enabled is None else bool(enabled)
        self.info_drawer.setVisible(target)
        if hasattr(self, "btn_info"):
            self.btn_info.blockSignals(True)
            self.btn_info.setChecked(target)
            self.btn_info.blockSignals(False)
        if target:
            self._sync_info_drawer()
        QtCore.QTimer.singleShot(0, self._position_overlays)

    def toggle_filmstrip(self, enabled: bool | None = None) -> None:
        if not hasattr(self, "filmstrip"):
            return
        target = self.filmstrip.isHidden() if enabled is None else bool(enabled)
        self.filmstrip.setVisible(target)
        if hasattr(self, "btn_filmstrip"):
            self.btn_filmstrip.blockSignals(True)
            self.btn_filmstrip.setChecked(target)
            self.btn_filmstrip.blockSignals(False)
        if target:
            self.filmstrip.set_current_index(self.current_index)
        QtCore.QTimer.singleShot(0, self._position_overlays)

    def _on_filmstrip_selected(self, index: int) -> None:
        if 0 <= index < len(self.items) and index != self.current_index:
            if self._order_mgr.shuffle:
                self._order_mgr._history.append(self.current_index)
            self.current_index = index
            self.load_current_item()

    def copy_current_media(self) -> bool:
        img: QtGui.QImage | None = None
        idx = self.stack.currentIndex()
        if idx == 0 and self.image_view._source_image is not None:
            img = self.image_view._source_image
        elif idx == 1 and self.current_movie is not None:
            cand = self.current_movie.currentImage()
            if not cand.isNull():
                img = cand
        elif idx == 2:
            img = self._grab_video_frame_image()

        if img is None or img.isNull():
            return False
        cb = QtWidgets.QApplication.clipboard()
        if cb is not None:
            cb.setImage(img)
        self.show_osd("Imagem copiada")
        return True

    def reveal_current_in_file_manager(self) -> None:
        if self._current_file_path and self._current_file_path.parent.exists():
            QtGui.QDesktopServices.openUrl(
                QtCore.QUrl.fromLocalFile(str(self._current_file_path.parent))
            )

    def delete_current_item(self, confirm: bool = True) -> bool:
        if not self.items or not (0 <= self.current_index < len(self.items)):
            return False
        item = self.items[self.current_index]
        filename = item.get("filename", "")
        item_root = self._item_folder_root(item)
        item_db = self._item_folder_db(item)
        file_path = self._resolve_item_path(item)

        try:
            validate_path_containment(file_path, item_root)
        except Exception:
            self.show_osd("Caminho inválido para exclusão")
            return False

        if confirm:
            ans = QtWidgets.QMessageBox.question(
                self,
                "Excluir Mídia",
                f"Excluir '{filename}' permanentemente do disco?\nEle também será marcado como ignorado para evitar redownload.",
                QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
                QtWidgets.QMessageBox.StandardButton.Yes,
            )
            if ans != QtWidgets.QMessageBox.StandardButton.Yes:
                return False

        if self.player:
            self.player.stop()
        if self.current_movie:
            self.current_movie.stop()
            self.current_movie = None

        if file_path.is_file():
            use_trash = bool(getattr(self._config, "use_trash", True))
            safe_remove_path(file_path, use_trash=use_trash)
        self._prefetch_cache.pop(str(file_path), None)
        archive_key = item.get("archive_key")
        if item_db is not None and archive_key:
            item_db.mark_as_ignored_or_deleted(archive_key)

        self.items.pop(self.current_index)
        self.curation_changed = True

        if not self.items:
            self.close()
            return True

        self.current_index = min(self.current_index, len(self.items) - 1)
        self._has_multiple_folders = self._detect_multiple_folders()
        self._order_mgr.reset_for_count(len(self.items), self.current_index)
        self.filmstrip.set_items(self.items, self.folder_root)
        self.load_current_item()
        self.show_osd("Mídia excluída")
        return True

    def toggle_fullscreen(self, enabled: bool | None = None) -> None:
        target = (not self._is_fullscreen) if enabled is None else bool(enabled)
        if target == self._is_fullscreen:
            return
        self._is_fullscreen = target
        for btn_name in ("btn_fullscreen", "btn_fullscreen_img", "btn_fullscreen_gif"):
            btn = getattr(self, btn_name, None)
            if btn is not None:
                btn.blockSignals(True)
                btn.setChecked(self._is_fullscreen)
                btn.blockSignals(False)
        backdrop = self.parentWidget()
        if not self.isWindow() and backdrop is not None and hasattr(backdrop, "set_fullscreen_fill"):
            host = self.window()
            if self._is_fullscreen:
                self._host_prev_fullscreen = host.isFullScreen()
                self._host_prev_maximized = host.isMaximized()
                backdrop.set_fullscreen_fill(True)
                if not host.isFullScreen():
                    host.showFullScreen()
                self.show_osd("Tela cheia (F11)")
            else:
                backdrop.set_fullscreen_fill(False)
                if not self._host_prev_fullscreen:
                    if self._host_prev_maximized:
                        host.showMaximized()
                    else:
                        host.showNormal()
        else:
            if self._is_fullscreen:
                self.showFullScreen()
                self.show_osd("Tela cheia (F11)")
            else:
                self.showNormal()
        self._position_overlays()

    def _build_video_more_menu(self) -> QtWidgets.QMenu:
        menu = create_styled_menu(self, "Opções de Vídeo")
        ab_act = menu.addAction(get_icon("repeat", size=14), "Loop A–B (A)")
        ab_act.setCheckable(True)
        ab_act.setChecked(self._ab_start_ms is not None)
        ab_act.triggered.connect(self.cycle_ab_loop)

        snap_act = menu.addAction(get_icon("camera", size=14), "Capturar Frame (Snapshot)")
        snap_act.triggered.connect(self.capture_video_snapshot)

        aspect_act = menu.addAction(get_icon("aspect", size=14), "Alternar Proporção (V)")
        aspect_act.setCheckable(True)
        aspect_act.setChecked(self._video_aspect_expand)
        aspect_act.triggered.connect(self.cycle_video_aspect_mode)

        frame_act = menu.addAction(get_icon("skip_forward", size=14), "Avançar 1 Frame (E)")
        frame_act.triggered.connect(self.step_video_frame)
        return menu

    def _show_video_more_menu(self) -> None:
        menu = self._build_video_more_menu()
        pos = self.btn_video_more.mapToGlobal(QtCore.QPoint(0, -menu.sizeHint().height() - 6))
        menu.exec(pos)

    # --- Video & VLC style features ---

    def toggle_play_pause(self) -> None:
        if self.player:
            if self.player.playbackState() == QtMultimedia.QMediaPlayer.PlaybackState.PlayingState:
                self.player.pause()
            else:
                self.player.play()

    def on_playback_state_changed(self, state) -> None:
        if state == QtMultimedia.QMediaPlayer.PlaybackState.PlayingState:
            self.play_btn.setIcon(get_icon("pause", color="#FFFFFF", size=14))
            self.play_btn.setToolTip("Pausar (Espaço)")
            self._inactivity_timer.start()
        else:
            self.play_btn.setIcon(get_icon("play", color="#FFFFFF", size=14))
            self.play_btn.setToolTip("Reproduzir (Espaço)")
            self._inactivity_timer.stop()
            self.video_controls.show()

    def _on_video_inactivity_timeout(self) -> None:
        if (
            self.stack.currentIndex() == 2
            and self.player
            and self.player.playbackState() == QtMultimedia.QMediaPlayer.PlaybackState.PlayingState
        ):
            if (
                self.video_controls.isVisible()
                and self.video_controls.rect().contains(
                    self.video_controls.mapFromGlobal(QtGui.QCursor.pos())
                )
            ):
                self._inactivity_timer.start()
                return
            self.video_controls.hide()

    def _wake_video_controls(self) -> None:
        if self.stack.currentIndex() == 2 and self._video_available:
            if self.video_controls.isHidden():
                self.video_controls.show()
            self._inactivity_timer.start()

    def _on_scrub_started(self) -> None:
        self._was_playing_before_scrub = bool(
            self.player
            and self.player.playbackState() == QtMultimedia.QMediaPlayer.PlaybackState.PlayingState
        )
        if self._was_playing_before_scrub and self.player:
            self.player.pause()

    def _on_scrub_finished(self) -> None:
        was_playing = self._was_playing_before_scrub
        self._was_playing_before_scrub = False
        if was_playing and self.player:
            self.player.play()

    def on_position_changed(self, position: int) -> None:
        if (
            self._ab_start_ms is not None
            and self._ab_end_ms is not None
            and position >= self._ab_end_ms
            and self.player is not None
        ):
            self.player.setPosition(self._ab_start_ms)
            position = self._ab_start_ms
        if not self.time_slider.isSliderDown():
            self.time_slider.setValue(position)
        if self.player:
            self.update_time_label(position, self.player.duration())

    def on_duration_changed(self, duration: int) -> None:
        self.time_slider.setRange(0, duration)
        if self.player:
            self.update_time_label(self.player.position(), duration)

    def set_position(self, position: int) -> None:
        if self.player:
            self.player.setPosition(position)
            self.update_time_label(position, self.player.duration())

    def update_time_label(self, pos_ms: int, dur_ms: int) -> None:
        if hasattr(self, "time_current_label"):
            self.time_current_label.setText(_format_ms_time(pos_ms))
        if hasattr(self, "time_total_label"):
            self.time_total_label.setText(_format_ms_time(dur_ms))

    def _clear_ab_loop(self, silent: bool = False) -> None:
        self._ab_start_ms = None
        self._ab_end_ms = None
        if hasattr(self, "btn_ab_loop"):
            self.btn_ab_loop.blockSignals(True)
            self.btn_ab_loop.setChecked(False)
            self.btn_ab_loop.setText("A–B")
            self.btn_ab_loop.blockSignals(False)
        if not silent:
            self.show_osd("Loop A–B desativado")

    def cycle_ab_loop(self) -> None:
        if self.stack.currentIndex() != 2:
            return
        cur_pos = self.player.position() if self.player else 0
        if self._ab_start_ms is None:
            self._ab_start_ms = cur_pos
            self._ab_end_ms = None
            self.btn_ab_loop.setChecked(True)
            self.btn_ab_loop.setText("A…")
            self.show_osd(f"Ponto A: {_format_ms_time(cur_pos)}")
        elif self._ab_end_ms is None:
            end_pos = cur_pos if cur_pos > self._ab_start_ms + 250 else (self._ab_start_ms + 2000)
            self._ab_end_ms = end_pos
            self.btn_ab_loop.setChecked(True)
            self.btn_ab_loop.setText("A–B")
            self.show_osd(f"Loop A–B: {_format_ms_time(self._ab_start_ms)} – {_format_ms_time(end_pos)}")
        else:
            self._clear_ab_loop(silent=False)

    def step_video_frame(self) -> None:
        if self.stack.currentIndex() != 2:
            return
        if self.player and self.player.playbackState() == QtMultimedia.QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        self.seek_relative(33)
        self.show_osd("Frame +33ms")

    def cycle_video_aspect_mode(self) -> None:
        if self.stack.currentIndex() != 2:
            return
        self._video_aspect_expand = not self._video_aspect_expand
        if self.video_widget is not None:
            self.video_widget.setAspectRatioMode(
                QtCore.Qt.AspectRatioMode.KeepAspectRatioByExpanding
                if self._video_aspect_expand
                else QtCore.Qt.AspectRatioMode.KeepAspectRatio
            )
        self.show_osd("Proporção: Preencher" if self._video_aspect_expand else "Proporção: Ajustar")

    def _grab_video_frame_image(self) -> QtGui.QImage | None:
        if self.player is not None:
            try:
                sink = self.player.videoSink()
                if sink is not None:
                    vf = sink.videoFrame()
                    if vf.isValid():
                        img = vf.toImage()
                        if not img.isNull():
                            return img
            except Exception:
                pass
        if self.video_widget is not None:
            pix = self.video_widget.grab()
            if not pix.isNull():
                return pix.toImage()
        return None

    def capture_video_snapshot(self) -> Path | None:
        if self.stack.currentIndex() != 2 or self._current_file_path is None:
            return None
        img = self._grab_video_frame_image()
        if img is None or img.isNull():
            self.show_osd("Sem quadro disponível para captura")
            return None

        pos_ms = self.player.position() if self.player else 0
        stem = self._current_file_path.stem
        parent_dir = self._current_file_path.parent
        candidate = (parent_dir / f"{stem}_snap_{pos_ms}.png").resolve()
        counter = 1
        while candidate.exists():
            candidate = (parent_dir / f"{stem}_snap_{pos_ms}_{counter}.png").resolve()
            counter += 1

        try:
            cur_root = (
                self._item_folder_root(self.items[self.current_index])
                if 0 <= self.current_index < len(self.items)
                else self.folder_root
            )
            validate_path_containment(candidate, cur_root)
        except Exception:
            self.show_osd("Destino de snapshot inválido")
            return None

        if img.save(str(candidate), "PNG"):
            self.curation_changed = True
            self.show_osd(f"Snapshot: {candidate.name}")
            return candidate
        return None

    def next_item(self) -> None:
        if not self.items:
            return
        if self._order_mgr.shuffle:
            nxt = self._order_mgr.next_index(self.current_index)
            if nxt is not None:
                self.current_index = nxt
                self.load_current_item()
            return
        if self.current_index < len(self.items) - 1:
            self.current_index += 1
            self.load_current_item()

    def prev_item(self) -> None:
        if not self.items:
            return
        if self._order_mgr.shuffle:
            prev = self._order_mgr.prev_index(self.current_index)
            if prev is not None:
                self.current_index = prev
                self.load_current_item()
            return
        if self.current_index > 0:
            self.current_index -= 1
            self.load_current_item()

    # --- GIF playback controls ---

    def _sync_gif_controls_state(self, current_frame: int = 0) -> None:
        fc = max(1, self.current_movie.frameCount()) if self.current_movie else 1
        cur = max(0, min(fc - 1, int(current_frame)))
        if hasattr(self, "gif_slider"):
            self.gif_slider.blockSignals(True)
            self.gif_slider.setRange(0, max(0, fc - 1))
            if not self.gif_slider.isSliderDown():
                self.gif_slider.setValue(cur)
            self.gif_slider.blockSignals(False)
        if hasattr(self, "gif_frame_label"):
            self.gif_frame_label.setText(f"{cur + 1} / {fc}")
        if hasattr(self, "gif_play_btn"):
            if self._gif_paused:
                self.gif_play_btn.setIcon(get_icon("play", color="#FFFFFF", size=14))
                self.gif_play_btn.setToolTip("Reproduzir (Espaço)")
            else:
                self.gif_play_btn.setIcon(get_icon("pause", color="#FFFFFF", size=14))
                self.gif_play_btn.setToolTip("Pausar (Espaço)")
        if hasattr(self, "gif_btn_speed"):
            self.gif_btn_speed.setText(f"{self._playback_rate:g}x")
        if hasattr(self, "gif_btn_loop"):
            self.gif_btn_loop.blockSignals(True)
            self.gif_btn_loop.setChecked(self._loop_enabled)
            self.gif_btn_loop.blockSignals(False)

    def toggle_gif_play_pause(self) -> None:
        if not self.current_movie:
            return
        self._gif_paused = not self._gif_paused
        self.current_movie.setPaused(self._gif_paused)
        if not self._gif_paused and self.current_movie.state() != QtGui.QMovie.MovieState.Running:
            self.current_movie.start()
        self._sync_gif_controls_state(max(0, self.current_movie.currentFrameNumber()))

    def _jump_movie_to_frame(self, target: int) -> int:
        if not self.current_movie:
            return 0
        fc = max(1, self.current_movie.frameCount())
        target = max(0, min(fc - 1, int(target)))
        if not self.current_movie.jumpToFrame(target) or self.current_movie.currentFrameNumber() != target:
            for _ in range(fc):
                if not self.current_movie.jumpToNextFrame():
                    break
                if self.current_movie.currentFrameNumber() == target:
                    break
        return max(0, self.current_movie.currentFrameNumber())

    def step_gif_frame(self, delta: int) -> None:
        if not self.current_movie:
            return
        self._gif_paused = True
        self.current_movie.setPaused(True)
        fc = max(1, self.current_movie.frameCount())
        cur = max(0, self.current_movie.currentFrameNumber())
        target = (cur + int(delta)) % fc
        if int(delta) == 1 and target == (cur + 1) % fc:
            self.current_movie.jumpToNextFrame()
            actual = max(0, self.current_movie.currentFrameNumber())
            if actual != target:
                actual = self._jump_movie_to_frame(target)
        else:
            actual = self._jump_movie_to_frame(target)
        self._sync_gif_controls_state(actual)

    def seek_gif_frame(self, frame_idx: int) -> None:
        if not self.current_movie:
            return
        actual = self._jump_movie_to_frame(frame_idx)
        self._sync_gif_controls_state(actual)

    def _on_gif_frame_changed(self, frame_num: int) -> None:
        if not self.current_movie:
            return
        fc = max(1, self.current_movie.frameCount())
        if self._slideshow_active and not self._gif_loop_completed:
            if fc <= 1 or (self._last_gif_frame > 0 and (frame_num < self._last_gif_frame or frame_num >= fc - 1)):
                self._gif_loop_completed = True
                self._maybe_advance_gif_slideshow()
        self._last_gif_frame = frame_num
        if not self._loop_enabled and not self._slideshow_active and fc > 1 and frame_num >= fc - 1 and not self._gif_paused:
            self._gif_paused = True
            self.current_movie.setPaused(True)
        self._sync_gif_controls_state(frame_num)

    def _toggle_maximize(self) -> None:
        backdrop = self.parentWidget()
        if not self.isWindow() and backdrop is not None and hasattr(backdrop, "toggle_maximize"):
            is_max = backdrop.toggle_maximize()
            if hasattr(self, "btn_win_max"):
                self.btn_win_max.setIcon(get_icon("restore" if is_max else "maximize", size=13))
            return
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()
        if hasattr(self, "btn_win_max"):
            self.btn_win_max.setIcon(get_icon("restore" if self.isMaximized() else "maximize", size=13))

    def _is_mouse_inside_viewer(self, watched) -> bool:
        try:
            if not self.isVisible():
                return False
            if isinstance(watched, QtWidgets.QWidget) and (watched is self or self.isAncestorOf(watched)):
                return True
            if isinstance(watched, QtGui.QWindow) and watched is self.windowHandle():
                return True
            local_pos = self.mapFromGlobal(QtGui.QCursor.pos())
            return self.rect().contains(local_pos)
        except RuntimeError:
            return False

    def eventFilter(self, watched, event) -> bool:
        etype = event.type()
        if etype in (QtCore.QEvent.Type.MouseMove, QtCore.QEvent.Type.HoverMove):
            stack = getattr(self, "stack", None)
            if (
                stack is not None
                and stack.currentIndex() == 2
                and self._video_available
                and self._is_mouse_inside_viewer(watched)
            ):
                self._wake_video_controls()
        elif etype == QtCore.QEvent.Type.Leave and watched is self:
            stack = getattr(self, "stack", None)
            if (
                stack is not None
                and stack.currentIndex() == 2
                and self.player is not None
                and self.player.playbackState() == QtMultimedia.QMediaPlayer.PlaybackState.PlayingState
                and not self.rect().contains(self.mapFromGlobal(QtGui.QCursor.pos()))
            ):
                self.video_controls.hide()

        if watched is getattr(self, "stack", None):
            if etype == QtCore.QEvent.Type.Resize:
                self._position_overlays()
        elif watched is getattr(self, "video_widget", None):
            if etype == QtCore.QEvent.Type.Wheel:
                delta = 0.05 if event.angleDelta().y() > 0 else -0.05
                self.adjust_volume(delta)
                event.accept()
                return True
            elif etype == QtCore.QEvent.Type.MouseButtonDblClick and event.button() == QtCore.Qt.MouseButton.LeftButton:
                self.toggle_fullscreen()
                return True
            elif etype == QtCore.QEvent.Type.MouseButtonPress and event.button() == QtCore.Qt.MouseButton.LeftButton:
                self._wake_video_controls()
                return True
            elif etype == QtCore.QEvent.Type.MouseButtonRelease and event.button() == QtCore.Qt.MouseButton.LeftButton:
                self.toggle_play_pause()
                return True
        elif watched is getattr(self, "gif_label", None):
            if etype == QtCore.QEvent.Type.MouseButtonPress and event.button() == QtCore.Qt.MouseButton.LeftButton:
                return True
            if etype == QtCore.QEvent.Type.MouseButtonRelease and event.button() == QtCore.Qt.MouseButton.LeftButton:
                self.toggle_gif_play_pause()
                return True
        elif watched is getattr(self, "top_bar", None):
            if etype == QtCore.QEvent.Type.MouseButtonPress and event.button() == QtCore.Qt.MouseButton.LeftButton:
                child = self.top_bar.childAt(event.position().toPoint())
                if not isinstance(child, QtWidgets.QAbstractButton):
                    backdrop = self.parentWidget()
                    if not self.isWindow() and backdrop is not None and hasattr(backdrop, "move_dialog_to"):
                        self._top_bar_drag_pos = event.globalPosition().toPoint() - self.pos()
                        return True
                    handle = self.windowHandle()
                    if handle and handle.startSystemMove():
                        return True
            elif etype == QtCore.QEvent.Type.MouseMove and (event.buttons() & QtCore.Qt.MouseButton.LeftButton):
                if self._top_bar_drag_pos is not None:
                    backdrop = self.parentWidget()
                    if not self.isWindow() and backdrop is not None and hasattr(backdrop, "move_dialog_to"):
                        backdrop.move_dialog_to(event.globalPosition().toPoint() - self._top_bar_drag_pos)
                        return True
            elif etype == QtCore.QEvent.Type.MouseButtonRelease:
                self._top_bar_drag_pos = None
            elif etype == QtCore.QEvent.Type.MouseButtonDblClick and event.button() == QtCore.Qt.MouseButton.LeftButton:
                child = self.top_bar.childAt(event.position().toPoint())
                if not isinstance(child, QtWidgets.QAbstractButton):
                    self._toggle_maximize()
                    return True
        return super().eventFilter(watched, event)

    def _setup_shortcuts(self) -> None:
        """Bind arrow keys and media/viewer shortcuts so they work regardless of child widget focus."""
        ctx = QtCore.Qt.ShortcutContext.WidgetWithChildrenShortcut
        self._sc_left = QtGui.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key.Key_Left), self, context=ctx)
        self._sc_left.activated.connect(self._on_left_arrow)

        self._sc_right = QtGui.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key.Key_Right), self, context=ctx)
        self._sc_right.activated.connect(self._on_right_arrow)

        self._sc_shift_left = QtGui.QShortcut(QtGui.QKeySequence("Shift+Left"), self, context=ctx)
        self._sc_shift_left.activated.connect(self.prev_item)

        self._sc_shift_right = QtGui.QShortcut(QtGui.QKeySequence("Shift+Right"), self, context=ctx)
        self._sc_shift_right.activated.connect(self.next_item)

        self._sc_ctrl_left = QtGui.QShortcut(QtGui.QKeySequence("Ctrl+Left"), self, context=ctx)
        self._sc_ctrl_left.activated.connect(lambda: self.seek_relative(-15000))

        self._sc_ctrl_right = QtGui.QShortcut(QtGui.QKeySequence("Ctrl+Right"), self, context=ctx)
        self._sc_ctrl_right.activated.connect(lambda: self.seek_relative(15000))

        self._sc_up = QtGui.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key.Key_Up), self, context=ctx)
        self._sc_up.activated.connect(lambda: self.adjust_volume(0.05))

        self._sc_down = QtGui.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key.Key_Down), self, context=ctx)
        self._sc_down.activated.connect(lambda: self.adjust_volume(-0.05))

        self._sc_space = QtGui.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key.Key_Space), self, context=ctx)
        self._sc_space.activated.connect(self._on_space_pressed)

        self._sc_pgup = QtGui.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key.Key_PageUp), self, context=ctx)
        self._sc_pgup.activated.connect(self.prev_item)

        self._sc_pgdn = QtGui.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key.Key_PageDown), self, context=ctx)
        self._sc_pgdn.activated.connect(self.next_item)

        self._sc_l = QtGui.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key.Key_L), self, context=ctx)
        self._sc_l.activated.connect(lambda: self.set_loop_enabled(not self._loop_enabled))

        self._sc_m = QtGui.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key.Key_M), self, context=ctx)
        self._sc_m.activated.connect(lambda: self.toggle_mute() if self.stack.currentIndex() == 2 else None)

        self._sc_bracket_l = QtGui.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key.Key_BracketLeft), self, context=ctx)
        self._sc_bracket_l.activated.connect(lambda: self.step_playback_rate(-1) if self.stack.currentIndex() in (1, 2) else None)

        self._sc_bracket_r = QtGui.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key.Key_BracketRight), self, context=ctx)
        self._sc_bracket_r.activated.connect(lambda: self.step_playback_rate(1) if self.stack.currentIndex() in (1, 2) else None)

        self._sc_comma = QtGui.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key.Key_Comma), self, context=ctx)
        self._sc_comma.activated.connect(lambda: self._on_step_fine(-1))

        self._sc_period = QtGui.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key.Key_Period), self, context=ctx)
        self._sc_period.activated.connect(lambda: self._on_step_fine(1))

        # Windows Photos shortcuts
        self._sc_ctrl_r = QtGui.QShortcut(QtGui.QKeySequence("Ctrl+R"), self, context=ctx)
        self._sc_ctrl_r.activated.connect(lambda: self.rotate_image(90))

        self._sc_alt_r = QtGui.QShortcut(QtGui.QKeySequence("Alt+R"), self, context=ctx)
        self._sc_alt_r.activated.connect(lambda: self.rotate_image(-90))

        self._sc_h = QtGui.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key.Key_H), self, context=ctx)
        self._sc_h.activated.connect(self.flip_image_horizontal)

        self._sc_ctrl_plus = QtGui.QShortcut(QtGui.QKeySequence("Ctrl++"), self, context=ctx)
        self._sc_ctrl_plus.activated.connect(self.image_view.zoom_in)

        self._sc_ctrl_eq = QtGui.QShortcut(QtGui.QKeySequence("Ctrl+="), self, context=ctx)
        self._sc_ctrl_eq.activated.connect(self.image_view.zoom_in)

        self._sc_ctrl_minus = QtGui.QShortcut(QtGui.QKeySequence("Ctrl+-"), self, context=ctx)
        self._sc_ctrl_minus.activated.connect(self.image_view.zoom_out)

        self._sc_ctrl_0 = QtGui.QShortcut(QtGui.QKeySequence("Ctrl+0"), self, context=ctx)
        self._sc_ctrl_0.activated.connect(self.fit_zoom)

        self._sc_ctrl_1 = QtGui.QShortcut(QtGui.QKeySequence("Ctrl+1"), self, context=ctx)
        self._sc_ctrl_1.activated.connect(self.set_actual_size)

        self._sc_f5 = QtGui.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key.Key_F5), self, context=ctx)
        self._sc_f5.activated.connect(lambda: self.toggle_slideshow())

        self._sc_s_shuffle = QtGui.QShortcut(QtGui.QKeySequence("S"), self, context=ctx)
        self._sc_s_shuffle.activated.connect(lambda: self.toggle_shuffle())

        self._sc_r_repeat = QtGui.QShortcut(QtGui.QKeySequence("R"), self, context=ctx)
        self._sc_r_repeat.activated.connect(lambda: self.toggle_slideshow_repeat())

        self._sc_i = QtGui.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key.Key_I), self, context=ctx)
        self._sc_i.activated.connect(lambda: self.toggle_info_drawer())

        self._sc_b = QtGui.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key.Key_B), self, context=ctx)
        self._sc_b.activated.connect(lambda: self.toggle_filmstrip())

        self._sc_ctrl_c = QtGui.QShortcut(QtGui.QKeySequence("Ctrl+C"), self, context=ctx)
        self._sc_ctrl_c.activated.connect(self.copy_current_media)

        self._sc_del = QtGui.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key.Key_Delete), self, context=ctx)
        self._sc_del.activated.connect(lambda: self.delete_current_item(confirm=True))

        self._sc_f11 = QtGui.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key.Key_F11), self, context=ctx)
        self._sc_f11.activated.connect(lambda: self.toggle_fullscreen())

        # VLC extra shortcuts
        self._sc_a = QtGui.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key.Key_A), self, context=ctx)
        self._sc_a.activated.connect(self.cycle_ab_loop)

        self._sc_shift_s = QtGui.QShortcut(QtGui.QKeySequence("Shift+S"), self, context=ctx)
        self._sc_shift_s.activated.connect(self.capture_video_snapshot)

        self._sc_e = QtGui.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key.Key_E), self, context=ctx)
        self._sc_e.activated.connect(self.step_video_frame)

        self._sc_v = QtGui.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key.Key_V), self, context=ctx)
        self._sc_v.activated.connect(self.cycle_video_aspect_mode)

        self._sc_digits: list[QtGui.QShortcut] = []
        for digit in range(10):
            sc = QtGui.QShortcut(QtGui.QKeySequence(str(digit)), self, context=ctx)
            sc.activated.connect(lambda d=digit: self.seek_percent(d / 10.0))
            self._sc_digits.append(sc)

        self._sc_esc = QtGui.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key.Key_Escape), self, context=ctx)
        self._sc_esc.activated.connect(self._on_escape_pressed)

    def _on_escape_pressed(self) -> None:
        if self._is_fullscreen:
            self.toggle_fullscreen(False)
        else:
            self.close()

    def _on_left_arrow(self) -> None:
        if self.stack.currentIndex() == 2 and self.player:
            self.seek_relative(-5000)
        else:
            self.prev_item()

    def _on_right_arrow(self) -> None:
        if self.stack.currentIndex() == 2 and self.player:
            self.seek_relative(5000)
        else:
            self.next_item()

    def _on_space_pressed(self) -> None:
        idx = self.stack.currentIndex()
        if idx == 2:
            self.toggle_play_pause()
        elif idx == 1:
            self.toggle_gif_play_pause()

    def _on_step_fine(self, delta: int) -> None:
        idx = self.stack.currentIndex()
        if idx == 1:
            self.step_gif_frame(delta)
        elif idx == 2:
            self.seek_relative(1000 * int(delta))

    def seek_percent(self, pct: float) -> None:
        pct = max(0.0, min(0.99, float(pct)))
        idx = self.stack.currentIndex()
        if idx == 2 and self.player:
            dur = self.player.duration()
            if dur > 0:
                self.set_position(int(round(dur * pct)))
                self.show_osd(f"{int(round(pct * 100))}%")
        elif idx == 1 and self.current_movie:
            fc = max(1, self.current_movie.frameCount())
            target = int(round((fc - 1) * pct))
            self.seek_gif_frame(target)

    def seek_relative(self, delta_ms: int) -> None:
        if not self.player:
            return
        dur = self.player.duration()
        new_pos = max(0, self.player.position() + delta_ms)
        if dur > 0:
            new_pos = min(dur, new_pos)
        self.player.setPosition(new_pos)
        if not self.time_slider.isSliderDown():
            self.time_slider.setValue(new_pos)
        self.update_time_label(new_pos, dur)
        sign = "+" if delta_ms >= 0 else ""
        self.show_osd(f"{sign}{delta_ms // 1000}s")

    def adjust_volume(self, delta: float) -> None:
        if self.stack.currentIndex() != 2:
            return
        new_vol = max(0.0, min(1.0, round(self._volume + delta, 2)))
        self._muted = False
        self.set_volume(new_vol)
        self.show_osd(f"Volume: {int(round(new_vol * 100))}%")

    def _persist_audio_state(self) -> None:
        if self._config is not None and hasattr(self._config, "set_player_audio"):
            self._config.set_player_audio(self._volume, self._muted)

    def set_volume(self, vol: float, persist: bool = True) -> None:
        self._volume = max(0.0, min(1.0, float(vol)))
        if self.audio_output:
            self.audio_output.setVolume(self._volume)
            self.audio_output.setMuted(self._muted)
        pct = int(round(self._volume * 100))
        if hasattr(self, "volume_slider"):
            self.volume_slider.blockSignals(True)
            self.volume_slider.setValue(pct)
            self.volume_slider.blockSignals(False)
        if hasattr(self, "volume_label"):
            self.volume_label.setText(f"{pct}%")
        if hasattr(self, "btn_mute"):
            self.btn_mute.setIcon(get_icon("volume_off" if (self._muted or pct == 0) else "volume_on", size=15))
        if persist:
            self._persist_audio_state()

    def _on_volume_slider_changed(self, value: int) -> None:
        self._muted = value == 0
        self.set_volume(value / 100.0)

    def toggle_mute(self) -> None:
        self._muted = not self._muted
        if self.audio_output:
            self.audio_output.setMuted(self._muted)
        if hasattr(self, "btn_mute"):
            self.btn_mute.setIcon(get_icon("volume_off" if self._muted else "volume_on", size=15))
        self._persist_audio_state()
        self.show_osd("Sem áudio" if self._muted else f"Volume: {int(round(self._volume * 100))}%")

    def set_playback_rate(self, rate: float) -> None:
        self._playback_rate = float(rate)
        rate_txt = f"{self._playback_rate:g}x"
        if hasattr(self, "btn_speed"):
            self.btn_speed.setText(rate_txt)
        if hasattr(self, "gif_btn_speed"):
            self.gif_btn_speed.setText(rate_txt)
        if self.player:
            self.player.setPlaybackRate(self._playback_rate)
        if self.current_movie:
            self.current_movie.setSpeed(int(round(self._playback_rate * 100)))
        self.show_osd(f"Velocidade: {rate_txt}")

    def cycle_playback_rate(self) -> None:
        rates = (1.0, 1.25, 1.5, 2.0, 0.5, 0.75)
        try:
            idx = rates.index(self._playback_rate)
            next_rate = rates[(idx + 1) % len(rates)]
        except ValueError:
            next_rate = 1.0
        self.set_playback_rate(next_rate)

    def step_playback_rate(self, delta: int) -> None:
        rates = (0.5, 0.75, 1.0, 1.25, 1.5, 2.0)
        try:
            idx = rates.index(self._playback_rate)
        except ValueError:
            idx = 2
        nxt_idx = max(0, min(len(rates) - 1, idx + int(delta)))
        self.set_playback_rate(rates[nxt_idx])

    def set_loop_enabled(self, enabled: bool) -> None:
        self._loop_enabled = bool(enabled)
        for btn_name in ("btn_loop", "gif_btn_loop"):
            btn = getattr(self, btn_name, None)
            if btn is not None:
                btn.blockSignals(True)
                btn.setChecked(self._loop_enabled)
                btn.blockSignals(False)
        if self.player:
            self.player.setLoops(
                QtMultimedia.QMediaPlayer.Loops.Infinite
                if self._loop_enabled
                else QtMultimedia.QMediaPlayer.Loops.Once
            )
        self.show_osd("Loop ativado" if self._loop_enabled else "Loop desativado")

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        key = event.key()
        mods = event.modifiers()
        if key == QtCore.Qt.Key.Key_Right:
            if mods & QtCore.Qt.KeyboardModifier.ControlModifier:
                self.seek_relative(15000)
            elif mods & QtCore.Qt.KeyboardModifier.ShiftModifier:
                self.next_item()
            else:
                self._on_right_arrow()
        elif key == QtCore.Qt.Key.Key_Left:
            if mods & QtCore.Qt.KeyboardModifier.ControlModifier:
                self.seek_relative(-15000)
            elif mods & QtCore.Qt.KeyboardModifier.ShiftModifier:
                self.prev_item()
            else:
                self._on_left_arrow()
        elif key == QtCore.Qt.Key.Key_Up:
            self.adjust_volume(0.05)
        elif key == QtCore.Qt.Key.Key_Down:
            self.adjust_volume(-0.05)
        elif key == QtCore.Qt.Key.Key_Space:
            self._on_space_pressed()
        elif key == QtCore.Qt.Key.Key_L:
            self.set_loop_enabled(not self._loop_enabled)
        elif key == QtCore.Qt.Key.Key_M and self.stack.currentIndex() == 2:
            self.toggle_mute()
        elif key == QtCore.Qt.Key.Key_BracketLeft and self.stack.currentIndex() in (1, 2):
            self.step_playback_rate(-1)
        elif key == QtCore.Qt.Key.Key_BracketRight and self.stack.currentIndex() in (1, 2):
            self.step_playback_rate(1)
        elif key == QtCore.Qt.Key.Key_Comma:
            self._on_step_fine(-1)
        elif key == QtCore.Qt.Key.Key_Period:
            self._on_step_fine(1)
        elif key == QtCore.Qt.Key.Key_F:
            self.toggle_current_favorite()
        elif key == QtCore.Qt.Key.Key_T:
            self.edit_current_tags()
        elif key == QtCore.Qt.Key.Key_I:
            self.toggle_info_drawer()
        elif key == QtCore.Qt.Key.Key_B:
            self.toggle_filmstrip()
        elif key == QtCore.Qt.Key.Key_F5:
            self.toggle_slideshow()
        elif key == QtCore.Qt.Key.Key_F11:
            self.toggle_fullscreen()
        elif key == QtCore.Qt.Key.Key_H:
            self.flip_image_horizontal()
        elif key == QtCore.Qt.Key.Key_R and (mods & QtCore.Qt.KeyboardModifier.ControlModifier):
            self.rotate_image(90)
        elif key == QtCore.Qt.Key.Key_R and (mods & QtCore.Qt.KeyboardModifier.AltModifier):
            self.rotate_image(-90)
        elif key == QtCore.Qt.Key.Key_C and (mods & QtCore.Qt.KeyboardModifier.ControlModifier):
            self.copy_current_media()
        elif key == QtCore.Qt.Key.Key_0 and (mods & QtCore.Qt.KeyboardModifier.ControlModifier):
            self.fit_zoom()
        elif key == QtCore.Qt.Key.Key_1 and (mods & QtCore.Qt.KeyboardModifier.ControlModifier):
            self.set_actual_size()
        elif key in (QtCore.Qt.Key.Key_Plus, QtCore.Qt.Key.Key_Equal) and (mods & QtCore.Qt.KeyboardModifier.ControlModifier):
            self.image_view.zoom_in()
        elif key == QtCore.Qt.Key.Key_Minus and (mods & QtCore.Qt.KeyboardModifier.ControlModifier):
            self.image_view.zoom_out()
        elif key == QtCore.Qt.Key.Key_Delete:
            self.delete_current_item(confirm=True)
        elif key == QtCore.Qt.Key.Key_A:
            self.cycle_ab_loop()
        elif key == QtCore.Qt.Key.Key_S and (mods & QtCore.Qt.KeyboardModifier.ShiftModifier):
            self.capture_video_snapshot()
        elif key == QtCore.Qt.Key.Key_S and not mods:
            self.toggle_shuffle()
        elif key == QtCore.Qt.Key.Key_R and not mods:
            self.toggle_slideshow_repeat()
        elif key == QtCore.Qt.Key.Key_E:
            self.step_video_frame()
        elif key == QtCore.Qt.Key.Key_V:
            self.cycle_video_aspect_mode()
        elif key == QtCore.Qt.Key.Key_Escape:
            self._on_escape_pressed()
        else:
            super().keyPressEvent(event)

    def _sync_curation_buttons(self) -> None:
        if not self.items or not (0 <= self.current_index < len(self.items)):
            return
        item = self.items[self.current_index]
        is_fav = bool(item.get("is_favorite", 0))
        if hasattr(self, "btn_favorite"):
            self.btn_favorite.blockSignals(True)
            self.btn_favorite.setChecked(is_fav)
            self.btn_favorite.setIcon(
                get_icon("star_filled", color="#FFD60A", size=16) if is_fav else get_icon("star", size=16)
            )
            self.btn_favorite.blockSignals(False)
        if hasattr(self, "btn_tags"):
            tags_list = normalize_tags(item.get("tags", ""))
            is_wide = self.width() >= 960
            if is_wide:
                self.btn_tags.setText(f"Tags ({len(tags_list)})" if tags_list else "Tags")
            else:
                self.btn_tags.setText(str(len(tags_list)) if tags_list else "")
            self.btn_tags.setToolTip(
                f"Tags: {', '.join(tags_list)} (T)" if tags_list else "Editar Tags (T)"
            )

    def toggle_current_favorite(self) -> None:
        if not self.items or not (0 <= self.current_index < len(self.items)):
            return
        item = self.items[self.current_index]
        new_state = not bool(item.get("is_favorite", 0))
        item["is_favorite"] = 1 if new_state else 0
        key = item.get("archive_key")
        db = self._item_folder_db(item)
        if db is not None and key:
            db.set_favorite(key, new_state)
        self.curation_changed = True
        self._sync_curation_buttons()
        self._sync_info_drawer()

    def edit_current_tags(self) -> None:
        if not self.items or not (0 <= self.current_index < len(self.items)):
            return
        item = self.items[self.current_index]
        cur_tags = ", ".join(normalize_tags(item.get("tags", "")))
        text, ok = QtWidgets.QInputDialog.getText(
            self,
            "Editar Tags",
            "Informe as tags separadas por vírgula:",
            text=cur_tags,
        )
        if not ok:
            return
        norm = normalize_tags(text)
        item["tags"] = ",".join(norm)
        key = item.get("archive_key")
        db = self._item_folder_db(item)
        if db is not None and key:
            db.set_tags(key, norm)
        self.curation_changed = True
        self._sync_curation_buttons()
        self._sync_info_drawer()

    def _on_drawer_tag_clicked(self, tag: str) -> None:
        clean = str(tag or "").strip().lstrip("#")
        if not clean:
            return
        self.tag_search_requested.emit(clean)
        self.accept()

    def exec(self) -> int:
        return run_non_modal_dialog(self)

    def closeEvent(self, event) -> None:
        if self._is_fullscreen and not self.isWindow():
            self._is_fullscreen = False
            backdrop = self.parentWidget()
            if backdrop is not None and hasattr(backdrop, "set_fullscreen_fill"):
                backdrop.set_fullscreen_fill(False)
            host = self.window()
            if host is not None and not self._host_prev_fullscreen:
                if self._host_prev_maximized:
                    host.showMaximized()
                else:
                    host.showNormal()
        self._persist_audio_state()
        self._slideshow_timer.stop()
        self._gif_safety_timer.stop()
        self._inactivity_timer.stop()
        if self._app_filter_installed:
            app = QtWidgets.QApplication.instance()
            if app is not None:
                app.removeEventFilter(self)
            self._app_filter_installed = False
        if self.player:
            self.player.stop()
        if self.current_movie:
            self.current_movie.stop()
        super().closeEvent(event)

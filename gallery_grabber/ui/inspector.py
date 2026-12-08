"""
Right-side inspector panel: folder stats, count by extension, cooldown settings, sources, and mini-CMD log.
"""

from datetime import datetime
from pathlib import Path
from PySide6 import QtCore, QtGui, QtWidgets, QtMultimedia, QtMultimediaWidgets
from gallery_grabber.core.database import normalize_tags
from gallery_grabber.core.downloader import validate_url
from gallery_grabber.core.folder import GalleryFolder
from gallery_grabber.core.i18n import tr
from gallery_grabber.core.gdl_bootstrap import (
    any_url_is_twitter_account,
    any_url_supports_chapter_organization,
)
from gallery_grabber.core.thumbnails import get_thumb_filename, generate_video_thumbnail
from gallery_grabber.ui.icons import get_icon, get_pixmap
from gallery_grabber.ui.media_viewer import SeekableVideoSlider
from gallery_grabber.ui.new_folder import CooldownComboBox, OrganizationComboBox
from gallery_grabber.ui.theme import get_accent_color, is_dark_theme
from gallery_grabber.ui.twitter_options import TwitterOptionsWidget


def format_bytes(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    elif size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    elif size < 1024 * 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MB"
    else:
        return f"{size / (1024 * 1024 * 1024):.2f} GB"


PLAYBACK_RATES = (1.0, 1.25, 1.5, 2.0, 0.5, 0.75)


class MiniMediaPreviewWidget(QtWidgets.QFrame):
    """Compact media previewer inside the Inspector: Folder icon, Image, GIF autoplay, and Video player."""

    expand_requested = QtCore.Signal(dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("miniPreviewCard")
        self.setFixedHeight(74)

        self._mode: str = "folder"
        self._current_item: dict | None = None
        self._current_file_path: Path | None = None
        self._current_pixmap: QtGui.QPixmap | None = None
        self._current_movie: QtGui.QMovie | None = None
        self._folder_title: str = "Nenhuma pasta selecionada"
        self._folder_subtitle: str = ""

        self._player: QtMultimedia.QMediaPlayer | None = None
        self._audio_output: QtMultimedia.QAudioOutput | None = None
        self._video_widget: QtMultimediaWidgets.QVideoWidget | None = None
        self._video_initialized: bool = False
        self._video_available: bool = False
        self._muted: bool = False
        self._playback_rate: float = 1.0
        self._loop_enabled: bool = True
        self._was_playing_before_scrub: bool = False

        self.setup_ui()
        self.show_folder("Biblioteca", "Selecione uma pasta ou mídia")

    def setup_ui(self) -> None:
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Top content stack: folder header (compact), media canvas, or live QVideoWidget
        self.display_stack = QtWidgets.QStackedWidget(self)

        # Compact Horizontal Folder Header Page
        self.folder_header_page = QtWidgets.QWidget(self.display_stack)
        fh_layout = QtWidgets.QHBoxLayout(self.folder_header_page)
        fh_layout.setContentsMargins(12, 10, 12, 10)
        fh_layout.setSpacing(12)

        self.folder_icon_badge = QtWidgets.QFrame(self.folder_header_page)
        self.folder_icon_badge.setObjectName("heroIconBadge")
        self.folder_icon_badge.setFixedSize(44, 44)
        badge_layout = QtWidgets.QVBoxLayout(self.folder_icon_badge)
        badge_layout.setContentsMargins(0, 0, 0, 0)
        badge_layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)

        self.folder_badge_icon = QtWidgets.QLabel(self.folder_icon_badge)
        self.folder_badge_icon.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        badge_layout.addWidget(self.folder_badge_icon)
        fh_layout.addWidget(self.folder_icon_badge)

        fh_text = QtWidgets.QVBoxLayout()
        fh_text.setContentsMargins(0, 0, 0, 0)
        fh_text.setSpacing(2)
        fh_text.setAlignment(QtCore.Qt.AlignmentFlag.AlignVCenter)

        self.folder_title_lbl = QtWidgets.QLabel("", self.folder_header_page)
        self.folder_title_lbl.setObjectName("cardTitle")
        self.folder_title_lbl.setWordWrap(False)
        fh_text.addWidget(self.folder_title_lbl)

        self.folder_sub_lbl = QtWidgets.QLabel("", self.folder_header_page)
        self.folder_sub_lbl.setObjectName("subMutedLabel")
        self.folder_sub_lbl.setWordWrap(False)
        fh_text.addWidget(self.folder_sub_lbl)

        fh_layout.addLayout(fh_text, stretch=1)
        self.display_stack.addWidget(self.folder_header_page)

        # Visual Canvas Page (Image, GIF, Video Thumbnail)
        self.canvas_page = QtWidgets.QWidget(self.display_stack)
        canvas_layout = QtWidgets.QVBoxLayout(self.canvas_page)
        canvas_layout.setContentsMargins(10, 10, 10, 8)
        canvas_layout.setSpacing(4)
        canvas_layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)

        self.media_label = QtWidgets.QLabel(self.canvas_page)
        self.media_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.media_label.setMinimumHeight(120)
        self.media_label.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Expanding,
        )
        canvas_layout.addWidget(self.media_label, stretch=1)

        self.caption_label = QtWidgets.QLabel("", self.canvas_page)
        self.caption_label.setObjectName("cardTitle")
        self.caption_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.caption_label.setWordWrap(False)
        canvas_layout.addWidget(self.caption_label)

        self.subcaption_label = QtWidgets.QLabel("", self.canvas_page)
        self.subcaption_label.setObjectName("subMutedLabel")
        self.subcaption_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        canvas_layout.addWidget(self.subcaption_label)

        # Overlay buttons inside canvas_page (Expand + Video Center Play)
        self.btn_expand = QtWidgets.QPushButton(self.canvas_page)
        self.btn_expand.setIcon(get_icon("maximize_2", size=14))
        self.btn_expand.setObjectName("iconButton")
        self.btn_expand.setFixedSize(26, 26)
        self.btn_expand.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_expand.setToolTip("Abrir no visualizador completo")
        self.btn_expand.clicked.connect(self._on_expand_clicked)
        self.btn_expand.setVisible(False)

        self.btn_overlay_play = QtWidgets.QPushButton(self.canvas_page)
        self.btn_overlay_play.setIcon(get_icon("play", color="#FFFFFF", size=20))
        self.btn_overlay_play.setFixedSize(46, 46)
        self.btn_overlay_play.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_overlay_play.setToolTip("Reproduzir vídeo aqui")
        self.btn_overlay_play.setStyleSheet(
            "QPushButton { background-color: rgba(15, 17, 23, 0.78); "
            "border: 2px solid rgba(255, 255, 255, 0.85); border-radius: 23px; padding-left: 2px; }"
            "QPushButton:hover { background-color: rgba(10, 132, 255, 0.92); }"
        )
        self.btn_overlay_play.clicked.connect(self.play_video)
        self.btn_overlay_play.setVisible(False)

        self.display_stack.addWidget(self.canvas_page)
        layout.addWidget(self.display_stack, stretch=1)

        # Bottom Video Controls Bar (shown only when a video is selected)
        self.video_controls = QtWidgets.QFrame(self)
        self.video_controls.setObjectName("miniVideoControls")
        self.video_controls.setFixedHeight(36)
        vc_layout = QtWidgets.QHBoxLayout(self.video_controls)
        vc_layout.setContentsMargins(8, 0, 8, 0)
        vc_layout.setSpacing(6)

        self.btn_play_pause = QtWidgets.QPushButton(self.video_controls)
        self.btn_play_pause.setIcon(get_icon("play", size=14))
        self.btn_play_pause.setObjectName("iconButton")
        self.btn_play_pause.setFixedSize(26, 26)
        self.btn_play_pause.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_play_pause.setToolTip("Play / Pausar")
        self.btn_play_pause.clicked.connect(self.toggle_play_pause)
        vc_layout.addWidget(self.btn_play_pause)

        self.time_slider = SeekableVideoSlider(QtCore.Qt.Orientation.Horizontal, self.video_controls)
        self.time_slider.setRange(0, 0)
        self.time_slider.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.time_slider.sliderPressed.connect(self._on_scrub_started)
        self.time_slider.seek_requested.connect(self._set_position)
        self.time_slider.sliderReleased.connect(self._on_scrub_finished)
        vc_layout.addWidget(self.time_slider, stretch=1)

        self.lbl_time = QtWidgets.QLabel("00:00", self.video_controls)
        self.lbl_time.setObjectName("subMutedLabel")
        vc_layout.addWidget(self.lbl_time)

        self.btn_speed = QtWidgets.QPushButton("1x", self.video_controls)
        self.btn_speed.setObjectName("iconButton")
        self.btn_speed.setFixedSize(40, 26)
        self.btn_speed.setStyleSheet("font-size: 11px; font-weight: 600;")
        self.btn_speed.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_speed.setToolTip("Velocidade de reprodução (clique para alternar)")
        self.btn_speed.clicked.connect(self.cycle_playback_rate)
        vc_layout.addWidget(self.btn_speed)

        self.btn_loop = QtWidgets.QPushButton(self.video_controls)
        self.btn_loop.setIcon(get_icon("repeat", size=13))
        self.btn_loop.setObjectName("iconButton")
        self.btn_loop.setFixedSize(26, 26)
        self.btn_loop.setCheckable(True)
        self.btn_loop.setChecked(True)
        self.btn_loop.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_loop.setToolTip("Repetir vídeo (Loop)")
        self.btn_loop.toggled.connect(self.set_loop_enabled)
        vc_layout.addWidget(self.btn_loop)

        self.btn_mute = QtWidgets.QPushButton(self.video_controls)
        self.btn_mute.setIcon(get_icon("volume_on", size=14))
        self.btn_mute.setObjectName("iconButton")
        self.btn_mute.setFixedSize(26, 26)
        self.btn_mute.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_mute.setToolTip("Silenciar / Ativar áudio")
        self.btn_mute.clicked.connect(self.toggle_mute)
        vc_layout.addWidget(self.btn_mute)

        self.btn_vc_expand = QtWidgets.QPushButton(self.video_controls)
        self.btn_vc_expand.setIcon(get_icon("maximize_2", size=13))
        self.btn_vc_expand.setObjectName("iconButton")
        self.btn_vc_expand.setFixedSize(26, 26)
        self.btn_vc_expand.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_vc_expand.setToolTip("Abrir em tela cheia")
        self.btn_vc_expand.clicked.connect(self._on_expand_clicked)
        vc_layout.addWidget(self.btn_vc_expand)

        self.video_controls.setVisible(False)
        layout.addWidget(self.video_controls)

    def _position_overlays(self) -> None:
        cw = self.canvas_page.width()
        ch = self.canvas_page.height()
        self.btn_expand.move(max(4, cw - self.btn_expand.width() - 6), 6)
        self.btn_expand.raise_()
        if self.btn_overlay_play.isVisible():
            ml_geo = self.media_label.geometry()
            px = ml_geo.x() + (ml_geo.width() - self.btn_overlay_play.width()) // 2
            py = ml_geo.y() + (ml_geo.height() - self.btn_overlay_play.height()) // 2
            self.btn_overlay_play.move(max(0, px), max(0, py))
            self.btn_overlay_play.raise_()

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._position_overlays()
        if self._mode == "image" and self._current_pixmap:
            self._render_scaled_pixmap()

    def mouseDoubleClickEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._current_item and self._mode in {"image", "gif", "video"}:
            self.expand_requested.emit(self._current_item)
        super().mouseDoubleClickEvent(event)

    def stop_playback(self) -> None:
        self._was_playing_before_scrub = False
        if hasattr(self, "time_slider"):
            self.time_slider.setSliderDown(False)
        if self._player:
            self._player.stop()
        if self._current_movie:
            self._current_movie.stop()
            self.media_label.setMovie(None)
            self._current_movie = None

    def show_folder(self, title: str, subtitle: str = "") -> None:
        self.stop_playback()
        self._mode = "folder"
        self._current_item = None
        self._current_file_path = None
        self._current_pixmap = None
        self._folder_title = title
        self._folder_subtitle = subtitle

        self.setFixedHeight(74)
        self.display_stack.setCurrentWidget(self.folder_header_page)
        self.video_controls.setVisible(False)
        self.btn_expand.setVisible(False)
        self.btn_overlay_play.setVisible(False)

        accent = get_accent_color()
        self.folder_badge_icon.setPixmap(get_pixmap("folder", color=accent, size=22))
        self.folder_title_lbl.setText(self._elide(title, 28))
        self.folder_title_lbl.setToolTip(title)
        self.folder_sub_lbl.setText(subtitle or "Selecione uma pasta ou mídia")

        self.media_label.setPixmap(get_pixmap("folder", color=accent, size=54))
        self.caption_label.setVisible(True)
        self.caption_label.setText(self._elide(title, 34))
        self.subcaption_label.setVisible(bool(subtitle))
        self.subcaption_label.setText(subtitle)

    def show_media(self, item: dict, folder_root: Path, thumbs_dir: Path | None = None) -> None:
        self.stop_playback()
        self.setFixedHeight(220)
        self._current_item = item
        filename = item.get("filename", "")
        rel_path = item.get("relative_path", filename)
        file_path = (Path(folder_root) / rel_path).resolve()
        self._current_file_path = file_path
        media_type = item.get("media_type", "image")

        self.display_stack.setCurrentWidget(self.canvas_page)
        self.caption_label.setVisible(True)
        self.caption_label.setText(self._elide(filename, 34))
        self.subcaption_label.setVisible(False)

        if not file_path.exists():
            self._mode = "folder"
            self.video_controls.setVisible(False)
            self.btn_expand.setVisible(False)
            self.btn_overlay_play.setVisible(False)
            self.media_label.setPixmap(get_pixmap("eye", size=36))
            self.subcaption_label.setVisible(True)
            self.subcaption_label.setText("Arquivo não encontrado")
            return

        if media_type == "gif":
            self._mode = "gif"
            self.video_controls.setVisible(False)
            self.btn_overlay_play.setVisible(False)
            self.btn_expand.setVisible(True)

            movie = QtGui.QMovie(str(file_path))
            movie.jumpToFrame(0)
            orig = movie.currentImage().size()
            box_w = max(160, self.width() - 24)
            box_h = 152
            if orig.isValid() and not orig.isEmpty():
                scaled = orig.scaled(box_w, box_h, QtCore.Qt.AspectRatioMode.KeepAspectRatio)
                movie.setScaledSize(scaled)
            self._current_movie = movie
            self.media_label.setMovie(movie)
            movie.start()
        elif media_type == "video":
            self._mode = "video"
            self.btn_expand.setVisible(False)
            self.video_controls.setVisible(True)
            self.time_slider.setRange(0, 0)
            self.time_slider.setValue(0)
            self.lbl_time.setText("00:00")
            self.btn_play_pause.setIcon(get_icon("play", size=14))

            # Load or generate cached video thumbnail if present
            pix: QtGui.QPixmap | None = None
            if thumbs_dir:
                thumb_path = Path(thumbs_dir) / get_thumb_filename(item.get("archive_key", rel_path), filename)
                if not thumb_path.exists():
                    generate_video_thumbnail(file_path, thumb_path)
                if thumb_path.exists():
                    loaded = QtGui.QPixmap(str(thumb_path))
                    if not loaded.isNull():
                        pix = loaded

            self._current_pixmap = pix
            if pix:
                self._render_scaled_pixmap(max_h=126)
            else:
                self.media_label.setPixmap(get_pixmap("video", color="#818cf8", size=48))
            self.btn_overlay_play.setVisible(True)
        else:
            self._mode = "image"
            self.video_controls.setVisible(False)
            self.btn_overlay_play.setVisible(False)
            self.btn_expand.setVisible(True)

            reader = QtGui.QImageReader(str(file_path))
            reader.setAutoTransform(True)
            img = reader.read()
            if not img.isNull():
                self._current_pixmap = QtGui.QPixmap.fromImage(img)
                self._render_scaled_pixmap()
            else:
                self._current_pixmap = None
                self.media_label.setPixmap(get_pixmap("eye", size=36))

        QtCore.QTimer.singleShot(0, self._position_overlays)

    def _render_scaled_pixmap(self, max_h: int = 152) -> None:
        if not self._current_pixmap or self._current_pixmap.isNull():
            return
        w = max(160, self.width() - 24)
        h = max(100, min(max_h, self.media_label.height() or max_h))
        scaled = self._current_pixmap.scaled(
            w, h,
            QtCore.Qt.AspectRatioMode.KeepAspectRatio,
            QtCore.Qt.TransformationMode.SmoothTransformation,
        )
        self.media_label.setPixmap(scaled)

    @staticmethod
    def _elide(text: str, limit: int) -> str:
        return text if len(text) <= limit else text[: limit - 1] + "…"

    @staticmethod
    def _has_multimedia_backend() -> bool:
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
        if self._video_initialized:
            return self._video_available

        self._video_initialized = True
        if not self._has_multimedia_backend():
            self._video_available = False
            return False

        try:
            self._video_widget = QtMultimediaWidgets.QVideoWidget(self.display_stack)
            self._video_widget.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            self._video_widget.installEventFilter(self)
            self.display_stack.addWidget(self._video_widget)

            self._player = QtMultimedia.QMediaPlayer(self)
            if not self._player.isAvailable():
                self._video_available = False
                self._player = None
                return False

            self._audio_output = QtMultimedia.QAudioOutput(self)
            self._audio_output.setMuted(self._muted)
            self._player.setAudioOutput(self._audio_output)
            self._player.setVideoOutput(self._video_widget)
            self._player.setLoops(
                QtMultimedia.QMediaPlayer.Loops.Infinite
                if self._loop_enabled
                else QtMultimedia.QMediaPlayer.Loops.Once
            )
            self._player.setPlaybackRate(self._playback_rate)

            self._player.positionChanged.connect(self._on_position_changed)
            self._player.durationChanged.connect(self._on_duration_changed)
            self._player.playbackStateChanged.connect(self._on_playback_state_changed)

            self._video_available = True
            return True
        except Exception:
            self._video_available = False
            self._player = None
            self._video_widget = None
            return False

    def play_video(self) -> None:
        if not self._current_file_path or not self._current_file_path.exists():
            return
        if self._ensure_video_player() and self._player and self._video_widget:
            self.btn_overlay_play.setVisible(False)
            self.display_stack.setCurrentWidget(self._video_widget)
            self._player.setSource(QtCore.QUrl.fromLocalFile(str(self._current_file_path)))
            self._player.setLoops(
                QtMultimedia.QMediaPlayer.Loops.Infinite
                if self._loop_enabled
                else QtMultimedia.QMediaPlayer.Loops.Once
            )
            self._player.setPlaybackRate(self._playback_rate)
            self._player.play()
        else:
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(self._current_file_path)))

    def set_playback_rate(self, rate: float) -> None:
        self._playback_rate = float(rate)
        self.btn_speed.setText(f"{self._playback_rate:g}x")
        if self._player:
            self._player.setPlaybackRate(self._playback_rate)

    def cycle_playback_rate(self) -> None:
        try:
            idx = PLAYBACK_RATES.index(self._playback_rate)
            next_rate = PLAYBACK_RATES[(idx + 1) % len(PLAYBACK_RATES)]
        except ValueError:
            next_rate = 1.0
        self.set_playback_rate(next_rate)

    def set_loop_enabled(self, enabled: bool) -> None:
        self._loop_enabled = bool(enabled)
        self.btn_loop.blockSignals(True)
        self.btn_loop.setChecked(self._loop_enabled)
        self.btn_loop.blockSignals(False)
        if self._player:
            self._player.setLoops(
                QtMultimedia.QMediaPlayer.Loops.Infinite
                if self._loop_enabled
                else QtMultimedia.QMediaPlayer.Loops.Once
            )

    def toggle_play_pause(self) -> None:
        if not self._current_file_path:
            return
        if self._player is None or self.display_stack.currentWidget() is not self._video_widget:
            self.play_video()
            return
        if self._player.playbackState() == QtMultimedia.QMediaPlayer.PlaybackState.PlayingState:
            self._player.pause()
        else:
            self._player.play()

    def toggle_mute(self) -> None:
        self._muted = not self._muted
        if self._audio_output:
            self._audio_output.setMuted(self._muted)
        self.btn_mute.setIcon(get_icon("volume_off" if self._muted else "volume_on", size=14))

    def _on_scrub_started(self) -> None:
        self._was_playing_before_scrub = bool(
            self._player
            and self._player.playbackState() == QtMultimedia.QMediaPlayer.PlaybackState.PlayingState
        )
        if self._was_playing_before_scrub and self._player:
            self._player.pause()

    def _on_scrub_finished(self) -> None:
        was_playing = self._was_playing_before_scrub
        self._was_playing_before_scrub = False
        if was_playing and self._player:
            self._player.play()

    def _set_position(self, position: int) -> None:
        if self._player:
            self._player.setPosition(position)
        sec = max(0, position) // 1000
        self.lbl_time.setText(f"{sec // 60:02d}:{sec % 60:02d}")

    def _on_playback_state_changed(self, state) -> None:
        is_playing = state == QtMultimedia.QMediaPlayer.PlaybackState.PlayingState
        self.btn_play_pause.setIcon(get_icon("pause" if is_playing else "play", size=14))

    def _on_position_changed(self, position: int) -> None:
        if not self.time_slider.isSliderDown():
            self.time_slider.setValue(position)
        sec = position // 1000
        self.lbl_time.setText(f"{sec // 60:02d}:{sec % 60:02d}")

    def _on_duration_changed(self, duration: int) -> None:
        self.time_slider.setRange(0, duration)

    def _on_expand_clicked(self) -> None:
        if self._current_item:
            self.expand_requested.emit(self._current_item)

    def eventFilter(self, watched, event) -> bool:
        if watched is self._video_widget:
            if event.type() == QtCore.QEvent.Type.MouseButtonPress and event.button() == QtCore.Qt.MouseButton.LeftButton:
                return True
            if event.type() == QtCore.QEvent.Type.MouseButtonRelease and event.button() == QtCore.Qt.MouseButton.LeftButton:
                self.toggle_play_pause()
                return True
        return super().eventFilter(watched, event)

    def refresh_theme(self) -> None:
        self.btn_expand.setIcon(get_icon("maximize_2", size=14))
        self.btn_vc_expand.setIcon(get_icon("maximize_2", size=13))
        self.btn_loop.setIcon(get_icon("repeat", size=13))
        self.btn_mute.setIcon(get_icon("volume_off" if self._muted else "volume_on", size=14))
        is_playing = (
            self._player is not None
            and self._player.playbackState() == QtMultimedia.QMediaPlayer.PlaybackState.PlayingState
        )
        self.btn_play_pause.setIcon(get_icon("pause" if is_playing else "play", size=14))
        if self._mode == "folder":
            accent = get_accent_color()
            self.folder_badge_icon.setPixmap(get_pixmap("folder", color=accent, size=22))
            self.media_label.setPixmap(get_pixmap("folder", color=accent, size=54))


class InspectorPanel(QtWidgets.QFrame):
    check_new_requested = QtCore.Signal(object)       # GalleryFolder
    rescan_missing_requested = QtCore.Signal(object)  # GalleryFolder
    sync_tags_requested = QtCore.Signal(object)       # GalleryFolder
    download_requested = QtCore.Signal(object)        # GalleryFolder
    stop_download_requested = QtCore.Signal()
    folder_updated = QtCore.Signal(object)            # GalleryFolder
    open_media_requested = QtCore.Signal(dict)        # item from MiniMediaPreview
    open_queue_requested = QtCore.Signal()
    tag_clicked = QtCore.Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("inspectorPanel")
        self.setMinimumWidth(280)
        self.setMaximumWidth(560)

        self.current_folder: GalleryFolder | None = None
        self._previewed_item: dict | None = None
        self._is_downloading: bool = False
        self.setup_ui()

    def setup_ui(self) -> None:
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        # Block 1: Adaptive Mini Preview / Compact Folder Header (top)
        self.preview_widget = MiniMediaPreviewWidget(self)
        self.preview_widget.expand_requested.connect(self.open_media_requested.emit)
        layout.addWidget(self.preview_widget)

        # Compact clickable media tags card (shown only when a media item is previewed)
        self.media_tags_card = QtWidgets.QFrame(self)
        self.media_tags_card.setObjectName("cardFrame")
        self.media_tags_card.setVisible(False)
        mt_layout = QtWidgets.QVBoxLayout(self.media_tags_card)
        mt_layout.setContentsMargins(10, 8, 10, 8)
        mt_layout.setSpacing(6)

        mt_header = QtWidgets.QHBoxLayout()
        lbl_mt = QtWidgets.QLabel("Tags da Mídia", self.media_tags_card)
        lbl_mt.setObjectName("sectionCaption")
        mt_header.addWidget(lbl_mt)
        mt_header.addStretch()
        self.btn_edit_media_tags = QtWidgets.QPushButton("Editar", self.media_tags_card)
        self.btn_edit_media_tags.setObjectName("ghostButton")
        self.btn_edit_media_tags.setFixedHeight(22)
        self.btn_edit_media_tags.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_edit_media_tags.clicked.connect(self._edit_previewed_media_tags)
        mt_header.addWidget(self.btn_edit_media_tags)
        mt_layout.addLayout(mt_header)

        self.tags_chip_container = QtWidgets.QWidget(self.media_tags_card)
        self.tags_chip_container.setStyleSheet("background: transparent;")
        self._tags_chip_layout = QtWidgets.QVBoxLayout(self.tags_chip_container)
        self._tags_chip_layout.setContentsMargins(0, 0, 0, 0)
        self._tags_chip_layout.setSpacing(4)
        mt_layout.addWidget(self.tags_chip_container)
        layout.addWidget(self.media_tags_card)

        # Hidden compatibility labels synced with folder metadata
        self.header_title = QtWidgets.QLabel("Informações e Opções", self)
        self.header_title.setVisible(False)
        self.lbl_folder_title = QtWidgets.QLabel("Selecione uma pasta", self)
        self.lbl_folder_title.setVisible(False)
        self.lbl_totals = QtWidgets.QLabel("0 arquivos · 0 B", self)
        self.lbl_totals.setVisible(False)

        # Block 2: Quick Actions (always pinned and immediately accessible)
        actions_card = QtWidgets.QFrame(self)
        actions_card.setObjectName("cardFrame")
        act_layout = QtWidgets.QVBoxLayout(actions_card)
        act_layout.setContentsMargins(10, 10, 10, 10)
        act_layout.setSpacing(8)

        self.btn_download_now = QtWidgets.QPushButton("Iniciar Download", actions_card)
        self.btn_download_now.setIcon(get_icon("download", color="#FFFFFF"))
        self.btn_download_now.setObjectName("primaryButton")
        self.btn_download_now.setMinimumHeight(34)
        self.btn_download_now.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_download_now.clicked.connect(lambda: self.download_requested.emit(self.current_folder))
        act_layout.addWidget(self.btn_download_now)

        self.btn_stop_download = QtWidgets.QPushButton("Parar Download", actions_card)
        self.btn_stop_download.setIcon(get_icon("stop", color="#FFFFFF"))
        self.btn_stop_download.setObjectName("dangerButton")
        self.btn_stop_download.setMinimumHeight(34)
        self.btn_stop_download.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_stop_download.setVisible(False)
        self.btn_stop_download.clicked.connect(lambda: self.stop_download_requested.emit())
        act_layout.addWidget(self.btn_stop_download)

        scan_row = QtWidgets.QHBoxLayout()
        scan_row.setContentsMargins(0, 0, 0, 0)
        scan_row.setSpacing(6)

        self.btn_check_new = QtWidgets.QPushButton("Verificar Novos", actions_card)
        self.btn_check_new.setIcon(get_icon("check_circle"))
        self.btn_check_new.setToolTip("Verificar Conteúdos Novos")
        self.btn_check_new.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_check_new.clicked.connect(lambda: self.check_new_requested.emit(self.current_folder))
        scan_row.addWidget(self.btn_check_new, stretch=1)

        self.btn_rescan = QtWidgets.QPushButton("Reescanear", actions_card)
        self.btn_rescan.setIcon(get_icon("refresh"))
        self.btn_rescan.setToolTip(
            "Reescanear todo o histórico para achar faltantes.\n"
            "Aviso: percorre toda a galeria na API e pode atingir o rate limit mais rápido."
        )
        self.btn_rescan.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_rescan.clicked.connect(lambda: self.rescan_missing_requested.emit(self.current_folder))
        scan_row.addWidget(self.btn_rescan, stretch=1)

        act_layout.addLayout(scan_row)

        self.btn_sync_tags = QtWidgets.QPushButton("Importar Tags dos Sites", actions_card)
        self.btn_sync_tags.setIcon(get_icon("tag"))
        self.btn_sync_tags.setToolTip(
            "Buscar e salvar apenas as tags dos sites para arquivos já baixados nesta pasta."
        )
        self.btn_sync_tags.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_sync_tags.clicked.connect(lambda: self.sync_tags_requested.emit(self.current_folder))
        act_layout.addWidget(self.btn_sync_tags)

        self.lbl_download_status = QtWidgets.QLabel("Status: Ocioso", actions_card)
        self._update_download_status_style(False)
        act_layout.addWidget(self.lbl_download_status)

        layout.addWidget(actions_card)

        # Block 3: Streamlined 2-Tab Dock ("Geral" & "Opções")
        self.inspector_tabs = QtWidgets.QTabWidget(self)
        self.inspector_tabs.setObjectName("inspectorTabs")
        self.inspector_tabs.tabBar().setExpanding(True)
        self.inspector_tabs.tabBar().setCursor(QtCore.Qt.CursorShape.PointingHandCursor)

        # --- Tab 0: Geral (Sources + Collapsible Log) ---
        general_tab = QtWidgets.QWidget(self.inspector_tabs)
        gen_layout = QtWidgets.QVBoxLayout(general_tab)
        gen_layout.setContentsMargins(0, 2, 0, 0)
        gen_layout.setSpacing(8)

        sources_header = QtWidgets.QHBoxLayout()
        lbl_src = QtWidgets.QLabel("Links de Origem:", general_tab)
        lbl_src.setObjectName("sectionCaption")
        sources_header.addWidget(lbl_src)
        sources_header.addStretch()

        self.btn_add_url = QtWidgets.QPushButton("Adicionar", general_tab)
        self.btn_add_url.setIcon(get_icon("plus"))
        self.btn_add_url.setFixedHeight(26)
        self.btn_add_url.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_add_url.clicked.connect(self.on_add_url)
        sources_header.addWidget(self.btn_add_url)

        # Internal hooks retained for programmatic/context actions
        self.btn_edit_url = QtWidgets.QPushButton(self)
        self.btn_edit_url.setVisible(False)
        self.btn_edit_url.clicked.connect(self.on_edit_url)
        self.btn_remove_url = QtWidgets.QPushButton(self)
        self.btn_remove_url.setVisible(False)
        self.btn_remove_url.clicked.connect(self.on_remove_url)

        gen_layout.addLayout(sources_header)

        self.sources_list = QtWidgets.QListWidget(general_tab)
        self.sources_list.setMinimumHeight(96)
        self.sources_list.setToolTip("Clique com o botão direito para editar, copiar ou remover um link")
        self.sources_list.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self.sources_list.customContextMenuRequested.connect(self.on_sources_context_menu)
        gen_layout.addWidget(self.sources_list, stretch=1)

        self.btn_open_queue = QtWidgets.QPushButton("Ver Fila e Atividades", general_tab)
        self.btn_open_queue.setObjectName("ghostButton")
        self.btn_open_queue.setIcon(get_icon("activity", size=14))
        self.btn_open_queue.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_open_queue.setToolTip("Abrir visualização dedicada da Fila e Log de Atividades")
        self.btn_open_queue.clicked.connect(self.open_queue_requested.emit)
        gen_layout.addWidget(self.btn_open_queue)

        # Hidden compatibility console hooks kept for existing callers/tests (visible UI lives in QueueViewWidget)
        self._legacy_log_container = QtWidgets.QWidget(self)
        self._legacy_log_container.setVisible(False)
        self.log_output = QtWidgets.QPlainTextEdit(self._legacy_log_container)
        self.log_output.setObjectName("cmdConsole")
        self.log_output.setReadOnly(True)
        self.btn_toggle_log = QtWidgets.QPushButton(self._legacy_log_container)
        self.btn_toggle_log.setIcon(get_icon("chevron_down", size=13))
        self.btn_toggle_log.clicked.connect(self._toggle_log_panel)
        self.btn_clear_log = QtWidgets.QPushButton("Limpar", self._legacy_log_container)
        self.btn_clear_log.setIcon(get_icon("trash", size=13))
        self.btn_clear_log.clicked.connect(self.log_output.clear)

        self.inspector_tabs.addTab(general_tab, "Geral")

        # --- Tab 1: Opções (Auto-sync, Organização, X/Twitter) ---
        options_tab = QtWidgets.QWidget(self.inspector_tabs)
        opt_tab_layout = QtWidgets.QVBoxLayout(options_tab)
        opt_tab_layout.setContentsMargins(0, 0, 0, 0)
        opt_tab_layout.setSpacing(0)

        scroll = QtWidgets.QScrollArea(options_tab)
        scroll.setObjectName("transparentScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)

        container = QtWidgets.QWidget()
        self.content_layout = QtWidgets.QVBoxLayout(container)
        self.content_layout.setContentsMargins(2, 4, 2, 4)
        self.content_layout.setSpacing(10)

        lbl_sync_cap = QtWidgets.QLabel("Sincronização Automática", container)
        lbl_sync_cap.setObjectName("sectionCaption")
        self.content_layout.addWidget(lbl_sync_cap)

        self.sync_toggle = QtWidgets.QCheckBox("Download Recorrente Automático", container)
        self.sync_toggle.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.sync_toggle.toggled.connect(self.on_sync_toggled)
        self.content_layout.addWidget(self.sync_toggle)

        self.cooldown_container = QtWidgets.QWidget(container)
        cooldown_row = QtWidgets.QHBoxLayout(self.cooldown_container)
        cooldown_row.setContentsMargins(0, 0, 0, 0)
        cooldown_row.setSpacing(8)
        lbl_cd = QtWidgets.QLabel("Intervalo:", self.cooldown_container)
        lbl_cd.setObjectName("mutedLabel")
        cooldown_row.addWidget(lbl_cd)

        self.spin_cooldown = CooldownComboBox(self.cooldown_container)
        self.spin_cooldown.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.spin_cooldown.valueChanged.connect(self.on_cooldown_changed)
        cooldown_row.addWidget(self.spin_cooldown, stretch=1)
        self.cooldown_container.setVisible(False)
        self.content_layout.addWidget(self.cooldown_container)

        self.org_container = QtWidgets.QWidget(container)
        org_layout = QtWidgets.QVBoxLayout(self.org_container)
        org_layout.setContentsMargins(0, 4, 0, 0)
        org_layout.setSpacing(6)
        org_div = QtWidgets.QFrame(self.org_container)
        org_div.setObjectName("sectionDivider")
        org_layout.addWidget(org_div)
        lbl_org = QtWidgets.QLabel("Organização dos Arquivos:", self.org_container)
        lbl_org.setObjectName("sectionCaption")
        org_layout.addWidget(lbl_org)

        self.combo_org = OrganizationComboBox(self.org_container)
        self.combo_org.setMinimumWidth(0)
        self.combo_org.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.combo_org.valueChanged.connect(self.on_organization_changed)
        org_layout.addWidget(self.combo_org)
        self.org_container.setVisible(False)
        self.content_layout.addWidget(self.org_container)

        self.twitter_options = TwitterOptionsWidget(container, compact=True)
        self.twitter_options.setVisible(False)
        self.twitter_options.settings_changed.connect(self._on_twitter_options_changed)
        self.content_layout.addWidget(self.twitter_options)

        self.content_layout.addStretch()

        self.lbl_created_at = QtWidgets.QLabel("", container)
        self.lbl_created_at.setObjectName("subMutedLabel")
        self.content_layout.addWidget(self.lbl_created_at)

        scroll.setWidget(container)
        opt_tab_layout.addWidget(scroll)

        self.inspector_tabs.addTab(options_tab, "Opções")
        layout.addWidget(self.inspector_tabs, stretch=1)

    def _toggle_log_panel(self) -> None:
        should_show = self.log_output.isHidden()
        self.log_output.setVisible(should_show)
        self.btn_toggle_log.setIcon(get_icon("chevron_down" if should_show else "chevron_up", size=13))

    @staticmethod
    def _format_count_label(count: int) -> str:
        return tr("1 arquivo" if count == 1 else f"{count} arquivos")

    def refresh_stats_only(self) -> None:
        if not self.current_folder:
            return
        stats = self.current_folder.get_stats()
        summary = f"{self._format_count_label(stats['total_files'])} · {format_bytes(stats['total_size'])}"
        self.lbl_folder_title.setText(self.current_folder.title)
        self.lbl_totals.setText(summary)

        is_subfolder_preview = (
            self.preview_widget._mode == "folder"
            and self.preview_widget._folder_subtitle in ("Subpasta", tr("Subpasta"))
        )
        if self.preview_widget._mode == "folder" and not is_subfolder_preview:
            self.preview_widget.show_folder(self.current_folder.title, summary)
        elif not is_subfolder_preview:
            self.preview_widget._folder_title = self.current_folder.title
            self.preview_widget._folder_subtitle = summary

    def set_folder(self, folder: GalleryFolder | None, preserve_media_preview: bool = False) -> None:
        prev_folder = self.current_folder
        self.current_folder = folder
        if not folder:
            self.preview_widget.show_folder(tr("Biblioteca"), tr("Selecione uma pasta ou mídia"))
            self.lbl_folder_title.setText(tr("Nenhuma pasta selecionada"))
            self.lbl_totals.setText(tr("0 arquivos · 0 B"))
            self.lbl_created_at.setText("")
            self.clear_badges()
            self.sources_list.clear()
            self.btn_download_now.setEnabled(False)
            self.btn_check_new.setEnabled(False)
            self.btn_rescan.setEnabled(False)
            self.sync_toggle.setEnabled(False)
            self.spin_cooldown.setEnabled(False)
            self.cooldown_container.setVisible(False)
            self.combo_org.setEnabled(False)
            self.org_container.setVisible(False)
            self.twitter_options.setVisible(False)
            self.btn_add_url.setEnabled(False)
            self.btn_edit_url.setEnabled(False)
            self.btn_remove_url.setEnabled(False)
            return

        has_sources = bool(folder.sources)
        source_urls = [s.get("url", "") for s in folder.sources]
        supports_chapter_org = any_url_supports_chapter_organization(source_urls)
        is_twitter_folder = any_url_is_twitter_account(source_urls)
        self.btn_download_now.setEnabled(has_sources)
        self.btn_check_new.setEnabled(has_sources)
        self.btn_rescan.setEnabled(has_sources)
        self.sync_toggle.setEnabled(True)
        self.spin_cooldown.setEnabled(True)
        self.org_container.setVisible(supports_chapter_org)
        self.combo_org.setEnabled(supports_chapter_org)
        self.twitter_options.setVisible(is_twitter_folder)
        if is_twitter_folder:
            self.twitter_options.set_state(
                mode=folder.twitter_download_mode,
                categories=folder.twitter_categories,
                organize_by_category=folder.twitter_organize_by_category,
            )
        self.btn_add_url.setEnabled(True)
        self.btn_edit_url.setEnabled(has_sources)
        self.btn_remove_url.setEnabled(has_sources)

        # Load folder stats
        stats = folder.get_stats()
        summary = f"{self._format_count_label(stats['total_files'])} · {format_bytes(stats['total_size'])}"
        same_folder = prev_folder is not None and prev_folder.path == folder.path
        preserve_media = (
            preserve_media_preview
            and same_folder
            and self.preview_widget._mode in ("image", "gif", "video")
            and self.preview_widget._current_file_path is not None
            and self.preview_widget._current_file_path.is_file()
        )
        if preserve_media:
            self.preview_widget._folder_title = folder.title
            self.preview_widget._folder_subtitle = summary
        else:
            self._previewed_item = None
            self.media_tags_card.setVisible(False)
            self.preview_widget.show_folder(folder.title, summary)
        self.lbl_folder_title.setText(folder.title)
        self.lbl_totals.setText(summary)
        created_raw = stats.get("created_at")
        if created_raw:
            try:
                dt = datetime.fromisoformat(created_raw)
                self.lbl_created_at.setText(tr(f"Criada em: {dt.strftime('%d/%m/%Y %H:%M')}"))
            except Exception:
                self.lbl_created_at.setText(tr(f"Criada em: {created_raw[:10]}"))
        else:
            self.lbl_created_at.setText("")

        # Update extensions badges
        self.update_badges(stats.get("by_extension", {}))

        # Update sync & organization controls (block signals to avoid unwanted saves)
        self.sync_toggle.blockSignals(True)
        self.spin_cooldown.blockSignals(True)
        self.combo_org.blockSignals(True)
        self.sync_toggle.setChecked(folder.auto_sync_enabled)
        self.spin_cooldown.setValue(folder.cooldown_minutes)
        self.spin_cooldown.setEnabled(folder.auto_sync_enabled)
        self.cooldown_container.setVisible(bool(folder.auto_sync_enabled))
        self.combo_org.setValue(folder.organization_mode)
        self.sync_toggle.blockSignals(False)
        self.spin_cooldown.blockSignals(False)
        self.combo_org.blockSignals(False)

        # Update sources
        self.update_sources_list(folder.sources)

    def clear_badges(self) -> None:
        return

    def update_badges(self, by_extension: dict[str, int]) -> None:
        return

    @staticmethod
    def _status_icon(status: str) -> str:
        icons = {"OK": "🟢", "ERROR": "🔴", "PARTIAL": "⏸️"}
        return icons.get(status, "⏳")

    def update_sources_list(self, sources: list[dict]) -> None:
        selected_url = self._get_selected_source_url()
        self.sources_list.blockSignals(True)
        try:
            self.sources_list.clear()
            for s in sources:
                url = s.get("url", "")
                status = s.get("status", "OK")
                icon = self._status_icon(status)
                item = QtWidgets.QListWidgetItem(f"{icon} {url}")
                item.setData(QtCore.Qt.ItemDataRole.UserRole, url)
                item.setToolTip(f"{url}\nStatus: {status}")
                self.sources_list.addItem(item)
                if selected_url and url == selected_url:
                    self.sources_list.setCurrentItem(item)
        finally:
            self.sources_list.blockSignals(False)

    def on_sync_toggled(self, checked: bool) -> None:
        self.cooldown_container.setVisible(checked)
        self.spin_cooldown.setEnabled(checked)
        if self.current_folder:
            self.current_folder.auto_sync_enabled = checked
            self.folder_updated.emit(self.current_folder)

    def on_cooldown_changed(self, value: int) -> None:
        if self.current_folder:
            self.current_folder.cooldown_minutes = value
            self.folder_updated.emit(self.current_folder)

    def on_organization_changed(self, mode: str) -> None:
        if self.current_folder:
            self.current_folder.organization_mode = mode
            self.folder_updated.emit(self.current_folder)

    def _on_twitter_options_changed(self) -> None:
        if self.current_folder:
            self.current_folder.twitter_download_mode = self.twitter_options.mode()
            self.current_folder.twitter_categories = self.twitter_options.selected_categories()
            self.current_folder.twitter_organize_by_category = self.twitter_options.organize_by_category()
            self.folder_updated.emit(self.current_folder)

    def _get_selected_source_url(self) -> str | None:
        curr = self.sources_list.currentItem()
        if not curr or not self.current_folder:
            return None
        data_url = curr.data(QtCore.Qt.ItemDataRole.UserRole)
        if isinstance(data_url, str) and data_url:
            return data_url
        raw_text = curr.text()
        for s in sorted(self.current_folder.sources, key=lambda x: len(x.get("url", "")), reverse=True):
            if s["url"] in raw_text:
                return s["url"]
        return None

    def on_add_url(self) -> None:
        if not self.current_folder:
            return
        text, ok = QtWidgets.QInputDialog.getText(
            self, "Adicionar Link de Origem", "URL da galeria / perfil:"
        )
        if ok and text.strip():
            try:
                clean_url = validate_url(text.strip())
            except ValueError as e:
                QtWidgets.QMessageBox.warning(self, "URL Inválida", str(e))
                return
            if self.current_folder.add_source(clean_url):
                self.set_folder(
                    self.current_folder,
                    preserve_media_preview=self.preview_widget._mode in ("image", "gif", "video"),
                )
                self.folder_updated.emit(self.current_folder)

    def on_edit_url(self) -> None:
        url = self._get_selected_source_url()
        if not url or not self.current_folder:
            return
        new_url, ok = QtWidgets.QInputDialog.getText(
            self, "Editar Link de Origem", "URL:", text=url
        )
        if ok and new_url.strip() and new_url.strip() != url:
            try:
                clean_new = validate_url(new_url.strip())
            except ValueError as e:
                QtWidgets.QMessageBox.warning(self, "URL Inválida", str(e))
                return
            if any(s.get("url") == clean_new for s in self.current_folder.sources):
                QtWidgets.QMessageBox.information(self, "Link Duplicado", "Esta URL já está cadastrada nesta pasta.")
                return
            self.current_folder.remove_source(url)
            self.current_folder.add_source(clean_new)
            self.set_folder(
                self.current_folder,
                preserve_media_preview=self.preview_widget._mode in ("image", "gif", "video"),
            )
            self.folder_updated.emit(self.current_folder)

    def on_remove_url(self) -> None:
        url = self._get_selected_source_url()
        if not url or not self.current_folder:
            return
        confirm = QtWidgets.QMessageBox.question(
            self,
            "Remover Link",
            f"Deseja remover o link de origem:\n{url}?",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No
        )
        if confirm == QtWidgets.QMessageBox.StandardButton.Yes:
            self.current_folder.remove_source(url)
            self.set_folder(
                self.current_folder,
                preserve_media_preview=self.preview_widget._mode in ("image", "gif", "video"),
            )
            self.folder_updated.emit(self.current_folder)

    def on_sources_context_menu(self, pos: QtCore.QPoint) -> None:
        item = self.sources_list.itemAt(pos)
        if not item or not self.current_folder:
            return
        self.sources_list.setCurrentItem(item)
        url = self._get_selected_source_url()
        if not url:
            return

        menu = QtWidgets.QMenu(self)
        edit_act = menu.addAction(get_icon("edit", size=14), "Editar Link")
        copy_act = menu.addAction(get_icon("copy", size=14), "Copiar Link")
        menu.addSeparator()
        del_act = menu.addAction(get_icon("trash", size=14), "Remover Link")

        chosen = menu.exec(self.sources_list.mapToGlobal(pos))
        if chosen == edit_act:
            self.on_edit_url()
        elif chosen == copy_act:
            QtWidgets.QApplication.clipboard().setText(url)
        elif chosen == del_act:
            self.on_remove_url()

    def append_log(self, text: str) -> None:
        clean = tr(text.strip())
        if not clean:
            return
        now_str = datetime.now().strftime("%H:%M:%S")
        self.log_output.appendPlainText(f"[{now_str}] {clean}")
        scrollbar = self.log_output.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def _update_download_status_style(self, is_downloading: bool) -> None:
        dark = is_dark_theme()
        if is_downloading:
            color = "#FFD60A" if dark else "#B25000"
        else:
            color = "#30D158" if dark else "#248A3D"
        self.lbl_download_status.setStyleSheet(f"color: {color}; font-weight: 600; font-size: 11px;")

    def _clear_media_tag_chips(self) -> None:
        while self._tags_chip_layout.count():
            row_item = self._tags_chip_layout.takeAt(0)
            row_layout = row_item.layout()
            if row_layout is not None:
                while row_layout.count():
                    child = row_layout.takeAt(0)
                    w = child.widget()
                    if w is not None:
                        w.deleteLater()
            elif row_item.widget() is not None:
                row_item.widget().deleteLater()

    def _refresh_media_tags_ui(self, item: dict | None) -> None:
        self._clear_media_tag_chips()
        if not item:
            self.media_tags_card.setVisible(False)
            return

        tags_list = normalize_tags(item.get("tags", ""))
        if not tags_list:
            lbl = QtWidgets.QLabel("Sem tags", self.tags_chip_container)
            lbl.setObjectName("subMutedLabel")
            self._tags_chip_layout.addWidget(lbl)
            self.media_tags_card.setVisible(True)
            return

        shown = tags_list[:16]
        row_layout = QtWidgets.QHBoxLayout()
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(4)
        cur_chars = 0
        for tag in shown:
            chip_len = len(tag) + 3
            if cur_chars > 0 and cur_chars + chip_len > 30:
                row_layout.addStretch(1)
                self._tags_chip_layout.addLayout(row_layout)
                row_layout = QtWidgets.QHBoxLayout()
                row_layout.setContentsMargins(0, 0, 0, 0)
                row_layout.setSpacing(4)
                cur_chars = 0
            btn = QtWidgets.QPushButton(f"#{tag}", self.tags_chip_container)
            btn.setObjectName("filterTabBtn")
            btn.setFixedHeight(22)
            btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(f"Pesquisar #{tag} em todas as pastas")
            btn.clicked.connect(lambda _c=False, t=tag: self.tag_clicked.emit(t))
            row_layout.addWidget(btn)
            cur_chars += chip_len

        if len(tags_list) > 16:
            more = QtWidgets.QLabel(f"+{len(tags_list) - 16}", self.tags_chip_container)
            more.setObjectName("subMutedLabel")
            row_layout.addWidget(more)
        row_layout.addStretch(1)
        self._tags_chip_layout.addLayout(row_layout)
        self.media_tags_card.setVisible(True)

    def _edit_previewed_media_tags(self) -> None:
        if not self.current_folder or not self._previewed_item:
            return
        cur_tags = ", ".join(normalize_tags(self._previewed_item.get("tags", "")))
        text, ok = QtWidgets.QInputDialog.getText(
            self,
            "Editar Tags",
            "Informe as tags separadas por vírgula:",
            text=cur_tags,
        )
        if not ok:
            return
        norm = normalize_tags(text)
        key = self._previewed_item.get("archive_key")
        if key:
            self.current_folder.db.set_tags(key, norm)
        self._previewed_item["tags"] = ",".join(norm)
        self._refresh_media_tags_ui(self._previewed_item)

    def preview_media(self, item: dict) -> None:
        if not self.current_folder:
            return
        self._previewed_item = item
        self._refresh_media_tags_ui(item)
        self.preview_widget.show_media(
            item,
            self.current_folder.path,
            thumbs_dir=self.current_folder.thumbs_dir,
        )

    def preview_subfolder(self, name: str) -> None:
        self._previewed_item = None
        self.media_tags_card.setVisible(False)
        self.preview_widget.show_folder(name, tr("Subpasta"))

    def clear_media_preview(self) -> None:
        self._previewed_item = None
        self.media_tags_card.setVisible(False)
        if self.current_folder:
            stats = self.current_folder.get_stats()
            summary = f"{self._format_count_label(stats['total_files'])} · {format_bytes(stats['total_size'])}"
            self.preview_widget.show_folder(self.current_folder.title, summary)
        else:
            self.preview_widget.show_folder(tr("Biblioteca"), tr("Selecione uma pasta ou mídia"))

    def refresh_theme(self) -> None:
        self.preview_widget.refresh_theme()
        self.btn_download_now.setIcon(get_icon("download", color="#FFFFFF"))
        self.btn_stop_download.setIcon(get_icon("stop", color="#FFFFFF"))
        self.btn_check_new.setIcon(get_icon("check_circle"))
        self.btn_rescan.setIcon(get_icon("refresh"))
        self.btn_sync_tags.setIcon(get_icon("tag"))
        self.btn_add_url.setIcon(get_icon("plus"))
        self.btn_open_queue.setIcon(get_icon("activity", size=14))
        self.btn_toggle_log.setIcon(
            get_icon("chevron_down" if not self.log_output.isHidden() else "chevron_up", size=13)
        )
        self.btn_clear_log.setIcon(get_icon("trash", size=13))
        self._update_download_status_style(self._is_downloading)

    def set_downloading_state(self, is_downloading: bool) -> None:
        self._is_downloading = is_downloading
        self.btn_download_now.setVisible(not is_downloading)
        self.btn_stop_download.setVisible(is_downloading)
        if hasattr(self, "btn_sync_tags"):
            self.btn_sync_tags.setEnabled(not is_downloading)
        if is_downloading:
            self.lbl_download_status.setText(tr("Status: Baixando..."))
        else:
            self.lbl_download_status.setText(tr("Status: Ocioso"))
        self._update_download_status_style(is_downloading)

    def update_source_status(self, url: str, status: str) -> None:
        for i in range(self.sources_list.count()):
            item = self.sources_list.item(i)
            item_url = item.data(QtCore.Qt.ItemDataRole.UserRole)
            if (item_url == url) if item_url is not None else (url in item.text()):
                icon = self._status_icon(status)
                item.setText(f"{icon} {url}")
                item.setToolTip(f"{url}\nStatus: {status}")

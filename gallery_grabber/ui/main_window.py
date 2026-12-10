"""
Main application window for GalleryGrabber.
"""

from datetime import datetime
import logging
import os
from pathlib import Path
import shutil
import sqlite3
import threading
from PySide6 import QtCore, QtGui, QtWidgets

from gallery_grabber import __version__
from gallery_grabber.core.config import AppConfig
from gallery_grabber.core.i18n import (
    install_qt_i18n,
    retranslate_all_widgets,
    retranslate_widget_tree,
    set_language,
    tr,
)
from gallery_grabber.core.folder import (
    GalleryFolder,
    discover_folders,
    create_gallery_folder,
    link_external_folder,
)
from gallery_grabber.core.operations import ClipboardManager, safe_remove_path
from gallery_grabber.core.slideshow import sort_slideshow_items
from gallery_grabber.core.system_integration import send_desktop_notification
from gallery_grabber.core.thumbnails import create_thumbnail_thread_pool
from gallery_grabber.core.updater import UpdateCheckWorker, parse_semver
from gallery_grabber.ui.first_boot import FirstBootDialog
from gallery_grabber.ui.duplicates_dialog import DuplicatesDialog
from gallery_grabber.ui.folder_settings_dialog import FolderSettingsDialog
from gallery_grabber.ui.new_folder import NewFolderDialog
from gallery_grabber.ui.folder_view import FolderExplorerWidget
from gallery_grabber.ui.inspector import InspectorPanel, format_bytes
from gallery_grabber.ui.media_viewer import MediaViewerDialog
from gallery_grabber.ui.changelog_dialog import ChangelogDialog
from gallery_grabber.ui.shortcuts_dialog import ShortcutsDialog
from gallery_grabber.core.downloader import GalleryDLDownloader
from gallery_grabber.core.import_worker import (
    ExternalFilesImportWorker,
    FolderLinkImportWorker,
)
from gallery_grabber.core.queue_manager import DownloadQueueManager
from gallery_grabber.core.verifier import GalleryDLVerifier
from gallery_grabber.ui.scan_progress_dialog import ScanProgressDialog
from gallery_grabber.ui.selection_dialog import SelectionDialog
from gallery_grabber.ui.settings_dialog import SettingsDialog
from gallery_grabber.ui.sidebar import LibrarySidebarWidget
from gallery_grabber.ui.theme import apply_theme, is_dark_theme
from gallery_grabber.ui.icons import get_icon, get_pixmap
from gallery_grabber.ui.views import (
    FavoritesViewWidget,
    FeedViewWidget,
    GlobalSearchViewWidget,
    QueueViewWidget,
)


class _DraggableHeaderBar(QtWidgets.QFrame):
    """Integrated title/header bar supporting native drag-to-move and double-click maximize."""

    def __init__(self, main_window: "MainWindow"):
        super().__init__(main_window)
        self._main_window = main_window
        self._drag_pos: QtCore.QPoint | None = None

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            child = self.childAt(event.position().toPoint())
            if not isinstance(child, (QtWidgets.QAbstractButton, QtWidgets.QLineEdit)):
                handle = self._main_window.windowHandle()
                if handle and handle.startSystemMove():
                    event.accept()
                    return
                self._drag_pos = event.globalPosition().toPoint() - self._main_window.frameGeometry().topLeft()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._drag_pos is not None and (event.buttons() & QtCore.Qt.MouseButton.LeftButton):
            self._main_window.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        self._drag_pos = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            child = self.childAt(event.position().toPoint())
            if not isinstance(child, (QtWidgets.QAbstractButton, QtWidgets.QLineEdit)):
                self._main_window.toggle_maximize_restore()
                event.accept()
                return
        super().mouseDoubleClickEvent(event)


class _ResizeEdgeGrip(QtWidgets.QWidget):
    """Invisible border/corner grip enabling native cursor & resize on frameless MainWindow."""

    def __init__(self, main_window: "MainWindow", edges: QtCore.Qt.Edge):
        super().__init__(main_window)
        self._main_window = main_window
        self._edges = edges
        self._resizing = False
        self._drag_origin = QtCore.QPoint()
        self._start_geom = QtCore.QRect()
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setStyleSheet("background: transparent;")

        left = bool(edges & QtCore.Qt.Edge.LeftEdge)
        right = bool(edges & QtCore.Qt.Edge.RightEdge)
        top = bool(edges & QtCore.Qt.Edge.TopEdge)
        bottom = bool(edges & QtCore.Qt.Edge.BottomEdge)
        if (left and top) or (right and bottom):
            self.setCursor(QtCore.Qt.CursorShape.SizeFDiagCursor)
        elif (right and top) or (left and bottom):
            self.setCursor(QtCore.Qt.CursorShape.SizeBDiagCursor)
        elif left or right:
            self.setCursor(QtCore.Qt.CursorShape.SizeHorCursor)
        elif top or bottom:
            self.setCursor(QtCore.Qt.CursorShape.SizeVerCursor)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton and not self._main_window.isMaximized():
            handle = self._main_window.windowHandle()
            if handle and handle.startSystemResize(self._edges):
                event.accept()
                return
            self._resizing = True
            self._drag_origin = event.globalPosition().toPoint()
            self._start_geom = QtCore.QRect(self._main_window.geometry())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._resizing and (event.buttons() & QtCore.Qt.MouseButton.LeftButton):
            delta = event.globalPosition().toPoint() - self._drag_origin
            rect = QtCore.QRect(self._start_geom)
            min_w = max(400, self._main_window.minimumWidth())
            min_h = max(300, self._main_window.minimumHeight())

            if self._edges & QtCore.Qt.Edge.RightEdge:
                rect.setRight(max(rect.left() + min_w - 1, self._start_geom.right() + delta.x()))
            if self._edges & QtCore.Qt.Edge.BottomEdge:
                rect.setBottom(max(rect.top() + min_h - 1, self._start_geom.bottom() + delta.y()))
            if self._edges & QtCore.Qt.Edge.LeftEdge:
                new_left = min(self._start_geom.right() - min_w + 1, self._start_geom.left() + delta.x())
                rect.setLeft(new_left)
            if self._edges & QtCore.Qt.Edge.TopEdge:
                new_top = min(self._start_geom.bottom() - min_h + 1, self._start_geom.top() + delta.y())
                rect.setTop(new_top)

            self._main_window.setGeometry(rect)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        self._resizing = False
        super().mouseReleaseEvent(event)


class _BackgroundFolderSyncSignals(QtCore.QObject):
    changed = QtCore.Signal(object)
    finished = QtCore.Signal(object)


class _BackgroundFolderSyncTask(QtCore.QRunnable):
    """Reconciles external disk changes in the background after opening a folder."""

    def __init__(self, folder: GalleryFolder, cancel_event: threading.Event):
        super().__init__()
        self.folder = folder
        self.cancel_event = cancel_event
        self.signals = _BackgroundFolderSyncSignals()

    @QtCore.Slot()
    def run(self) -> None:
        try:
            if self.cancel_event.is_set() or not self.folder.path.exists() or not self.folder.gallery_dir.exists():
                return
            before_total = self.folder.db.get_stats()["total_files"]
            res = self.folder.db.sync_disk_files(
                self.folder.path,
                cancel_check=self.cancel_event.is_set,
            )
            if (
                self.cancel_event.is_set()
                or res.get("cancelled")
                or not self.folder.gallery_dir.exists()
            ):
                return
            after_total = self.folder.db.get_stats()["total_files"]
            if res.get("indexed", 0) > 0 or res.get("updated", 0) > 0 or before_total != after_total:
                self.signals.changed.emit(self.folder)
        except (sqlite3.OperationalError, OSError) as exc:
            if not self.cancel_event.is_set() and self.folder.gallery_dir.exists():
                logging.getLogger(__name__).warning(
                    "Background folder sync failed for %s: %s", self.folder.path, exc
                )
        finally:
            if not self.cancel_event.is_set():
                try:
                    self.signals.finished.emit(self)
                except RuntimeError as exc:
                    logging.getLogger(__name__).debug("Sync signal target destroyed: %s", exc)


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self, config: AppConfig | None = None, parent=None):
        super().__init__(parent)
        self.config = config or AppConfig()
        set_language(self.config.language)
        qapp = QtWidgets.QApplication.instance()
        if qapp is not None:
            install_qt_i18n(qapp)
        self.thread_pool = create_thumbnail_thread_pool(self)

        self.setWindowTitle("GalleryGrabber")
        self.setWindowFlags(self.windowFlags() | QtCore.Qt.WindowType.FramelessWindowHint)
        self.setMinimumSize(880, 560)
        saved_w = max(880, int(self.config.get("window_width") or 1280))
        saved_h = max(560, int(self.config.get("window_height") or 820))
        self.resize(saved_w, saved_h)

        saved_x = self.config.get("window_x")
        saved_y = self.config.get("window_y")
        if isinstance(saved_x, int) and isinstance(saved_y, int):
            target_rect = QtCore.QRect(saved_x, saved_y, saved_w, saved_h)
            if any(scr.availableGeometry().intersects(target_rect) for scr in QtWidgets.QApplication.screens()):
                self.move(saved_x, saved_y)

        self._restore_maximized: bool = bool(self.config.get("window_maximized", False))
        self._normal_geometry: QtCore.QRect = QtCore.QRect(self.geometry())
        self._edge_margin = 6
        self._resize_grips: list[_ResizeEdgeGrip] = []
        self.installEventFilter(self)

        self.folders: list[GalleryFolder] = []
        self.current_folder: GalleryFolder | None = None
        self.library_filter: str = "all"
        self._nav_history: list[tuple[str | None, str]] = [(None, "")]
        self._nav_index: int = 0
        self._nav_lock: bool = False
        self._counts_initialized: bool = False
        self._folder_sync_cancel = threading.Event()
        self._active_sync_tasks: set[_BackgroundFolderSyncTask] = set()
        self._force_quit: bool = False
        self._auto_sync_paused: bool = bool(self.config.auto_sync_paused)
        self._tray_notified_once: bool = False
        self.tray_icon: QtWidgets.QSystemTrayIcon | None = None
        self._tray_menu: QtWidgets.QMenu | None = None
        self._startup_update_timer: QtCore.QTimer | None = None
        self._startup_update_worker: UpdateCheckWorker | None = None

        self.setup_ui()
        if self.config.language != "pt_BR":
            retranslate_widget_tree(self)
        self._sync_trash_setting()
        self._setup_system_tray()

        # Background Auto-Sync scheduler (checks every 60s for folders past cooldown_minutes)
        self._auto_sync_timer = QtCore.QTimer(self)
        self._auto_sync_timer.setInterval(60_000)
        self._auto_sync_timer.timeout.connect(self._check_auto_sync_due)
        self._auto_sync_timer.start()

        if self.config.default_folder:
            self.load_galleries()
        else:
            QtCore.QTimer.singleShot(0, self.check_first_boot)

        if self.config.pending_changelog and not os.environ.get("PYTEST_CURRENT_TEST"):
            QtCore.QTimer.singleShot(350, self._show_pending_changelog_if_any)

        if (
            self.config.auto_check_updates
            and self.config.update_repo
            and not os.environ.get("PYTEST_CURRENT_TEST")
        ):
            self._startup_update_timer = QtCore.QTimer(self)
            self._startup_update_timer.setSingleShot(True)
            self._startup_update_timer.setInterval(1200)
            self._startup_update_timer.timeout.connect(self._check_updates_on_startup)
            self._startup_update_timer.start()

    def setup_ui(self) -> None:
        central_widget = QtWidgets.QWidget(self)
        central_widget.setObjectName("centralCanvas")
        self.setCentralWidget(central_widget)

        root_layout = QtWidgets.QVBoxLayout(central_widget)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # 1. Integrated Title & Header Bar (< > [caminho da pasta]  [busca] [+] [filtro] [config] [painel] | [min] [max] [close])
        self.header_bar = _DraggableHeaderBar(self)
        self.header_bar.setObjectName("headerBar")
        self.header_bar.setFixedHeight(46)
        header_layout = QtWidgets.QHBoxLayout(self.header_bar)
        header_layout.setContentsMargins(10, 0, 10, 0)
        header_layout.setSpacing(6)

        # Sidebar toggle + Back & Forward navigation buttons
        self.btn_toggle_sidebar = QtWidgets.QPushButton(self.header_bar)
        self.btn_toggle_sidebar.setIcon(get_icon("panel_left"))
        self.btn_toggle_sidebar.setObjectName("iconButton")
        self.btn_toggle_sidebar.setFixedSize(30, 30)
        self.btn_toggle_sidebar.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_toggle_sidebar.setCheckable(True)
        self.btn_toggle_sidebar.setChecked(True)
        self.btn_toggle_sidebar.setToolTip("Mostrar/Ocultar Barra Lateral (Ctrl+B)")
        self.btn_toggle_sidebar.clicked.connect(self.toggle_sidebar)
        header_layout.addWidget(self.btn_toggle_sidebar)

        self.btn_back = QtWidgets.QPushButton(self.header_bar)
        self.btn_back.setIcon(get_icon("arrow_left"))
        self.btn_back.setObjectName("iconButton")
        self.btn_back.setFixedSize(30, 30)
        self.btn_back.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_back.setToolTip("Voltar (Alt+Esquerda)")
        self.btn_back.setEnabled(False)
        self.btn_back.clicked.connect(self.navigate_back)
        header_layout.addWidget(self.btn_back)

        self.btn_forward = QtWidgets.QPushButton(self.header_bar)
        self.btn_forward.setIcon(get_icon("arrow_right"))
        self.btn_forward.setObjectName("iconButton")
        self.btn_forward.setFixedSize(30, 30)
        self.btn_forward.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_forward.setToolTip("Avançar (Alt+Direita)")
        self.btn_forward.setEnabled(False)
        self.btn_forward.clicked.connect(self.navigate_forward)
        header_layout.addWidget(self.btn_forward)

        self._shortcut_back = QtGui.QShortcut(QtGui.QKeySequence("Alt+Left"), self)
        self._shortcut_back.activated.connect(self.navigate_back)
        self._shortcut_fwd = QtGui.QShortcut(QtGui.QKeySequence("Alt+Right"), self)
        self._shortcut_fwd.activated.connect(self.navigate_forward)
        self._shortcut_up = QtGui.QShortcut(QtGui.QKeySequence("Alt+Up"), self)
        self._shortcut_up.activated.connect(self.navigate_up)
        self._shortcut_home = QtGui.QShortcut(QtGui.QKeySequence("Alt+Home"), self)
        self._shortcut_home.activated.connect(lambda: self.go_home())
        self._shortcut_refresh = QtGui.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key.Key_F5), self)
        self._shortcut_refresh.activated.connect(self.refresh_current_view)
        self._shortcut_shortcuts = QtGui.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key.Key_F1), self)
        self._shortcut_shortcuts.activated.connect(self.open_shortcuts_dialog)

        # Dolphin-style Address Bar / Path Bar
        self.address_bar = QtWidgets.QFrame(self.header_bar)
        self.address_bar.setObjectName("addressBarFrame")
        self.address_bar.setFixedHeight(32)
        ab_layout = QtWidgets.QHBoxLayout(self.address_bar)
        ab_layout.setContentsMargins(4, 0, 6, 0)
        ab_layout.setSpacing(4)

        self.breadcrumb_container = QtWidgets.QWidget(self.address_bar)
        self.breadcrumb_layout = QtWidgets.QHBoxLayout(self.breadcrumb_container)
        self.breadcrumb_layout.setContentsMargins(0, 0, 0, 0)
        self.breadcrumb_layout.setSpacing(4)
        self.breadcrumb_layout.setAlignment(
            QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter
        )

        self.btn_home = QtWidgets.QPushButton("Biblioteca", self.breadcrumb_container)
        self.btn_home.setIcon(get_icon("home"))
        self.btn_home.setObjectName("ghostButton")
        self.btn_home.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Fixed, QtWidgets.QSizePolicy.Policy.Fixed
        )
        self.btn_home.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_home.clicked.connect(self.go_home)
        self.breadcrumb_layout.addWidget(self.btn_home)

        ab_layout.addWidget(self.breadcrumb_container)
        ab_layout.addStretch()
        header_layout.addWidget(self.address_bar, stretch=1)

        # Collapsible Search Input (appears when Search icon is toggled)
        self.search_box = QtWidgets.QFrame(self.header_bar)
        self.search_box.setObjectName("searchBoxFrame")
        self.search_box.setFixedWidth(210)
        self.search_box.setFixedHeight(30)
        self.search_box.setVisible(False)
        sb_layout = QtWidgets.QHBoxLayout(self.search_box)
        sb_layout.setContentsMargins(8, 0, 6, 0)
        sb_layout.setSpacing(6)

        self.lbl_search_icon = QtWidgets.QLabel(self.search_box)
        self.lbl_search_icon.setPixmap(get_pixmap("search", size=14))
        self.lbl_search_icon.setObjectName("mutedLabel")
        sb_layout.addWidget(self.lbl_search_icon)

        self.search_input = QtWidgets.QLineEdit(self.search_box)
        self.search_input.setObjectName("searchLineEdit")
        self.search_input.setPlaceholderText("Buscar arquivos ou #tags (Enter)...")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self.on_search_changed)
        self.search_input.returnPressed.connect(self.run_global_search)
        sb_layout.addWidget(self.search_input, stretch=1)

        # Escape closes search bar
        class _SearchKeyFilter(QtCore.QObject):
            def __init__(self, main_win):
                super().__init__()
                self.main_win = main_win

            def eventFilter(self, watched, event):
                if event.type() == QtCore.QEvent.Type.KeyPress and event.key() == QtCore.Qt.Key.Key_Escape:
                    self.main_win.btn_toggle_search.setChecked(False)
                    self.main_win.explorer.setFocus()
                    return True
                return super().eventFilter(watched, event)

        self._search_key_filter = _SearchKeyFilter(self)
        self.search_input.installEventFilter(self._search_key_filter)

        header_layout.addWidget(self.search_box)

        self._search_shortcut = QtGui.QShortcut(QtGui.QKeySequence("Ctrl+K"), self)
        self._search_shortcut.activated.connect(self._focus_search)
        self._find_shortcut = QtGui.QShortcut(QtGui.QKeySequence("Ctrl+F"), self)
        self._find_shortcut.activated.connect(self._focus_search)
        self._global_search_shortcut = QtGui.QShortcut(QtGui.QKeySequence("Ctrl+Shift+F"), self)
        self._global_search_shortcut.activated.connect(self._focus_global_search)

        # Compact Right-side Icon Actions (Search, Settings, Inspector)
        self.btn_toggle_search = QtWidgets.QPushButton(self.header_bar)
        self.btn_toggle_search.setIcon(get_icon("search"))
        self.btn_toggle_search.setObjectName("iconButton")
        self.btn_toggle_search.setFixedSize(32, 30)
        self.btn_toggle_search.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_toggle_search.setCheckable(True)
        self.btn_toggle_search.setChecked(False)
        self.btn_toggle_search.setToolTip("Buscar mídias ou galerias (Ctrl+K)")
        self.btn_toggle_search.toggled.connect(self._on_search_toggled)
        header_layout.addWidget(self.btn_toggle_search)

        self.btn_settings = QtWidgets.QPushButton(self.header_bar)
        self.btn_settings.setIcon(get_icon("settings"))
        self.btn_settings.setObjectName("iconButton")
        self.btn_settings.setFixedSize(32, 30)
        self.btn_settings.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_settings.setToolTip("Configurações")
        self.btn_settings.setVisible(False)
        self.btn_settings.clicked.connect(self.open_settings_dialog)
        header_layout.addWidget(self.btn_settings)

        self.btn_toggle_inspector = QtWidgets.QPushButton(self.header_bar)
        self.btn_toggle_inspector.setIcon(get_icon("sidebar"))
        self.btn_toggle_inspector.setObjectName("iconButton")
        self.btn_toggle_inspector.setFixedSize(32, 30)
        self.btn_toggle_inspector.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_toggle_inspector.setCheckable(True)
        self.btn_toggle_inspector.setChecked(False)
        self.btn_toggle_inspector.setToolTip("Mostrar/Ocultar Painel Lateral")
        self.btn_toggle_inspector.clicked.connect(self.toggle_inspector)
        self.btn_toggle_inspector.setVisible(False)
        header_layout.addWidget(self.btn_toggle_inspector)

        self._shortcut_sidebar = QtGui.QShortcut(QtGui.QKeySequence("Ctrl+B"), self)
        self._shortcut_sidebar.activated.connect(self.toggle_sidebar)
        header_layout.addWidget(self.btn_toggle_inspector)

        divider = QtWidgets.QFrame(self.header_bar)
        divider.setObjectName("headerDivider")
        divider.setFixedHeight(18)
        header_layout.addWidget(divider)

        # Integrated Window Controls (Minimize, Maximize/Restore, Close)
        self.btn_win_min = QtWidgets.QPushButton(self.header_bar)
        self.btn_win_min.setIcon(get_icon("minimize", size=14))
        self.btn_win_min.setObjectName("winControlBtn")
        self.btn_win_min.setFixedSize(28, 28)
        self.btn_win_min.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_win_min.setToolTip("Minimizar")
        self.btn_win_min.clicked.connect(self.showMinimized)
        header_layout.addWidget(self.btn_win_min)

        self.btn_win_max = QtWidgets.QPushButton(self.header_bar)
        self.btn_win_max.setIcon(get_icon("maximize", size=13))
        self.btn_win_max.setObjectName("winControlBtn")
        self.btn_win_max.setFixedSize(28, 28)
        self.btn_win_max.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_win_max.setToolTip("Maximizar / Restaurar")
        self.btn_win_max.clicked.connect(self.toggle_maximize_restore)
        header_layout.addWidget(self.btn_win_max)

        self.btn_win_close = QtWidgets.QPushButton(self.header_bar)
        self.btn_win_close.setIcon(get_icon("close", size=14))
        self.btn_win_close.setObjectName("winCloseBtn")
        self.btn_win_close.setFixedSize(28, 28)
        self.btn_win_close.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_win_close.setToolTip("Fechar")
        self.btn_win_close.clicked.connect(self.close)
        header_layout.addWidget(self.btn_win_close)

        # Retained hidden instances for API and backward compatibility
        self.btn_theme = QtWidgets.QPushButton(self.header_bar)
        self.btn_theme.setObjectName("iconButton")
        self.btn_theme.setVisible(False)
        self.btn_theme.clicked.connect(self.toggle_theme)

        self.toolbar = QtWidgets.QFrame(self)
        self.toolbar.setVisible(False)

        self._refresh_theme_icon()
        root_layout.addWidget(self.header_bar)

        # 3. Main Body (Center Explorer/Footer + Right Inspector Dock)
        body_widget = QtWidgets.QWidget(self)
        body_layout = QtWidgets.QHBoxLayout(body_widget)
        body_layout.setContentsMargins(0, 0, 8, 0)
        body_layout.setSpacing(6)

        # Collapsible Eagle / Apple Photos Left Sidebar
        self.left_sidebar = LibrarySidebarWidget(body_widget)
        self.left_sidebar.section_selected.connect(self.switch_workspace_view)
        self.left_sidebar.folder_clicked.connect(self.on_folder_opened)
        self.left_sidebar.new_folder_requested.connect(self.open_new_folder_dialog)
        self.left_sidebar.settings_requested.connect(self.open_settings_dialog)
        self.left_sidebar.duplicates_requested.connect(lambda: self.open_duplicates_dialog())
        self.left_sidebar.folder_download_requested.connect(self.start_folder_download)
        self.left_sidebar.folder_sync_tags_requested.connect(self.start_sync_tags)
        self.left_sidebar.folder_duplicates_requested.connect(self.open_duplicates_dialog)
        self.left_sidebar.folder_settings_requested.connect(self.open_folder_settings_dialog)
        self.left_sidebar.folder_priority_changed.connect(self.set_folder_sync_priority)
        self.left_sidebar.folder_rename_requested.connect(self.rename_gallery)
        self.left_sidebar.folder_delete_requested.connect(lambda f: self.delete_gallery(f, delete_from_disk=False))
        self.left_sidebar.folder_delete_from_disk_requested.connect(
            lambda f: self.delete_gallery(f, delete_from_disk=True)
        )
        body_layout.addWidget(self.left_sidebar)

        # Hidden navigation rail kept for compatibility
        self.nav_rail = QtWidgets.QWidget(self)
        self.nav_rail.setObjectName("navRail")
        self.nav_rail.setVisible(False)
        self.nav_btn_library = QtWidgets.QPushButton(self.nav_rail)
        self.nav_btn_folder = QtWidgets.QPushButton(self.nav_rail)
        self.nav_btn_sync = QtWidgets.QPushButton(self.nav_rail)
        self.nav_btn_unseen = QtWidgets.QPushButton(self.nav_rail)
        self.nav_btn_settings = QtWidgets.QPushButton(self.nav_rail)

        # Center Workspace Stack + Right Splitter
        self.splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal, body_widget)
        self.splitter.setHandleWidth(4)
        self.splitter.setChildrenCollapsible(False)

        self.workspace_stack = QtWidgets.QStackedWidget(self.splitter)
        explorer_wrapper = QtWidgets.QWidget(self.workspace_stack)
        ew_layout = QtWidgets.QVBoxLayout(explorer_wrapper)
        ew_layout.setContentsMargins(0, 0, 0, 0)
        ew_layout.setSpacing(0)

        # Legacy Home Library Bar kept hidden (replaced by LibrarySidebarWidget)
        self.library_home_container = QtWidgets.QWidget(explorer_wrapper)
        self.library_home_container.setVisible(False)
        lhc_layout = QtWidgets.QVBoxLayout(self.library_home_container)
        lhc_layout.setContentsMargins(16, 12, 16, 0)
        lhc_layout.setSpacing(0)

        self.library_filter_bar = QtWidgets.QFrame(self.library_home_container)
        self.library_filter_bar.setObjectName("controlsBar")
        self.library_filter_bar.setFixedHeight(46)
        filter_bar_layout = QtWidgets.QHBoxLayout(self.library_filter_bar)
        filter_bar_layout.setContentsMargins(10, 0, 10, 0)
        filter_bar_layout.setSpacing(6)

        self.btn_filter_all = QtWidgets.QPushButton("Todas  0", self.library_filter_bar)
        self.btn_filter_all.setIcon(get_icon("layers"))
        self.btn_filter_all.setObjectName("filterTabBtn")
        self.btn_filter_all.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_filter_all.setCheckable(True)
        self.btn_filter_all.setChecked(True)
        self.btn_filter_all.clicked.connect(lambda: self.set_library_filter("all"))
        filter_bar_layout.addWidget(self.btn_filter_all)

        self.btn_filter_autosync = QtWidgets.QPushButton("Auto-Sync  0", self.library_filter_bar)
        self.btn_filter_autosync.setIcon(get_icon("refresh"))
        self.btn_filter_autosync.setObjectName("filterTabBtn")
        self.btn_filter_autosync.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_filter_autosync.setCheckable(True)
        self.btn_filter_autosync.clicked.connect(lambda: self.set_library_filter("autosync"))
        filter_bar_layout.addWidget(self.btn_filter_autosync)

        self.btn_filter_recent = QtWidgets.QPushButton("Recentes", self.library_filter_bar)
        self.btn_filter_recent.setIcon(get_icon("eye"))
        self.btn_filter_recent.setObjectName("filterTabBtn")
        self.btn_filter_recent.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_filter_recent.setCheckable(True)
        self.btn_filter_recent.clicked.connect(lambda: self.set_library_filter("recent"))
        filter_bar_layout.addWidget(self.btn_filter_recent)

        filter_bar_layout.addStretch()

        self.lbl_free_space_icon = QtWidgets.QLabel(self.library_filter_bar)
        self.lbl_free_space_icon.setPixmap(get_pixmap("hard_drive", size=14))
        self.lbl_free_space_icon.setToolTip("Espaço livre no volume da biblioteca")
        filter_bar_layout.addWidget(self.lbl_free_space_icon)

        self.lbl_free_space = QtWidgets.QLabel("--", self.library_filter_bar)
        self.lbl_free_space.setObjectName("freeSpaceLabel")
        self.lbl_free_space.setToolTip("Espaço livre no volume da biblioteca")
        filter_bar_layout.addWidget(self.lbl_free_space)

        filter_bar_layout.addSpacing(8)

        self.btn_new_folder = QtWidgets.QPushButton("Nova Pasta", self.library_filter_bar)
        self.btn_new_folder.setIcon(get_icon("folder_plus", color="#FFFFFF"))
        self.btn_new_folder.setObjectName("primaryButton")
        self.btn_new_folder.setFixedHeight(32)
        self.btn_new_folder.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_new_folder.clicked.connect(self.open_new_folder_dialog)
        filter_bar_layout.addWidget(self.btn_new_folder)

        lhc_layout.addWidget(self.library_filter_bar)
        ew_layout.addWidget(self.library_home_container)

        # Inline non-blocking banner for drag-and-drop folder/file import progress
        self.import_banner = QtWidgets.QFrame(explorer_wrapper)
        self.import_banner.setObjectName("controlsBar")
        self.import_banner.setFixedHeight(42)
        self.import_banner.setVisible(False)
        ib_layout = QtWidgets.QHBoxLayout(self.import_banner)
        ib_layout.setContentsMargins(14, 6, 14, 6)
        ib_layout.setSpacing(10)

        self.lbl_import_status = QtWidgets.QLabel("Preparando importação...", self.import_banner)
        self.lbl_import_status.setObjectName("mediaTitle")
        ib_layout.addWidget(self.lbl_import_status)

        self.import_progress_bar = QtWidgets.QProgressBar(self.import_banner)
        self.import_progress_bar.setRange(0, 0)
        self.import_progress_bar.setFixedHeight(14)
        self.import_progress_bar.setMinimumWidth(160)
        ib_layout.addWidget(self.import_progress_bar, stretch=1)

        self.btn_cancel_import = QtWidgets.QPushButton("Cancelar", self.import_banner)
        self.btn_cancel_import.setObjectName("ghostButton")
        self.btn_cancel_import.setFixedHeight(28)
        self.btn_cancel_import.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_cancel_import.clicked.connect(self.cancel_active_import)
        ib_layout.addWidget(self.btn_cancel_import)
        ew_layout.addWidget(self.import_banner)

        self._import_worker: QtCore.QThread | None = None

        self.explorer = FolderExplorerWidget(self.thread_pool, explorer_wrapper)
        self.explorer._slideshow_interval_sec = self.config.slideshow_interval_sec
        self.explorer.slideshow_requested.connect(self.open_slideshow_viewer)
        self.explorer.folder_selected.connect(self.on_folder_selected)
        self.explorer.folder_opened.connect(self.on_folder_opened)
        self.explorer.folder_updated.connect(self.on_folder_updated)
        self.explorer.media_item_opened.connect(self.on_media_opened)
        self.explorer.navigation_changed.connect(self.on_navigation_changed)
        self.explorer.navigate_up_requested.connect(self.navigate_up)
        self.explorer.gallery_rename_requested.connect(self.rename_gallery)
        self.explorer.gallery_delete_requested.connect(lambda f: self.delete_gallery(f, delete_from_disk=False))
        self.explorer.gallery_delete_from_disk_requested.connect(lambda f: self.delete_gallery(f, delete_from_disk=True))
        self.explorer.gallery_settings_requested.connect(self.open_folder_settings_dialog)
        self.explorer.gallery_priority_changed.connect(self.set_folder_sync_priority)
        self.explorer.download_requested.connect(self.start_folder_download)
        self.explorer.sync_tags_requested.connect(self.start_sync_tags)
        self.explorer.folder_deselected.connect(self.on_folder_deselected)
        self.explorer.add_folder_requested.connect(self.open_new_folder_dialog)
        self.explorer.external_folders_dropped.connect(self.link_dropped_folders_async)
        self.explorer.external_files_dropped.connect(self.import_dropped_files_async)
        self.explorer.library_refresh_requested.connect(self.load_galleries)
        self.explorer.open_library_dir_requested.connect(self.open_library_in_file_manager)
        self.explorer.app_settings_requested.connect(self.open_settings_dialog)
        self.explorer.duplicates_requested.connect(lambda: self.open_duplicates_dialog())
        self.explorer.folder_duplicates_requested.connect(self.open_duplicates_dialog)
        self.explorer.folder_card_size_changed.connect(self._on_folder_card_size_changed)
        self.explorer.card_size_changed.connect(
            lambda w: self._on_media_card_size_changed(w, source=self.explorer)
        )
        ew_layout.addWidget(self.explorer, stretch=1)

        # Bottom Status Strip (hidden by default to keep the interface clean and decluttered)
        self.status_strip = QtWidgets.QFrame(explorer_wrapper)
        self.status_strip.setObjectName("statusStrip")
        self.status_strip.setFixedHeight(28)
        self.status_strip.setVisible(False)
        strip_layout = QtWidgets.QHBoxLayout(self.status_strip)
        strip_layout.setContentsMargins(14, 0, 14, 0)
        strip_layout.setSpacing(12)

        self.lbl_footer_stats = QtWidgets.QLabel("0 diretórios • 0 arquivos", self.status_strip)
        self.lbl_footer_stats.setObjectName("mutedLabel")
        strip_layout.addWidget(self.lbl_footer_stats)

        strip_layout.addStretch()

        self.lbl_footer_engine = QtWidgets.QLabel("● gallery-dl integrado • Pronto", self.status_strip)
        self.lbl_footer_engine.setObjectName("footerEngineLabel")
        strip_layout.addWidget(self.lbl_footer_engine)

        ew_layout.addWidget(self.status_strip)
        self.workspace_stack.addWidget(explorer_wrapper)

        self.feed_view = FeedViewWidget(self.workspace_stack, thread_pool=self.thread_pool)
        self.feed_view.media_opened.connect(self._on_feed_media_opened)
        self.feed_view.favorite_changed.connect(self._on_curation_changed)
        self.feed_view.slideshow_requested.connect(self.open_slideshow_viewer)
        self.feed_view.folder_open_requested.connect(self.on_folder_opened)
        self.feed_view.card_size_changed.connect(
            lambda w: self._on_media_card_size_changed(w, source=self.feed_view)
        )
        self.workspace_stack.addWidget(self.feed_view)

        self.favorites_view = FavoritesViewWidget(self.workspace_stack, thread_pool=self.thread_pool)
        self.favorites_view.media_opened.connect(self._on_feed_media_opened)
        self.favorites_view.favorite_changed.connect(self._on_curation_changed)
        self.favorites_view.duplicates_requested.connect(self.open_duplicates_dialog)
        self.favorites_view.slideshow_requested.connect(self.open_slideshow_viewer)
        self.favorites_view.folder_open_requested.connect(self.on_folder_opened)
        self.favorites_view.card_size_changed.connect(
            lambda w: self._on_media_card_size_changed(w, source=self.favorites_view)
        )
        self.workspace_stack.addWidget(self.favorites_view)

        self.queue_view = QueueViewWidget(self.workspace_stack)
        self.queue_view.stop_requested.connect(self._on_queue_stop_requested)
        self.workspace_stack.addWidget(self.queue_view)

        self.global_search_view = GlobalSearchViewWidget(self.workspace_stack, thread_pool=self.thread_pool)
        self.global_search_view.media_opened.connect(self._on_feed_media_opened)
        self.global_search_view.favorite_changed.connect(self._on_curation_changed)
        self.global_search_view.slideshow_requested.connect(self.open_slideshow_viewer)
        self.global_search_view.folder_open_requested.connect(self.on_folder_opened)
        self.global_search_view.card_size_changed.connect(
            lambda w: self._on_media_card_size_changed(w, source=self.global_search_view)
        )
        self.workspace_stack.addWidget(self.global_search_view)

        self._restore_saved_card_sizes()

        self.splitter.addWidget(self.workspace_stack)

        # Inspector Panel (hidden by default for Option 1 Apple Photos single-sidebar workflow; toggle via Ctrl+I)
        self.inspector = InspectorPanel(self.splitter)
        self.inspector.setVisible(False)
        self.inspector.folder_updated.connect(self.on_folder_updated)
        self.inspector.open_media_requested.connect(self._on_preview_expand_requested)
        self.inspector.open_queue_requested.connect(lambda: self.switch_workspace_view("queue"))
        self.explorer.media_item_selected.connect(self.inspector.preview_media)
        self.explorer.subfolder_selected.connect(self.inspector.preview_subfolder)
        self.explorer.selection_cleared.connect(self.inspector.clear_media_preview)
        self.inspector.download_requested.connect(self.start_folder_download)
        self.inspector.stop_download_requested.connect(self.stop_folder_download)
        self.inspector.check_new_requested.connect(self.start_check_new)
        self.inspector.rescan_missing_requested.connect(self.start_rescan_missing)
        self.inspector.sync_tags_requested.connect(self.start_sync_tags)
        self.inspector.tag_clicked.connect(self.search_by_tag)
        self.splitter.addWidget(self.inspector)

        # Downloader engine + Multi-folder global Queue Manager
        self.downloader = GalleryDLDownloader(self)
        self.queue_manager = DownloadQueueManager(
            self.downloader,
            cookies_provider=lambda: self.config.cookies_file,
            pixiv_auth_provider=lambda: self.config.pixiv_auth_file,
            global_excluded_tags_provider=lambda: self.config.global_excluded_tags,
            parent=self,
        )
        self.queue_manager.queue_changed.connect(self._refresh_queue_view)
        self.queue_manager.log_received.connect(self.queue_view.append_log)
        self.queue_manager.log_received.connect(self.inspector.append_log)
        self.queue_manager.status_changed.connect(
            lambda msg, active: self._sync_queue_activity(msg, force_active=active)
        )
        self.queue_view.pause_toggled.connect(
            lambda paused: self.queue_manager.pause_queue() if paused else self.queue_manager.resume_queue()
        )
        self.queue_view.move_job_requested.connect(self.queue_manager.move_job)
        self.queue_view.cancel_job_requested.connect(self.queue_manager.cancel_job)
        self.queue_view.clear_finished_requested.connect(self.queue_manager.clear_finished)

        self.downloader.log_received.connect(self.inspector.append_log)
        self.downloader.log_received.connect(self.queue_view.append_log)
        self.downloader.status_changed.connect(
            lambda msg: self._sync_queue_activity(msg)
        )
        self.downloader.file_downloaded.connect(self.on_file_downloaded)
        self.downloader.url_started.connect(self.on_download_url_started)
        self.downloader.url_finished.connect(self.on_download_url_finished)
        self.downloader.download_finished.connect(self.on_download_finished)

        # Verification & Scanning engine
        self.verifier = GalleryDLVerifier(self)
        self.verifier.log_received.connect(self.inspector.append_log)
        self.verifier.log_received.connect(self.queue_view.append_log)
        self.verifier.progress_updated.connect(self.on_scan_progress)
        self.verifier.progress_updated.connect(
            lambda cnt, msg: self._sync_queue_activity(f"{msg} ({cnt} item(ns))", force_active=True)
        )
        self.verifier.scan_finished.connect(self.on_scan_finished)
        self.verifier.scan_finished.connect(
            lambda _items, _stopped: self._sync_queue_activity(
                "Status: Ocioso" if not self.queue_manager.has_pending_or_active() else self.queue_view.lbl_status.text()
            )
        )
        self._current_scan_dialog: ScanProgressDialog | None = None
        self._scan_results: tuple[list, bool] | None = None

        self.splitter.setCollapsible(0, False)
        self.splitter.setCollapsible(1, False)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 0)
        self.splitter.setSizes([900, 340])
        body_layout.addWidget(self.splitter, stretch=1)

        root_layout.addWidget(body_widget, stretch=1)

        edge_defs = (
            QtCore.Qt.Edge.LeftEdge,
            QtCore.Qt.Edge.RightEdge,
            QtCore.Qt.Edge.TopEdge,
            QtCore.Qt.Edge.BottomEdge,
            QtCore.Qt.Edge.TopEdge | QtCore.Qt.Edge.LeftEdge,
            QtCore.Qt.Edge.TopEdge | QtCore.Qt.Edge.RightEdge,
            QtCore.Qt.Edge.BottomEdge | QtCore.Qt.Edge.LeftEdge,
            QtCore.Qt.Edge.BottomEdge | QtCore.Qt.Edge.RightEdge,
        )
        self._resize_grips = [_ResizeEdgeGrip(self, edges) for edges in edge_defs]
        self._layout_resize_grips()

    def _layout_resize_grips(self) -> None:
        if not self._resize_grips:
            return
        if self.isMaximized() or self.isFullScreen():
            for grip in self._resize_grips:
                grip.hide()
            return
        m = self._edge_margin
        c = 12
        w = max(self.width(), c * 2 + 1)
        h = max(self.height(), c * 2 + 1)
        geometries = (
            QtCore.QRect(0, c, m, h - 2 * c),
            QtCore.QRect(w - m, c, m, h - 2 * c),
            QtCore.QRect(c, 0, w - 2 * c, m),
            QtCore.QRect(c, h - m, w - 2 * c, m),
            QtCore.QRect(0, 0, c, c),
            QtCore.QRect(w - c, 0, c, c),
            QtCore.QRect(0, h - c, c, c),
            QtCore.QRect(w - c, h - c, c, c),
        )
        for grip, rect in zip(self._resize_grips, geometries):
            grip.setGeometry(rect)
            grip.show()
            grip.raise_()

    def _save_window_state(self) -> None:
        is_max = bool(self.isMaximized() or self.isFullScreen())
        geom = self._normal_geometry if (is_max and self._normal_geometry.isValid()) else self.geometry()
        self.config.data["window_maximized"] = is_max
        self.config.data["window_width"] = max(880, geom.width())
        self.config.data["window_height"] = max(560, geom.height())
        self.config.data["window_x"] = geom.x()
        self.config.data["window_y"] = geom.y()
        self.config.save()

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        self._layout_resize_grips()
        if self._restore_maximized:
            self._restore_maximized = False
            self.showMaximized()
            if hasattr(self, "btn_win_max"):
                self.btn_win_max.setIcon(get_icon("restore" if self.isMaximized() else "maximize", size=13))

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        if not self.isMaximized() and not self.isFullScreen():
            self._normal_geometry = QtCore.QRect(self.geometry())
        self._layout_resize_grips()

    def moveEvent(self, event: QtGui.QMoveEvent) -> None:
        super().moveEvent(event)
        if not self.isMaximized() and not self.isFullScreen():
            self._normal_geometry = QtCore.QRect(self.geometry())

    def changeEvent(self, event: QtCore.QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QtCore.QEvent.Type.WindowStateChange:
            if hasattr(self, "btn_win_max"):
                self.btn_win_max.setIcon(get_icon("restore" if self.isMaximized() else "maximize", size=13))
            self._layout_resize_grips()
            self._save_window_state()

    def check_first_boot(self) -> None:
        if not self.config.default_folder:
            dialog = FirstBootDialog(self, current_folder=self.config.default_folder)
            if dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted:
                sel = dialog.get_selected_path()
                if sel:
                    self.config.default_folder = sel
            else:
                if not self.config.default_folder:
                    fallback = Path.home() / "GalleryGrabber_Media"
                    fallback.mkdir(parents=True, exist_ok=True)
                    self.config.default_folder = fallback

            chosen_lang = dialog.get_selected_language()
            self.config.language = chosen_lang
            self._on_language_changed(chosen_lang)

        self.load_galleries()

    def _on_search_toggled(self, active: bool) -> None:
        self.search_box.setVisible(active)
        if active:
            self.search_input.setFocus()
            self.search_input.selectAll()
        else:
            if self.search_input.text():
                self.search_input.clear()

    def _focus_search(self) -> None:
        if hasattr(self, "btn_toggle_search"):
            if not self.btn_toggle_search.isChecked():
                self.btn_toggle_search.setChecked(True)
                return
        self.search_input.setFocus()
        self.search_input.selectAll()

    def toggle_maximize_restore(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()
        if hasattr(self, "btn_win_max"):
            self.btn_win_max.setIcon(get_icon("restore" if self.isMaximized() else "maximize", size=13))

    def _set_home_bar_visible(self, visible: bool) -> None:
        if hasattr(self, "library_home_container"):
            # Left sidebar owns Biblioteca / Auto-Sync / Recentes / Nova Pasta
            self.library_home_container.setVisible(False)

    def eventFilter(self, watched, event) -> bool:
        if watched is self and event.type() == QtCore.QEvent.Type.MouseButtonPress and not self.isMaximized():
            if event.button() == QtCore.Qt.MouseButton.LeftButton:
                pos = event.position().toPoint()
                m = self._edge_margin
                edges = QtCore.Qt.Edge(0)
                if pos.x() <= m:
                    edges |= QtCore.Qt.Edge.LeftEdge
                elif pos.x() >= self.width() - m:
                    edges |= QtCore.Qt.Edge.RightEdge
                if pos.y() <= m:
                    edges |= QtCore.Qt.Edge.TopEdge
                elif pos.y() >= self.height() - m:
                    edges |= QtCore.Qt.Edge.BottomEdge
                if edges:
                    handle = self.windowHandle()
                    if handle and handle.startSystemResize(edges):
                        return True
        return super().eventFilter(watched, event)

    @staticmethod
    def _is_text_input_focused() -> bool:
        fw = QtWidgets.QApplication.focusWidget()
        return isinstance(
            fw,
            (
                QtWidgets.QLineEdit,
                QtWidgets.QTextEdit,
                QtWidgets.QPlainTextEdit,
                QtWidgets.QAbstractSpinBox,
                QtWidgets.QComboBox,
            ),
        )

    def navigate_up(self) -> None:
        """Navigates up one level: nested subfolder -> gallery root -> Biblioteca."""
        if hasattr(self, "workspace_stack") and self.workspace_stack.currentIndex() != 0:
            self.go_home()
            return
        if self.current_folder is None:
            return
        if self.explorer.current_rel_subfolder:
            self.explorer.navigate_up()
            self.explorer.setFocus()
        else:
            self.go_home()

    def refresh_current_view(self) -> None:
        if self.current_folder is not None:
            self.explorer.refresh(sync_disk=True)
        else:
            self.load_galleries(rediscover=True)

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        key = event.key()
        if key == QtCore.Qt.Key.Key_Escape:
            if hasattr(self, "search_input") and self.search_input.hasFocus():
                if self.search_input.text():
                    self.search_input.clear()
                if hasattr(self, "btn_toggle_search") and self.btn_toggle_search.isChecked():
                    self.btn_toggle_search.setChecked(False)
                self.explorer.setFocus()
                event.accept()
                return
            if self._is_text_input_focused():
                fw = QtWidgets.QApplication.focusWidget()
                if fw is not None:
                    fw.clearFocus()
                self.explorer.setFocus()
                event.accept()
                return
            if hasattr(self, "workspace_stack") and self.workspace_stack.currentIndex() != 0:
                self.go_home()
                event.accept()
                return
            if self.explorer._has_active_selection():
                self.explorer.clear_selection()
                event.accept()
                return
            if self.current_folder is not None:
                event.accept()
                return
        elif key == QtCore.Qt.Key.Key_Backspace and not self._is_text_input_focused():
            if self.current_folder is not None:
                self.navigate_up()
                event.accept()
                return
        elif key == QtCore.Qt.Key.Key_Question and not self._is_text_input_focused():
            self.open_shortcuts_dialog()
            event.accept()
            return
        super().keyPressEvent(event)

    def _sync_trash_setting(self) -> None:
        use_trash = self.config.use_trash
        for w in (self.explorer, self.feed_view, self.favorites_view, self.global_search_view):
            w._use_trash = use_trash

    def open_shortcuts_dialog(self) -> None:
        dlg = ShortcutsDialog(parent=self)
        dlg.exec()

    def _show_pending_changelog_if_any(self) -> bool:
        payload = self.config.pending_changelog
        if not isinstance(payload, dict):
            return False
        self.config.pending_changelog = None
        target_ver = str(payload.get("version") or "").strip()
        if target_ver and parse_semver(__version__) < parse_semver(target_ver):
            return False
        dlg = ChangelogDialog(
            version=target_ver or __version__,
            notes=str(payload.get("notes") or ""),
            release_url=str(payload.get("release_url") or ""),
            parent=self,
        )
        dlg.exec()
        return True

    def _check_updates_on_startup(self) -> None:
        repo = self.config.update_repo
        if not repo or self._startup_update_worker is not None:
            return
        worker = UpdateCheckWorker(
            repo,
            current_version=__version__,
            token=self.config.github_token,
            parent=None,
        )
        worker.completed.connect(self._on_startup_update_checked)
        worker.finished.connect(worker.deleteLater)
        self._startup_update_worker = worker
        worker.start()

    @QtCore.Slot(object)
    def _on_startup_update_checked(self, info) -> None:
        self._startup_update_worker = None
        if info.error or not info.available:
            return
        if hasattr(self, "lbl_footer_engine"):
            self.lbl_footer_engine.setText(
                tr(f"● Atualização disponível ({info.latest_version}) — abra Configurações")
            )
            self.status_strip.setVisible(True)
        if self.config.notifications_enabled:
            send_desktop_notification(
                "Atualização disponível",
                f"GalleryGrabber {info.latest_version} disponível no GitHub.",
                tray_icon=self.tray_icon,
            )

    def _refresh_theme_icon(self) -> None:
        dark = is_dark_theme()
        if hasattr(self, "btn_theme"):
            self.btn_theme.setIcon(get_icon("sun" if dark else "moon"))
            self.btn_theme.setText("")
        if hasattr(self, "btn_back"):
            self.btn_back.setIcon(get_icon("arrow_left"))
        if hasattr(self, "btn_forward"):
            self.btn_forward.setIcon(get_icon("arrow_right"))
        if hasattr(self, "btn_toggle_search"):
            self.btn_toggle_search.setIcon(get_icon("search"))
        if hasattr(self, "btn_new_folder"):
            self.btn_new_folder.setIcon(get_icon("folder_plus", color="#FFFFFF"))
        if hasattr(self, "btn_home"):
            self.btn_home.setIcon(get_icon("home"))
        if hasattr(self, "btn_settings"):
            self.btn_settings.setIcon(get_icon("settings"))
        if hasattr(self, "btn_toggle_sidebar"):
            self.btn_toggle_sidebar.setIcon(get_icon("panel_left"))
        if hasattr(self, "btn_toggle_inspector"):
            self.btn_toggle_inspector.setIcon(get_icon("sidebar"))
        if hasattr(self, "left_sidebar"):
            self.left_sidebar.refresh_theme()
        if hasattr(self, "feed_view"):
            self.feed_view.refresh_theme()
        if hasattr(self, "favorites_view"):
            self.favorites_view.refresh_theme()
        if hasattr(self, "queue_view"):
            self.queue_view.refresh_theme()
        if hasattr(self, "global_search_view"):
            self.global_search_view.refresh_theme()
        if hasattr(self, "btn_win_min"):
            self.btn_win_min.setIcon(get_icon("minimize", size=14))
        if hasattr(self, "btn_win_max"):
            self.btn_win_max.setIcon(get_icon("restore" if self.isMaximized() else "maximize", size=13))
        if hasattr(self, "btn_win_close"):
            self.btn_win_close.setIcon(get_icon("close", size=14))
        if hasattr(self, "btn_filter_all"):
            self.btn_filter_all.setIcon(get_icon("layers"))
        if hasattr(self, "btn_filter_autosync"):
            self.btn_filter_autosync.setIcon(get_icon("refresh"))
        if hasattr(self, "btn_filter_recent"):
            self.btn_filter_recent.setIcon(get_icon("eye"))
        if hasattr(self, "lbl_free_space_icon"):
            self.lbl_free_space_icon.setPixmap(get_pixmap("hard_drive", size=14))
        if hasattr(self, "lbl_search_icon"):
            self.lbl_search_icon.setPixmap(get_pixmap("search", size=14))

    def _restore_saved_card_sizes(self) -> None:
        folder_w = self.config.folder_card_width
        media_w = self.config.media_card_width
        self.explorer.blockSignals(True)
        try:
            self.explorer.set_folder_card_size(folder_w, from_preset=False)
            self.explorer.set_card_size(media_w, from_preset=False, emit_signal=False)
        finally:
            self.explorer.blockSignals(False)
        for view in (self.feed_view, self.favorites_view, self.global_search_view):
            view.set_card_size(media_w, from_preset=False, emit_signal=False)

    def _on_folder_card_size_changed(self, width: int) -> None:
        self.config.folder_card_width = width

    def _on_media_card_size_changed(self, width: int, source=None) -> None:
        self.config.media_card_width = width
        if source is not self.explorer:
            self.explorer.set_card_size(width, from_preset=False, emit_signal=False)
        for view in (self.feed_view, self.favorites_view, self.global_search_view):
            if source is not view:
                view.set_card_size(width, from_preset=False, emit_signal=False)

    def _record_nav(self, folder: GalleryFolder | None, rel_subfolder: str = "") -> None:
        fpath = str(folder.path) if folder else None
        self._record_nav_state((fpath, rel_subfolder))

    def _record_nav_section(self, section: str) -> None:
        self._record_nav_state((f"__section__:{section}", ""))

    def _record_nav_state(self, state: tuple[str | None, str]) -> None:
        if getattr(self, "_nav_lock", False):
            return
        if hasattr(self, "_nav_history") and self._nav_history:
            if 0 <= self._nav_index < len(self._nav_history):
                if self._nav_history[self._nav_index] == state:
                    return
        self._nav_history = self._nav_history[: self._nav_index + 1]
        self._nav_history.append(state)
        self._nav_index = len(self._nav_history) - 1
        self._update_nav_history_buttons()

    def _update_nav_history_buttons(self) -> None:
        if hasattr(self, "btn_back"):
            self.btn_back.setEnabled(self._nav_index > 0)
        if hasattr(self, "btn_forward"):
            self.btn_forward.setEnabled(self._nav_index < len(self._nav_history) - 1)

    def navigate_back(self) -> None:
        if self._nav_index > 0:
            self._nav_index -= 1
            self._apply_nav_state(self._nav_history[self._nav_index])

    def navigate_forward(self) -> None:
        if self._nav_index < len(self._nav_history) - 1:
            self._nav_index += 1
            self._apply_nav_state(self._nav_history[self._nav_index])

    def _apply_nav_state(self, state: tuple[str | None, str]) -> None:
        folder_path, rel_subfolder = state
        self._nav_lock = True
        try:
            if isinstance(folder_path, str) and folder_path.startswith("__section__:"):
                section = folder_path[len("__section__:"):]
                self.switch_workspace_view(section)
                return
            if hasattr(self, "workspace_stack"):
                self.workspace_stack.setCurrentIndex(0)
            if folder_path is None:
                self.current_folder = None
                self._set_home_bar_visible(True)
                self.search_input.clear()
                self.on_navigation_changed([])
                self.load_galleries(rediscover=False)
                if hasattr(self, "left_sidebar"):
                    self.left_sidebar.set_active_section("library")
                    self.left_sidebar.set_folders(self.folders, None)
            else:
                matched = next((f for f in self.folders if str(f.path) == folder_path), None)
                if matched:
                    self.current_folder = matched
                    self._set_home_bar_visible(False)
                    self.search_input.clear()
                    self.inspector.set_folder(matched, preserve_media_preview=False)
                    self.explorer.current_rel_subfolder = rel_subfolder
                    self.explorer.view_mode = "real"
                    self.explorer.show_folder_contents(matched, sync_disk=False)
                    self.update_library_counts_and_footer()
                    self._update_nav_rail_state()
                    if hasattr(self, "left_sidebar"):
                        self.left_sidebar.set_active_section("")
                        self.left_sidebar.set_folders(self.folders, matched)
                else:
                    self.go_home()
        finally:
            self._nav_lock = False
            self._update_nav_history_buttons()

    def toggle_theme(self) -> None:
        new_theme = "light" if is_dark_theme() else "dark"
        apply_theme(new_theme)
        self.config.set("theme", new_theme)
        self._refresh_theme_icon()
        self.explorer.refresh_theme()
        self.inspector.refresh_theme()

    def toggle_sidebar(self) -> None:
        visible = self.left_sidebar.isHidden()
        self.left_sidebar.setVisible(visible)
        self.btn_toggle_sidebar.setChecked(visible)

    def switch_workspace_view(self, section: str) -> None:
        self.left_sidebar.set_active_section(section)
        target_widget_by_sec = {
            "feed": self.feed_view,
            "favorites": self.favorites_view,
            "tags": self.global_search_view,
        }
        target_secondary = target_widget_by_sec.get(section)
        for v in (self.feed_view, self.favorites_view, self.global_search_view):
            if v is not target_secondary:
                v.cancel_pending_thumbnails()

        if section in ("library", "autosync", "recent"):
            self.workspace_stack.setCurrentIndex(0)
            filter_mode = "all" if section == "library" else section
            self.set_library_filter(filter_mode)
        elif section == "feed":
            self._record_nav_section("feed")
            self.workspace_stack.setCurrentWidget(self.feed_view)
            self.feed_view.refresh_async(self.folders)
        elif section == "favorites":
            self._record_nav_section("favorites")
            self.workspace_stack.setCurrentWidget(self.favorites_view)
            self.favorites_view.refresh_async(self.folders)
        elif section == "tags":
            self._record_nav_section("tags")
            self.workspace_stack.setCurrentWidget(self.global_search_view)
            self.global_search_view.refresh_async(self.folders)
            self.global_search_view.search_edit.setFocus()
        elif section == "queue":
            self._record_nav_section("queue")
            self.workspace_stack.setCurrentWidget(self.queue_view)

    def _focus_global_search(self) -> None:
        self._focus_search()
        self.run_global_search()

    def run_global_search(self) -> None:
        query = self.search_input.text().strip() if hasattr(self, "search_input") else ""
        self._record_nav_section("tags")
        self.left_sidebar.set_active_section("tags")
        self.workspace_stack.setCurrentWidget(self.global_search_view)
        self.global_search_view.search_async(self.folders, query)

    def search_by_tag(self, tag: str) -> None:
        clean = str(tag or "").strip().lstrip("#")
        if not clean:
            return
        query = f"#{clean}"
        if hasattr(self, "search_input"):
            self.search_input.blockSignals(True)
            self.search_input.setText(query)
            self.search_input.blockSignals(False)
        self.run_global_search()

    def _on_curation_changed(self) -> None:
        cur = self.workspace_stack.currentWidget() if hasattr(self, "workspace_stack") else None
        if cur is self.favorites_view:
            self.favorites_view.refresh(self.folders)
        elif cur is self.global_search_view:
            self.global_search_view.refresh(self.folders)
        elif cur is self.feed_view:
            self.feed_view.refresh(self.folders)
        elif self.current_folder is not None:
            self.explorer.refresh()

    def open_duplicates_dialog(self, target_folder: GalleryFolder | None = None) -> None:
        if not self.folders:
            QtWidgets.QMessageBox.information(
                self,
                "Detector de Duplicatas",
                "Adicione pelo menos uma pasta à biblioteca para escanear duplicatas.",
            )
            return
        dlg = DuplicatesDialog(self.folders, parent=self, target_folder=target_folder)
        dlg._use_trash = bool(self.config.use_trash)
        dlg.duplicates_deleted.connect(lambda _cnt: self.load_galleries())
        dlg.exec()

    def _on_feed_media_opened(self, folder: GalleryFolder, items: list[dict], index: int) -> None:
        self.inspector.preview_widget.stop_playback()
        viewer = MediaViewerDialog(items, index, folder.path, self, folder_db=folder.db, config=self.config)
        viewer.tag_search_requested.connect(self.search_by_tag)
        viewer.exec()
        if getattr(viewer, "curation_changed", False):
            self._on_curation_changed()

    def _on_queue_stop_requested(self) -> None:
        if self.downloader.is_running():
            self.stop_folder_download()
        if self.verifier.is_running():
            self.verifier.stop()

    def toggle_inspector(self) -> None:
        visible = self.inspector.isHidden()
        self.inspector.setVisible(visible)
        self.btn_toggle_inspector.setChecked(visible)

    def _update_nav_rail_state(self) -> None:
        on_home = self.current_folder is None
        is_unseen = False
        if not on_home and hasattr(self.explorer, "combo_filter_type"):
            is_unseen = self.explorer.combo_filter_type.currentData() == "unseen"

        self.nav_btn_library.setChecked(on_home and self.library_filter == "all")
        self.nav_btn_sync.setChecked(on_home and self.library_filter == "autosync")
        self.nav_btn_folder.setChecked(not on_home and not is_unseen)
        self.nav_btn_unseen.setChecked((on_home and self.library_filter == "recent") or is_unseen)

    def _on_nav_library_clicked(self) -> None:
        self.library_filter = "all"
        self.btn_filter_all.setChecked(True)
        self.btn_filter_autosync.setChecked(False)
        self.btn_filter_recent.setChecked(False)
        self.go_home()

    def _on_nav_folder_clicked(self) -> None:
        target = self.current_folder or getattr(self.inspector, "current_folder", None)
        if target is None and self.folders:
            target = self.folders[0]
        if target is not None:
            self.on_folder_opened(target)

    def _on_nav_sync_clicked(self) -> None:
        self.set_library_filter("autosync")

    def _on_nav_unseen_clicked(self) -> None:
        if mode == "all":
            sidebar_sec = "library"
        else:
            sidebar_sec = mode
        if hasattr(self, "workspace_stack"):
            self.workspace_stack.setCurrentIndex(0)
        if hasattr(self, "left_sidebar"):
            self.left_sidebar.set_active_section(sidebar_sec)

        if self.current_folder is not None:
            cur = self.explorer.combo_filter_type.currentData()
            self.explorer.set_filter_type("all" if cur == "unseen" else "unseen")
            self._update_nav_rail_state()
        else:
            self.set_library_filter("recent")

    def set_library_filter(self, mode: str) -> None:
        if mode not in ("all", "autosync", "recent"):
            mode = "all"
        self.library_filter = mode
        self.btn_filter_all.setChecked(mode == "all")
        self.btn_filter_autosync.setChecked(mode == "autosync")
        self.btn_filter_recent.setChecked(mode == "recent")

        if mode == "all":
            sidebar_sec = "library"
        else:
            sidebar_sec = mode
        if hasattr(self, "workspace_stack"):
            self.workspace_stack.setCurrentIndex(0)
        if hasattr(self, "left_sidebar"):
            self.left_sidebar.set_active_section(sidebar_sec)

        if self.current_folder is not None:
            self.current_folder = None
            self.on_navigation_changed([])
            self.load_galleries(rediscover=False)
        else:
            self._set_home_bar_visible(True)
            filtered = self._get_filtered_folders()
            cur_paths = [f.path.resolve() for f in self.explorer.displayed_folders]
            new_paths = [f.path.resolve() for f in filtered]
            if self.explorer.folder_cards and cur_paths == new_paths:
                self.explorer.realign_grid()
            else:
                self.explorer.show_folders(filtered)
            self._update_nav_rail_state()

    def _get_filtered_folders(self) -> list[GalleryFolder]:
        folders = list(self.folders)
        if self.library_filter == "autosync":
            folders = [f for f in folders if f.auto_sync_enabled]
        elif self.library_filter == "recent":
            folders.sort(
                key=lambda f: (f.config.get("updated_at") or f.config.get("created_at") or ""),
                reverse=True,
            )

        q = self.search_input.text().strip().lower()
        if q:
            folders = [f for f in folders if q in f.title.lower()]
        return folders

    def update_library_counts_and_footer(self) -> None:
        total_folders = len(self.folders)
        autosync_count = sum(1 for f in self.folders if f.auto_sync_enabled)
        self.btn_filter_all.setText(tr(f"Todas  {total_folders}"))
        self.btn_filter_autosync.setText(tr(f"Auto-Sync  {autosync_count}"))

        total_files = 0
        total_bytes = 0
        for f in self.folders:
            try:
                stats = f.get_stats()
                total_files += int(stats.get("total_files", 0))
                total_bytes += int(stats.get("total_size", 0))
            except Exception:
                pass

        dirs_lbl = "1 diretório" if total_folders == 1 else f"{total_folders} diretórios"
        files_lbl = "1 arquivo" if total_files == 1 else f"{total_files} arquivos"
        self.lbl_footer_stats.setText(
            tr(f"{dirs_lbl} • {files_lbl} • {format_bytes(total_bytes)} ocupados")
        )

        usage_target = self.config.default_folder or Path.home()
        try:
            if not Path(usage_target).exists():
                usage_target = Path.home()
            usage = shutil.disk_usage(usage_target)
            self.lbl_free_space.setText(tr(f"{format_bytes(usage.free)} livres"))
        except Exception:
            self.lbl_free_space.setText("--")

        if hasattr(self, "left_sidebar"):
            self.left_sidebar.set_counts(total_folders, autosync_count, self.lbl_free_space.text())
        self._counts_initialized = True

    def load_galleries(self, rediscover: bool = True) -> None:
        if self.config.default_folder or self.config.linked_folders:
            if rediscover or not self.folders:
                self.explorer.invalidate_library_cache()
                self.folders = discover_folders(
                    self.config.default_folder,
                    linked_folders=self.config.linked_folders,
                    prune_callback=self.config.remove_linked_folder,
                )
            if self.current_folder is None:
                self._set_home_bar_visible(True)
                self.explorer.show_folders(self._get_filtered_folders())
                prev_selected = getattr(self.inspector, "current_folder", None)
                matched = next((f for f in self.folders if prev_selected and f.path == prev_selected.path), None)
                selected_folder = matched
                self.inspector.set_folder(selected_folder, preserve_media_preview=False)
                self.explorer.select_folder_card(selected_folder)
            else:
                self._set_home_bar_visible(False)
                self.explorer.show_folder_contents(self.current_folder, self.search_input.text().strip())
                self.inspector.set_folder(
                    self.current_folder,
                    preserve_media_preview=bool(self.explorer.selected_archive_keys),
                )
        else:
            self.folders = []
            self._set_home_bar_visible(self.current_folder is None)
            if self.current_folder is None:
                self.explorer.show_folders([])

        if rediscover or not self._counts_initialized:
            self.update_library_counts_and_footer()
        self._update_nav_rail_state()
        if hasattr(self, "left_sidebar"):
            self.left_sidebar.set_folders(self.folders, self.current_folder)
            if self.current_folder is not None:
                self.left_sidebar.set_active_section("")
            elif self.workspace_stack.currentIndex() == 0:
                sec = "library" if self.library_filter == "all" else self.library_filter
                self.left_sidebar.set_active_section(sec)

    def go_home(self, *, rediscover: bool = False) -> None:
        self.current_folder = None
        self.library_filter = "all"
        self.btn_filter_all.setChecked(True)
        self.btn_filter_autosync.setChecked(False)
        self.btn_filter_recent.setChecked(False)
        if hasattr(self, "workspace_stack"):
            self.workspace_stack.setCurrentIndex(0)
        if hasattr(self, "left_sidebar"):
            self.left_sidebar.set_active_section("library")
        self.search_input.clear()
        self.on_navigation_changed([])
        self.load_galleries(rediscover=rediscover)
        self._record_nav(None, "")
        self.explorer.setFocus()

    def on_folder_selected(self, folder: GalleryFolder) -> None:
        self.inspector.set_folder(folder)

    def on_folder_deselected(self) -> None:
        self.inspector.set_folder(None)

    def open_folder_settings_dialog(self, folder: GalleryFolder | None = None) -> None:
        target = folder or self.current_folder or getattr(self.inspector, "current_folder", None)
        if not target:
            return
        dialog = FolderSettingsDialog(target, parent=self, config=self.config)
        dialog.download_requested.connect(self.start_folder_download)
        dialog.single_url_download_requested.connect(lambda f, u: self.start_folder_download(f, urls=[u]))
        dialog.check_new_requested.connect(self.start_check_new)
        dialog.rescan_missing_requested.connect(self.start_rescan_missing)
        dialog.folder_updated.connect(self.on_folder_updated)
        dialog.filter_folder_by_items_requested.connect(self._on_filter_folder_by_tag_matches)
        dialog.items_trashed.connect(self._on_folder_items_trashed)
        dialog.exec()

    def _on_filter_folder_by_tag_matches(self, folder: GalleryFolder, archive_keys: list) -> None:
        if self.current_folder is None or self.current_folder.path.resolve() != folder.path.resolve():
            self.on_folder_opened(folder)
        self.explorer.set_archive_key_filter(archive_keys)

    def _on_folder_items_trashed(self, folder: GalleryFolder, _count: int) -> None:
        if self.current_folder is not None and self.current_folder.path.resolve() == folder.path.resolve():
            self.explorer.show_folder_contents(self.current_folder, sync_disk=False)
        self.inspector.set_folder(folder)
        self.update_library_counts_and_footer()

    @QtCore.Slot(object)
    def _on_background_folder_synced(self, synced_folder: GalleryFolder) -> None:
        if not synced_folder.path.exists() or not synced_folder.gallery_dir.exists():
            return
        if self.current_folder is not None and self.current_folder.path.resolve() == synced_folder.path.resolve():
            self.explorer.show_folder_contents(synced_folder, sync_disk=False)
        self.update_library_counts_and_footer()

    @QtCore.Slot(object)
    def _on_background_sync_task_finished(self, task: _BackgroundFolderSyncTask) -> None:
        self._active_sync_tasks.discard(task)

    def _schedule_background_folder_sync(self, folder: GalleryFolder) -> None:
        self._folder_sync_cancel.set()
        self._folder_sync_cancel = threading.Event()
        task = _BackgroundFolderSyncTask(folder, self._folder_sync_cancel)
        task.signals.changed.connect(self._on_background_folder_synced)
        task.signals.finished.connect(self._on_background_sync_task_finished)
        self._active_sync_tasks.add(task)
        self.thread_pool.start(task)

    def on_folder_opened(self, folder: GalleryFolder) -> None:
        self.current_folder = folder
        if hasattr(self, "workspace_stack"):
            self.workspace_stack.setCurrentIndex(0)
        if hasattr(self, "left_sidebar"):
            self.left_sidebar.set_active_section("")
            self.left_sidebar.set_folders(self.folders, folder)
        self._set_home_bar_visible(False)
        self.search_input.clear()
        self.inspector.set_folder(folder, preserve_media_preview=False)
        self.explorer.current_rel_subfolder = ""
        self.explorer.view_mode = "real"
        self.explorer.show_folder_contents(folder, sync_disk=False)
        self._update_nav_rail_state()
        self._record_nav(folder, "")
        self._schedule_background_folder_sync(folder)
        self.explorer.setFocus()

    def on_folder_updated(self, folder: GalleryFolder) -> None:
        self.inspector.set_folder(
            folder,
            preserve_media_preview=(
                self.current_folder is not None and bool(self.explorer.selected_archive_keys)
            ),
        )
        if hasattr(self, "left_sidebar"):
            self.left_sidebar.set_folders(self.folders, self.current_folder)
        if self.current_folder is None:
            updated_card = False
            try:
                target_path = folder.path.resolve()
                for card in getattr(self.explorer, "folder_cards", []):
                    if card.folder.path.resolve() == target_path:
                        card.refresh_stats_and_cover()
                        updated_card = True
                        break
            except Exception:
                updated_card = False
            if updated_card:
                self.update_library_counts_and_footer()
            else:
                self.load_galleries()
        else:
            self.explorer.invalidate_library_cache(folder)
            self.update_library_counts_and_footer()

    def set_folder_sync_priority(self, folder: GalleryFolder, priority: str) -> None:
        if folder is None:
            return
        folder.sync_priority = priority
        self.on_folder_updated(folder)

    def on_navigation_changed(self, crumbs: list[str]) -> None:
        self.address_bar.setUpdatesEnabled(False)
        try:
            # Clear existing dynamic crumbs (keep btn_home) immediately in the same frame
            while self.breadcrumb_layout.count() > 1:
                child = self.breadcrumb_layout.takeAt(1)
                w = child.widget() if child is not None else None
                if w is not None:
                    w.hide()
                    w.setParent(None)
                    w.deleteLater()

            if not crumbs or not self.current_folder:
                self._set_home_bar_visible(True)
                self._record_nav(None, "")
                return

            self._set_home_bar_visible(False)

            for idx, crumb in enumerate(crumbs):
                sep = QtWidgets.QLabel("›", self.breadcrumb_container)
                sep.setObjectName("breadcrumbSep")
                self.breadcrumb_layout.addWidget(sep)

                if idx == len(crumbs) - 1:
                    # Active leaf crumb
                    lbl = QtWidgets.QLabel(crumb, self.breadcrumb_container)
                    lbl.setObjectName("breadcrumbActive")
                    self.breadcrumb_layout.addWidget(lbl)
                else:
                    btn = QtWidgets.QPushButton(crumb, self.breadcrumb_container)
                    btn.setObjectName("ghostButton")
                    btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
                    if idx == 0:
                        # Gallery Root level
                        btn.clicked.connect(lambda: self.navigate_to_subfolder(""))
                    else:
                        # Intermediate real subfolder level
                        sub_target = "/".join(crumbs[1:idx+1])
                        btn.clicked.connect(lambda checked=False, target=sub_target: self.navigate_to_subfolder(target))
                    self.breadcrumb_layout.addWidget(btn)

            rel = "/".join(crumbs[1:]) if len(crumbs) > 1 else ""
            self._record_nav(self.current_folder, rel)
        finally:
            self.address_bar.setUpdatesEnabled(True)

    def navigate_to_subfolder(self, target_rel: str) -> None:
        self.explorer.current_rel_subfolder = target_rel
        self.explorer.refresh()
        self._record_nav(self.current_folder, target_rel)

    def rename_gallery(self, folder: GalleryFolder) -> None:
        new_title, ok = QtWidgets.QInputDialog.getText(
            self, "Renomear Galeria", "Novo nome da galeria:", text=folder.title
        )
        if ok and new_title.strip() and new_title.strip() != folder.title:
            folder.title = new_title.strip()
            self.load_galleries()

    def _is_external_linked_folder(self, folder: GalleryFolder) -> bool:
        try:
            target = folder.path.resolve()
        except Exception:
            return False
        linked_set = {p.resolve() for p in self.config.linked_folders}
        if target in linked_set:
            return True
        if self.config.default_folder:
            try:
                return target.parent != self.config.default_folder.resolve()
            except Exception:
                return False
        return True

    def _show_import_banner(self, message: str) -> None:
        self.lbl_import_status.setText(message)
        self.import_progress_bar.setRange(0, 0)
        self.btn_cancel_import.setEnabled(True)
        self.import_banner.setVisible(True)
        self._sync_queue_activity(message, force_active=True)

    def _update_import_progress(self, done: int, total: int, message: str) -> None:
        if total > 0:
            self.import_progress_bar.setRange(0, total)
            self.import_progress_bar.setValue(min(done, total))
        else:
            self.import_progress_bar.setRange(0, 0)
        if message:
            self.lbl_import_status.setText(message)
            self._sync_queue_activity(message, force_active=True)

    def _hide_import_banner(self) -> None:
        self.import_banner.setVisible(False)
        self.import_progress_bar.setRange(0, 0)
        self._sync_queue_activity(
            "Status: Ocioso"
            if not self.queue_manager.has_pending_or_active()
            else self.queue_view.lbl_status.text()
        )

    def cancel_active_import(self) -> None:
        if self._import_worker is not None and self._import_worker.isRunning():
            if hasattr(self._import_worker, "request_cancel"):
                self._import_worker.request_cancel()
            self.btn_cancel_import.setEnabled(False)
            self.lbl_import_status.setText("Cancelando importação...")

    def _stop_import_worker_if_running(self) -> None:
        worker = getattr(self, "_import_worker", None)
        if worker is not None:
            if hasattr(worker, "request_cancel"):
                worker.request_cancel()
            if worker.isRunning():
                worker.wait(2000)
            self._import_worker = None

    def link_dropped_folders_async(self, paths: list[Path]) -> None:
        if not paths:
            return
        if self._import_worker is not None and self._import_worker.isRunning():
            QtWidgets.QMessageBox.information(
                self,
                "Importação em Andamento",
                "Aguarde ou cancele a importação atual antes de iniciar outra.",
            )
            return

        self._show_import_banner(f"Lendo {len(paths)} pasta(s)...")
        worker = FolderLinkImportWorker(paths, parent=self)
        worker.progress_updated.connect(self._update_import_progress)

        def _on_folder_linked(folder: GalleryFolder) -> None:
            self.config.add_linked_folder(folder.path)

        def _on_finished(linked: list, errors: list, cancelled: bool) -> None:
            cur = self._import_worker
            self._import_worker = None
            if cur is not None:
                cur.wait(1000)
                cur.deleteLater()
            self._hide_import_banner()
            if linked:
                self.load_galleries()
            if errors and not cancelled:
                QtWidgets.QMessageBox.warning(
                    self,
                    "Vincular Pasta",
                    "\n".join(errors),
                )

        worker.folder_linked.connect(_on_folder_linked)
        worker.finished_all.connect(_on_finished)
        self._import_worker = worker
        worker.start()

    def import_dropped_files_async(self, paths: list[Path]) -> None:
        target_folder = self.current_folder
        if not target_folder or not paths:
            return
        if self._import_worker is not None and self._import_worker.isRunning():
            QtWidgets.QMessageBox.information(
                self,
                "Importação em Andamento",
                "Aguarde ou cancele a importação atual antes de iniciar outra.",
            )
            return

        self._show_import_banner("Preparando leitura dos arquivos...")
        worker = ExternalFilesImportWorker(
            target_folder,
            self.explorer.current_rel_subfolder,
            paths,
            parent=self,
        )
        worker.progress_updated.connect(self._update_import_progress)

        def _on_finished(imported: int, errors: list, cancelled: bool) -> None:
            cur = self._import_worker
            self._import_worker = None
            if cur is not None:
                cur.wait(1000)
                cur.deleteLater()
            self._hide_import_banner()
            if imported > 0 and self.current_folder is target_folder:
                self.explorer.show_folder_contents(target_folder, sync_disk=False)
                self.update_library_counts_and_footer()
            elif imported > 0:
                self.load_galleries()
            if errors and not cancelled:
                QtWidgets.QMessageBox.warning(
                    self,
                    "Importar Arquivos",
                    "\n".join(errors[:15]),
                )

        worker.finished_all.connect(_on_finished)
        self._import_worker = worker
        worker.start()

    def link_dropped_folders(self, paths: list[Path]) -> None:
        linked_any = False
        errors: list[str] = []
        for raw_path in paths:
            try:
                folder = link_external_folder(raw_path)
                self.config.add_linked_folder(folder.path)
                linked_any = True
            except Exception as e:
                errors.append(str(e))
        if linked_any:
            self.load_galleries()
        if errors:
            QtWidgets.QMessageBox.warning(
                self,
                "Vincular Pasta",
                "\n".join(errors),
            )

    def delete_gallery(self, folder: GalleryFolder, delete_from_disk: bool | None = None) -> None:
        selected_paths = getattr(self.explorer, "selected_folder_paths", set())
        if (
            self.explorer.current_folder is None
            and len(selected_paths) > 1
            and folder.path.resolve() in selected_paths
        ):
            targets = self.explorer.get_selected_folders() or [folder]
        else:
            targets = [folder]
        self.delete_galleries(targets, delete_from_disk=delete_from_disk)

    def delete_galleries(
        self, folders: list[GalleryFolder], delete_from_disk: bool | None = None
    ) -> None:
        targets: list[GalleryFolder] = []
        seen_paths: set[Path] = set()
        for f in folders:
            res = f.path.resolve()
            if res not in seen_paths:
                seen_paths.add(res)
                targets.append(f)
        if not targets:
            return

        if len(targets) == 1:
            folder = targets[0]
            is_linked = self._is_external_linked_folder(folder)
            remove_disk = (not is_linked) if delete_from_disk is None else bool(delete_from_disk)
            target_path = folder.path.resolve()

            if remove_disk:
                protected = {Path("/").resolve(), Path.home().resolve()}
                if self.config.default_folder:
                    protected.add(Path(self.config.default_folder).resolve())
                if target_path.parent == target_path or target_path in protected:
                    QtWidgets.QMessageBox.warning(
                        self,
                        "Exclusão Bloqueada",
                        f"Por segurança, não é permitido excluir este diretório raiz:\n{target_path}",
                    )
                    return

                confirm = QtWidgets.QMessageBox.warning(
                    self,
                    "Excluir Pasta do Disco",
                    f"Deseja excluir PERMANENTEMENTE a pasta '{folder.title}' e TODOS os arquivos de mídia dentro dela do disco?\n\n"
                    f"Caminho: {target_path}\n"
                    "Esta ação não pode ser desfeita.",
                    QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
                    QtWidgets.QMessageBox.StandardButton.Yes,
                )
            else:
                confirm = QtWidgets.QMessageBox.question(
                    self,
                    "Remover da Biblioteca",
                    f"Deseja remover a pasta '{folder.title}' da biblioteca do GalleryGrabber?\n"
                    "Os arquivos originais no disco serão mantidos intactos (apenas o vínculo e os metadados .gallery serão removidos).",
                    QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
                    QtWidgets.QMessageBox.StandardButton.Yes,
                )

            if confirm != QtWidgets.QMessageBox.StandardButton.Yes:
                return
            per_folder_flags = [(folder, remove_disk)]
        else:
            per_folder_flags = [
                (
                    f,
                    ((not self._is_external_linked_folder(f)) if delete_from_disk is None else bool(delete_from_disk)),
                )
                for f in targets
            ]
            any_disk_delete = any(rm_disk for _f, rm_disk in per_folder_flags)
            if any_disk_delete:
                protected = {Path("/").resolve(), Path.home().resolve()}
                if self.config.default_folder:
                    protected.add(Path(self.config.default_folder).resolve())
                for f, rm_disk in per_folder_flags:
                    if not rm_disk:
                        continue
                    tpath = f.path.resolve()
                    if tpath.parent == tpath or tpath in protected:
                        QtWidgets.QMessageBox.warning(
                            self,
                            "Exclusão Bloqueada",
                            f"Por segurança, não é permitido excluir este diretório raiz:\n{tpath}",
                        )
                        return

            titles_preview = ", ".join(f"'{f.title}'" for f in targets[:8])
            if len(targets) > 8:
                titles_preview += f" ... e mais {len(targets) - 8}"

            if delete_from_disk is True or (delete_from_disk is None and all(rm for _f, rm in per_folder_flags)):
                confirm = QtWidgets.QMessageBox.warning(
                    self,
                    "Excluir Pastas do Disco",
                    f"Deseja excluir PERMANENTEMENTE as {len(targets)} pastas selecionadas ({titles_preview}) e TODOS os arquivos dentro delas do disco?\n\n"
                    "Esta ação não pode ser desfeita.",
                    QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
                    QtWidgets.QMessageBox.StandardButton.Yes,
                )
            else:
                confirm = QtWidgets.QMessageBox.question(
                    self,
                    "Remover da Biblioteca",
                    f"Deseja remover as {len(targets)} pastas selecionadas ({titles_preview}) da biblioteca do GalleryGrabber?\n"
                    "Os arquivos originais no disco serão mantidos intactos (apenas o vínculo e os metadados .gallery serão removidos).",
                    QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
                    QtWidgets.QMessageBox.StandardButton.Yes,
                )

            if confirm != QtWidgets.QMessageBox.StandardButton.Yes:
                return

        try:
            self._folder_sync_cancel.set()
            self._folder_sync_cancel = threading.Event()
            self.thread_pool.waitForDone(500)

            cb = ClipboardManager.get_instance()
            dl_folder = getattr(self.downloader, "current_folder", None)
            ver_folder = getattr(self.verifier, "folder", None)
            insp_folder = getattr(self.inspector, "current_folder", None)
            cover_cache = getattr(self.explorer, "_folder_cover_cache", None)

            for folder, remove_disk in per_folder_flags:
                target_path = folder.path.resolve()
                if dl_folder and dl_folder.path.resolve() == target_path and self.downloader.is_running():
                    self.downloader.stop()
                if ver_folder and ver_folder.path.resolve() == target_path and self.verifier.is_running():
                    self.verifier.stop()
                if cb.source_folder and cb.source_folder.path.resolve() == target_path:
                    cb.clear()
                self.inspector.preview_widget.stop_playback()
                if insp_folder and insp_folder.path.resolve() == target_path:
                    self.inspector.set_folder(None)
                    insp_folder = None
                if isinstance(cover_cache, dict):
                    for cache_key in [k for k in cover_cache if k[0] == target_path]:
                        cover_cache.pop(cache_key, None)

                self.config.remove_linked_folder(folder.path)
                if remove_disk:
                    if folder.path.exists() and folder.path.is_dir():
                        safe_remove_path(folder.path, use_trash=self.config.use_trash)
                else:
                    if folder.gallery_dir.exists() and folder.gallery_dir.is_dir():
                        shutil.rmtree(folder.gallery_dir)

            deleted_paths = {f.path.resolve() for f, _ in per_folder_flags}
            self.folders = [f for f in self.folders if f.path.resolve() not in deleted_paths]
            if hasattr(self.explorer, "selected_folder_paths"):
                self.explorer.selected_folder_paths.clear()
            self.go_home(rediscover=True)
        except Exception as e:
            QtWidgets.QMessageBox.critical(self, "Erro ao excluir", f"Falha ao excluir pasta:\n{e}")

    def on_search_changed(self, text: str) -> None:
        if self.current_folder:
            self.explorer.show_folder_contents(self.current_folder, search_query=text.strip())
        else:
            self.explorer.show_folders(self._get_filtered_folders())

    def _on_preview_expand_requested(self, item: dict) -> None:
        if not self.current_folder:
            return
        items = getattr(self.explorer, "displayed_items", []) or [item]
        key = item.get("archive_key")
        idx = next((i for i, it in enumerate(items) if it.get("archive_key") == key), 0)
        self.on_media_opened(items, idx)

    def on_media_opened(self, items: list[dict], index: int) -> None:
        if not self.current_folder:
            return
        opened_item = items[index] if 0 <= index < len(items) else None
        self.inspector.preview_widget.stop_playback()
        viewer = MediaViewerDialog(items, index, self.current_folder.path, self, folder_db=self.current_folder.db, config=self.config)
        viewer.tag_search_requested.connect(self.search_by_tag)
        viewer.exec()
        if getattr(viewer, "curation_changed", False):
            self.explorer.refresh()
        self.inspector.set_folder(self.current_folder)
        selected_items = self.explorer.get_selected_items()
        restore_item = selected_items[0] if selected_items else opened_item
        if restore_item:
            self.inspector.preview_media(restore_item)

    def open_slideshow_viewer(
        self,
        items: list[dict],
        order: str = "current",
        interval_sec: int | None = None,
    ) -> None:
        if not items:
            return
        ordered = sort_slideshow_items(items, order=order) if order != "current" else list(items)
        first = ordered[0]
        fallback_root = (
            Path(first["_folder_root"]).resolve()
            if first.get("_folder_root")
            else (
                self.current_folder.path
                if self.current_folder is not None
                else (self.config.default_folder or Path.home())
            )
        )
        first_db = first.get("_folder_db") or (self.current_folder.db if self.current_folder else None)
        eff_interval = int(interval_sec) if interval_sec is not None else self.config.slideshow_interval_sec
        self.config.slideshow_interval_sec = eff_interval

        self.inspector.preview_widget.stop_playback()
        viewer = MediaViewerDialog(
            ordered,
            0,
            fallback_root,
            self,
            folder_db=first_db,
            config=self.config,
            autoplay_slideshow=True,
            slideshow_shuffle=(order == "random"),
            slideshow_repeat=True,
            slideshow_interval_sec=eff_interval,
        )
        viewer.tag_search_requested.connect(self.search_by_tag)
        viewer.exec()
        self.explorer._slideshow_interval_sec = self.config.slideshow_interval_sec
        if getattr(viewer, "curation_changed", False):
            if self.current_folder is not None:
                self.explorer.refresh()
                self.inspector.set_folder(self.current_folder)
            else:
                self._on_curation_changed()

    def _setup_system_tray(self, force_create: bool = False) -> bool:
        if not force_create and not QtWidgets.QSystemTrayIcon.isSystemTrayAvailable():
            return False
        if self.tray_icon is not None:
            return True

        tray = QtWidgets.QSystemTrayIcon(get_icon("layers", color="#0A84FF", size=32), self)
        tray.setToolTip("GalleryGrabber")

        menu = QtWidgets.QMenu(self)
        self.tray_act_open = menu.addAction(get_icon("home"), "Abrir GalleryGrabber")
        self.tray_act_open.triggered.connect(self.restore_from_tray)

        pause_label = "Retomar Auto-Sync" if self._auto_sync_paused else "Pausar Auto-Sync"
        self.tray_act_toggle_autosync = menu.addAction(
            get_icon("play" if self._auto_sync_paused else "pause"),
            pause_label,
        )
        self.tray_act_toggle_autosync.triggered.connect(lambda: self.toggle_auto_sync_paused())

        menu.addSeparator()
        self.tray_act_quit = menu.addAction(get_icon("close"), "Sair Completamente")
        self.tray_act_quit.triggered.connect(self.quit_application)

        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        tray.show()
        self._tray_menu = menu
        self.tray_icon = tray
        return True

    def _on_tray_activated(self, reason: QtWidgets.QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QtWidgets.QSystemTrayIcon.ActivationReason.Trigger,
            QtWidgets.QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.restore_from_tray()

    def restore_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def toggle_auto_sync_paused(self, paused: bool | None = None) -> bool:
        target = (not self._auto_sync_paused) if paused is None else bool(paused)
        self._auto_sync_paused = target
        self.config.auto_sync_paused = target
        if hasattr(self, "tray_act_toggle_autosync"):
            self.tray_act_toggle_autosync.setText(
                "Retomar Auto-Sync" if target else "Pausar Auto-Sync"
            )
            self.tray_act_toggle_autosync.setIcon(
                get_icon("play" if target else "pause")
            )
        state_msg = "[Auto-Sync] Pausado pelo usuário." if target else "[Auto-Sync] Retomado."
        self.inspector.append_log(state_msg)
        return target

    def quit_application(self) -> None:
        self._force_quit = True
        self.close()
        app = QtWidgets.QApplication.instance()
        if app is not None:
            app.quit()

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        self._save_window_state()
        if self._startup_update_timer is not None:
            self._startup_update_timer.stop()
        if self._startup_update_worker is not None:
            try:
                self._startup_update_worker.completed.disconnect(self._on_startup_update_checked)
            except RuntimeError:
                pass
            if self._startup_update_worker.isRunning():
                self._startup_update_worker.wait(500)
        for dlg in self.findChildren(QtWidgets.QDialog):
            if dlg.isVisible():
                dlg.reject()
        self.inspector.preview_widget.stop_playback()

        should_hide_to_tray = (
            self.config.minimize_to_tray
            and not self._force_quit
            and self.tray_icon is not None
            and self.tray_icon.isVisible()
        )
        if should_hide_to_tray:
            self.hide()
            event.ignore()
            if not self._tray_notified_once and self.config.notifications_enabled:
                self._tray_notified_once = True
                send_desktop_notification(
                    "GalleryGrabber",
                    "O aplicativo continua ativo em segundo plano na bandeja do sistema.",
                    tray_icon=self.tray_icon,
                )
            return

        self._folder_sync_cancel.set()
        self._stop_import_worker_if_running()
        self.thread_pool.waitForDone(1000)
        if hasattr(self, "_auto_sync_timer"):
            self._auto_sync_timer.stop()
        if self.tray_icon is not None:
            self.tray_icon.hide()
        super().closeEvent(event)

    def open_new_folder_dialog(self) -> None:
        if not self.config.default_folder:
            self.check_first_boot()
            if not self.config.default_folder:
                return

        dialog = NewFolderDialog(self, default_dir=self.config.default_folder)
        if dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            data = dialog.get_data()
            try:
                if data.get("mode") == "existing":
                    new_f = link_external_folder(data["directory"])
                    if data.get("title"):
                        new_f.title = data["title"]
                    new_f.auto_sync_enabled = data["auto_sync"]
                    new_f.cooldown_minutes = data["cooldown_minutes"]
                    new_f.organization_mode = data.get("organization_mode", "auto")
                    new_f.twitter_download_mode = data.get("twitter_download_mode", "all")
                    if data.get("twitter_categories") is not None:
                        new_f.twitter_categories = data["twitter_categories"]
                    new_f.twitter_organize_by_category = data.get("twitter_organize_by_category", False)
                    for u in data["urls"]:
                        new_f.add_source(u)
                    new_f.save_config()
                    self.config.add_linked_folder(new_f.path)
                else:
                    target_parent = (
                        Path(data["directory"]).resolve()
                        if data.get("directory")
                        else self.config.default_folder
                    )
                    new_f = create_gallery_folder(
                        default_folder=target_parent,
                        title=data["title"],
                        urls=data["urls"],
                        auto_sync=data["auto_sync"],
                        cooldown_minutes=data["cooldown_minutes"],
                        organization_mode=data.get("organization_mode", "auto"),
                        twitter_download_mode=data.get("twitter_download_mode", "all"),
                        twitter_categories=data.get("twitter_categories"),
                        twitter_organize_by_category=data.get("twitter_organize_by_category", False),
                    )
                    if (
                        self.config.default_folder is None
                        or target_parent != self.config.default_folder.resolve()
                    ):
                        self.config.add_linked_folder(new_f.path)
                self.inspector.append_log(f"Pasta '{new_f.title}' adicionada com sucesso!")
                self.load_galleries()
                self.on_folder_opened(new_f)
            except Exception as e:
                QtWidgets.QMessageBox.critical(self, "Erro", f"Não foi possível adicionar a pasta:\n{e}")

    def open_library_in_file_manager(self) -> None:
        if self.config.default_folder and self.config.default_folder.exists():
            QtGui.QDesktopServices.openUrl(
                QtCore.QUrl.fromLocalFile(str(self.config.default_folder))
            )

    def open_settings_dialog(self, initial_tab: int = 0) -> None:
        tab = 0 if isinstance(initial_tab, bool) else initial_tab
        dialog = SettingsDialog(self.config, parent=self, initial_tab=tab, folders=self.folders)
        if hasattr(dialog, "theme_changed"):
            dialog.theme_changed.connect(
                lambda _t: (
                    self._refresh_theme_icon(),
                    self.explorer.refresh_theme(),
                    self.inspector.refresh_theme(),
                )
            )
        if hasattr(dialog, "language_changed"):
            dialog.language_changed.connect(self._on_language_changed)
        dialog.exec()
        self._sync_trash_setting()
        self._refresh_theme_icon()
        self.explorer.refresh_theme()
        self.inspector.refresh_theme()
        if dialog.default_folder_changed:
            self.go_home()

    def _on_language_changed(self, lang: str) -> None:
        set_language(lang)
        retranslate_all_widgets()
        self.update_library_counts_and_footer()
        if hasattr(self, "left_sidebar"):
            self.left_sidebar._apply_queue_indicator()
        if self.current_folder is not None:
            self.inspector.set_folder(
                self.current_folder,
                preserve_media_preview=bool(self.explorer.selected_archive_keys),
            )
        else:
            self.inspector.refresh_stats_only()
        cur_view = self.workspace_stack.currentWidget() if hasattr(self, "workspace_stack") else None
        if cur_view is getattr(self, "feed_view", None):
            self.feed_view.refresh(self.folders)
        elif cur_view is getattr(self, "favorites_view", None):
            self.favorites_view.refresh(self.folders)
        elif cur_view is getattr(self, "global_search_view", None):
            self.global_search_view.refresh(self.folders)
        elif cur_view is getattr(self, "queue_view", None):
            self._refresh_queue_view()
        self.explorer.update()

    # --- Auto-Sync & Download Engine handlers ---
    def _check_auto_sync_due(self) -> None:
        if getattr(self, "_auto_sync_paused", False):
            return
        if self.downloader.is_running() or self.verifier.is_running():
            return
        if not self.folders:
            return

        now = datetime.now()
        due_candidates: list[tuple[tuple[int, float, str], GalleryFolder]] = []
        for folder in self.folders:
            if not folder.auto_sync_enabled:
                continue
            active_urls = (
                folder.get_active_source_urls()
                if hasattr(folder, "get_active_source_urls")
                else [s.get("url", "") for s in folder.sources]
            )
            if not active_urls:
                continue

            timestamps: list[datetime] = []
            last_auto = folder.config.get("last_auto_sync")
            if last_auto:
                try:
                    timestamps.append(datetime.fromisoformat(last_auto))
                except ValueError:
                    pass
            for src in folder.sources:
                lc = src.get("last_checked")
                if lc:
                    try:
                        timestamps.append(datetime.fromisoformat(lc))
                    except ValueError:
                        pass

            latest_epoch = 0.0
            if timestamps:
                latest = max(timestamps)
                if (now - latest).total_seconds() < folder.cooldown_minutes * 60:
                    continue
                latest_epoch = latest.timestamp()

            prio_weight = getattr(folder, "sync_priority_weight", 1)
            due_candidates.append(((prio_weight, latest_epoch, folder.title.lower()), folder))

        if not due_candidates:
            return
        due_candidates.sort(key=lambda item: item[0])
        chosen_folder = due_candidates[0][1]
        chosen_folder.config["last_auto_sync"] = now.isoformat()
        chosen_folder.save_config()
        self.inspector.append_log(f"[Auto-Sync] Iniciando sincronização automática de '{chosen_folder.title}'...")
        self.start_folder_download(chosen_folder, source_label="Auto-Sync")

    def start_folder_download(
        self,
        folder: GalleryFolder | None = None,
        source_label: str = "Manual",
        urls: list[str] | None = None,
    ) -> None:
        target = folder or self.current_folder
        if not target:
            return
        if not target.sources:
            self.inspector.append_log("[Aviso] Adicione pelo menos um link source nesta pasta para baixar.")
            return
        if urls is None and hasattr(target, "get_active_source_urls") and not target.get_active_source_urls():
            self.inspector.append_log("[Aviso] Todos os links desta pasta estão pausados.")
            return
        self.inspector.set_downloading_state(True)
        self.lbl_footer_engine.setText("● gallery-dl integrado • Baixando...")
        self.queue_manager.enqueue(target, urls=urls, source_label=source_label)

    def stop_folder_download(self) -> None:
        if hasattr(self, "queue_manager") and self.queue_manager.active_job is not None:
            self.queue_manager.cancel_job(self.queue_manager.active_job.job_id)
        else:
            self.downloader.stop()
        self.inspector.set_downloading_state(False)
        self.lbl_footer_engine.setText("● gallery-dl integrado • Interrompido")
        self._sync_queue_activity("Status: Interrompido", force_active=False)

    def _refresh_queue_view(self) -> None:
        if hasattr(self, "queue_view") and hasattr(self, "queue_manager"):
            self.queue_view.set_jobs(self.queue_manager.jobs, is_paused=self.queue_manager.is_paused)

    def _sync_queue_activity(self, msg: str, force_active: bool | None = None) -> None:
        if force_active is None:
            verifier_running = hasattr(self.verifier, "is_running") and self.verifier.is_running()
            queue_pending = hasattr(self, "queue_manager") and self.queue_manager.has_pending_or_active()
            active = bool(self.downloader.is_running() or verifier_running or queue_pending)
        else:
            active = bool(force_active)
        self.queue_view.set_status(msg, active=active)
        if hasattr(self, "left_sidebar"):
            self.left_sidebar.set_queue_active(active, msg if active else "")

    def on_download_url_started(self, url: str) -> None:
        self.inspector.update_source_status(url, "SYNCING")

    def on_download_url_finished(self, url: str, success: bool, error: str) -> None:
        if error == "PARTIAL":
            status = "PARTIAL"
        else:
            status = "OK" if success else "ERROR"
        self.inspector.update_source_status(url, status)

    def on_file_downloaded(self, item: dict) -> None:
        dl_folder = getattr(self.downloader, "current_folder", None)
        if self.current_folder and dl_folder and self.current_folder.path == dl_folder.path:
            self.explorer.add_single_media_item(item)
        insp_folder = getattr(self.inspector, "current_folder", None)
        if insp_folder and dl_folder and insp_folder.path == dl_folder.path:
            self.schedule_inspector_update()

    def schedule_inspector_update(self) -> None:
        if not hasattr(self, "_inspector_timer"):
            self._inspector_timer = QtCore.QTimer(self)
            self._inspector_timer.setSingleShot(True)
            self._inspector_timer.setInterval(300)
            self._inspector_timer.timeout.connect(self._do_inspector_update)
        if not self._inspector_timer.isActive():
            self._inspector_timer.start()

    def _do_inspector_update(self) -> None:
        if self.inspector.current_folder:
            self.inspector.refresh_stats_only()

    def on_download_finished(self, success: bool, count: int) -> None:
        self.inspector.set_downloading_state(False)
        self.lbl_footer_engine.setText(tr("● gallery-dl integrado • Pronto"))
        if self.current_folder:
            self.explorer.refresh(sync_disk=True)
            self.inspector.set_folder(
                self.current_folder,
                preserve_media_preview=bool(self.explorer.selected_archive_keys),
            )
            selected = self.explorer.get_selected_items()
            if selected:
                cur_prev = self.inspector.preview_widget._current_item
                if (
                    self.inspector.preview_widget._mode == "folder"
                    or not cur_prev
                    or cur_prev.get("archive_key") != selected[0].get("archive_key")
                ):
                    self.inspector.preview_media(selected[0])
        dl_folder = getattr(self.downloader, "current_folder", None)
        if dl_folder is not None:
            self.explorer.invalidate_library_cache(dl_folder)
        self.update_library_counts_and_footer()
        if hasattr(self, "feed_view") and self.workspace_stack.currentWidget() is self.feed_view:
            self.feed_view.refresh(self.folders)
        if success and count > 0 and self.config.notifications_enabled:
            dl_folder = getattr(self.downloader, "current_folder", None)
            dl_title = dl_folder.title if dl_folder is not None else "Galeria"
            send_desktop_notification(
                "GalleryGrabber — Download concluído",
                f"{count} novo(s) arquivo(s) baixado(s) em '{dl_title}'.",
                tray_icon=getattr(self, "tray_icon", None),
            )

    # --- Verification & Scan handlers (Etapa 4) ---
    def start_check_new(self, folder: GalleryFolder | None = None) -> None:
        target = folder or self.current_folder
        if not target:
            return
        if not target.sources:
            self.inspector.append_log("[Aviso] Adicione pelo menos um link source nesta pasta para verificar.")
            return
        if self.downloader.is_running() or self.verifier.is_running():
            self.inspector.append_log("[Aviso] Já existe um download ou verificação em andamento.")
            return

        self._scan_results = None
        self._current_scan_dialog = ScanProgressDialog("Verificando Conteúdos Novos...", parent=self)
        self._current_scan_dialog.stop_requested.connect(self.verifier.stop)

        scan_kwargs = {
            "mode": "check_new",
            "cookies_file": self.config.cookies_file,
            "global_excluded_tags": self.config.global_excluded_tags,
        }
        if self.config.pixiv_auth_file is not None:
            scan_kwargs["pixiv_auth_file"] = self.config.pixiv_auth_file
        self.verifier.start_scan(target, **scan_kwargs)
        self._current_scan_dialog.exec()

        results = self._scan_results
        self._current_scan_dialog = None
        if results is not None:
            found_items, was_stopped = results
            self.handle_scan_results(target, found_items, was_stopped)

    def start_rescan_missing(self, folder: GalleryFolder | None = None) -> None:
        target = folder or self.current_folder
        if not target:
            return
        if not target.sources:
            self.inspector.append_log("[Aviso] Adicione pelo menos um link source nesta pasta para reescanear.")
            return
        if self.downloader.is_running() or self.verifier.is_running():
            self.inspector.append_log("[Aviso] Já existe um download ou verificação em andamento.")
            return

        self._scan_results = None
        self.inspector.append_log("[Aviso] Reescaneamento percorre todo o histórico e pode atingir o rate limit mais rápido.")
        self._current_scan_dialog = ScanProgressDialog(
            "Reescaneando Pasta (Faltantes)...",
            parent=self,
            warning_text="Aviso: o reescaneamento percorre todo o histórico e tem maior chance de atingir o rate limit mais rápido.",
        )
        self._current_scan_dialog.stop_requested.connect(self.verifier.stop)

        scan_kwargs = {
            "mode": "rescan_missing",
            "cookies_file": self.config.cookies_file,
            "global_excluded_tags": self.config.global_excluded_tags,
        }
        if self.config.pixiv_auth_file is not None:
            scan_kwargs["pixiv_auth_file"] = self.config.pixiv_auth_file
        self.verifier.start_scan(target, **scan_kwargs)
        self._current_scan_dialog.exec()

        results = self._scan_results
        self._current_scan_dialog = None
        if results is not None:
            found_items, was_stopped = results
            self.handle_scan_results(target, found_items, was_stopped)

    def start_sync_tags(self, folder: GalleryFolder | None = None) -> None:
        target = folder or self.current_folder
        if not target:
            return
        if not target.sources:
            self.inspector.append_log("[Aviso] Adicione pelo menos um link source nesta pasta para importar tags.")
            QtWidgets.QMessageBox.information(
                self,
                "Importar Tags",
                "Adicione pelo menos um link de origem nesta pasta antes de importar tags.",
            )
            return
        if self.downloader.is_running() or self.verifier.is_running():
            self.inspector.append_log("[Aviso] Já existe um download ou verificação em andamento.")
            return

        self._scan_results = None
        self._current_scan_dialog = ScanProgressDialog(
            "Importando Tags em Inglês dos Sites...",
            parent=self,
        )
        self._current_scan_dialog.stop_requested.connect(self.verifier.stop)

        scan_kwargs = {"mode": "sync_tags", "cookies_file": self.config.cookies_file}
        if self.config.pixiv_auth_file is not None:
            scan_kwargs["pixiv_auth_file"] = self.config.pixiv_auth_file
        self.verifier.start_scan(target, **scan_kwargs)
        self._current_scan_dialog.exec()

        results = self._scan_results
        self._current_scan_dialog = None
        if results is not None:
            found_items, _was_stopped = results
            self.inspector.append_log(f"[Tags] Tags em inglês atualizadas em {len(found_items)} arquivo(s).")
            if self.current_folder and self.current_folder.path == target.path:
                self.explorer.refresh()
                selected = self.explorer.get_selected_items()
                self.inspector.set_folder(target, preserve_media_preview=bool(selected))
                if selected:
                    self.inspector.preview_media(selected[0])
            msg = (
                f"Tags em inglês importadas para {len(found_items)} arquivo(s) em '{target.title}'."
                if found_items
                else f"Nenhuma tag em inglês nova encontrada para os arquivos já baixados em '{target.title}'."
            )
            QtWidgets.QMessageBox.information(self, "Importação de Tags Concluída", msg)

    def on_scan_progress(self, count: int, message: str) -> None:
        if self._current_scan_dialog:
            self._current_scan_dialog.set_status(count, message)

    def on_scan_finished(self, found_items: list, was_stopped: bool) -> None:
        self._scan_results = (found_items, was_stopped)
        if self._current_scan_dialog:
            self._current_scan_dialog.accept()

    def handle_scan_results(self, folder: GalleryFolder, found_items: list[dict], was_stopped: bool) -> None:
        if not found_items:
            if was_stopped:
                QtWidgets.QMessageBox.information(
                    self,
                    "Verificação Interrompida",
                    "A verificação foi interrompida antes que itens fossem encontrados."
                )
            else:
                QtWidgets.QMessageBox.information(
                    self,
                    "Verificação Concluída",
                    "Nenhum novo item encontrado para baixar. Sua galeria já está atualizada!"
                )
            return

        dialog = SelectionDialog(
            found_items,
            folder.path,
            cookies_file=self.config.cookies_file,
            parent=self,
        )
        if dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            res = dialog.get_result()
            selected = res.get("selected_items", [])
            unselected = res.get("unselected_items", [])
            ignore_unselected = res.get("ignore_unselected", False)

            if ignore_unselected and unselected:
                count_ignored = folder.db.mark_items_as_ignored(unselected)
                self.inspector.append_log(f"Salvos {count_ignored} item(ns) desmarcados como 'Deletados/Ignorados'.")
                self.inspector.set_folder(
                    folder,
                    preserve_media_preview=(
                        self.current_folder is not None
                        and self.current_folder.path == folder.path
                        and bool(self.explorer.selected_archive_keys)
                    ),
                )

            if selected:
                urls = [it["url"] for it in selected]
                self.inspector.append_log(f"Iniciando download de {len(urls)} item(ns) selecionados...")
                self.inspector.set_downloading_state(True)
                self.queue_manager.enqueue(
                    folder,
                    urls=urls,
                    batch_mode=True,
                    selected_items=selected,
                    source_label="Seleção",
                )

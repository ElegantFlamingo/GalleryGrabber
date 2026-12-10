"""
Collapsible Eagle / Apple Photos-style left library sidebar for GalleryGrabber.
"""

from __future__ import annotations

from pathlib import Path
from PySide6 import QtCore, QtWidgets
from gallery_grabber.core.i18n import tr
from gallery_grabber.ui.icons import get_icon, get_pixmap
from gallery_grabber.ui.theme import create_styled_menu, get_accent_color


class LibrarySidebarWidget(QtWidgets.QFrame):
    """Left navigation sidebar with primary workspace views, folder quick-jump list, and footer actions."""

    section_selected = QtCore.Signal(str)
    folder_clicked = QtCore.Signal(object)
    new_folder_requested = QtCore.Signal()
    settings_requested = QtCore.Signal()
    duplicates_requested = QtCore.Signal()
    folder_download_requested = QtCore.Signal(object)
    folder_sync_tags_requested = QtCore.Signal(object)
    folder_duplicates_requested = QtCore.Signal(object)
    folder_settings_requested = QtCore.Signal(object)
    folder_priority_changed = QtCore.Signal(object, str)
    folder_rename_requested = QtCore.Signal(object)
    folder_delete_requested = QtCore.Signal(object)
    folder_delete_from_disk_requested = QtCore.Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("leftSidebar")
        self.setFixedWidth(224)
        self._active_section: str = "library"
        self._nav_buttons: dict[str, QtWidgets.QPushButton] = {}
        self._folder_buttons: list[QtWidgets.QPushButton] = []
        self._folder_paths: list[Path] = []
        self._folder_titles: list[str] = []
        self._queue_active: bool = False
        self._queue_hint: str = ""
        self._pulse_on: bool = False
        self._pulse_timer = QtCore.QTimer(self)
        self._pulse_timer.setInterval(650)
        self._pulse_timer.timeout.connect(self._on_pulse_tick)
        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(12, 14, 12, 12)
        layout.setSpacing(6)

        self.btn_new_folder = QtWidgets.QPushButton("Nova Pasta", self)
        self.btn_new_folder.setObjectName("primaryButton")
        self.btn_new_folder.setIcon(get_icon("folder_plus", color="#FFFFFF", size=16))
        self.btn_new_folder.setMinimumHeight(34)
        self.btn_new_folder.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_new_folder.clicked.connect(self.new_folder_requested.emit)
        self.btn_new_folder.setVisible(False)
        layout.addWidget(self.btn_new_folder)

        layout.addSpacing(2)

        lbl_explore = QtWidgets.QLabel("EXPLORAR", self)
        lbl_explore.setObjectName("sidebarSectionLabel")
        layout.addWidget(lbl_explore)

        nav_specs = (
            ("library", "Biblioteca", "layers"),
            ("feed", "Novidades", "sparkles"),
            ("favorites", "Favoritos", "star"),
            ("tags", "Tags", "tag"),
            ("autosync", "Auto-Sync", "refresh"),
            ("recent", "Recentes", "clock"),
            ("queue", "Fila", "activity"),
        )
        for sec_id, label, icon_name in nav_specs:
            btn = QtWidgets.QPushButton(label, self)
            btn.setObjectName("sidebarNavItem")
            btn.setIcon(get_icon(icon_name, size=16))
            btn.setCheckable(True)
            btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _checked=False, sid=sec_id: self._on_nav_clicked(sid))
            layout.addWidget(btn)
            self._nav_buttons[sec_id] = btn

        self.btn_all = self._nav_buttons["library"]
        self.btn_feed = self._nav_buttons["feed"]
        self.btn_favorites = self._nav_buttons["favorites"]
        self.btn_tags = self._nav_buttons["tags"]
        self.btn_autosync = self._nav_buttons["autosync"]
        self.btn_autosync.setVisible(False)
        self.btn_recent = self._nav_buttons["recent"]
        self.btn_recent.setVisible(False)
        self.btn_queue = self._nav_buttons["queue"]
        self.btn_queue.setToolTip("Ver fila e atividades")

        self.btn_duplicates = QtWidgets.QPushButton("Duplicatas", self)
        self.btn_duplicates.setObjectName("sidebarNavItem")
        self.btn_duplicates.setIcon(get_icon("copy", size=16))
        self.btn_duplicates.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_duplicates.setToolTip("Detectar e limpar arquivos duplicados")
        self.btn_duplicates.clicked.connect(self.duplicates_requested.emit)
        layout.addWidget(self.btn_duplicates)

        div_top = QtWidgets.QFrame(self)
        div_top.setObjectName("sectionDivider")
        layout.addWidget(div_top)

        lbl_folders = QtWidgets.QLabel("PASTAS", self)
        lbl_folders.setObjectName("sidebarSectionLabel")
        layout.addWidget(lbl_folders)

        self.folders_scroll = QtWidgets.QScrollArea(self)
        self.folders_scroll.setObjectName("transparentScroll")
        self.folders_scroll.setWidgetResizable(True)
        self.folders_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.folders_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self._folders_container = QtWidgets.QWidget(self.folders_scroll)
        self._folders_layout = QtWidgets.QVBoxLayout(self._folders_container)
        self._folders_layout.setContentsMargins(0, 0, 0, 0)
        self._folders_layout.setSpacing(2)
        self._folders_layout.addStretch()
        self.folders_scroll.setWidget(self._folders_container)
        layout.addWidget(self.folders_scroll, stretch=1)

        div_bottom = QtWidgets.QFrame(self)
        div_bottom.setObjectName("sectionDivider")
        layout.addWidget(div_bottom)

        space_row = QtWidgets.QHBoxLayout()
        space_row.setContentsMargins(8, 2, 8, 2)
        space_row.setSpacing(6)
        self.lbl_space_icon = QtWidgets.QLabel(self)
        self.lbl_space_icon.setPixmap(get_pixmap("hard_drive", size=13))
        space_row.addWidget(self.lbl_space_icon)

        self.lbl_space = QtWidgets.QLabel("--", self)
        self.lbl_space.setObjectName("subMutedLabel")
        space_row.addWidget(self.lbl_space, stretch=1)
        layout.addLayout(space_row)

        self.btn_settings = QtWidgets.QPushButton("Configurações", self)
        self.btn_settings.setObjectName("sidebarNavItem")
        self.btn_settings.setIcon(get_icon("settings", size=16))
        self.btn_settings.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_settings.clicked.connect(self.settings_requested.emit)
        layout.addWidget(self.btn_settings)

        self.set_active_section("library")

    def _on_nav_clicked(self, section: str) -> None:
        self.set_active_section(section)
        self.section_selected.emit(section)

    def set_active_section(self, section: str) -> None:
        self._active_section = section
        for sid, btn in self._nav_buttons.items():
            btn.blockSignals(True)
            btn.setChecked(bool(section) and sid == section)
            btn.blockSignals(False)

    def set_active_folder(self, active_folder=None) -> None:
        active_path = active_folder.path.resolve() if active_folder is not None else None
        for btn, fpath in zip(self._folder_buttons, self._folder_paths):
            btn.blockSignals(True)
            btn.setChecked(active_path is not None and fpath == active_path)
            btn.blockSignals(False)

    def set_folders(self, folders: list, active_folder=None) -> None:
        new_paths = [f.path.resolve() for f in folders]
        new_titles = [
            f"{f.title} ★" if getattr(f, "sync_priority", "normal") == "high" else f.title
            for f in folders
        ]
        if (
            self._folder_buttons
            and new_paths == self._folder_paths
            and new_titles == self._folder_titles
        ):
            self.set_active_folder(active_folder)
            return

        while self._folders_layout.count() > 1:
            item = self._folders_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._folder_buttons.clear()
        self._folder_paths = new_paths
        self._folder_titles = new_titles

        active_path = active_folder.path.resolve() if active_folder is not None else None
        fm = self.fontMetrics()
        for f, fpath, disp_title in zip(folders, new_paths, new_titles):
            elided = fm.elidedText(disp_title, QtCore.Qt.TextElideMode.ElideRight, 152)
            btn = QtWidgets.QPushButton(elided, self._folders_container)
            btn.setObjectName("sidebarNavItem")
            btn.setIcon(get_icon("folder", size=15))
            btn.setCheckable(True)
            btn.setChecked(active_path is not None and fpath == active_path)
            btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            is_high = getattr(f, "sync_priority", "normal") == "high"
            btn.setToolTip(f"{f.title} ({tr('Prioridade: Alta')})" if is_high else f.title)
            btn.clicked.connect(lambda _checked=False, target=f: self.folder_clicked.emit(target))
            btn.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
            btn.customContextMenuRequested.connect(
                lambda pos, target=f, b=btn: self._on_folder_context_menu(target, b.mapToGlobal(pos))
            )
            self._folders_layout.insertWidget(self._folders_layout.count() - 1, btn)
            self._folder_buttons.append(btn)

    def _on_folder_context_menu(self, folder, global_pos: QtCore.QPoint) -> None:
        menu = create_styled_menu(self)
        open_act = menu.addAction(get_icon("folder"), "Abrir Galeria")
        dl_act = menu.addAction(get_icon("download"), "Baixar / Adicionar à Fila")
        tags_act = menu.addAction(get_icon("tag"), "Importar Tags dos Sites")
        dup_act = menu.addAction(get_icon("copy"), "Detectar Duplicatas nesta Pasta")
        cfg_act = menu.addAction(get_icon("settings"), "Configurações da Pasta")

        prio_menu = menu.addMenu(get_icon("star"), "Prioridade de Verificação")
        prio_actions: dict[object, str] = {}
        cur_prio = getattr(folder, "sync_priority", "normal")
        for p_key, p_label in (("high", "Alta"), ("normal", "Normal"), ("low", "Baixa")):
            act = prio_menu.addAction(p_label)
            act.setCheckable(True)
            act.setChecked(cur_prio == p_key)
            prio_actions[act] = p_key

        menu.addSeparator()
        rename_act = menu.addAction(get_icon("edit"), "Renomear Galeria")
        remove_act = menu.addAction(get_icon("close"), "Remover da Biblioteca")
        del_disk_act = menu.addAction(get_icon("trash"), "Excluir Pasta do Disco")

        chosen = menu.exec(global_pos)
        if chosen == open_act:
            self.folder_clicked.emit(folder)
        elif chosen == dl_act:
            self.folder_download_requested.emit(folder)
        elif chosen == tags_act:
            self.folder_sync_tags_requested.emit(folder)
        elif chosen == dup_act:
            self.folder_duplicates_requested.emit(folder)
        elif chosen == cfg_act:
            self.folder_settings_requested.emit(folder)
        elif chosen in prio_actions:
            self.folder_priority_changed.emit(folder, prio_actions[chosen])
        elif chosen == rename_act:
            self.folder_rename_requested.emit(folder)
        elif chosen == remove_act:
            self.folder_delete_requested.emit(folder)
        elif chosen == del_disk_act:
            self.folder_delete_from_disk_requested.emit(folder)

    def set_counts(self, total_folders: int, autosync_count: int, free_space_text: str) -> None:
        self.btn_all.setText(tr(f"Biblioteca ({total_folders})" if total_folders else "Biblioteca"))
        self.btn_autosync.setText(tr(f"Auto-Sync ({autosync_count})" if autosync_count else "Auto-Sync"))
        self.lbl_space.setText(free_space_text or "--")

    def set_queue_active(self, active: bool, hint: str = "") -> None:
        self._queue_active = bool(active)
        self._queue_hint = hint or ""
        if self._queue_active:
            if not self._pulse_timer.isActive():
                self._pulse_on = True
                self._pulse_timer.start()
        else:
            self._pulse_timer.stop()
            self._pulse_on = False
        self._apply_queue_indicator()
        if hasattr(self, "btn_duplicates"):
            self.btn_duplicates.setIcon(get_icon("copy", size=16))

    def _on_pulse_tick(self) -> None:
        if not self._queue_active:
            self._pulse_timer.stop()
            return
        self._pulse_on = not self._pulse_on
        self._apply_queue_indicator()
        if hasattr(self, "btn_duplicates"):
            self.btn_duplicates.setIcon(get_icon("copy", size=16))

    def _apply_queue_indicator(self) -> None:
        if self._queue_active:
            color = "#30D158" if self._pulse_on else get_accent_color()
            self.btn_queue.setText(tr("Fila  ●"))
            self.btn_queue.setIcon(get_icon("activity", color=color, size=16))
            self.btn_queue.setToolTip(tr(self._queue_hint or "Atividade em andamento na fila"))
        else:
            self.btn_queue.setText(tr("Fila"))
            self.btn_queue.setIcon(get_icon("activity", size=16))
            self.btn_queue.setToolTip(tr("Ver fila e atividades"))

    def refresh_theme(self) -> None:
        self.btn_new_folder.setIcon(get_icon("folder_plus", color="#FFFFFF", size=16))
        icons = {
            "library": "layers",
            "feed": "sparkles",
            "favorites": "star",
            "tags": "tag",
            "autosync": "refresh",
            "recent": "clock",
            "queue": "activity",
        }
        for sid, icon_name in icons.items():
            if sid in self._nav_buttons:
                self._nav_buttons[sid].setIcon(get_icon(icon_name, size=16))
        self._apply_queue_indicator()
        if hasattr(self, "btn_duplicates"):
            self.btn_duplicates.setIcon(get_icon("copy", size=16))
        for btn in self._folder_buttons:
            btn.setIcon(get_icon("folder", size=15))
        self.lbl_space_icon.setPixmap(get_pixmap("hard_drive", size=13))
        self.btn_settings.setIcon(get_icon("settings", size=16))

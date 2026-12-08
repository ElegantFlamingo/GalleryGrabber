"""
First boot dialog: prompting user to select the default collection folder.
Supports all local and secondary drives (/var/mnt, /mnt, /media, /run/media, etc.)
with direct typing/pasting, quick drive buttons, and custom sidebar bookmarks.
"""

from pathlib import Path
import os
from PySide6 import QtCore, QtWidgets
from gallery_grabber.core.folder import discover_folders
from gallery_grabber.core.i18n import (
    LANGUAGE_LABELS,
    SUPPORTED_LANGUAGES,
    get_language,
    normalize_language,
    retranslate_widget_tree,
    set_language,
    tr,
)
from gallery_grabber.ui.icons import get_icon, get_pixmap
from gallery_grabber.ui.dialog_chrome import setup_frameless_dialog_surface, run_non_modal_dialog


def detect_available_drives() -> list[tuple[str, Path]]:
    """
    Detects mounted secondary drives, home directory, and system root.
    Resolves symlinks and checks device/inode to prevent duplicate mount entries.
    Returns a list of tuples: (display_name, Path).
    """
    drives = []
    seen_paths = set()
    seen_inodes = set()

    def add_drive(prefix_kind: str, path: Path | str) -> None:
        try:
            p = Path(path).resolve()
            if not p.is_dir():
                return
            st = p.stat()
            ident = (st.st_dev, st.st_ino)
            if p in seen_paths or ident in seen_inodes:
                return
            seen_paths.add(p)
            seen_inodes.add(ident)
            if prefix_kind == "home":
                name = "Pasta Pessoal"
            elif prefix_kind == "root":
                name = "Raiz do Sistema"
            else:
                name = p.name if p.name else str(p)
            drives.append((f"{name} ({p})", p))
        except Exception:
            pass

    # 1. Check known secondary mount points
    search_dirs = ["/var/mnt", "/run/media", "/media", "/mnt"]
    for base in search_dirs:
        p = Path(base)
        if p.is_dir():
            try:
                for sub in p.iterdir():
                    if sub.is_dir():
                        add_drive("drive", sub)
            except Exception:
                pass

    # 2. Check /proc/mounts for any additional unique mounts
    try:
        with open("/proc/mounts", "r") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 2:
                    target = parts[1]
                    if target.startswith(("/var/mnt/", "/run/media/", "/media/", "/mnt/")):
                        add_drive("drive", target)
    except Exception:
        pass

    # 3. User Home
    add_drive("home", Path.home())

    # 4. System Root
    add_drive("root", Path("/"))

    return drives


def _set_label_status(label: QtWidgets.QLabel, object_name: str, text: str) -> None:
    label.setObjectName(object_name)
    label.setStyleSheet("")
    label.setText(tr(text))
    style = label.style()
    if style:
        style.unpolish(label)
        style.polish(label)


class FirstBootDialog(QtWidgets.QDialog):
    folder_selected = QtCore.Signal(str)
    language_changed = QtCore.Signal(str)

    def __init__(self, parent=None, current_folder: Path | None = None):
        super().__init__(parent)
        self.setWindowTitle("Configuração da Pasta Padrão — GalleryGrabber")
        self.setMinimumSize(620, 440)

        self.selected_path: Path | None = current_folder
        self.selected_language: str = get_language()
        self.available_drives = detect_available_drives()
        self._drive_buttons: list[tuple[Path, QtWidgets.QPushButton]] = []

        self.setup_ui()
        if self.selected_path:
            self.path_input.setText(str(self.selected_path))
        if self.selected_language != "pt_BR":
            retranslate_widget_tree(self)
            self._update_drive_button_labels()

    def setup_ui(self) -> None:
        self.dialog_header, surface_layout = setup_frameless_dialog_surface(self, "Pasta Padrão de Coleção")

        content_widget = QtWidgets.QWidget(self)
        layout = QtWidgets.QVBoxLayout(content_widget)
        layout.setContentsMargins(24, 18, 24, 22)
        layout.setSpacing(12)
        surface_layout.addWidget(content_widget, stretch=1)

        # Language Selector Row
        lang_row = QtWidgets.QHBoxLayout()
        lang_row.setSpacing(8)
        lang_icon = QtWidgets.QLabel(content_widget)
        lang_icon.setPixmap(get_pixmap("globe", size=15))
        lang_row.addWidget(lang_icon)

        self.lbl_language = QtWidgets.QLabel("Idioma / Language:", content_widget)
        self.lbl_language.setObjectName("sectionTitle")
        lang_row.addWidget(self.lbl_language)

        self.lang_combo = QtWidgets.QComboBox(content_widget)
        self.lang_combo.setProperty("_i18n_skip_items", True)
        self.lang_combo.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        for code in SUPPORTED_LANGUAGES:
            self.lang_combo.addItem(LANGUAGE_LABELS[code], code)
        lang_idx = self.lang_combo.findData(self.selected_language)
        if lang_idx >= 0:
            self.lang_combo.setCurrentIndex(lang_idx)
        self.lang_combo.currentIndexChanged.connect(self._on_language_changed)
        lang_row.addWidget(self.lang_combo)
        lang_row.addStretch()
        layout.addLayout(lang_row)

        desc = QtWidgets.QLabel(
            "Selecione onde suas galerias e mídias serão salvas. "
            "Você pode selecionar uma pasta em qualquer disco rígido (incluindo drives secundários), "
            "digitar/colar o caminho diretamente, ou usar os atalhos rápidos abaixo.",
            self
        )
        desc.setObjectName("subtitleLabel")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        # Quick drive shortcuts bar (horizontally scrollable so many drives never overflow)
        if self.available_drives:
            drives_box = QtWidgets.QFrame(self)
            drives_box.setObjectName("cardFrame")
            drives_layout = QtWidgets.QVBoxLayout(drives_box)
            drives_layout.setContentsMargins(12, 10, 12, 10)
            drives_layout.setSpacing(6)

            drives_title = QtWidgets.QLabel("Discos e Unidades Detectadas (clique para selecionar):", drives_box)
            drives_title.setObjectName("sectionCaption")
            drives_layout.addWidget(drives_title)

            chips_scroll = QtWidgets.QScrollArea(drives_box)
            chips_scroll.setWidgetResizable(True)
            chips_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
            chips_scroll.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            chips_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            chips_scroll.setFixedHeight(44)

            chips_container = QtWidgets.QWidget(chips_scroll)
            chips_layout = QtWidgets.QHBoxLayout(chips_container)
            chips_layout.setContentsMargins(0, 0, 0, 2)
            chips_layout.setSpacing(8)

            home_resolved = Path.home().resolve()
            root_resolved = Path("/").resolve()
            for label, drive_path in self.available_drives:
                icon_name = "home" if drive_path == home_resolved else ("folder" if drive_path == root_resolved else "hard_drive")
                btn = QtWidgets.QPushButton(label, chips_container)
                btn.setIcon(get_icon(icon_name, size=14))
                btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
                btn.setStyleSheet("padding: 5px 10px; font-size: 12px; font-weight: 500; text-align: left;")
                btn.clicked.connect(lambda checked=False, p=drive_path: self.set_drive_path(p))
                chips_layout.addWidget(btn)
                self._drive_buttons.append((drive_path, btn))

            chips_layout.addStretch()
            chips_scroll.setWidget(chips_container)
            drives_layout.addWidget(chips_scroll)
            layout.addWidget(drives_box)

        # Folder Input and Browse Row
        folder_label = QtWidgets.QLabel("Caminho da Pasta:", self)
        folder_label.setObjectName("sectionTitle")
        layout.addWidget(folder_label)

        picker_layout = QtWidgets.QHBoxLayout()
        picker_layout.setSpacing(8)

        self.path_input = QtWidgets.QLineEdit(self)
        self.path_input.setPlaceholderText("Digite, cole o caminho ou clique em Procurar... (ex: /home/usuario/Galerias)")
        self.path_input.textChanged.connect(self.on_path_text_changed)
        picker_layout.addWidget(self.path_input, stretch=1)

        browse_btn = QtWidgets.QPushButton("Procurar...", self)
        browse_btn.setIcon(get_icon("folder"))
        browse_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        browse_btn.clicked.connect(self.browse_folder)
        picker_layout.addWidget(browse_btn)

        layout.addLayout(picker_layout)

        # Feedback & Discovery Label
        self.feedback_label = QtWidgets.QLabel("", self)
        self.feedback_label.setObjectName("mutedLabel")
        self.feedback_label.setWordWrap(True)
        self.feedback_label.setMinimumHeight(24)
        layout.addWidget(self.feedback_label)

        layout.addStretch()

        # Bottom Buttons
        btn_layout = QtWidgets.QHBoxLayout()
        btn_layout.setSpacing(10)
        btn_layout.addStretch()

        cancel_btn = QtWidgets.QPushButton("Cancelar", self)
        cancel_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        cancel_btn.clicked.connect(self.reject)
        btn_layout.addWidget(cancel_btn)

        self.confirm_btn = QtWidgets.QPushButton("Confirmar e Abrir", self)
        self.confirm_btn.setIcon(get_icon("folder_plus", color="#FFFFFF"))
        self.confirm_btn.setObjectName("primaryButton")
        self.confirm_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.confirm_btn.setEnabled(False)
        self.confirm_btn.clicked.connect(self.validate_and_accept)
        btn_layout.addWidget(self.confirm_btn)

        layout.addLayout(btn_layout)

    def _update_drive_button_labels(self) -> None:
        home_resolved = Path.home().resolve()
        root_resolved = Path("/").resolve()
        for drive_path, btn in getattr(self, "_drive_buttons", []):
            if drive_path == home_resolved:
                btn.setText(f"{tr('Pasta Pessoal')} ({drive_path})")
            elif drive_path == root_resolved:
                btn.setText(f"{tr('Raiz do Sistema')} ({drive_path})")

    def _on_language_changed(self) -> None:
        self.selected_language = normalize_language(self.lang_combo.currentData())
        set_language(self.selected_language)
        retranslate_widget_tree(self)
        self._update_drive_button_labels()
        if self.path_input.text().strip():
            self.on_path_text_changed(self.path_input.text())
        self.language_changed.emit(self.selected_language)

    def get_selected_language(self) -> str:
        return self.selected_language

    def set_drive_path(self, path: Path) -> None:
        self.path_input.setText(str(path))

    def on_path_text_changed(self, text: str) -> None:
        clean = text.strip()
        if not clean:
            self.selected_path = None
            self.confirm_btn.setEnabled(False)
            _set_label_status(self.feedback_label, "mutedLabel", "Nenhuma pasta informada.")
            return

        p = Path(clean).resolve()
        if p.is_dir():
            self.selected_path = p
            self.confirm_btn.setEnabled(True)

            existing = discover_folders(p)
            if existing:
                _set_label_status(
                    self.feedback_label,
                    "statusSuccess",
                    f"Encontrada(s) {len(existing)} galeria(s) existente(s) nesta pasta. "
                    "Elas serão importadas automaticamente!",
                )
            else:
                _set_label_status(
                    self.feedback_label,
                    "statusInfo",
                    "Pasta existente e válida selecionada.",
                )
        else:
            # Check if parent exists so it can be created
            if p.parent.is_dir():
                self.selected_path = p
                self.confirm_btn.setEnabled(True)
                _set_label_status(
                    self.feedback_label,
                    "statusWarning",
                    f"A pasta '{p.name}' será criada automaticamente ao confirmar.",
                )
            else:
                self.selected_path = None
                self.confirm_btn.setEnabled(False)
                _set_label_status(
                    self.feedback_label,
                    "statusError",
                    "O caminho informado não existe.",
                )

    def browse_folder(self) -> None:
        # Determine best starting directory (prioritizing current secondary drive or input)
        start_dir = None
        if self.selected_path and self.selected_path.is_dir():
            start_dir = str(self.selected_path)
        elif self.path_input.text().strip():
            candidate = Path(self.path_input.text().strip()).resolve()
            if candidate.is_dir():
                start_dir = str(candidate)

        if not start_dir:
            # Look for secondary drive first
            for _, d_path in self.available_drives:
                if str(d_path).startswith(("/var/mnt", "/run/media", "/media", "/mnt")):
                    start_dir = str(d_path)
                    break

        if not start_dir:
            start_dir = str(Path.home())

        # Create QFileDialog with sidebar bookmarks for all drives
        dialog = QtWidgets.QFileDialog(self, tr("Selecione a Pasta de Galerias"), start_dir)
        dialog.setFileMode(QtWidgets.QFileDialog.FileMode.Directory)
        dialog.setOption(QtWidgets.QFileDialog.Option.ShowDirsOnly, True)

        # Set sidebar URLs so all drives show up in the left sidebar
        sidebar_urls = []
        for _, d_path in self.available_drives:
            sidebar_urls.append(QtCore.QUrl.fromLocalFile(str(d_path)))
        dialog.setSidebarUrls(sidebar_urls)

        if dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            selected_dirs = dialog.selectedFiles()
            if selected_dirs:
                chosen = Path(selected_dirs[0]).resolve()
                self.path_input.setText(str(chosen))

    def validate_and_accept(self) -> None:
        if self.selected_path:
            self.selected_path.mkdir(parents=True, exist_ok=True)
            self.accept()

    def exec(self) -> int:
        return run_non_modal_dialog(self)

    def get_selected_path(self) -> Path | None:
        return self.selected_path

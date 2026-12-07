"""
Dialog for creating a new gallery folder with links and recurrence settings.
"""

from pathlib import Path
from PySide6 import QtCore, QtGui, QtWidgets
import urllib.parse
from gallery_grabber.core.downloader import validate_url
from gallery_grabber.core.folder import is_unsafe_link_target
from gallery_grabber.core.gdl_bootstrap import (
    ORGANIZATION_MODES,
    any_url_is_twitter_account,
    any_url_supports_chapter_organization,
    extract_twitter_account_base,
)
from gallery_grabber.core.security import sanitize_folder_name
from gallery_grabber.ui.icons import get_icon, get_pixmap
from gallery_grabber.ui.dialog_chrome import setup_frameless_dialog_surface, run_non_modal_dialog
from gallery_grabber.ui.theme import get_accent_color
from gallery_grabber.ui.twitter_options import TwitterOptionsWidget


_KNOWN_PROVIDER_NAMES: tuple[tuple[str, str], ...] = (
    ("x.com", "X / Twitter"),
    ("twitter.com", "X / Twitter"),
    ("pixiv.net", "Pixiv"),
    ("danbooru.donmai.us", "Danbooru"),
    ("gelbooru.com", "Gelbooru"),
    ("mangafire.to", "MangaFire"),
    ("mangadex.org", "MangaDex"),
    ("kemono.su", "Kemono"),
    ("kemono.cr", "Kemono"),
    ("coomer.su", "Coomer"),
    ("reddit.com", "Reddit"),
    ("deviantart.com", "DeviantArt"),
)


def detect_link_providers(urls: list[str]) -> tuple[list[tuple[str, int]], int]:
    """Identifies known gallery providers and counts invalid URLs from a raw URL list."""
    counts: dict[str, int] = {}
    order: list[str] = []
    invalid_count = 0

    for raw in urls:
        clean = raw.strip()
        if not clean:
            continue
        try:
            validate_url(clean)
        except ValueError:
            invalid_count += 1
            continue

        host = (urllib.parse.urlsplit(clean).hostname or "").lower()
        provider = ""
        for domain, label in _KNOWN_PROVIDER_NAMES:
            if host == domain or host.endswith(f".{domain}"):
                provider = label
                break
        if not provider:
            provider = host.removeprefix("www.") or "Link Web"

        if provider not in counts:
            counts[provider] = 0
            order.append(provider)
        counts[provider] += 1

    return [(name, counts[name]) for name in order], invalid_count


def suggest_folder_name_from_urls(urls: list[str]) -> str:
    """Derives a clean folder name suggestion from the first recognized gallery URL."""
    for raw in urls:
        clean = raw.strip()
        if not clean:
            continue
        try:
            validate_url(clean)
        except ValueError:
            continue

        tw_base = extract_twitter_account_base(clean)
        if tw_base:
            handle = tw_base.rstrip("/").rsplit("/", 1)[-1]
            try:
                return sanitize_folder_name(handle)
            except Exception:
                pass

        parsed = urllib.parse.urlsplit(clean)
        segments = [seg for seg in parsed.path.split("/") if seg]
        if segments:
            candidate = segments[-1]
            if candidate.lower() in {"posts", "artworks", "illustrations", "media", "with_replies", "tweets"} and len(segments) >= 2:
                candidate = segments[-2]
            try:
                return sanitize_folder_name(candidate)
            except Exception:
                pass

        host = (parsed.hostname or "").removeprefix("www.")
        if host:
            try:
                return sanitize_folder_name(host.split(".")[0])
            except Exception:
                pass
    return ""


COOLDOWN_PRESETS: tuple[tuple[int, str], ...] = (
    (15, "15 minutos"),
    (30, "30 minutos"),
    (60, "1 hora"),
    (120, "2 horas"),
    (240, "4 horas"),
    (360, "6 horas"),
    (720, "12 horas"),
    (1440, "24 horas (1 dia)"),
)


class CooldownComboBox(QtWidgets.QComboBox):
    """Controlled dropdown selector for recurring verification intervals."""

    valueChanged = QtCore.Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setEditable(False)
        self.setMinimumWidth(145)
        for minutes, label in COOLDOWN_PRESETS:
            self.addItem(label, minutes)
        self.setValue(60)
        self.currentIndexChanged.connect(self._emit_value_changed)

    def _emit_value_changed(self, _index: int) -> None:
        self.valueChanged.emit(self.value())

    def value(self) -> int:
        data = self.currentData()
        return int(data) if data is not None else 60

    def setValue(self, minutes: int) -> None:
        target = int(minutes)
        idx = self.findData(target)
        if idx < 0 and self.count() > 0:
            idx = min(
                range(self.count()),
                key=lambda i: abs(int(self.itemData(i)) - target),
            )
        if idx >= 0:
            self.setCurrentIndex(idx)


class OrganizationComboBox(QtWidgets.QComboBox):
    """Controlled dropdown selector for folder download organization modes."""

    valueChanged = QtCore.Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setEditable(False)
        self.setMinimumWidth(210)
        for mode_id, label in ORGANIZATION_MODES:
            self.addItem(label, mode_id)
        self.setValue("auto")
        self.currentIndexChanged.connect(self._emit_value_changed)

    def _emit_value_changed(self, _index: int) -> None:
        self.valueChanged.emit(self.value())

    def value(self) -> str:
        data = self.currentData()
        return str(data) if data is not None else "auto"

    def setValue(self, mode: str) -> None:
        clean = str(mode or "auto").strip().lower()
        idx = self.findData(clean)
        if idx < 0:
            idx = self.findData("auto")
        if idx >= 0:
            self.setCurrentIndex(idx)


class NewFolderDialog(QtWidgets.QDialog):
    def __init__(self, parent=None, default_dir: Path | str | None = None):
        super().__init__(parent)
        self.setWindowTitle("Adicionar Pasta — GalleryGrabber")
        self.setMinimumWidth(560)
        self.setMaximumWidth(640)
        self._default_dir = str(Path(default_dir).resolve()) if default_dir else ""
        self._mode: str = "new"
        self._suggested_name: str = ""
        self.setup_ui()

    def exec(self) -> int:
        return run_non_modal_dialog(self)

    def setup_ui(self) -> None:
        self.dialog_header, surface_layout = setup_frameless_dialog_surface(self, "Adicionar Pasta")

        # Hero Banner
        hero_frame = QtWidgets.QFrame(self)
        hero_frame.setObjectName("dialogHeroFrame")
        hero_layout = QtWidgets.QHBoxLayout(hero_frame)
        hero_layout.setContentsMargins(24, 14, 24, 14)
        hero_layout.setSpacing(12)

        hero_badge = QtWidgets.QFrame(hero_frame)
        hero_badge.setObjectName("heroIconBadge")
        hero_badge.setFixedSize(40, 40)
        badge_layout = QtWidgets.QVBoxLayout(hero_badge)
        badge_layout.setContentsMargins(0, 0, 0, 0)
        badge_layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        hero_icon = QtWidgets.QLabel(hero_badge)
        accent = get_accent_color()
        hero_icon.setPixmap(get_pixmap("folder_plus", color=accent, size=20))
        badge_layout.addWidget(hero_icon)
        hero_layout.addWidget(hero_badge)

        hero_text_col = QtWidgets.QVBoxLayout()
        hero_text_col.setContentsMargins(0, 0, 0, 0)
        hero_text_col.setSpacing(2)
        hero_title = QtWidgets.QLabel("Adicionar Pasta", hero_frame)
        hero_title.setObjectName("cardTitle")
        hero_sub = QtWidgets.QLabel(
            "Crie uma nova pasta ou vincule uma pasta existente do sistema.",
            hero_frame,
        )
        hero_sub.setObjectName("subMutedLabel")
        hero_text_col.addWidget(hero_title)
        hero_text_col.addWidget(hero_sub)
        hero_layout.addLayout(hero_text_col, stretch=1)

        surface_layout.addWidget(hero_frame)

        content_widget = QtWidgets.QWidget(self)
        layout = QtWidgets.QVBoxLayout(content_widget)
        layout.setContentsMargins(24, 16, 24, 20)
        layout.setSpacing(12)
        surface_layout.addWidget(content_widget, stretch=1)

        # Mode switch: Nova Pasta vs Pasta Existente
        mode_row = QtWidgets.QHBoxLayout()
        mode_row.setSpacing(8)
        self.btn_mode_new = QtWidgets.QPushButton("Nova Pasta", self)
        self.btn_mode_new.setObjectName("filterTabBtn")
        self.btn_mode_new.setCheckable(True)
        self.btn_mode_new.setChecked(True)
        self.btn_mode_new.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_mode_new.clicked.connect(lambda: self.set_mode("new"))

        self.btn_mode_existing = QtWidgets.QPushButton("Pasta Existente", self)
        self.btn_mode_existing.setObjectName("filterTabBtn")
        self.btn_mode_existing.setCheckable(True)
        self.btn_mode_existing.setChecked(False)
        self.btn_mode_existing.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_mode_existing.clicked.connect(lambda: self.set_mode("existing"))

        mode_row.addWidget(self.btn_mode_new)
        mode_row.addWidget(self.btn_mode_existing)
        mode_row.addStretch()
        layout.addLayout(mode_row)

        # Target / existing directory picker
        self.dir_label = QtWidgets.QLabel("Diretório de Destino", self)
        self.dir_label.setObjectName("sectionTitle")
        layout.addWidget(self.dir_label)

        dir_row = QtWidgets.QHBoxLayout()
        dir_row.setSpacing(8)
        self.dir_input = QtWidgets.QLineEdit(self)
        self.dir_input.setText(self._default_dir)
        self.dir_input.setPlaceholderText("Diretório padrão da biblioteca")
        dir_row.addWidget(self.dir_input, stretch=1)

        self.btn_browse_dir = QtWidgets.QPushButton("Escolher...", self)
        self.btn_browse_dir.setIcon(get_icon("folder"))
        self.btn_browse_dir.setAutoDefault(False)
        self.btn_browse_dir.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_browse_dir.clicked.connect(self._browse_directory)
        dir_row.addWidget(self.btn_browse_dir)
        layout.addLayout(dir_row)

        # Name input + inline suggestion chip
        name_header = QtWidgets.QHBoxLayout()
        name_label = QtWidgets.QLabel("Título da Pasta", self)
        name_label.setObjectName("sectionTitle")
        name_header.addWidget(name_label)
        name_header.addStretch()

        self.btn_suggest_name = QtWidgets.QPushButton("", self)
        self.btn_suggest_name.setObjectName("suggestChipBtn")
        self.btn_suggest_name.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_suggest_name.setToolTip("Preencher título sugerido a partir do link")
        self.btn_suggest_name.setVisible(False)
        self.btn_suggest_name.clicked.connect(self._apply_suggested_name)
        name_header.addWidget(self.btn_suggest_name)
        layout.addLayout(name_header)

        self.name_input = QtWidgets.QLineEdit(self)
        self.name_input.setPlaceholderText("Ex: Artistas Favoritos, Wallpapers, Coleções...")
        self.name_input.textChanged.connect(self._on_name_text_changed)
        self.name_input.returnPressed.connect(self.validate_and_accept)
        layout.addWidget(self.name_input)

        # URLs input + live provider chips
        urls_header = QtWidgets.QHBoxLayout()
        urls_label = QtWidgets.QLabel("Links de Origem", self)
        urls_label.setObjectName("sectionTitle")
        urls_header.addWidget(urls_label)
        urls_header.addStretch()
        urls_hint = QtWidgets.QLabel("Uma URL por linha", self)
        urls_hint.setObjectName("subMutedLabel")
        urls_header.addWidget(urls_hint)
        layout.addLayout(urls_header)

        self.urls_input = QtWidgets.QTextEdit(self)
        self.urls_input.setMinimumHeight(92)
        self.urls_input.setMaximumHeight(124)
        self.urls_input.setPlaceholderText(
            "Cole aqui os links das galerias ou perfis...\n"
            "https://x.com/...\n"
            "https://www.pixiv.net/users/..."
        )
        self.urls_input.textChanged.connect(self._update_org_visibility)
        layout.addWidget(self.urls_input)

        self.providers_container = QtWidgets.QWidget(self)
        self.providers_layout = QtWidgets.QHBoxLayout(self.providers_container)
        self.providers_layout.setContentsMargins(0, 0, 0, 0)
        self.providers_layout.setSpacing(6)
        layout.addWidget(self.providers_container)

        # Auto sync + contextual options card
        sync_group = QtWidgets.QFrame(self)
        sync_group.setObjectName("cardFrame")
        sync_layout = QtWidgets.QVBoxLayout(sync_group)
        sync_layout.setContentsMargins(14, 12, 14, 12)
        sync_layout.setSpacing(8)

        self.auto_sync_check = QtWidgets.QCheckBox("Sincronização automática em segundo plano", self)
        self.auto_sync_check.setChecked(False)
        self.auto_sync_check.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.auto_sync_check.toggled.connect(self.on_auto_sync_toggled)
        sync_layout.addWidget(self.auto_sync_check)

        self.cooldown_container = QtWidgets.QWidget(sync_group)
        cooldown_row = QtWidgets.QHBoxLayout(self.cooldown_container)
        cooldown_row.setContentsMargins(24, 0, 0, 0)
        cooldown_row.setSpacing(10)

        cooldown_label = QtWidgets.QLabel("Intervalo de Verificação:", self.cooldown_container)
        cooldown_label.setObjectName("mutedLabel")
        cooldown_row.addWidget(cooldown_label)

        self.cooldown_spin = CooldownComboBox(self.cooldown_container)
        self.cooldown_spin.setValue(60)
        self.cooldown_spin.setEnabled(False)
        self.cooldown_spin.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        cooldown_row.addWidget(self.cooldown_spin)
        cooldown_row.addStretch()

        self.cooldown_container.setVisible(False)
        sync_layout.addWidget(self.cooldown_container)

        self.contextual_divider = QtWidgets.QFrame(sync_group)
        self.contextual_divider.setObjectName("sectionDivider")
        self.contextual_divider.setVisible(False)
        sync_layout.addWidget(self.contextual_divider)

        self.org_container = QtWidgets.QWidget(sync_group)
        org_row = QtWidgets.QHBoxLayout(self.org_container)
        org_row.setContentsMargins(0, 0, 0, 0)
        org_row.setSpacing(10)

        org_label = QtWidgets.QLabel("Organização dos Arquivos:", self.org_container)
        org_label.setObjectName("mutedLabel")
        org_row.addWidget(org_label)

        self.org_combo = OrganizationComboBox(self.org_container)
        self.org_combo.setValue("auto")
        self.org_combo.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        org_row.addWidget(self.org_combo, stretch=1)

        self.org_container.setVisible(False)
        sync_layout.addWidget(self.org_container)

        self.twitter_options = TwitterOptionsWidget(sync_group)
        self.twitter_options.setVisible(False)
        sync_layout.addWidget(self.twitter_options)
        layout.addWidget(sync_group)

        # Error label (only visible on validation error)
        self.error_label = QtWidgets.QLabel("", self)
        self.error_label.setObjectName("statusError")
        self.error_label.setWordWrap(True)
        self.error_label.setVisible(False)
        layout.addWidget(self.error_label)

        footer_divider = QtWidgets.QFrame(self)
        footer_divider.setObjectName("sectionDivider")
        layout.addWidget(footer_divider)

        # Action Buttons
        btn_layout = QtWidgets.QHBoxLayout()
        btn_layout.setSpacing(10)

        shortcut_hint = QtWidgets.QLabel("Atalho: Ctrl+Enter para criar", self)
        shortcut_hint.setObjectName("subMutedLabel")
        btn_layout.addWidget(shortcut_hint)
        btn_layout.addStretch()

        cancel_btn = QtWidgets.QPushButton("Cancelar", self)
        cancel_btn.setAutoDefault(False)
        cancel_btn.setDefault(False)
        cancel_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        cancel_btn.clicked.connect(self.reject)
        btn_layout.addWidget(cancel_btn)

        self.create_btn = QtWidgets.QPushButton("Adicionar Pasta", self)
        self.create_btn.setIcon(get_icon("folder_plus", color="#FFFFFF"))
        self.create_btn.setObjectName("primaryButton")
        self.create_btn.setAutoDefault(True)
        self.create_btn.setDefault(True)
        self.create_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.create_btn.clicked.connect(self.validate_and_accept)
        btn_layout.addWidget(self.create_btn)

        layout.addLayout(btn_layout)

        ctx = QtCore.Qt.ShortcutContext.WidgetWithChildrenShortcut
        self._sc_ctrl_return = QtGui.QShortcut(QtGui.QKeySequence("Ctrl+Return"), self, context=ctx)
        self._sc_ctrl_return.activated.connect(self.validate_and_accept)
        self._sc_ctrl_enter = QtGui.QShortcut(QtGui.QKeySequence("Ctrl+Enter"), self, context=ctx)
        self._sc_ctrl_enter.activated.connect(self.validate_and_accept)

        self._refresh_provider_chips([])
        self.adjustSize()

    def _clean_urls(self) -> list[str]:
        raw_urls = self.urls_input.toPlainText().strip().splitlines()
        return [u.strip() for u in raw_urls if u.strip() and not u.strip().startswith("#")]

    def _set_error(self, message: str) -> None:
        self.error_label.setText(message)
        self.error_label.setVisible(bool(message))

    def _refresh_provider_chips(self, urls: list[str]) -> None:
        while self.providers_layout.count():
            item = self.providers_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        providers, invalid_count = detect_link_providers(urls)
        if not providers and invalid_count == 0:
            lbl = QtWidgets.QLabel(
                "Nenhum link adicionado (você poderá adicionar depois).",
                self.providers_container,
            )
            lbl.setObjectName("subMutedLabel")
            self.providers_layout.addWidget(lbl)
            self.providers_layout.addStretch()
            return

        for label, count in providers:
            chip = QtWidgets.QLabel(
                f"{label} · {count}" if count > 1 else label,
                self.providers_container,
            )
            chip.setObjectName("providerChip")
            self.providers_layout.addWidget(chip)

        if invalid_count > 0:
            warn_text = "1 link inválido" if invalid_count == 1 else f"{invalid_count} links inválidos"
            warn_lbl = QtWidgets.QLabel(warn_text, self.providers_container)
            warn_lbl.setObjectName("badgeWarning")
            self.providers_layout.addWidget(warn_lbl)

        self.providers_layout.addStretch()

    def _update_name_suggestion(self, urls: list[str]) -> None:
        if self.name_input.text().strip():
            self.btn_suggest_name.setVisible(False)
            self._suggested_name = ""
            return
        suggestion = suggest_folder_name_from_urls(urls)
        self._suggested_name = suggestion
        if suggestion:
            self.btn_suggest_name.setText(f"Usar \"{suggestion}\"")
            self.btn_suggest_name.setVisible(True)
        else:
            self.btn_suggest_name.setVisible(False)

    def _on_name_text_changed(self, text: str) -> None:
        if text.strip():
            self.btn_suggest_name.setVisible(False)
        else:
            self._update_name_suggestion(self._clean_urls())

    def _apply_suggested_name(self) -> None:
        if self._suggested_name:
            self.name_input.setText(self._suggested_name)
            self.btn_suggest_name.setVisible(False)

    def _update_org_visibility(self) -> None:
        urls = self._clean_urls()
        show_chapter = any_url_supports_chapter_organization(urls)
        show_twitter = any_url_is_twitter_account(urls)
        self.org_container.setVisible(show_chapter)
        self.twitter_options.setVisible(show_twitter)
        self.contextual_divider.setVisible(show_chapter or show_twitter)
        self._refresh_provider_chips(urls)
        self._update_name_suggestion(urls)
        self.adjustSize()

    def on_auto_sync_toggled(self, checked: bool) -> None:
        self.cooldown_spin.setEnabled(checked)
        self.cooldown_container.setVisible(checked)
        self.adjustSize()

    def set_mode(self, mode: str) -> None:
        self._mode = "existing" if mode == "existing" else "new"
        is_existing = self._mode == "existing"
        self.btn_mode_new.blockSignals(True)
        self.btn_mode_existing.blockSignals(True)
        self.btn_mode_new.setChecked(not is_existing)
        self.btn_mode_existing.setChecked(is_existing)
        self.btn_mode_new.blockSignals(False)
        self.btn_mode_existing.blockSignals(False)

        if is_existing:
            self.dir_label.setText("Pasta Existente")
            self.dir_input.setPlaceholderText("Selecione uma pasta existente no disco...")
            if self._default_dir and self.dir_input.text().strip() == self._default_dir:
                self.dir_input.clear()
        else:
            self.dir_label.setText("Diretório de Destino")
            self.dir_input.setPlaceholderText("Diretório padrão da biblioteca")
            if not self.dir_input.text().strip() and self._default_dir:
                self.dir_input.setText(self._default_dir)
        self._set_error("")

    def _browse_directory(self) -> None:
        start_dir = self.dir_input.text().strip() or self._default_dir or str(Path.home())
        title = (
            "Selecionar Pasta Existente"
            if self._mode == "existing"
            else "Escolher Diretório de Destino"
        )
        chosen = QtWidgets.QFileDialog.getExistingDirectory(self, title, start_dir)
        if chosen:
            self.dir_input.setText(chosen)
            if self._mode == "existing" and not self.name_input.text().strip():
                self.name_input.setText(Path(chosen).name)

    def validate_and_accept(self) -> None:
        raw_dir = self.dir_input.text().strip()
        raw_name = self.name_input.text().strip()

        if self._mode == "existing":
            if not raw_dir or not Path(raw_dir).is_dir():
                self._set_error("Por favor, selecione uma pasta existente válida.")
                return
            resolved_dir = Path(raw_dir).resolve()
            if is_unsafe_link_target(resolved_dir):
                self._set_error("Por segurança, não é permitido vincular esta pasta do sistema.")
                return
            if not raw_name:
                raw_name = resolved_dir.name
                self.name_input.setText(raw_name)
        else:
            if not raw_name:
                self._set_error("Por favor, informe um título para a pasta.")
                return
            try:
                sanitize_folder_name(raw_name)
            except Exception as e:
                self._set_error(str(e))
                return
            if raw_dir and not Path(raw_dir).is_dir():
                self._set_error("O diretório de destino selecionado não existe.")
                return

        raw_urls = self.urls_input.toPlainText().strip().splitlines()
        for raw_u in raw_urls:
            clean_u = raw_u.strip()
            if not clean_u or clean_u.startswith("#"):
                continue
            try:
                validate_url(clean_u)
            except ValueError as e:
                self._set_error(str(e))
                return

        self._set_error("")
        self.accept()

    def get_data(self) -> dict:
        raw_urls = self.urls_input.toPlainText().strip().splitlines()
        clean_urls = [u.strip() for u in raw_urls if u.strip() and not u.strip().startswith("#")]

        return {
            "mode": self._mode,
            "directory": self.dir_input.text().strip(),
            "title": self.name_input.text().strip(),
            "urls": clean_urls,
            "auto_sync": self.auto_sync_check.isChecked(),
            "cooldown_minutes": self.cooldown_spin.value(),
            "organization_mode": self.org_combo.value(),
            "twitter_download_mode": self.twitter_options.mode(),
            "twitter_categories": self.twitter_options.selected_categories(),
            "twitter_organize_by_category": self.twitter_options.organize_by_category(),
        }

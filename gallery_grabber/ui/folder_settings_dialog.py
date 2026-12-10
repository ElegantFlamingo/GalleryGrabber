"""
Per-folder settings and quick-actions modal dialog (Option 1: Apple Photos-inspired single-sidebar workflow).
"""

from __future__ import annotations

from datetime import datetime
from PySide6 import QtCore, QtWidgets

from gallery_grabber.core.config import AppConfig
from gallery_grabber.core.downloader import validate_url
from gallery_grabber.core.folder import SYNC_PRIORITY_LEVELS, GalleryFolder
from gallery_grabber.core.i18n import tr
from gallery_grabber.core.operations import delete_media_items
from gallery_grabber.core.tags import COMMON_TAG_FILTER_PRESETS
from gallery_grabber.core.gdl_bootstrap import (
    any_url_is_twitter_account,
    any_url_supports_chapter_organization,
)
from gallery_grabber.ui.dialog_chrome import run_non_modal_dialog, setup_frameless_dialog_surface
from gallery_grabber.ui.icons import get_icon, get_pixmap
from gallery_grabber.ui.inspector import format_bytes
from gallery_grabber.ui.new_folder import CooldownComboBox, OrganizationComboBox
from gallery_grabber.ui.source_row_widget import BulkAddSourcesDialog, SourceListWidget, SourceRowWidget
from gallery_grabber.ui.tag_filter_widgets import TagChipEditor
from gallery_grabber.ui.theme import get_accent_color
from gallery_grabber.ui.twitter_options import TwitterOptionsWidget


def _format_file_count(count: int) -> str:
    return "1 arquivo" if count == 1 else f"{count} arquivos"


class FolderSettingsDialog(QtWidgets.QDialog):
    """Modal settings & quick-actions sheet for a single GalleryFolder."""

    download_requested = QtCore.Signal(object)
    single_url_download_requested = QtCore.Signal(object, str)
    check_new_requested = QtCore.Signal(object)
    rescan_missing_requested = QtCore.Signal(object)
    folder_updated = QtCore.Signal(object)
    filter_folder_by_items_requested = QtCore.Signal(object, list)
    items_trashed = QtCore.Signal(object, int)

    def __init__(self, folder: GalleryFolder, parent=None, config: AppConfig | None = None):
        super().__init__(parent)
        self.folder = folder
        self.config = config
        self._block_sync = False
        self._matching_existing_items: list[dict] = []
        self._emit_updated_timer = QtCore.QTimer(self)
        self._emit_updated_timer.setSingleShot(True)
        self._emit_updated_timer.setInterval(180)
        self._emit_updated_timer.timeout.connect(self._flush_folder_updated)
        self.setWindowTitle(f"Configurações — {folder.title}")
        self.setMinimumWidth(540)
        self.setMaximumWidth(620)
        self._setup_ui()
        self._load_folder_state()

    def exec(self) -> int:
        return run_non_modal_dialog(self)

    def _setup_ui(self) -> None:
        self.dialog_header, surface_layout = setup_frameless_dialog_surface(
            self, f"Configurações — {self.folder.title}"
        )

        # Hero Summary Header
        hero_frame = QtWidgets.QFrame(self)
        hero_frame.setObjectName("dialogHeroFrame")
        hero_layout = QtWidgets.QHBoxLayout(hero_frame)
        hero_layout.setContentsMargins(22, 14, 22, 14)
        hero_layout.setSpacing(12)

        badge = QtWidgets.QFrame(hero_frame)
        badge.setObjectName("heroIconBadge")
        badge.setFixedSize(42, 42)
        badge_layout = QtWidgets.QVBoxLayout(badge)
        badge_layout.setContentsMargins(0, 0, 0, 0)
        badge_layout.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        badge_icon = QtWidgets.QLabel(badge)
        badge_icon.setPixmap(get_pixmap("folder", color=get_accent_color(), size=21))
        badge_layout.addWidget(badge_icon)
        hero_layout.addWidget(badge)

        text_col = QtWidgets.QVBoxLayout()
        text_col.setSpacing(2)
        self.lbl_title = QtWidgets.QLabel(self.folder.title, hero_frame)
        self.lbl_title.setObjectName("cardTitle")
        self.lbl_stats = QtWidgets.QLabel("", hero_frame)
        self.lbl_stats.setObjectName("subMutedLabel")
        text_col.addWidget(self.lbl_title)
        text_col.addWidget(self.lbl_stats)
        hero_layout.addLayout(text_col, stretch=1)
        surface_layout.addWidget(hero_frame)

        content = QtWidgets.QWidget(self)
        layout = QtWidgets.QVBoxLayout(content)
        layout.setContentsMargins(22, 16, 22, 20)
        layout.setSpacing(14)
        surface_layout.addWidget(content, stretch=1)

        # Quick Sync Action Row
        actions_row = QtWidgets.QHBoxLayout()
        actions_row.setSpacing(8)

        self.btn_download = QtWidgets.QPushButton("Iniciar Download", content)
        self.btn_download.setObjectName("primaryButton")
        self.btn_download.setIcon(get_icon("download", color="#FFFFFF"))
        self.btn_download.setMinimumHeight(34)
        self.btn_download.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_download.clicked.connect(lambda: self._trigger_action(self.download_requested))
        actions_row.addWidget(self.btn_download, stretch=2)

        self.btn_check_new = QtWidgets.QPushButton("Verificar Novos", content)
        self.btn_check_new.setIcon(get_icon("check_circle"))
        self.btn_check_new.setMinimumHeight(34)
        self.btn_check_new.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_check_new.clicked.connect(lambda: self._trigger_action(self.check_new_requested))
        actions_row.addWidget(self.btn_check_new, stretch=1)

        self.btn_rescan = QtWidgets.QPushButton("Reescanear", content)
        self.btn_rescan.setIcon(get_icon("refresh"))
        self.btn_rescan.setMinimumHeight(34)
        self.btn_rescan.setToolTip(
            "Reescanear todo o histórico para achar faltantes.\n"
            "Aviso: percorre toda a galeria na API e pode atingir o rate limit mais rápido."
        )
        self.btn_rescan.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_rescan.clicked.connect(lambda: self._trigger_action(self.rescan_missing_requested))
        actions_row.addWidget(self.btn_rescan, stretch=1)

        layout.addLayout(actions_row)

        # 2-Tab Body ("Links de Origem" & "Opções")
        self.tabs = QtWidgets.QTabWidget(content)
        self.tabs.setObjectName("settingsTabs")
        self.tabs.tabBar().setCursor(QtCore.Qt.CursorShape.PointingHandCursor)

        # Tab 0: Sources
        sources_tab = QtWidgets.QWidget(self.tabs)
        src_layout = QtWidgets.QVBoxLayout(sources_tab)
        src_layout.setContentsMargins(0, 6, 0, 0)
        src_layout.setSpacing(8)

        src_header = QtWidgets.QHBoxLayout()
        src_lbl = QtWidgets.QLabel("Links cadastrados nesta pasta", sources_tab)
        src_lbl.setObjectName("mutedLabel")
        src_header.addWidget(src_lbl)
        src_header.addStretch()

        self.btn_add_url = QtWidgets.QPushButton("Adicionar Link", sources_tab)
        self.btn_add_url.setIcon(get_icon("plus"))
        self.btn_add_url.setFixedHeight(28)
        self.btn_add_url.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_add_url.clicked.connect(self._on_add_url)
        src_header.addWidget(self.btn_add_url)
        src_layout.addLayout(src_header)

        self.sources_list = SourceListWidget(sources_tab)
        self.sources_list.setMinimumHeight(230)
        self.sources_list.setToolTip(
            "Arraste os links ou use as setas para reordenar; botão direito para editar, copiar ou remover"
        )
        self.sources_list.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self.sources_list.customContextMenuRequested.connect(self._on_sources_context_menu)
        self.sources_list.order_changed.connect(self._on_sources_reordered)
        src_layout.addWidget(self.sources_list, stretch=1)

        self.tabs.addTab(sources_tab, "Links de Origem")

        # Tab 1: Options (scrollable so all controls remain accessible on smaller screens)
        options_tab = QtWidgets.QScrollArea(self.tabs)
        options_tab.setObjectName("transparentScroll")
        options_tab.setWidgetResizable(True)
        options_tab.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        options_content = QtWidgets.QWidget(options_tab)
        opt_layout = QtWidgets.QVBoxLayout(options_content)
        opt_layout.setContentsMargins(0, 8, 4, 0)
        opt_layout.setSpacing(12)

        sync_card = QtWidgets.QFrame(options_content)
        sync_card.setObjectName("cardFrame")
        sc_layout = QtWidgets.QVBoxLayout(sync_card)
        sc_layout.setContentsMargins(14, 12, 14, 12)
        sc_layout.setSpacing(8)

        self.sync_toggle = QtWidgets.QCheckBox("Download Recorrente Automático", sync_card)
        self.sync_toggle.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.sync_toggle.toggled.connect(self._on_sync_toggled)
        sc_layout.addWidget(self.sync_toggle)

        self.cooldown_container = QtWidgets.QWidget(sync_card)
        cd_row = QtWidgets.QHBoxLayout(self.cooldown_container)
        cd_row.setContentsMargins(24, 0, 0, 0)
        cd_row.setSpacing(10)
        cd_lbl = QtWidgets.QLabel("Intervalo de Verificação:", self.cooldown_container)
        cd_lbl.setObjectName("mutedLabel")
        cd_row.addWidget(cd_lbl)

        self.spin_cooldown = CooldownComboBox(self.cooldown_container)
        self.spin_cooldown.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.spin_cooldown.valueChanged.connect(self._on_cooldown_changed)
        cd_row.addWidget(self.spin_cooldown)
        cd_row.addStretch()
        self.cooldown_container.setVisible(False)
        sc_layout.addWidget(self.cooldown_container)

        prio_row = QtWidgets.QHBoxLayout()
        prio_row.setContentsMargins(0, 4, 0, 0)
        prio_row.setSpacing(10)
        prio_lbl = QtWidgets.QLabel("Prioridade de Verificação:", sync_card)
        prio_lbl.setObjectName("mutedLabel")
        prio_row.addWidget(prio_lbl)

        self.combo_priority = QtWidgets.QComboBox(sync_card)
        self.combo_priority.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        for p_key, p_label in SYNC_PRIORITY_LEVELS:
            self.combo_priority.addItem(tr(p_label), p_key)
        self.combo_priority.currentIndexChanged.connect(self._on_priority_changed)
        prio_row.addWidget(self.combo_priority, stretch=1)
        sc_layout.addLayout(prio_row)

        self.org_container = QtWidgets.QWidget(sync_card)
        org_layout = QtWidgets.QHBoxLayout(self.org_container)
        org_layout.setContentsMargins(0, 4, 0, 0)
        org_layout.setSpacing(10)
        org_lbl = QtWidgets.QLabel("Organização dos Arquivos:", self.org_container)
        org_lbl.setObjectName("mutedLabel")
        org_layout.addWidget(org_lbl)

        self.combo_org = OrganizationComboBox(self.org_container)
        self.combo_org.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.combo_org.valueChanged.connect(self._on_organization_changed)
        org_layout.addWidget(self.combo_org, stretch=1)
        self.org_container.setVisible(False)
        sc_layout.addWidget(self.org_container)

        self.twitter_options = TwitterOptionsWidget(sync_card)
        self.twitter_options.setVisible(False)
        self.twitter_options.settings_changed.connect(self._on_twitter_options_changed)
        sc_layout.addWidget(self.twitter_options)

        opt_layout.addWidget(sync_card)

        tags_filter_card = QtWidgets.QFrame(options_content)
        tags_filter_card.setObjectName("cardFrame")
        tf_layout = QtWidgets.QVBoxLayout(tags_filter_card)
        tf_layout.setContentsMargins(14, 14, 14, 14)
        tf_layout.setSpacing(10)

        tf_title = QtWidgets.QLabel("Filtro de Tags", tags_filter_card)
        tf_title.setObjectName("cardTitle")
        tf_layout.addWidget(tf_title)

        self.chk_inherit_global = QtWidgets.QCheckBox("Usar blacklist global", tags_filter_card)
        self.chk_inherit_global.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.chk_inherit_global.toggled.connect(self._on_inherit_global_toggled)
        tf_layout.addWidget(self.chk_inherit_global)

        bl_title = QtWidgets.QLabel("Não baixar (Blacklist)", tags_filter_card)
        bl_title.setObjectName("cardSubtitle")
        tf_layout.addWidget(bl_title)

        tf_hint = QtWidgets.QLabel(
            "Mídias com qualquer regra abaixo não serão baixadas. Suporta wildcards (*) e combinações (tag1 + tag2):",
            tags_filter_card,
        )
        tf_hint.setObjectName("mutedLabel")
        tf_hint.setWordWrap(True)
        tf_layout.addWidget(tf_hint)

        self.excluded_tags_editor = TagChipEditor(
            variant="blacklist",
            placeholder="Ex: beach, sketch*, comic + monochrome",
            presets=COMMON_TAG_FILTER_PRESETS,
            parent=tags_filter_card,
        )
        self.excluded_tags_editor.tags_changed.connect(self._on_excluded_tags_changed)
        self.excluded_tags_input = self.excluded_tags_editor.line_edit
        tf_layout.addWidget(self.excluded_tags_editor)

        divider_tf = QtWidgets.QFrame(tags_filter_card)
        divider_tf.setObjectName("sectionDivider")
        tf_layout.addWidget(divider_tf)

        wl_title = QtWidgets.QLabel("Baixar apenas com (Whitelist — opcional)", tags_filter_card)
        wl_title.setObjectName("cardSubtitle")
        tf_layout.addWidget(wl_title)

        wl_hint = QtWidgets.QLabel(
            "Se preenchido, só baixa mídias que possuam ao menos uma destas regras:",
            tags_filter_card,
        )
        wl_hint.setObjectName("mutedLabel")
        wl_hint.setWordWrap(True)
        tf_layout.addWidget(wl_hint)

        self.required_tags_editor = TagChipEditor(
            variant="whitelist",
            placeholder="Ex: 1girl, solo + original",
            presets=(),
            parent=tags_filter_card,
        )
        self.required_tags_editor.tags_changed.connect(self._on_required_tags_changed)
        tf_layout.addWidget(self.required_tags_editor)

        impact_divider = QtWidgets.QFrame(tags_filter_card)
        impact_divider.setObjectName("sectionDivider")
        tf_layout.addWidget(impact_divider)

        self.lbl_filter_impact = QtWidgets.QLabel("", tags_filter_card)
        self.lbl_filter_impact.setObjectName("mutedLabel")
        self.lbl_filter_impact.setWordWrap(True)
        tf_layout.addWidget(self.lbl_filter_impact)

        impact_actions = QtWidgets.QHBoxLayout()
        impact_actions.setSpacing(8)
        self.btn_preview_filtered = QtWidgets.QPushButton("Filtrar na pasta", tags_filter_card)
        self.btn_preview_filtered.setIcon(get_icon("search"))
        self.btn_preview_filtered.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_preview_filtered.clicked.connect(self._on_preview_filtered_clicked)
        impact_actions.addWidget(self.btn_preview_filtered)

        self.btn_trash_filtered = QtWidgets.QPushButton("Mover correspondentes para a lixeira", tags_filter_card)
        self.btn_trash_filtered.setObjectName("dangerButton")
        self.btn_trash_filtered.setIcon(get_icon("trash", color="#FFFFFF"))
        self.btn_trash_filtered.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_trash_filtered.clicked.connect(self._on_trash_filtered_clicked)
        impact_actions.addWidget(self.btn_trash_filtered)
        impact_actions.addStretch()
        tf_layout.addLayout(impact_actions)

        opt_layout.addWidget(tags_filter_card)

        self.lbl_created_at = QtWidgets.QLabel("", options_content)
        self.lbl_created_at.setObjectName("subMutedLabel")
        opt_layout.addWidget(self.lbl_created_at)
        opt_layout.addStretch()

        options_tab.setWidget(options_content)
        self.tabs.addTab(options_tab, "Opções")
        layout.addWidget(self.tabs, stretch=1)

        footer = QtWidgets.QHBoxLayout()
        footer.addStretch()
        btn_close = QtWidgets.QPushButton("Fechar", content)
        btn_close.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        btn_close.clicked.connect(self.accept)
        footer.addWidget(btn_close)
        layout.addLayout(footer)

    def _flush_folder_updated(self) -> None:
        self.folder_updated.emit(self.folder)

    def _schedule_folder_updated(self) -> None:
        self._emit_updated_timer.start()

    def _trigger_action(self, signal: QtCore.SignalInstance) -> None:
        self.accept()
        signal.emit(self.folder)

    def _refresh_sources_list(
        self,
        highlight_url: str = "",
        move_direction: int = 0,
        settle_offset_y: int | None = None,
    ) -> None:
        has_active_sources = bool(self.folder.get_active_source_urls())
        self.btn_download.setEnabled(has_active_sources)
        self.btn_check_new.setEnabled(has_active_sources)
        self.btn_rescan.setEnabled(has_active_sources)

        source_urls = [s.get("url", "") for s in self.folder.sources]
        show_chapter = any_url_supports_chapter_organization(source_urls)
        show_twitter = any_url_is_twitter_account(source_urls)
        self.org_container.setVisible(show_chapter)
        self.twitter_options.setVisible(show_twitter)

        vbar = self.sources_list.verticalScrollBar()
        saved_scroll = vbar.value() if vbar is not None else 0
        highlight_target: tuple[QtWidgets.QListWidgetItem, SourceRowWidget] | None = None

        self.sources_list.setUpdatesEnabled(False)
        try:
            self.sources_list.clear()
            favicons_dir = getattr(self.config, "favicons_dir", None) if self.config is not None else None
            total_sources = len(self.folder.sources)
            for idx, s in enumerate(self.folder.sources):
                url = s.get("url", "")
                item = QtWidgets.QListWidgetItem(self.sources_list)
                item.setFlags(
                    (item.flags() | QtCore.Qt.ItemFlag.ItemIsDragEnabled)
                    & ~QtCore.Qt.ItemFlag.ItemIsDropEnabled
                )
                item.setData(QtCore.Qt.ItemDataRole.UserRole, url)
                item.setToolTip(url)
                row_w = SourceRowWidget(
                    s,
                    index=idx,
                    total=total_sources,
                    favicons_dir=favicons_dir,
                    parent=self.sources_list,
                )
                row_w.move_up_requested.connect(lambda u: self._on_move_url(u, -1))
                row_w.move_down_requested.connect(lambda u: self._on_move_url(u, 1))
                row_w.toggle_enabled_requested.connect(self._on_toggle_url_enabled)
                row_w.download_single_requested.connect(self._on_download_single_url)
                row_w.edit_requested.connect(lambda u: self._on_edit_url(u))
                row_w.remove_requested.connect(lambda u: self._on_remove_url(u))
                item.setSizeHint(
                    QtCore.QSize(0, max(row_w.height(), row_w.sizeHint().height()))
                )
                self.sources_list.setItemWidget(item, row_w)
                if highlight_url and url == highlight_url:
                    highlight_target = (item, row_w)
        finally:
            self.sources_list.setUpdatesEnabled(True)

        self.sources_list.doItemsLayout()
        if vbar is not None:
            vbar.setValue(max(vbar.minimum(), min(saved_scroll, vbar.maximum())))
        if highlight_target is not None:
            hl_item, hl_row = highlight_target
            self.sources_list.scrollToItem(
                hl_item, QtWidgets.QAbstractItemView.ScrollHint.EnsureVisible
            )
            hl_row.play_move_feedback(
                direction=move_direction, start_offset_y=settle_offset_y
            )
        if vbar is not None and saved_scroll > 0:
            final_scroll = vbar.value()

            def _restore_scroll() -> None:
                try:
                    bar = self.sources_list.verticalScrollBar()
                    if bar is not None:
                        bar.setValue(max(bar.minimum(), min(final_scroll, bar.maximum())))
                except RuntimeError:
                    pass

            QtCore.QTimer.singleShot(0, _restore_scroll)

    def _load_folder_state(
        self,
        highlight_url: str = "",
        move_direction: int = 0,
        settle_offset_y: int | None = None,
    ) -> None:
        self._block_sync = True
        try:
            stats = self.folder.get_stats()
            self.lbl_stats.setText(f"{_format_file_count(stats['total_files'])} · {format_bytes(stats['total_size'])}")

            created_raw = stats.get("created_at")
            if created_raw:
                try:
                    dt = datetime.fromisoformat(created_raw)
                    self.lbl_created_at.setText(f"Pasta criada em {dt.strftime('%d/%m/%Y %H:%M')}")
                except Exception:
                    self.lbl_created_at.setText(f"Pasta criada em {created_raw[:10]}")
            else:
                self.lbl_created_at.setText("")

            self.sync_toggle.setChecked(bool(self.folder.auto_sync_enabled))
            self.spin_cooldown.setValue(self.folder.cooldown_minutes)
            self.spin_cooldown.setEnabled(bool(self.folder.auto_sync_enabled))
            self.cooldown_container.setVisible(bool(self.folder.auto_sync_enabled))
            p_idx = self.combo_priority.findData(self.folder.sync_priority)
            if p_idx >= 0:
                self.combo_priority.setCurrentIndex(p_idx)
            self.combo_org.setValue(self.folder.organization_mode)

            tag_counts = self.folder.db.get_tag_counts()
            self.excluded_tags_editor.set_suggestions(tag_counts)
            self.required_tags_editor.set_suggestions(tag_counts)
            self.chk_inherit_global.setChecked(self.folder.inherit_global_excluded_tags)
            global_tags = self._get_global_excluded_tags()
            self.excluded_tags_editor.set_inherited_tags(
                global_tags if self.folder.inherit_global_excluded_tags else []
            )
            self.excluded_tags_editor.set_tags(self.folder.excluded_tags)
            self.required_tags_editor.set_tags(self.folder.required_tags)
            self._refresh_filter_impact()

            source_urls = [s.get("url", "") for s in self.folder.sources]
            if any_url_is_twitter_account(source_urls):
                self.twitter_options.set_state(
                    mode=self.folder.twitter_download_mode,
                    categories=self.folder.twitter_categories,
                    organize_by_category=self.folder.twitter_organize_by_category,
                )

            self._refresh_sources_list(
                highlight_url=highlight_url,
                move_direction=move_direction,
                settle_offset_y=settle_offset_y,
            )
        finally:
            self._block_sync = False
        if not self.isVisible():
            self.adjustSize()

    def _on_sync_toggled(self, checked: bool) -> None:
        self.cooldown_container.setVisible(checked)
        self.spin_cooldown.setEnabled(checked)
        if not self._block_sync:
            self.folder.auto_sync_enabled = checked
            self.folder_updated.emit(self.folder)

    def _on_cooldown_changed(self, value: int) -> None:
        if not self._block_sync:
            self.folder.cooldown_minutes = value
            self.folder_updated.emit(self.folder)

    def _on_priority_changed(self) -> None:
        if not self._block_sync and hasattr(self, "combo_priority"):
            prio = str(self.combo_priority.currentData() or "normal")
            if prio != self.folder.sync_priority:
                self.folder.sync_priority = prio
                self.folder_updated.emit(self.folder)

    def _on_organization_changed(self, mode: str) -> None:
        if not self._block_sync:
            self.folder.organization_mode = mode
            self.folder_updated.emit(self.folder)

    def _on_twitter_options_changed(self) -> None:
        if not self._block_sync:
            self.folder.twitter_download_mode = self.twitter_options.mode()
            self.folder.twitter_categories = self.twitter_options.selected_categories()
            self.folder.twitter_organize_by_category = self.twitter_options.organize_by_category()
            self.folder_updated.emit(self.folder)

    def _get_global_excluded_tags(self) -> list[str]:
        if self.config is None:
            return []
        return list(getattr(self.config, "global_excluded_tags", []) or [])

    def _on_inherit_global_toggled(self, checked: bool) -> None:
        global_tags = self._get_global_excluded_tags()
        self.excluded_tags_editor.set_inherited_tags(global_tags if checked else [])
        if not self._block_sync:
            self.folder.inherit_global_excluded_tags = bool(checked)
            self._refresh_filter_impact()
            self.folder_updated.emit(self.folder)

    def _on_excluded_tags_changed(self, tags: list[str] | None = None) -> None:
        if not self._block_sync and hasattr(self, "excluded_tags_editor"):
            cleaned = list(tags) if tags is not None else self.excluded_tags_editor.tags()
            if cleaned != self.folder.excluded_tags:
                self.folder.excluded_tags = cleaned
                self.folder_updated.emit(self.folder)
            self._refresh_filter_impact()

    def _on_required_tags_changed(self, tags: list[str] | None = None) -> None:
        if not self._block_sync and hasattr(self, "required_tags_editor"):
            cleaned = list(tags) if tags is not None else self.required_tags_editor.tags()
            if cleaned != self.folder.required_tags:
                self.folder.required_tags = cleaned
                self.folder_updated.emit(self.folder)
            self._refresh_filter_impact()

    def _refresh_filter_impact(self) -> None:
        effective_excl = self.folder.get_effective_excluded_tags(self._get_global_excluded_tags())
        required = self.folder.required_tags
        if not effective_excl and not required:
            self._matching_existing_items = []
            self.lbl_filter_impact.setText(tr("Nenhuma regra ativa no momento."))
            self.btn_preview_filtered.setEnabled(False)
            self.btn_trash_filtered.setEnabled(False)
            return

        matches = self.folder.db.get_items_matching_tag_filters(
            excluded_tags=effective_excl,
            required_tags=required,
            status="PRESENT",
        )
        self._matching_existing_items = matches
        cnt = len(matches)
        if cnt == 0:
            self.lbl_filter_impact.setText(
                tr("0 mídias já baixadas nesta pasta correspondem às regras atuais.")
            )
        elif cnt == 1:
            self.lbl_filter_impact.setText(
                tr("1 mídia já baixada nesta pasta corresponde às regras atuais.")
            )
        else:
            self.lbl_filter_impact.setText(
                tr(f"{cnt} mídias já baixadas nesta pasta correspondem às regras atuais.")
            )
        self.btn_preview_filtered.setEnabled(cnt > 0)
        self.btn_trash_filtered.setEnabled(cnt > 0)

    def _on_preview_filtered_clicked(self) -> None:
        self._refresh_filter_impact()
        keys = [it.get("archive_key") for it in self._matching_existing_items if it.get("archive_key")]
        if not keys:
            return
        self.accept()
        self.filter_folder_by_items_requested.emit(self.folder, keys)

    def _on_trash_filtered_clicked(self) -> None:
        self._refresh_filter_impact()
        items = list(self._matching_existing_items)
        if not items:
            return
        cnt = len(items)
        use_trash = bool(getattr(self.config, "use_trash", True))
        confirm = QtWidgets.QMessageBox.question(
            self,
            tr("Limpar mídias filtradas"),
            tr(
                f"Mover {cnt} mídia(s) já baixada(s) que correspondem ao filtro de tags para a lixeira?"
                if use_trash
                else f"Excluir permanentemente {cnt} mídia(s) já baixada(s) que correspondem ao filtro de tags?"
            ),
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.No,
        )
        if confirm != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        delete_media_items(self.folder, items, use_trash=use_trash)
        stats = self.folder.get_stats()
        self.lbl_stats.setText(f"{_format_file_count(stats['total_files'])} · {format_bytes(stats['total_size'])}")
        self._refresh_filter_impact()
        self.items_trashed.emit(self.folder, cnt)
        self.folder_updated.emit(self.folder)

    def accept(self) -> None:
        if hasattr(self, "excluded_tags_editor"):
            self.excluded_tags_editor.commit_pending_input()
        if hasattr(self, "required_tags_editor"):
            self.required_tags_editor.commit_pending_input()
        self._on_excluded_tags_changed()
        self._on_required_tags_changed()
        if hasattr(self, "_emit_updated_timer") and self._emit_updated_timer.isActive():
            self._emit_updated_timer.stop()
            self.folder_updated.emit(self.folder)
        super().accept()

    def done(self, result: int) -> None:
        if hasattr(self, "_emit_updated_timer") and self._emit_updated_timer.isActive():
            self._emit_updated_timer.stop()
            self.folder_updated.emit(self.folder)
        super().done(result)

    def _selected_source_url(self) -> str | None:
        curr = self.sources_list.currentItem()
        if not curr:
            return None
        val = curr.data(QtCore.Qt.ItemDataRole.UserRole)
        return str(val) if val else None

    def _on_add_url(self) -> None:
        dlg = BulkAddSourcesDialog(parent=self)
        if dlg.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            urls = dlg.valid_urls()
            if urls and self.folder.add_sources_bulk(urls) > 0:
                self._refresh_sources_list()
                self.folder_updated.emit(self.folder)

    def _on_move_url(self, url: str, delta: int) -> None:
        if self.folder.move_source(url, delta):
            self._refresh_sources_list(highlight_url=url, move_direction=delta)
            self._schedule_folder_updated()

    def _on_sources_reordered(self, ordered_urls: list[str], moved_url: str) -> None:
        changed = self.folder.reorder_sources(ordered_urls)
        settle_dy = int(getattr(self.sources_list, "last_drop_settle_offset_y", 0) or 0)
        if hasattr(self.sources_list, "last_drop_settle_offset_y"):
            self.sources_list.last_drop_settle_offset_y = 0
        self._refresh_sources_list(
            highlight_url=moved_url,
            move_direction=0,
            settle_offset_y=settle_dy,
        )
        if changed:
            self._schedule_folder_updated()

    def _on_toggle_url_enabled(self, url: str, enabled: bool) -> None:
        if self.folder.set_source_enabled(url, enabled):
            self._refresh_sources_list()
            self._schedule_folder_updated()

    def _on_download_single_url(self, url: str) -> None:
        self.accept()
        self.single_url_download_requested.emit(self.folder, url)

    def _on_edit_url(self, target_url: str | None = None) -> None:
        url = target_url or self._selected_source_url()
        if not url:
            return
        new_url, ok = QtWidgets.QInputDialog.getText(self, "Editar Link de Origem", "URL:", text=url)
        if ok and new_url.strip() and new_url.strip() != url:
            try:
                clean = validate_url(new_url.strip())
            except ValueError as e:
                QtWidgets.QMessageBox.warning(self, "URL Inválida", str(e))
                return
            if any(s.get("url") == clean for s in self.folder.sources):
                QtWidgets.QMessageBox.information(self, "Link Duplicado", "Esta URL já está cadastrada.")
                return
            if self.folder.edit_source(url, clean):
                self._refresh_sources_list()
                self.folder_updated.emit(self.folder)

    def _on_remove_url(self, target_url: str | None = None) -> None:
        url = target_url or self._selected_source_url()
        if not url:
            return
        confirm = QtWidgets.QMessageBox.question(
            self,
            "Remover Link",
            f"Deseja remover o link de origem:\n{url}?",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
        )
        if confirm == QtWidgets.QMessageBox.StandardButton.Yes:
            self.folder.remove_source(url)
            self._refresh_sources_list()
            self.folder_updated.emit(self.folder)

    def _on_sources_context_menu(self, pos: QtCore.QPoint) -> None:
        item = self.sources_list.itemAt(pos)
        if not item:
            return
        self.sources_list.setCurrentItem(item)
        url = self._selected_source_url()
        if not url:
            return

        menu = QtWidgets.QMenu(self)
        edit_act = menu.addAction(get_icon("edit", size=14), "Editar Link")
        copy_act = menu.addAction(get_icon("copy", size=14), "Copiar Link")
        menu.addSeparator()
        del_act = menu.addAction(get_icon("trash", size=14), "Remover Link")

        chosen = menu.exec(self.sources_list.mapToGlobal(pos))
        if chosen == edit_act:
            self._on_edit_url()
        elif chosen == copy_act:
            QtWidgets.QApplication.clipboard().setText(url)
        elif chosen == del_act:
            self._on_remove_url()

"""
Reusable UI widget for X/Twitter account category selection and per-category subfolder organization.
"""

from __future__ import annotations

from PySide6 import QtCore, QtWidgets

from gallery_grabber.core.gdl_bootstrap import TWITTER_CATEGORY_SPECS


class TwitterOptionsWidget(QtWidgets.QWidget):
    """Configures Twitter/X download mode, specific categories, and category subfolders."""

    settings_changed = QtCore.Signal()

    def __init__(self, parent=None, compact: bool = False):
        super().__init__(parent)
        self._compact = compact
        self._block_signals = False
        self.category_checks: dict[str, QtWidgets.QCheckBox] = {}
        self._setup_ui()

    def _setup_ui(self) -> None:
        self.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Preferred,
        )
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(0, 4, 0, 0)
        root.setSpacing(6 if self._compact else 8)

        lbl_mode = QtWidgets.QLabel("Modo X/Twitter:", self)
        lbl_mode.setObjectName("mutedLabel")

        self.combo_mode = QtWidgets.QComboBox(self)
        self.combo_mode.addItem("Baixar tudo da conta (Automático)", "all")
        self.combo_mode.addItem("Selecionar categorias específicas", "custom")
        self.combo_mode.setMinimumWidth(0)
        self.combo_mode.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Fixed,
        )
        self.combo_mode.setSizeAdjustPolicy(
            QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.combo_mode.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.combo_mode.currentIndexChanged.connect(self._on_mode_changed)

        if self._compact:
            root.addWidget(lbl_mode)
            root.addWidget(self.combo_mode)
        else:
            mode_row = QtWidgets.QHBoxLayout()
            mode_row.setSpacing(8)
            mode_row.addWidget(lbl_mode)
            mode_row.addWidget(self.combo_mode, stretch=1)
            root.addLayout(mode_row)

        self.categories_box = QtWidgets.QWidget(self)
        grid = QtWidgets.QGridLayout(self.categories_box)
        grid.setContentsMargins(2, 2, 2, 2)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4 if self._compact else 6)

        cols = 1 if self._compact else 2
        for idx, (cid, label, _folder_name) in enumerate(TWITTER_CATEGORY_SPECS):
            chk = QtWidgets.QCheckBox(label, self.categories_box)
            chk.setChecked(cid in {"media", "tweets"})
            chk.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            chk.toggled.connect(self._on_categories_changed)
            self.category_checks[cid] = chk
            grid.addWidget(chk, idx // cols, idx % cols)

        root.addWidget(self.categories_box)

        self.chk_organize = QtWidgets.QCheckBox(
            "Separar em subpastas por categoria",
            self,
        )
        self.chk_organize.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.chk_organize.setToolTip(
            "Cria subpastas conforme a aba onde o conteúdo foi encontrado (Mídia/, Posts/)"
        )
        self.chk_organize.toggled.connect(self._emit_settings_changed)
        root.addWidget(self.chk_organize)

        self._sync_category_enabled_state()

    def _sync_category_enabled_state(self) -> None:
        is_custom = self.mode() == "custom"
        self.categories_box.setVisible(is_custom)
        for chk in self.category_checks.values():
            chk.setEnabled(is_custom)

    def _on_mode_changed(self) -> None:
        self._sync_category_enabled_state()
        self._emit_settings_changed()

    def _on_categories_changed(self) -> None:
        if self._block_signals:
            return
        if self.mode() == "custom" and not self.selected_categories():
            sender = self.sender()
            if isinstance(sender, QtWidgets.QCheckBox):
                self._block_signals = True
                sender.setChecked(True)
                self._block_signals = False
                return
        self._emit_settings_changed()

    def _emit_settings_changed(self) -> None:
        if not self._block_signals:
            self.settings_changed.emit()

    def mode(self) -> str:
        data = self.combo_mode.currentData()
        return str(data) if data in {"all", "custom"} else "all"

    def selected_categories(self) -> list[str]:
        return [
            cid for cid, _label, _folder in TWITTER_CATEGORY_SPECS
            if self.category_checks[cid].isChecked()
        ]

    def organize_by_category(self) -> bool:
        return self.chk_organize.isChecked()

    def set_state(
        self,
        mode: str = "all",
        categories: list[str] | None = None,
        organize_by_category: bool = False,
    ) -> None:
        self._block_signals = True
        try:
            idx = self.combo_mode.findData("custom" if mode == "custom" else "all")
            if idx >= 0:
                self.combo_mode.setCurrentIndex(idx)

            cat_set = set(categories or ["media", "tweets"])
            for cid, chk in self.category_checks.items():
                chk.setChecked(cid in cat_set)

            self.chk_organize.setChecked(bool(organize_by_category))
            self._sync_category_enabled_state()
        finally:
            self._block_signals = False

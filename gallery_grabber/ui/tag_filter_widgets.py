"""
Reusable Tag Chip Editor & FlowLayout widgets for blacklist/whitelist tag rules.
"""

from __future__ import annotations

import re
from PySide6 import QtCore, QtGui, QtWidgets

from gallery_grabber.core.i18n import tr
from gallery_grabber.core.tags import normalize_tag_rules


class FlowLayout(QtWidgets.QLayout):
    """Responsive wrapping layout for tag chips and quick-preset buttons."""

    def __init__(self, parent=None, margin: int = 0, h_spacing: int = 6, v_spacing: int = 6):
        super().__init__(parent)
        self._item_list: list[QtWidgets.QLayoutItem] = []
        self._h_space = h_spacing
        self._v_space = v_spacing
        self.setContentsMargins(margin, margin, margin, margin)

    def __del__(self):
        item = self.takeAt(0)
        while item is not None:
            item = self.takeAt(0)

    def addItem(self, item: QtWidgets.QLayoutItem) -> None:
        self._item_list.append(item)

    def count(self) -> int:
        return len(self._item_list)

    def itemAt(self, index: int) -> QtWidgets.QLayoutItem | None:
        if 0 <= index < len(self._item_list):
            return self._item_list[index]
        return None

    def takeAt(self, index: int) -> QtWidgets.QLayoutItem | None:
        if 0 <= index < len(self._item_list):
            return self._item_list.pop(index)
        return None

    def expandingDirections(self) -> QtCore.Qt.Orientation:
        return QtCore.Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QtCore.QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QtCore.QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QtCore.QSize:
        return self.minimumSize()

    def minimumSize(self) -> QtCore.QSize:
        size = QtCore.QSize()
        for item in self._item_list:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        size += QtCore.QSize(margins.left() + margins.right(), margins.top() + margins.bottom())
        return size

    def _do_layout(self, rect: QtCore.QRect, test_only: bool) -> int:
        left, top, right, bottom = self.getContentsMargins()
        effective = rect.adjusted(left, top, -right, -bottom)
        x = effective.x()
        y = effective.y()
        line_height = 0

        for item in self._item_list:
            wid = item.widget()
            if wid is not None and wid.isHidden():
                continue
            item_sz = item.sizeHint()
            next_x = x + item_sz.width() + self._h_space
            if next_x - self._h_space > effective.right() + 1 and line_height > 0:
                x = effective.x()
                y = y + line_height + self._v_space
                next_x = x + item_sz.width() + self._h_space
                line_height = 0
            if not test_only:
                item.setGeometry(QtCore.QRect(QtCore.QPoint(x, y), item_sz))
            x = next_x
            line_height = max(line_height, item_sz.height())

        return y + line_height - rect.y() + bottom


class _TagChip(QtWidgets.QFrame):
    """Pill chip representing one tag filter rule (removable or inherited read-only)."""

    remove_clicked = QtCore.Signal(str)

    _OBJ_BY_VARIANT = {
        "blacklist": "tagChipBlacklist",
        "whitelist": "tagChipWhitelist",
        "inherited": "tagChipInherited",
    }

    def __init__(self, rule: str, variant: str = "blacklist", parent=None):
        super().__init__(parent)
        self.rule = rule
        self.setObjectName(self._OBJ_BY_VARIANT.get(variant, "tagChipBlacklist"))
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Maximum, QtWidgets.QSizePolicy.Policy.Fixed)

        row = QtWidgets.QHBoxLayout(self)
        row.setContentsMargins(9, 3, 5 if variant != "inherited" else 9, 3)
        row.setSpacing(5)

        prefix = "🌐 " if variant == "inherited" else ""
        lbl = QtWidgets.QLabel(f"{prefix}{rule}", self)
        lbl.setProperty("_i18n_skip", True)
        row.addWidget(lbl)

        if variant == "inherited":
            self.setToolTip(tr("Herdada da blacklist global"))
        else:
            btn = QtWidgets.QToolButton(self)
            btn.setObjectName("tagChipRemoveBtn")
            btn.setText("×")
            btn.setProperty("_i18n_skip", True)
            btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(tr("Remover regra"))
            btn.setAutoRaise(True)
            btn.setFixedSize(16, 16)
            btn.clicked.connect(lambda: self.remove_clicked.emit(self.rule))
            row.addWidget(btn)


class TagChipEditor(QtWidgets.QWidget):
    """
    Tag-rule editor with removable chips, inherited global chips,
    autocomplete from folder tags, and quick one-click presets.
    """

    tags_changed = QtCore.Signal(list)

    def __init__(
        self,
        variant: str = "blacklist",
        placeholder: str = "",
        presets: tuple[str, ...] | list[str] = (),
        parent=None,
    ):
        super().__init__(parent)
        self.variant = variant if variant in {"blacklist", "whitelist"} else "blacklist"
        self._presets: list[str] = normalize_tag_rules(list(presets or ()))
        self._tags: list[str] = []
        self._inherited_tags: list[str] = []
        self._preset_buttons: dict[str, QtWidgets.QPushButton] = {}
        self._chip_widgets: list[_TagChip] = []

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        self.chips_container = QtWidgets.QWidget(self)
        self.chips_layout = FlowLayout(self.chips_container, margin=0, h_spacing=6, v_spacing=6)
        self.chips_container.setVisible(False)
        root.addWidget(self.chips_container)

        input_row = QtWidgets.QHBoxLayout()
        input_row.setContentsMargins(0, 0, 0, 0)
        input_row.setSpacing(6)

        self.line_edit = QtWidgets.QLineEdit(self)
        if placeholder:
            self.line_edit.setPlaceholderText(placeholder)
        self.line_edit.installEventFilter(self)
        self.line_edit.textEdited.connect(self._on_text_edited)
        self.line_edit.returnPressed.connect(self.commit_pending_input)

        self._completer_model = QtCore.QStringListModel(self)
        self._completer = QtWidgets.QCompleter(self._completer_model, self)
        self._completer.setCaseSensitivity(QtCore.Qt.CaseSensitivity.CaseInsensitive)
        self._completer.setFilterMode(QtCore.Qt.MatchFlag.MatchContains)
        self._completer.setCompletionMode(QtWidgets.QCompleter.CompletionMode.PopupCompletion)
        self._completer.activated[str].connect(self._on_completer_activated)
        self.line_edit.setCompleter(self._completer)

        input_row.addWidget(self.line_edit, stretch=1)

        self.btn_add = QtWidgets.QPushButton(tr("Adicionar"), self)
        self.btn_add.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_add.setFixedHeight(30)
        self.btn_add.clicked.connect(self.commit_pending_input)
        input_row.addWidget(self.btn_add)
        root.addLayout(input_row)

        self.presets_container = QtWidgets.QWidget(self)
        self.presets_layout = FlowLayout(self.presets_container, margin=0, h_spacing=6, v_spacing=5)
        if self._presets:
            for preset in self._presets:
                btn = QtWidgets.QPushButton(f"+ {preset}", self.presets_container)
                btn.setObjectName("tagChipPreset")
                btn.setProperty("_i18n_skip", True)
                btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
                btn.clicked.connect(lambda _checked=False, r=preset: self.add_rules([r]))
                self.presets_layout.addWidget(btn)
                self._preset_buttons[preset] = btn
        else:
            self.presets_container.setVisible(False)
        root.addWidget(self.presets_container)

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:
        if watched is self.line_edit and event.type() == QtCore.QEvent.Type.KeyPress:
            key_event = event  # type: ignore[assignment]
            if key_event.key() in (QtCore.Qt.Key.Key_Return, QtCore.Qt.Key.Key_Enter):
                popup = self._completer.popup()
                if popup is not None and popup.isVisible():
                    return False
                self.commit_pending_input()
                return True
        return super().eventFilter(watched, event)

    def tags(self) -> list[str]:
        return list(self._tags)

    def set_tags(self, tags: list[str] | str | None, emit: bool = False) -> None:
        cleaned = normalize_tag_rules(tags)
        if cleaned == self._tags and not emit:
            self._sync_preset_buttons()
            return
        self._tags = cleaned
        self._rebuild_chips()
        if emit:
            self.tags_changed.emit(list(self._tags))

    def set_inherited_tags(self, tags: list[str] | str | None) -> None:
        cleaned = normalize_tag_rules(tags)
        if cleaned == self._inherited_tags:
            return
        self._inherited_tags = cleaned
        self._rebuild_chips()

    def set_suggestions(self, tag_counts: list[tuple[str, int]]) -> None:
        labels: list[str] = []
        for tag, count in (tag_counts or []):
            clean_tag = str(tag or "").strip()
            if not clean_tag:
                continue
            labels.append(f"{clean_tag} ({int(count)})" if count else clean_tag)
        self._completer_model.setStringList(labels)

    def add_rules(self, rules: str | list[str] | tuple[str, ...] | set[str]) -> bool:
        incoming = normalize_tag_rules(rules)
        if not incoming:
            return False
        changed = False
        updated = list(self._tags)
        for rule in incoming:
            if rule not in updated:
                updated.append(rule)
                changed = True
        if changed:
            self._tags = updated
            self._rebuild_chips()
            self.tags_changed.emit(list(self._tags))
        return changed

    def remove_rule(self, rule: str) -> bool:
        if rule not in self._tags:
            return False
        self._tags = [r for r in self._tags if r != rule]
        self._rebuild_chips()
        self.tags_changed.emit(list(self._tags))
        return True

    def commit_pending_input(self) -> bool:
        raw = self.line_edit.text().strip()
        if not raw:
            return False
        raw = re.sub(r"\s+\(\d+\)\s*$", "", raw)
        changed = self.add_rules(raw)
        self.line_edit.clear()
        return changed

    def _on_text_edited(self, text: str) -> None:
        if any(sep in text for sep in (",", ";", "\n")):
            parts = re.split(r"[,;\n\r]+", text)
            tail = parts.pop() if not text.endswith((",", ";", "\n")) else ""
            committed_text = ",".join(parts)
            if committed_text.strip():
                self.add_rules(committed_text)
            self.line_edit.setText(tail.lstrip())

    def _on_completer_activated(self, text: str) -> None:
        clean = re.sub(r"\s+\(\d+\)\s*$", "", str(text or "").strip())
        if clean:
            self.add_rules([clean])
        QtCore.QTimer.singleShot(0, self.line_edit.clear)

    def _rebuild_chips(self) -> None:
        for chip in self._chip_widgets:
            self.chips_layout.removeWidget(chip)
            chip.deleteLater()
        self._chip_widgets.clear()

        # Inherited global blacklist chips first (deduplicated visually against local list)
        local_set = set(self._tags)
        for rule in self._inherited_tags:
            if rule in local_set:
                continue
            chip = _TagChip(rule, variant="inherited", parent=self.chips_container)
            self.chips_layout.addWidget(chip)
            self._chip_widgets.append(chip)

        for rule in self._tags:
            chip = _TagChip(rule, variant=self.variant, parent=self.chips_container)
            chip.remove_clicked.connect(self.remove_rule)
            self.chips_layout.addWidget(chip)
            self._chip_widgets.append(chip)

        has_chips = bool(self._chip_widgets)
        self.chips_container.setVisible(has_chips)
        self._sync_preset_buttons()
        self.chips_layout.invalidate()
        self.updateGeometry()

    def _sync_preset_buttons(self) -> None:
        if not self._preset_buttons:
            return
        active = set(self._tags) | set(self._inherited_tags)
        any_visible = False
        for preset, btn in self._preset_buttons.items():
            vis = preset not in active
            btn.setVisible(vis)
            if vis:
                any_visible = True
        self.presets_container.setVisible(any_visible)

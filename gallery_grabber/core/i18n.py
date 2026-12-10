"""
Internationalization (i18n) runtime for GalleryGrabber.
Supports Brazilian Portuguese (`pt_BR`, source language) and US English (`en_US`)
with live Qt widget retranslation and automatic interception of dynamic dialogs/menus.
"""

from __future__ import annotations

from gallery_grabber.core.i18n_en_us import PT_TO_EN, PT_TO_EN_PATTERNS

SUPPORTED_LANGUAGES: tuple[str, ...] = ("pt_BR", "en_US")
LANGUAGE_LABELS: dict[str, str] = {
    "pt_BR": "Português (Brasil)",
    "en_US": "English (US)",
}

_ACTIVE_LANGUAGE: str = "pt_BR"
_EVENT_FILTER = None

# Reverse exact lookup (only unambiguous 1-to-1 English -> Portuguese entries)
_EN_TO_PT_COUNTS: dict[str, int] = {}
_EN_TO_PT_RAW: dict[str, str] = {}
for _pt, _en in PT_TO_EN.items():
    if _en != _pt:
        _EN_TO_PT_COUNTS[_en] = _EN_TO_PT_COUNTS.get(_en, 0) + 1
        _EN_TO_PT_RAW.setdefault(_en, _pt)
EN_TO_PT: dict[str, str] = {
    en: pt for en, pt in _EN_TO_PT_RAW.items() if _EN_TO_PT_COUNTS.get(en) == 1
}


def normalize_language(lang: str | None) -> str:
    """Normalizes language codes to 'pt_BR' or 'en_US'."""
    clean = str(lang or "").strip().lower().replace("_", "-")
    if clean == "en" or clean.startswith("en-"):
        return "en_US"
    return "pt_BR"


def get_language() -> str:
    """Returns the currently active UI language code ('pt_BR' or 'en_US')."""
    return _ACTIVE_LANGUAGE


def set_language(lang: str | None) -> str:
    """Sets the active UI language code ('pt_BR' or 'en_US') and returns the normalized value."""
    global _ACTIVE_LANGUAGE
    _ACTIVE_LANGUAGE = normalize_language(lang)
    return _ACTIVE_LANGUAGE


def _translate_single_pt_to_en(text: str) -> str:
    exact = PT_TO_EN.get(text)
    if exact is not None:
        return exact
    for pattern, formatter in PT_TO_EN_PATTERNS:
        m = pattern.match(text)
        if m is not None:
            return formatter(m)
    return text


def tr(text: str, lang: str | None = None) -> str:
    """
    Translates a user-facing string to the active (or specified) language.
    Returns user content or unmatched strings unchanged.
    """
    if not isinstance(text, str) or not text:
        return text
    target = _ACTIVE_LANGUAGE if lang is None else normalize_language(lang)
    if target != "en_US":
        return text

    direct = _translate_single_pt_to_en(text)
    if direct != text or "\n" not in text:
        return direct

    lines = text.split("\n")
    translated_lines = [_translate_single_pt_to_en(line) if line else "" for line in lines]
    if any(new != old for new, old in zip(translated_lines, lines)):
        return "\n".join(translated_lines)
    return text


translate_text = tr


def is_valid_qobject(obj) -> bool:
    """Returns True when `obj` is non-None and its underlying C++ QObject has not been deleted."""
    if obj is None:
        return False
    try:
        import shiboken6

        return bool(shiboken6.isValid(obj))
    except Exception:
        return True


_is_valid_qobject = is_valid_qobject


def _get_store_val(obj, key: str):
    from PySide6 import QtCore

    if isinstance(obj, QtCore.QObject):
        return obj.property(key)
    return getattr(obj, key, None)


def _set_store_val(obj, key: str, value) -> None:
    from PySide6 import QtCore

    if isinstance(obj, QtCore.QObject):
        obj.setProperty(key, value)
    else:
        setattr(obj, key, value)


def _sync_text_prop(obj, key: str, getter, setter, *, size_preset: bool = False) -> None:
    if not _is_valid_qobject(obj):
        return
    try:
        cur = str(getter() or "")
    except RuntimeError:
        return

    orig_key = f"_i18n_orig_{key}"
    last_key = f"_i18n_last_{key}"
    orig = _get_store_val(obj, orig_key)
    last = _get_store_val(obj, last_key)

    if orig is None or cur != str(last if last is not None else ""):
        orig_str = cur
    else:
        orig_str = str(orig)

    lang = get_language()
    if lang == "en_US":
        if size_preset:
            new_val = {"P": "S", "G": "L"}.get(orig_str, tr(orig_str, "en_US"))
        else:
            new_val = tr(orig_str, "en_US")
    else:
        if size_preset:
            new_val = {"S": "P", "L": "G"}.get(orig_str, EN_TO_PT.get(orig_str, orig_str))
        else:
            new_val = EN_TO_PT.get(orig_str, orig_str)

    _set_store_val(obj, orig_key, orig_str)
    _set_store_val(obj, last_key, new_val)

    if new_val != cur:
        try:
            setter(new_val)
        except RuntimeError:
            pass


def _translate_action(act) -> None:
    if not _is_valid_qobject(act):
        return
    _sync_text_prop(act, "text", act.text, act.setText)
    _sync_text_prop(act, "toolTip", act.toolTip, act.setToolTip)


def _translate_single_widget(w) -> None:
    from PySide6 import QtWidgets

    if not _is_valid_qobject(w):
        return

    if w.isWindow() or isinstance(w, QtWidgets.QDialog):
        _sync_text_prop(w, "windowTitle", w.windowTitle, w.setWindowTitle)

    _sync_text_prop(w, "toolTip", w.toolTip, w.setToolTip)

    if isinstance(w, QtWidgets.QLabel):
        _sync_text_prop(w, "text", w.text, w.setText)
    elif isinstance(w, QtWidgets.QAbstractButton):
        _sync_text_prop(
            w,
            "text",
            w.text,
            w.setText,
            size_preset=(w.objectName() == "sizePresetBtn"),
        )
    elif isinstance(w, QtWidgets.QGroupBox):
        _sync_text_prop(w, "title", w.title, w.setTitle)
    elif isinstance(w, QtWidgets.QMenu):
        _sync_text_prop(w, "title", w.title, w.setTitle)
    elif isinstance(w, (QtWidgets.QLineEdit, QtWidgets.QPlainTextEdit, QtWidgets.QTextEdit)):
        _sync_text_prop(w, "placeholderText", w.placeholderText, w.setPlaceholderText)
    elif isinstance(w, QtWidgets.QTabWidget):
        for i in range(w.count()):
            _sync_text_prop(
                w,
                f"tab_{i}",
                lambda idx=i: w.tabText(idx),
                lambda txt, idx=i: w.setTabText(idx, txt),
            )
            _sync_text_prop(
                w,
                f"tab_tt_{i}",
                lambda idx=i: w.tabToolTip(idx),
                lambda txt, idx=i: w.setTabToolTip(idx, txt),
            )
    elif isinstance(w, QtWidgets.QComboBox):
        if not bool(w.property("_i18n_skip_items")):
            for i in range(w.count()):
                data = w.itemData(i)
                if type(data).__name__ == "GalleryFolder":
                    continue
                _sync_text_prop(
                    w,
                    f"combo_{i}",
                    lambda idx=i: w.itemText(idx),
                    lambda txt, idx=i: w.setItemText(idx, txt),
                )
    elif isinstance(w, QtWidgets.QListWidget):
        from PySide6 import QtCore

        for i in range(w.count()):
            item = w.item(i)
            if item is None:
                continue
            if type(item.data(QtCore.Qt.ItemDataRole.UserRole)).__name__ == "GalleryFolder":
                continue
            _sync_text_prop(item, "text", item.text, item.setText)
            _sync_text_prop(item, "toolTip", item.toolTip, item.setToolTip)
    elif isinstance(w, QtWidgets.QTableWidget):
        for col in range(w.columnCount()):
            hdr = w.horizontalHeaderItem(col)
            if hdr is not None:
                _sync_text_prop(hdr, "text", hdr.text, hdr.setText)
        for row in range(w.rowCount()):
            for col in range(w.columnCount()):
                cell = w.item(row, col)
                if cell is not None:
                    _sync_text_prop(cell, "text", cell.text, cell.setText)


def retranslate_widget_tree(root) -> None:
    """Recursively translates `root` and all child widgets, tabs, lists, combos, and actions."""
    from PySide6 import QtGui, QtWidgets

    if not _is_valid_qobject(root):
        return

    seen_widgets: set[int] = set()
    seen_actions: set[int] = set()

    widgets = [root, *root.findChildren(QtWidgets.QWidget)]
    for w in widgets:
        if not _is_valid_qobject(w):
            continue
        wid = id(w)
        if wid in seen_widgets:
            continue
        seen_widgets.add(wid)
        _translate_single_widget(w)
        try:
            for act in w.actions():
                aid = id(act)
                if aid not in seen_actions:
                    seen_actions.add(aid)
                    _translate_action(act)
        except RuntimeError:
            pass

    for act in root.findChildren(QtGui.QAction):
        aid = id(act)
        if aid not in seen_actions:
            seen_actions.add(aid)
            _translate_action(act)

    if root.isVisible():
        root.update()


def retranslate_all_widgets() -> None:
    """Retranslates all top-level widgets and system tray menus in the running QApplication."""
    from PySide6 import QtWidgets

    app = QtWidgets.QApplication.instance()
    if app is None:
        return

    for top in list(app.topLevelWidgets()):
        if _is_valid_qobject(top):
            retranslate_widget_tree(top)
            tray_menu = getattr(top, "_tray_menu", None)
            if _is_valid_qobject(tray_menu):
                retranslate_widget_tree(tray_menu)


def install_qt_i18n(app) -> None:
    """Installs a singleton QApplication event filter to translate dynamic dialogs/menus/tooltips."""
    global _EVENT_FILTER
    if app is None:
        return
    from PySide6 import QtCore, QtGui, QtWidgets

    if _EVENT_FILTER is not None and _is_valid_qobject(_EVENT_FILTER):
        try:
            app.removeEventFilter(_EVENT_FILTER)
        except RuntimeError:
            pass
        app.installEventFilter(_EVENT_FILTER)
        return

    class _QtI18nEventFilter(QtCore.QObject):
        def __init__(self, parent=None):
            super().__init__(parent)
            self._busy = False

        def eventFilter(self, watched, event) -> bool:
            if self._busy or get_language() == "pt_BR":
                return False
            etype = event.type()
            if etype in (
                QtCore.QEvent.Type.Show,
                QtCore.QEvent.Type.Polish,
                QtCore.QEvent.Type.WindowTitleChange,
                QtCore.QEvent.Type.ToolTip,
                QtCore.QEvent.Type.ActionChanged,
            ):
                self._busy = True
                try:
                    if etype == QtCore.QEvent.Type.ActionChanged and isinstance(watched, QtGui.QAction):
                        _translate_action(watched)
                    elif isinstance(watched, QtWidgets.QWidget) and _is_valid_qobject(watched):
                        if etype == QtCore.QEvent.Type.WindowTitleChange:
                            if watched.isWindow() or isinstance(watched, QtWidgets.QDialog):
                                _sync_text_prop(watched, "windowTitle", watched.windowTitle, watched.setWindowTitle)
                        elif etype == QtCore.QEvent.Type.ToolTip:
                            _sync_text_prop(watched, "toolTip", watched.toolTip, watched.setToolTip)
                        else:
                            retranslate_widget_tree(watched)
                finally:
                    self._busy = False
            return False

    _EVENT_FILTER = _QtI18nEventFilter(app)
    app.installEventFilter(_EVENT_FILTER)

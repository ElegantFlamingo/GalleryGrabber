"""
Shared frameless titlebar chrome and outside-click dismissal for modal dialogs.
"""

from __future__ import annotations

from PySide6 import QtCore, QtGui, QtWidgets
try:
    import shiboken6
except ImportError:  # pragma: no cover
    shiboken6 = None  # type: ignore[assignment]
from gallery_grabber.ui.icons import get_icon


def _is_valid_qobject(obj: QtCore.QObject | None) -> bool:
    if obj is None:
        return False
    if shiboken6 is not None:
        return bool(shiboken6.isValid(obj))
    return True


def _is_owned_by_dialog(dialog: QtWidgets.QDialog, obj: QtCore.QObject | None) -> bool:
    """Returns True if `obj` (QWidget or QWindow) is `dialog` or owned by `dialog` across window boundaries."""
    if obj is None:
        return False
    dlg_handle = dialog.windowHandle()
    visited: set[int] = set()
    cur: QtCore.QObject | None = obj
    while cur is not None and id(cur) not in visited:
        visited.add(id(cur))
        if cur is dialog or (dlg_handle is not None and cur is dlg_handle):
            return True
        if isinstance(cur, QtGui.QWindow):
            nxt = cur.transientParent() or cur.parent()
        else:
            nxt = cur.parent()
        cur = nxt
    return False


class _DialogOutsideClickFilter(QtCore.QObject):
    """Dismisses a non-modal QDialog when clicking outside its bounds and lets clicks pass through."""

    def __init__(self, dialog: QtWidgets.QDialog):
        super().__init__(dialog)
        self.dialog = dialog
        self._dismissed = False

    def _schedule_dismiss(self) -> None:
        if self._dismissed:
            return
        self._dismissed = True
        QtCore.QTimer.singleShot(0, self.dialog.reject)

    def _is_child_popup_or_modal(self) -> bool:
        if QtWidgets.QApplication.activePopupWidget():
            return True
        active_modal = QtWidgets.QApplication.activeModalWidget()
        if active_modal and active_modal is not self.dialog:
            return True
        active_win = QtWidgets.QApplication.activeWindow()
        if active_win and active_win is not self.dialog and (
            self.dialog.isAncestorOf(active_win) or _is_owned_by_dialog(self.dialog, active_win)
        ):
            return True
        for top_w in QtWidgets.QApplication.topLevelWidgets():
            if top_w is not self.dialog and top_w.isVisible() and _is_owned_by_dialog(self.dialog, top_w):
                return True
        return False

    def eventFilter(self, watched, event) -> bool:
        if not _is_valid_qobject(self.dialog):
            app = QtWidgets.QApplication.instance()
            if app is not None:
                app.removeEventFilter(self)
            return False
        if not self.dialog.isWindow():
            return super().eventFilter(watched, event)
        etype = event.type()
        if etype == QtCore.QEvent.Type.Show and watched is self.dialog:
            self._dismissed = False
            return super().eventFilter(watched, event)

        if etype in (
            QtCore.QEvent.Type.MouseButtonPress,
            QtCore.QEvent.Type.NonClientAreaMouseButtonPress,
        ):
            if not self.dialog.isVisible() or self._is_child_popup_or_modal():
                return super().eventFilter(watched, event)

            dlg_handle = self.dialog.windowHandle()
            global_pos = (
                event.globalPosition().toPoint()
                if hasattr(event, "globalPosition")
                else QtGui.QCursor.pos()
            )
            if self.dialog.frameGeometry().contains(global_pos):
                return super().eventFilter(watched, event)

            if isinstance(watched, QtGui.QWindow):
                if dlg_handle and (
                    watched is dlg_handle
                    or watched.parent() is dlg_handle
                    or watched.transientParent() is dlg_handle
                ) or _is_owned_by_dialog(self.dialog, watched):
                    pos = event.position().toPoint() if hasattr(event, "position") else None
                    if watched is dlg_handle and pos is not None and not self.dialog.rect().contains(pos):
                        self._schedule_dismiss()
                    return super().eventFilter(watched, event)
                if watched.type() in (
                    QtCore.Qt.WindowType.ToolTip,
                    QtCore.Qt.WindowType.Popup,
                ):
                    return super().eventFilter(watched, event)
                # Click occurred on another window (e.g., MainWindow): dismiss dialog and let click pass through
                self._schedule_dismiss()
                return False

            if isinstance(watched, QtWidgets.QWidget):
                if watched.windowType() in (
                    QtCore.Qt.WindowType.ToolTip,
                    QtCore.Qt.WindowType.Popup,
                ):
                    return super().eventFilter(watched, event)
                win = watched.window()
                if watched is self.dialog or self.dialog.isAncestorOf(watched) or win is self.dialog:
                    if watched is self.dialog and hasattr(event, "position"):
                        pos = event.position().toPoint()
                        if not self.dialog.rect().contains(pos):
                            self._schedule_dismiss()
                    return super().eventFilter(watched, event)
                if (win and self.dialog.isAncestorOf(win)) or _is_owned_by_dialog(self.dialog, watched) or _is_owned_by_dialog(self.dialog, win):
                    return super().eventFilter(watched, event)
                # Click occurred on MainWindow or another widget outside: dismiss dialog and let click execute
                self._schedule_dismiss()
                return False

        return super().eventFilter(watched, event)


class _DialogOverlayBackdrop(QtWidgets.QWidget):
    """In-window translucent backdrop hosting a dialog as a child widget instead of a 2nd OS window."""

    def __init__(self, host: QtWidgets.QWidget, dialog: QtWidgets.QDialog, dismiss_outside: bool = True):
        super().__init__(host)
        self._host = host
        self._dialog = dialog
        self._dismiss_outside = bool(dismiss_outside)
        self._is_maximized = False
        self._fullscreen_fill = False
        self._user_dragged = False
        sz = dialog.size()
        if not sz.isValid() or sz.width() <= 0 or sz.height() <= 0:
            sz = dialog.sizeHint()
        self._normal_size = QtCore.QSize(max(240, sz.width()), max(180, sz.height()))
        self.setObjectName("dialogOverlayBackdrop")
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        self.setGeometry(host.rect())
        host.installEventFilter(self)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        if not self._fullscreen_fill:
            painter.fillRect(self.rect(), QtGui.QColor(0, 0, 0, 115))

    def eventFilter(self, watched, event) -> bool:
        if watched is self._host and event.type() == QtCore.QEvent.Type.Resize:
            self.setGeometry(self._host.rect())
            self.reposition_dialog()
        return super().eventFilter(watched, event)

    def reposition_dialog(self) -> None:
        if not _is_valid_qobject(self._dialog):
            return
        host_w = max(1, self.width())
        host_h = max(1, self.height())
        if self._fullscreen_fill:
            self._dialog.setMinimumSize(0, 0)
            self._dialog.setGeometry(self.rect())
            return
        if self._is_maximized:
            margin_x = 12 if host_w > 48 else 0
            margin_y = 12 if host_h > 48 else 0
            target_rect = self.rect().adjusted(margin_x, margin_y, -margin_x, -margin_y)
            self._dialog.setMinimumSize(
                min(self._dialog.minimumWidth(), target_rect.width()),
                min(self._dialog.minimumHeight(), target_rect.height()),
            )
            self._dialog.setGeometry(target_rect)
            return

        max_w = max(200, host_w - 32)
        max_h = max(160, host_h - 32)
        if self._dialog.minimumWidth() > max_w or self._dialog.minimumHeight() > max_h:
            self._dialog.setMinimumSize(
                min(self._dialog.minimumWidth(), max_w),
                min(self._dialog.minimumHeight(), max_h),
            )
        target_w = min(max_w, max(self._dialog.minimumWidth(), self._normal_size.width()))
        target_h = min(max_h, max(self._dialog.minimumHeight(), self._normal_size.height()))

        if self._user_dragged:
            x = max(0, min(host_w - target_w, self._dialog.x()))
            y = max(0, min(host_h - target_h, self._dialog.y()))
        else:
            x = max(0, (host_w - target_w) // 2)
            y = max(0, (host_h - target_h) // 2)
        self._dialog.setGeometry(x, y, target_w, target_h)

    def toggle_maximize(self) -> bool:
        self._is_maximized = not self._is_maximized
        self._user_dragged = False
        self.reposition_dialog()
        return self._is_maximized

    def set_fullscreen_fill(self, enabled: bool) -> None:
        self._fullscreen_fill = bool(enabled)
        self.reposition_dialog()
        self.update()

    def move_dialog_to(self, pos: QtCore.QPoint) -> None:
        if not _is_valid_qobject(self._dialog) or self._is_maximized or self._fullscreen_fill:
            return
        self._user_dragged = True
        max_x = max(0, self.width() - self._dialog.width())
        max_y = max(0, self.height() - self._dialog.height())
        clamped = QtCore.QPoint(
            max(0, min(max_x, pos.x())),
            max(0, min(max_y, pos.y())),
        )
        self._dialog.move(clamped)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        event.accept()
        if (
            self._dismiss_outside
            and _is_valid_qobject(self._dialog)
            and not self._dialog.geometry().contains(event.position().toPoint())
        ):
            self._dialog.reject()

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        if (
            self._dismiss_outside
            and event.key() == QtCore.Qt.Key.Key_Escape
            and _is_valid_qobject(self._dialog)
        ):
            self._dialog.reject()
            event.accept()
            return
        super().keyPressEvent(event)


def run_non_modal_dialog(dialog: QtWidgets.QDialog, dismiss_outside: bool | None = None) -> int:
    """
    Runs a dialog synchronously.
    When `dialog` belongs to a visible top-level host window, embeds it inside an in-window
    modal overlay so desktop switchers (Alt+Tab) only see the single application window.
    """
    prop_dismiss = dialog.property("_dismiss_outside")
    eff_dismiss = (
        (True if prop_dismiss is None else bool(prop_dismiss))
        if dismiss_outside is None
        else bool(dismiss_outside)
    )
    dialog.setModal(False)
    dialog.setWindowModality(QtCore.Qt.WindowModality.NonModal)
    dialog.setResult(int(QtWidgets.QDialog.DialogCode.Rejected))

    parent_w = dialog.parentWidget()
    host = parent_w.window() if parent_w is not None else None
    if host is not None and host is not dialog and host.isVisible():
        prev_flags = dialog.windowFlags()
        prev_min_size = dialog.minimumSize()
        prev_max_size = dialog.maximumSize()
        prev_focus = QtWidgets.QApplication.focusWidget()
        backdrop = _DialogOverlayBackdrop(host, dialog, dismiss_outside=eff_dismiss)

        hidden_grips: list[QtWidgets.QSizeGrip] = []
        for grip in dialog.findChildren(QtWidgets.QSizeGrip):
            if not grip.isHidden():
                grip.hide()
                hidden_grips.append(grip)

        dialog.setParent(backdrop, QtCore.Qt.WindowType.Widget)
        backdrop.show()
        backdrop.raise_()
        backdrop.reposition_dialog()
        dialog.show()
        dialog.raise_()
        dialog.setFocus(QtCore.Qt.FocusReason.ActiveWindowFocusReason)

        loop = QtCore.QEventLoop(dialog)
        dialog.finished.connect(loop.quit)
        dialog.destroyed.connect(loop.quit)
        try:
            loop.exec()
        finally:
            try:
                if _is_valid_qobject(host):
                    host.removeEventFilter(backdrop)
            except RuntimeError:
                pass
            if _is_valid_qobject(backdrop):
                backdrop.hide()
            if _is_valid_qobject(dialog):
                res = int(dialog.result())
                for grip in hidden_grips:
                    if _is_valid_qobject(grip):
                        grip.show()
                if _is_valid_qobject(parent_w):
                    dialog.setParent(parent_w, prev_flags)
                dialog.setMinimumSize(prev_min_size)
                dialog.setMaximumSize(prev_max_size)
            else:
                res = int(QtWidgets.QDialog.DialogCode.Rejected)
            if _is_valid_qobject(backdrop):
                backdrop.deleteLater()
            if _is_valid_qobject(prev_focus) and prev_focus is not dialog and prev_focus.isVisible():
                prev_focus.setFocus(QtCore.Qt.FocusReason.OtherFocusReason)
            elif _is_valid_qobject(host) and host.isVisible():
                host.setFocus(QtCore.Qt.FocusReason.OtherFocusReason)
        return res

    loop = QtCore.QEventLoop(dialog)
    dialog.finished.connect(loop.quit)
    dialog.destroyed.connect(loop.quit)
    dialog.show()
    dialog.raise_()
    dialog.activateWindow()
    loop.exec()
    return int(dialog.result())


def install_outside_click_dismiss(dialog: QtWidgets.QDialog) -> _DialogOutsideClickFilter:
    """Installs Wayland-safe outside-click dismissal on a QDialog and auto-cleans on close."""
    flt = _DialogOutsideClickFilter(dialog)
    qapp = QtWidgets.QApplication.instance()
    if qapp:
        qapp.installEventFilter(flt)

        def _cleanup(*_args) -> None:
            try:
                app_inst = QtWidgets.QApplication.instance()
                if app_inst:
                    app_inst.removeEventFilter(flt)
            except Exception:
                pass

        dialog.finished.connect(_cleanup)
        dialog.destroyed.connect(_cleanup)
    return flt


class _DraggableDialogHeader(QtWidgets.QFrame):
    """Draggable integrated titlebar for frameless QDialog windows."""

    def __init__(self, dialog: QtWidgets.QDialog, title: str, show_maximize: bool = False):
        super().__init__(dialog)
        self._dialog = dialog
        self._show_maximize = show_maximize
        self._drag_pos: QtCore.QPoint | None = None
        self.setObjectName("dialogHeaderBar")
        self.setFixedHeight(40)

        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(14, 0, 10, 0)
        layout.setSpacing(6)

        self.lbl_title = QtWidgets.QLabel(title, self)
        self.lbl_title.setObjectName("dialogTitleLabel")
        layout.addWidget(self.lbl_title)
        layout.addStretch()

        if show_maximize:
            self.btn_max = QtWidgets.QPushButton(self)
            self.btn_max.setIcon(get_icon("maximize", size=13))
            self.btn_max.setObjectName("winControlBtn")
            self.btn_max.setFixedSize(28, 28)
            self.btn_max.setAutoDefault(False)
            self.btn_max.setDefault(False)
            self.btn_max.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
            self.btn_max.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            self.btn_max.setToolTip("Maximizar / Restaurar")
            self.btn_max.clicked.connect(self._toggle_maximize)
            layout.addWidget(self.btn_max)

        self.btn_close = QtWidgets.QPushButton(self)
        self.btn_close.setIcon(get_icon("close", size=14))
        self.btn_close.setObjectName("winCloseBtn")
        self.btn_close.setFixedSize(28, 28)
        self.btn_close.setAutoDefault(False)
        self.btn_close.setDefault(False)
        self.btn_close.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.btn_close.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_close.setToolTip("Fechar")
        self.btn_close.clicked.connect(dialog.reject)
        layout.addWidget(self.btn_close)

    def _toggle_maximize(self) -> None:
        parent_backdrop = self._dialog.parentWidget()
        if not self._dialog.isWindow() and isinstance(parent_backdrop, _DialogOverlayBackdrop):
            is_max = parent_backdrop.toggle_maximize()
            if hasattr(self, "btn_max"):
                self.btn_max.setIcon(get_icon("restore" if is_max else "maximize", size=12))
            return
        if self._dialog.isMaximized():
            self._dialog.showNormal()
        else:
            self._dialog.showMaximized()
        if hasattr(self, "btn_max"):
            self.btn_max.setIcon(get_icon("restore" if self._dialog.isMaximized() else "maximize", size=12))

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            child = self.childAt(event.position().toPoint())
            if not isinstance(child, QtWidgets.QAbstractButton):
                parent_backdrop = self._dialog.parentWidget()
                if not self._dialog.isWindow() and isinstance(parent_backdrop, _DialogOverlayBackdrop):
                    self._drag_pos = event.globalPosition().toPoint() - self._dialog.pos()
                    event.accept()
                    return
                handle = self._dialog.windowHandle()
                if handle and handle.startSystemMove():
                    event.accept()
                    return
                self._drag_pos = event.globalPosition().toPoint() - self._dialog.frameGeometry().topLeft()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._drag_pos is not None and (event.buttons() & QtCore.Qt.MouseButton.LeftButton):
            parent_backdrop = self._dialog.parentWidget()
            if not self._dialog.isWindow() and isinstance(parent_backdrop, _DialogOverlayBackdrop):
                parent_backdrop.move_dialog_to(event.globalPosition().toPoint() - self._drag_pos)
                event.accept()
                return
            self._dialog.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        self._drag_pos = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._show_maximize and event.button() == QtCore.Qt.MouseButton.LeftButton:
            child = self.childAt(event.position().toPoint())
            if not isinstance(child, QtWidgets.QAbstractButton):
                self._toggle_maximize()
                event.accept()
                return
        super().mouseDoubleClickEvent(event)


def apply_frameless_dialog_chrome(
    dialog: QtWidgets.QDialog,
    title: str,
    show_maximize: bool = False,
    dismiss_outside: bool = True,
) -> _DraggableDialogHeader:
    """Applies FramelessWindowHint, creates integrated titlebar, and optionally enables outside-click dismiss."""
    dialog.setProperty("_dismiss_outside", bool(dismiss_outside))
    dialog.setWindowFlags(dialog.windowFlags() | QtCore.Qt.WindowType.FramelessWindowHint)
    if dismiss_outside:
        dialog.setModal(False)
        dialog.setWindowModality(QtCore.Qt.WindowModality.NonModal)
        install_outside_click_dismiss(dialog)
    return _DraggableDialogHeader(dialog, title, show_maximize=show_maximize)


def setup_frameless_dialog_surface(
    dialog: QtWidgets.QDialog,
    title: str,
    show_maximize: bool = False,
    dismiss_outside: bool = True,
) -> tuple[_DraggableDialogHeader, QtWidgets.QVBoxLayout]:
    """Creates a rounded translucent frameless dialog container with integrated titlebar."""
    dialog.setProperty("_dismiss_outside", bool(dismiss_outside))
    dialog.setObjectName("framelessDialog")
    dialog.setWindowFlags(dialog.windowFlags() | QtCore.Qt.WindowType.FramelessWindowHint)
    dialog.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
    if dismiss_outside:
        dialog.setModal(False)
        dialog.setWindowModality(QtCore.Qt.WindowModality.NonModal)
        install_outside_click_dismiss(dialog)

    outer = QtWidgets.QVBoxLayout(dialog)
    outer.setContentsMargins(0, 0, 0, 0)
    outer.setSpacing(0)

    surface = QtWidgets.QFrame(dialog)
    surface.setObjectName("dialogSurface")
    outer.addWidget(surface)

    surface_layout = QtWidgets.QVBoxLayout(surface)
    surface_layout.setContentsMargins(1, 1, 1, 1)
    surface_layout.setSpacing(0)

    header = _DraggableDialogHeader(dialog, title, show_maximize=show_maximize)
    surface_layout.addWidget(header)
    return header, surface_layout

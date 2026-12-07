"""
Post-update Changelog ("What's New") modal dialog.
"""

from __future__ import annotations

from PySide6 import QtCore, QtGui, QtWidgets

from gallery_grabber.ui.dialog_chrome import run_non_modal_dialog, setup_frameless_dialog_surface
from gallery_grabber.ui.icons import get_icon


class ChangelogDialog(QtWidgets.QDialog):
    """Frameless modal showing release notes once immediately after an app update."""

    def __init__(self, version: str, notes: str = "", release_url: str = "", parent=None):
        super().__init__(parent)
        clean_ver = str(version or "").strip() or "atualizada"
        self.version = clean_ver
        self.notes = str(notes or "").strip()
        self.release_url = str(release_url or "").strip()

        self.setWindowTitle(f"Novidades da versão {clean_ver} — GalleryGrabber")
        self.resize(620, 460)
        self.setMinimumSize(460, 340)
        self._setup_ui()

    def exec(self) -> int:
        return run_non_modal_dialog(self)

    def _setup_ui(self) -> None:
        _hdr, surface_layout = setup_frameless_dialog_surface(
            self,
            f"Novidades da versão {self.version}",
        )

        body = QtWidgets.QWidget(self)
        layout = QtWidgets.QVBoxLayout(body)
        layout.setContentsMargins(20, 14, 20, 14)
        layout.setSpacing(10)

        subtitle = QtWidgets.QLabel("O GalleryGrabber foi atualizado com sucesso.", body)
        subtitle.setObjectName("mutedLabel")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        self.notes_browser = QtWidgets.QTextBrowser(body)
        self.notes_browser.setOpenExternalLinks(True)
        self.notes_browser.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.notes_browser.setObjectName("cardFrame")
        self.notes_browser.setMarkdown(
            self.notes if self.notes else "Melhorias de desempenho, estabilidade e correções."
        )
        layout.addWidget(self.notes_browser, stretch=1)

        surface_layout.addWidget(body, stretch=1)

        footer = QtWidgets.QFrame(self)
        footer.setObjectName("statusStrip")
        footer.setFixedHeight(50)
        f_layout = QtWidgets.QHBoxLayout(footer)
        f_layout.setContentsMargins(20, 6, 20, 6)
        f_layout.setSpacing(10)

        if self.release_url.startswith("https://github.com/"):
            self.btn_open_release = QtWidgets.QPushButton("Ver no GitHub", footer)
            self.btn_open_release.setObjectName("ghostButton")
            self.btn_open_release.setIcon(get_icon("globe"))
            self.btn_open_release.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            self.btn_open_release.clicked.connect(
                lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl(self.release_url))
            )
            f_layout.addWidget(self.btn_open_release)

        f_layout.addStretch()

        self.btn_ok = QtWidgets.QPushButton("Entendi", footer)
        self.btn_ok.setObjectName("primaryButton")
        self.btn_ok.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_ok.clicked.connect(self.accept)
        f_layout.addWidget(self.btn_ok)

        surface_layout.addWidget(footer)

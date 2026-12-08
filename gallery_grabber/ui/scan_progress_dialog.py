"""
Progress and cancellation dialog for gallery-dl scans.
Allows user to view live item counts and click 'Parar e Ver Resultados' at any moment.
"""

from PySide6 import QtCore, QtWidgets
from gallery_grabber.ui.icons import get_icon
from gallery_grabber.ui.dialog_chrome import run_non_modal_dialog, setup_frameless_dialog_surface


class ScanProgressDialog(QtWidgets.QDialog):
    stop_requested = QtCore.Signal()

    def __init__(self, title: str = "Verificando Conteúdos...", parent=None, warning_text: str = ""):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setFixedSize(440, 248 if warning_text else 210)
        self.setModal(True)

        self.dialog_header, surface_layout = setup_frameless_dialog_surface(
            self, title, dismiss_outside=False
        )
        self.lbl_title = self.dialog_header.lbl_title

        content_widget = QtWidgets.QWidget(self)
        layout = QtWidgets.QVBoxLayout(content_widget)
        layout.setContentsMargins(22, 16, 22, 18)
        layout.setSpacing(10)
        surface_layout.addWidget(content_widget, stretch=1)

        self.lbl_status = QtWidgets.QLabel("Conectando aos links e consultando metadados...", self)
        self.lbl_status.setObjectName("mutedLabel")
        self.lbl_status.setWordWrap(True)
        layout.addWidget(self.lbl_status)

        self.lbl_warning = QtWidgets.QLabel(warning_text, self)
        self.lbl_warning.setObjectName("statusWarning")
        self.lbl_warning.setWordWrap(True)
        self.lbl_warning.setVisible(bool(warning_text))
        layout.addWidget(self.lbl_warning)

        self.progress_bar = QtWidgets.QProgressBar(self)
        self.progress_bar.setRange(0, 0)  # Indeterminate spinner/marquee
        layout.addWidget(self.progress_bar)

        layout.addSpacing(6)

        btn_row = QtWidgets.QHBoxLayout()
        btn_row.addStretch()

        self.btn_stop = QtWidgets.QPushButton("Parar e Ver Resultados", self)
        self.btn_stop.setObjectName("dangerButton")
        self.btn_stop.setIcon(get_icon("stop", color="#FFFFFF"))
        self.btn_stop.setFixedHeight(34)
        self.btn_stop.clicked.connect(self._on_stop_clicked)
        btn_row.addWidget(self.btn_stop)

        layout.addLayout(btn_row)

    def set_status(self, count: int, message: str) -> None:
        self.lbl_status.setText(f"{message}\nItens encontrados até agora: {count}")

    def exec(self) -> int:
        return run_non_modal_dialog(self, dismiss_outside=False)

    def _on_stop_clicked(self) -> None:
        self.btn_stop.setEnabled(False)
        self.btn_stop.setText("Finalizando busca...")
        self.lbl_status.setText("Interrompendo verificação e abrindo resultados encontrados...")
        self.stop_requested.emit()

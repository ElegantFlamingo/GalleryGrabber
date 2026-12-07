"""
Keyboard shortcuts reference dialog (F1 / ?).
"""

from __future__ import annotations

from PySide6 import QtCore, QtWidgets

from gallery_grabber.ui.dialog_chrome import setup_frameless_dialog_surface, run_non_modal_dialog

SHORTCUT_SECTIONS: list[tuple[str, list[tuple[str, str]]]] = [
    (
        "Navegação & Pastas",
        [
            ("Setas / Home / End", "Navegar entre pastas, subpastas e mídias"),
            ("Enter / Espaço", "Abrir pasta, entrar na subpasta ou abrir mídia"),
            ("Esc / Backspace / Alt+↑", "Voltar um nível (subpasta → galeria → Biblioteca)"),
            ("Alt+← / Alt+→", "Voltar / Avançar no histórico de navegação"),
            ("Alt+Home", "Ir diretamente para a Biblioteca"),
            ("F5", "Atualizar pasta atual ou recarregar Biblioteca"),
        ],
    ),
    (
        "Seleção, Edição & Visualização",
        [
            ("Ctrl+A / Esc", "Selecionar tudo / Limpar seleção"),
            ("Ctrl+Clique / Shift+Clique", "Seleção múltipla ou contínua (pastas, galerias e abas)"),
            ("F2", "Renomear pasta, subpasta ou arquivo selecionado"),
            ("Ctrl+C / Ctrl+X / Ctrl+V", "Copiar, recortar e colar itens entre pastas"),
            ("Delete (+ Enter)", "Excluir selecionados (envia para Lixeira se ativado)"),
            ("Ctrl+Scroll", "Ajustar tamanho dos cards na Biblioteca, pastas e abas"),
        ],
    ),
    (
        "Visualizador de Mídia & Slideshow",
        [
            ("← / →", "Mídia anterior / Próxima mídia"),
            ("Espaço / P", "Reproduzir / Pausar vídeo ou GIF"),
            ("S / R / F5", "Alternar modo Aleatório / Repetir / Slideshow"),
            ("F / 0 / Ctrl+1", "Alternar ajuste à tela / zoom 1:1 (100%)"),
            ("F11 / Esc", "Tela cheia / Sair ou fechar visualizador"),
            ("A / Shift+S / E / V", "Loop A–B / Capturar quadro / Avançar frame / Proporção"),
            ("I / B / 0–9", "Painel de informações / Filmstrip / Pular para % do vídeo"),
        ],
    ),
    (
        "Global",
        [
            ("Ctrl+K / Ctrl+F", "Focar barra de pesquisa rápida"),
            ("Ctrl+Shift+F", "Busca Global / Tags em todas as pastas"),
            ("Ctrl+B", "Mostrar / Ocultar barra lateral"),
            ("F1 / ?", "Exibir este guia de atalhos"),
        ],
    ),
]


class ShortcutsDialog(QtWidgets.QDialog):
    """Frameless modal/non-modal cheatsheet listing all GalleryGrabber shortcuts."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Atalhos de Teclado — GalleryGrabber")
        self.resize(740, 580)
        self.setMinimumSize(560, 440)
        self._setup_ui()

    def exec(self) -> int:
        return run_non_modal_dialog(self)

    def _setup_ui(self) -> None:
        _hdr, surface_layout = setup_frameless_dialog_surface(self, "Atalhos de Teclado")

        scroll = QtWidgets.QScrollArea(self)
        scroll.setObjectName("transparentScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)

        container = QtWidgets.QWidget(scroll)
        layout = QtWidgets.QVBoxLayout(container)
        layout.setContentsMargins(20, 14, 20, 16)
        layout.setSpacing(12)

        for section_title, rows in SHORTCUT_SECTIONS:
            card = QtWidgets.QFrame(container)
            card.setObjectName("cardFrame")
            c_layout = QtWidgets.QVBoxLayout(card)
            c_layout.setContentsMargins(14, 12, 14, 12)
            c_layout.setSpacing(8)

            hdr = QtWidgets.QLabel(section_title, card)
            hdr.setObjectName("sectionTitle")
            c_layout.addWidget(hdr)

            grid = QtWidgets.QGridLayout()
            grid.setHorizontalSpacing(14)
            grid.setVerticalSpacing(6)
            for idx, (keys, desc) in enumerate(rows):
                key_lbl = QtWidgets.QLabel(keys, card)
                key_lbl.setObjectName("badge")
                key_lbl.setStyleSheet(
                    "padding: 2px 8px; border-radius: 6px; font-family: monospace; font-weight: 700;"
                )
                desc_lbl = QtWidgets.QLabel(desc, card)
                desc_lbl.setObjectName("mutedLabel")
                desc_lbl.setWordWrap(True)
                grid.addWidget(key_lbl, idx, 0, QtCore.Qt.AlignmentFlag.AlignLeft)
                grid.addWidget(desc_lbl, idx, 1)
            grid.setColumnStretch(1, 1)
            c_layout.addLayout(grid)
            layout.addWidget(card)

        layout.addStretch()
        scroll.setWidget(container)
        surface_layout.addWidget(scroll, stretch=1)

        footer = QtWidgets.QFrame(self)
        footer.setObjectName("statusStrip")
        footer.setFixedHeight(48)
        f_layout = QtWidgets.QHBoxLayout(footer)
        f_layout.setContentsMargins(20, 6, 20, 6)
        f_layout.addStretch()
        btn_close = QtWidgets.QPushButton("Fechar (Esc)", footer)
        btn_close.setObjectName("primaryButton")
        btn_close.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        btn_close.clicked.connect(self.close)
        f_layout.addWidget(btn_close)
        surface_layout.addWidget(footer)

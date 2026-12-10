"""
Post-update Changelog ("What's New") modal dialog.
"""

from __future__ import annotations

import os
from PySide6 import QtCore, QtGui, QtWidgets

from gallery_grabber import __version__
from gallery_grabber.core.system_integration import open_external_url
from gallery_grabber.core.updater import ReleaseNotesWorker, validate_github_repo
from gallery_grabber.ui.dialog_chrome import run_non_modal_dialog, setup_frameless_dialog_surface
from gallery_grabber.ui.icons import get_icon

_DEFAULT_FALLBACK_NOTES = "Melhorias de desempenho, estabilidade e correções."


class ChangelogDialog(QtWidgets.QDialog):
    """Frameless modal showing release notes once immediately after an app update."""

    def __init__(self, version: str, notes: str = "", release_url: str = "", parent=None):
        super().__init__(parent)
        clean_ver = str(version or "").strip() or "atualizada"
        self.version = clean_ver
        self.notes = str(notes or "").strip()
        self.release_url = str(release_url or "").strip()
        self._notes_worker: ReleaseNotesWorker | None = None
        self._active_workers: set[ReleaseNotesWorker] = set()
        self._closing = False

        self.setWindowTitle(f"Novidades da versão {clean_ver} — GalleryGrabber")
        self.resize(620, 460)
        self.setMinimumSize(460, 340)
        self._setup_ui()

    def exec(self) -> int:
        return run_non_modal_dialog(self)

    def _resolve_repo_and_token(self) -> tuple[str, str]:
        repo = ""
        token = ""
        parent = self.parent()
        cfg = getattr(parent, "config", None) if parent is not None else None
        if cfg is not None:
            raw_repo = str(getattr(cfg, "update_repo", "") or "").strip()
            token = str(getattr(cfg, "github_token", "") or "").strip()
            if raw_repo:
                try:
                    repo = validate_github_repo(raw_repo)
                except ValueError:
                    repo = ""
        if not repo and self.release_url.startswith("https://github.com/"):
            tail = self.release_url[len("https://github.com/"):].strip("/")
            parts = [p for p in tail.split("/") if p]
            if len(parts) >= 2:
                try:
                    repo = validate_github_repo(f"{parts[0]}/{parts[1]}")
                except ValueError:
                    repo = ""
        return repo, token

    def _start_fetch_notes_if_needed(self, force: bool = False) -> bool:
        if self.notes or self._notes_worker is not None or self._closing:
            return False
        if not force and os.environ.get("PYTEST_CURRENT_TEST"):
            return False
        repo, token = self._resolve_repo_and_token()
        if not repo:
            return False

        target_tag = (
            ""
            if self.version == "atualizada" or self.version.startswith("+")
            else self.version
        )
        self.notes_browser.setMarkdown("Carregando novidades da versão no GitHub...")
        worker = ReleaseNotesWorker(
            repo,
            target_tag,
            current_version=__version__,
            token=token,
            parent=None,
        )
        self._notes_worker = worker
        self._active_workers.add(worker)
        worker.completed.connect(self._on_notes_loaded)
        worker.finished.connect(lambda w=worker: self._cleanup_worker(w))
        worker.start()
        return True

    def _cleanup_worker(self, worker: ReleaseNotesWorker) -> None:
        self._active_workers.discard(worker)
        if self._notes_worker is worker:
            self._notes_worker = None
        worker.deleteLater()

    @QtCore.Slot(str)
    def _on_notes_loaded(self, notes: str) -> None:
        self._notes_worker = None
        if self._closing:
            return
        self.notes = str(notes or "").strip()
        self.notes_browser.setMarkdown(self.notes or _DEFAULT_FALLBACK_NOTES)

    def _detach_notes_worker(self) -> None:
        self._closing = True
        worker = self._notes_worker
        self._notes_worker = None
        if worker is not None:
            try:
                worker.completed.disconnect(self._on_notes_loaded)
            except (RuntimeError, TypeError):
                pass

    def done(self, result: int) -> None:
        self._detach_notes_worker()
        super().done(result)

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        self._detach_notes_worker()
        super().closeEvent(event)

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
        if self.notes:
            self.notes_browser.setMarkdown(self.notes)
        elif not self._start_fetch_notes_if_needed():
            self.notes_browser.setMarkdown(_DEFAULT_FALLBACK_NOTES)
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
                lambda: open_external_url(self.release_url)
            )
            f_layout.addWidget(self.btn_open_release)

        f_layout.addStretch()

        self.btn_ok = QtWidgets.QPushButton("Entendi", footer)
        self.btn_ok.setObjectName("primaryButton")
        self.btn_ok.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_ok.clicked.connect(self.accept)
        f_layout.addWidget(self.btn_ok)

        surface_layout.addWidget(footer)

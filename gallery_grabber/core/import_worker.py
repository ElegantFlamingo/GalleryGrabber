"""
Background QThread workers for non-blocking folder linking and external media file imports.
"""

from __future__ import annotations

import os
import shutil
import threading
from pathlib import Path
from PySide6 import QtCore

from gallery_grabber.core.database import (
    ALL_SUPPORTED_EXTS,
    compute_partial_hash,
    get_media_type,
)
from gallery_grabber.core.folder import GalleryFolder, link_external_folder
from gallery_grabber.core.security import sanitize_filename, validate_path_containment


class FolderLinkImportWorker(QtCore.QThread):
    """Links dropped external directories and indexes their disk files off the UI thread."""

    progress_updated = QtCore.Signal(int, int, str)
    folder_linked = QtCore.Signal(object)
    finished_all = QtCore.Signal(list, list, bool)

    def __init__(self, paths: list[Path], parent=None):
        super().__init__(parent)
        self._paths = [Path(p) for p in paths]
        self._cancel_event = threading.Event()

    def request_cancel(self) -> None:
        self._cancel_event.set()

    def run(self) -> None:
        linked: list[GalleryFolder] = []
        errors: list[str] = []
        total_folders = len(self._paths)

        for idx, raw_path in enumerate(self._paths, start=1):
            if self._cancel_event.is_set():
                break
            self.progress_updated.emit(
                0,
                0,
                f"Vinculando pasta ({idx}/{total_folders}): {Path(raw_path).name}...",
            )
            try:
                folder = link_external_folder(
                    raw_path,
                    sync_disk=True,
                    progress_callback=self.progress_updated.emit,
                    cancel_check=self._cancel_event.is_set,
                )
                linked.append(folder)
                self.folder_linked.emit(folder)
            except Exception as exc:
                errors.append(str(exc))

        self.finished_all.emit(linked, errors, self._cancel_event.is_set())


class ExternalFilesImportWorker(QtCore.QThread):
    """Copies and indexes external media files/folders dropped into a gallery off the UI thread."""

    progress_updated = QtCore.Signal(int, int, str)
    finished_all = QtCore.Signal(int, list, bool)

    def __init__(
        self,
        folder: GalleryFolder,
        rel_subfolder: str,
        source_paths: list[Path],
        parent=None,
    ):
        super().__init__(parent)
        self._folder = folder
        self._rel_subfolder = rel_subfolder.strip("/\\")
        self._source_paths = [Path(p) for p in source_paths]
        self._cancel_event = threading.Event()

    def request_cancel(self) -> None:
        self._cancel_event.set()

    @staticmethod
    def _unique_dest_path(dest_dir: Path, filename: str) -> Path:
        clean_name = sanitize_filename(filename)
        candidate = dest_dir / clean_name
        if not candidate.exists():
            return candidate
        stem = candidate.stem
        suffix = candidate.suffix
        counter = 1
        while True:
            cand = dest_dir / f"{stem}_{counter}{suffix}"
            if not cand.exists():
                return cand
            counter += 1

    def _collect_media_files(self) -> list[Path]:
        collected: list[Path] = []
        seen: set[Path] = set()
        self.progress_updated.emit(0, 0, "Lendo arquivos selecionados...")

        for src in self._source_paths:
            if self._cancel_event.is_set():
                break
            if src.is_symlink():
                continue
            if src.is_file():
                if src.suffix.lower() in ALL_SUPPORTED_EXTS:
                    res = src.resolve()
                    if res not in seen:
                        seen.add(res)
                        collected.append(res)
                continue
            if src.is_dir():
                for root, dirs, files in os.walk(src, followlinks=False):
                    if self._cancel_event.is_set():
                        break
                    cur_dir = Path(root)
                    dirs[:] = [
                        d for d in dirs
                        if d != ".gallery" and not (cur_dir / d).is_symlink()
                    ]
                    for fname in files:
                        ext = Path(fname).suffix.lower()
                        if ext not in ALL_SUPPORTED_EXTS:
                            continue
                        fp = cur_dir / fname
                        if fp.is_symlink() or not fp.is_file():
                            continue
                        res = fp.resolve()
                        if res not in seen:
                            seen.add(res)
                            collected.append(res)
                            if len(collected) % 100 == 0:
                                self.progress_updated.emit(
                                    0,
                                    0,
                                    f"Lendo arquivos ({len(collected)} encontrados)...",
                                )
        return collected

    def run(self) -> None:
        imported = 0
        errors: list[str] = []

        folder_root = Path(self._folder.path).resolve()
        dest_dir = (folder_root / self._rel_subfolder) if self._rel_subfolder else folder_root
        try:
            dest_dir = validate_path_containment(dest_dir, folder_root)
            dest_dir.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            self.finished_all.emit(0, [str(exc)], False)
            return

        files = self._collect_media_files()
        total = len(files)
        if self._cancel_event.is_set():
            self.finished_all.emit(0, errors, True)
            return

        for idx, src_path in enumerate(files, start=1):
            if self._cancel_event.is_set():
                break

            if idx == 1 or idx % 5 == 0 or idx == total:
                self.progress_updated.emit(
                    idx,
                    total,
                    f"Importando arquivos ({idx}/{total}): {src_path.name}",
                )

            try:
                if src_path.parent == dest_dir:
                    target_path = src_path
                else:
                    target_path = self._unique_dest_path(dest_dir, src_path.name)
                    validate_path_containment(target_path, folder_root)
                    shutil.copy2(src_path, target_path)

                rel_path = target_path.relative_to(folder_root).as_posix()
                ext = target_path.suffix.lower()
                size = int(target_path.stat().st_size)
                p_hash = compute_partial_hash(target_path)
                archive_key = f"local_{p_hash[:16]}_{rel_path}"

                self._folder.db.add_or_update_item(
                    archive_key=archive_key,
                    filename=target_path.name,
                    relative_path=rel_path,
                    extension=ext,
                    media_type=get_media_type(ext),
                    file_size=size,
                    hash_partial=p_hash,
                    source_url="",
                    status="PRESENT",
                    is_seen=0,
                )
                imported += 1
            except Exception as exc:
                errors.append(f"{src_path.name}: {exc}")

        self.finished_all.emit(imported, errors, self._cancel_event.is_set())

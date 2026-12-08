"""
Thumbnail generation and caching for media items (.gallery/thumbs/).
"""

from pathlib import Path
from PySide6 import QtCore, QtGui
import hashlib
import os
import shutil
import subprocess
import sys
import threading
import uuid

from gallery_grabber.core.database import GIF_EXTS, IMAGE_EXTS, VIDEO_EXTS

THUMB_SIZE = QtCore.QSize(280, 280)
IMAGE_EXTENSIONS = IMAGE_EXTS | GIF_EXTS
VIDEO_EXTENSIONS = VIDEO_EXTS
MAX_THUMB_THREADS = min(4, max(2, (os.cpu_count() or 4) // 2))
_FFMPEG_SEMAPHORE = threading.Semaphore(2)


def create_thumbnail_thread_pool(parent: QtCore.QObject | None = None) -> QtCore.QThreadPool:
    """Creates a bounded, low-priority QThreadPool so heavy thumbnail generation never starves the OS or UI."""
    pool = QtCore.QThreadPool(parent)
    pool.setMaxThreadCount(MAX_THUMB_THREADS)
    pool.setThreadPriority(QtCore.QThread.Priority.LowPriority)
    return pool


def create_thumb_cache_thread_pool(parent: QtCore.QObject | None = None) -> QtCore.QThreadPool:
    """Creates a higher-priority QThreadPool dedicated to decoding already-cached disk thumbnails."""
    pool = QtCore.QThreadPool(parent)
    pool.setMaxThreadCount(min(6, max(2, os.cpu_count() or 4)))
    pool.setThreadPriority(QtCore.QThread.Priority.NormalPriority)
    return pool


def _no_window_kwargs() -> dict[str, int]:
    """Suppresses transient console windows when spawning helper binaries on Windows."""
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


def _clean_subprocess_env() -> dict[str, str]:
    """Remove bundled PySide6/Qt paths from LD_LIBRARY_PATH so system ffmpeg links cleanly."""
    env = os.environ.copy()
    ld_path = env.get("LD_LIBRARY_PATH", "")
    if ld_path:
        cleaned = [
            p for p in ld_path.split(os.pathsep)
            if p and "PySide6" not in p and "shiboken6" not in p
        ]
        if cleaned:
            env["LD_LIBRARY_PATH"] = os.pathsep.join(cleaned)
        else:
            env.pop("LD_LIBRARY_PATH", None)
    return env


def get_thumb_filename(archive_key: str, filename: str) -> str:
    key_hash = hashlib.sha256(f"{archive_key}_{filename}".encode("utf-8")).hexdigest()[:16]
    return f"thumb_{key_hash}.jpg"


def _temp_thumb_path(output_path: Path) -> Path:
    return output_path.with_name(f".{output_path.stem}.{threading.get_ident()}.{uuid.uuid4().hex[:6]}.tmp.jpg")


def generate_video_thumbnail(file_path: Path, output_path: Path) -> bool:
    """Extracts a scaled frame thumbnail from a video file using ffmpeg (bounded & single-threaded)."""
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin or not file_path.is_file():
        return False

    tmp_out = _temp_thumb_path(output_path)
    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        vf = f"scale={THUMB_SIZE.width()}:{THUMB_SIZE.height()}:force_original_aspect_ratio=decrease"
        with _FFMPEG_SEMAPHORE:
            for seek_args in (["-ss", "0.5"], []):
                cmd = [
                    ffmpeg_bin,
                    "-y",
                    "-v", "error",
                    "-threads", "1",
                    *seek_args,
                    "-i", str(file_path),
                    "-frames:v", "1",
                    "-vf", vf,
                    "-q:v", "4",
                    str(tmp_out),
                ]
                subprocess.run(
                    cmd,
                    env=_clean_subprocess_env(),
                    capture_output=True,
                    timeout=10,
                    check=False,
                    **_no_window_kwargs(),
                )
                if tmp_out.is_file() and tmp_out.stat().st_size > 0:
                    os.replace(tmp_out, output_path)
                    return True
                tmp_out.unlink(missing_ok=True)
    except Exception:
        tmp_out.unlink(missing_ok=True)
    return False


def generate_image_thumbnail(file_path: Path, output_path: Path) -> bool:
    """
    Generates a scaled thumbnail from image/GIF and saves it atomically to output_path.
    """
    tmp_out = _temp_thumb_path(output_path)
    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        reader = QtGui.QImageReader(str(file_path))
        if not reader.canRead():
            return False
        reader.setAutoTransform(True)

        orig_size = reader.size()
        alloc_mb = QtGui.QImageReader.allocationLimit()
        supports_scaled = reader.supportsOption(QtGui.QImageIOHandler.ImageOption.ScaledSize)
        if (
            alloc_mb > 0
            and orig_size.isValid()
            and orig_size.width() > 0
            and orig_size.height() > 0
            and not supports_scaled
            and (orig_size.width() * orig_size.height() * 4) > (alloc_mb * 1024 * 1024)
        ):
            return False

        if not orig_size.isValid() or orig_size.isEmpty():
            img = reader.read()
            if img.isNull():
                return False
            scaled = img.scaled(THUMB_SIZE, QtCore.Qt.AspectRatioMode.KeepAspectRatio, QtCore.Qt.TransformationMode.SmoothTransformation)
            ok = scaled.save(str(tmp_out), "JPG", 85)
        else:
            # Scale efficiently while reading
            scaled_size = orig_size.scaled(THUMB_SIZE, QtCore.Qt.AspectRatioMode.KeepAspectRatio)
            reader.setScaledSize(scaled_size)
            img = reader.read()
            if img.isNull():
                return False
            ok = img.save(str(tmp_out), "JPG", 85)

        if ok and tmp_out.is_file() and tmp_out.stat().st_size > 0:
            os.replace(tmp_out, output_path)
            return True
        tmp_out.unlink(missing_ok=True)
        return False
    except Exception as e:
        tmp_out.unlink(missing_ok=True)
        print(f"[Thumbnail] Erro ao gerar thumbnail para {file_path.name}: {e}")
        return False


class ThumbnailWorkerSignals(QtCore.QObject):
    finished = QtCore.Signal(str, str)            # archive_key, thumb_path
    image_ready = QtCore.Signal(str, QtGui.QImage) # archive_key, decoded QImage
    skipped = QtCore.Signal(str)                   # archive_key


class ThumbnailWorker(QtCore.QRunnable):
    def __init__(
        self,
        archive_key: str,
        media_file: Path,
        thumbs_dir: Path,
        cancel_event: threading.Event | None = None,
        target_size: QtCore.QSize | None = None,
        should_skip=None,
    ):
        super().__init__()
        self.archive_key = archive_key
        self.media_file = Path(media_file)
        self.thumbs_dir = Path(thumbs_dir)
        self.cancel_event = cancel_event
        self.target_size = target_size
        self.should_skip = should_skip
        self.signals = ThumbnailWorkerSignals()

    def _is_cancelled(self) -> bool:
        return self.cancel_event is not None and self.cancel_event.is_set()

    def _should_abort_for_viewport(self) -> bool:
        if self._is_cancelled():
            return True
        if callable(self.should_skip):
            try:
                if self.should_skip():
                    try:
                        self.signals.skipped.emit(self.archive_key)
                    except RuntimeError:
                        pass
                    return True
            except Exception:
                return False
        return False

    @QtCore.Slot()
    def run(self) -> None:
        if self._should_abort_for_viewport():
            return
        thumb_name = get_thumb_filename(self.archive_key, self.media_file.name)
        thumb_path = self.thumbs_dir / thumb_name

        if not thumb_path.exists():
            ext = self.media_file.suffix.lower()
            if ext in IMAGE_EXTENSIONS:
                generate_image_thumbnail(self.media_file, thumb_path)
            elif ext in VIDEO_EXTENSIONS:
                generate_video_thumbnail(self.media_file, thumb_path)

        if self._should_abort_for_viewport():
            return
        if thumb_path.exists():
            img = QtGui.QImage(str(thumb_path))
            if self._should_abort_for_viewport():
                return
            if (
                not img.isNull()
                and self.target_size is not None
                and self.target_size.isValid()
                and self.target_size.width() > 0
                and self.target_size.height() > 0
            ):
                img = img.scaled(
                    self.target_size,
                    QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                    QtCore.Qt.TransformationMode.SmoothTransformation,
                )
                if self._should_abort_for_viewport():
                    return
            try:
                if not img.isNull():
                    self.signals.image_ready.emit(self.archive_key, img)
                self.signals.finished.emit(self.archive_key, str(thumb_path))
            except RuntimeError:
                pass


def cleanup_orphan_thumbnails(folders: list) -> tuple[int, int]:
    """
    Removes stale cached thumbnail files in each folder's .gallery/thumbs/ directory
    that no longer belong to any PRESENT media item, returning (removed_count, reclaimed_bytes).
    """
    removed = 0
    reclaimed = 0
    for folder in folders:
        thumbs_dir = getattr(folder, "thumbs_dir", None)
        if not thumbs_dir or not Path(thumbs_dir).is_dir():
            continue
        try:
            expected = {
                get_thumb_filename(
                    str(row["archive_key"] or ""),
                    Path(str(row["relative_path"] or row["filename"] or "")).name,
                )
                for row in folder.db.get_items(status="PRESENT")
                if row["archive_key"]
            }
        except Exception:
            continue

        for entry in Path(thumbs_dir).iterdir():
            if not entry.is_file() or entry.name in expected:
                continue
            try:
                sz = entry.stat().st_size
                entry.unlink(missing_ok=True)
                removed += 1
                reclaimed += sz
            except OSError:
                pass
    return removed, reclaimed

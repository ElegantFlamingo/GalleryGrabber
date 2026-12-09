"""
File operations engine: real subfolder management, cut, copy, paste, drag & drop,
and deletion synchronized with SQLite database (.gallery/db.sqlite3).
"""

from pathlib import Path
import shutil
import sys
from PySide6 import QtCore, QtGui
from gallery_grabber.core.security import sanitize_folder_name, validate_path_containment
from gallery_grabber.core.database import compute_partial_hash, get_media_type
from gallery_grabber.core.folder import GalleryFolder
from gallery_grabber.core.thumbnails import get_thumb_filename


class ClipboardManager:
    _instance = None

    def __init__(self):
        self.items: list[dict] = []
        self.mode: str | None = None  # "cut" or "copy"
        self.source_folder: GalleryFolder | None = None

    @classmethod
    def get_instance(cls) -> "ClipboardManager":
        if cls._instance is None:
            cls._instance = ClipboardManager()
        return cls._instance

    def set_cut(self, items: list[dict], source_folder: GalleryFolder) -> None:
        self.items = list(items)
        self.mode = "cut"
        self.source_folder = source_folder

    def set_copy(self, items: list[dict], source_folder: GalleryFolder) -> None:
        self.items = list(items)
        self.mode = "copy"
        self.source_folder = source_folder
        paths: list[Path] = []
        for item in self.items:
            rel_path = item.get("relative_path", item.get("filename", ""))
            if not rel_path:
                continue
            try:
                p = (source_folder.path / rel_path).resolve()
                validate_path_containment(p, source_folder.path)
                if p.is_file():
                    paths.append(p)
            except Exception:
                continue
        if paths:
            publish_files_to_system_clipboard(paths)

    def clear(self) -> None:
        self.items = []
        self.mode = None
        self.source_folder = None

    def has_items(self) -> bool:
        return bool(self.items) and self.mode in ("cut", "copy")


def publish_files_to_system_clipboard(paths: list[Path]) -> bool:
    """Publishes local file URLs to the OS clipboard so files paste directly into Discord/Explorer."""
    valid = [Path(p).resolve() for p in paths if Path(p).is_file()]
    if not valid:
        return False
    try:
        cb = QtGui.QGuiApplication.clipboard()
    except Exception:
        cb = None
    if cb is None:
        return False
    mime = QtCore.QMimeData()
    mime.setUrls([QtCore.QUrl.fromLocalFile(str(p)) for p in valid])
    cb.setMimeData(mime)
    return True


def _trash_paths_windows_batch(paths: list[Path]) -> bool:
    """Moves multiple files to the Windows Recycle Bin in one Shell operation."""
    if sys.platform != "win32" or len(paths) <= 1:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        class _SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [
                ("hwnd", wintypes.HWND),
                ("wFunc", ctypes.c_uint),
                ("pFrom", wintypes.LPCWSTR),
                ("pTo", wintypes.LPCWSTR),
                ("fFlags", ctypes.c_uint16),
                ("fAnyOperationsAborted", wintypes.BOOL),
                ("hNameMappings", ctypes.c_void_p),
                ("lpszProgressTitle", wintypes.LPCWSTR),
            ]

        FO_DELETE = 0x0003
        FOF_SILENT = 0x0004
        FOF_NOCONFIRMATION = 0x0010
        FOF_ALLOWUNDO = 0x0040
        FOF_NOERRORUI = 0x0400

        op = _SHFILEOPSTRUCTW()
        op.hwnd = None
        op.wFunc = FO_DELETE
        op.pFrom = "\0".join(str(p) for p in paths) + "\0\0"
        op.pTo = None
        op.fFlags = FOF_SILENT | FOF_NOCONFIRMATION | FOF_ALLOWUNDO | FOF_NOERRORUI
        op.fAnyOperationsAborted = False
        op.hNameMappings = None
        op.lpszProgressTitle = None
        rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        return rc == 0 and not op.fAnyOperationsAborted
    except Exception:
        return False


def create_real_subfolder(folder: GalleryFolder, parent_rel_path: str, subfolder_name: str) -> Path:
    """
    Creates a real physical subfolder on disk inside the gallery directory.
    Validates containment to prevent path traversal.
    """
    clean_name = sanitize_folder_name(subfolder_name)
    parent_dir = (folder.path / parent_rel_path).resolve()
    target_dir = parent_dir / clean_name

    # Validate containment within gallery root
    validate_path_containment(target_dir, folder.path)

    # Handle collision
    counter = 1
    base_dir = target_dir
    while target_dir.exists():
        target_dir = parent_dir / f"{clean_name}_{counter}"
        counter += 1

    target_dir.mkdir(parents=True, exist_ok=True)
    return target_dir


def safe_remove_path(path: Path, use_trash: bool = True) -> bool:
    """
    Removes a file or directory, preferring the OS recycle bin / trash when `use_trash=True`
    and falling back cleanly to permanent removal if trash is unavailable or disabled.
    """
    target = Path(path)
    if not target.exists():
        return False
    if use_trash:
        try:
            moved, _trashed_path = QtCore.QFile.moveToTrash(str(target))
            if moved and not target.exists():
                return True
        except Exception:
            pass
    try:
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target, ignore_errors=True)
        else:
            target.unlink(missing_ok=True)
        return not target.exists()
    except OSError:
        return False


def delete_media_items(
    folder: GalleryFolder, items: list[dict], use_trash: bool = True, mark_ignored: bool = True
) -> None:
    """
    Removes files from disk (batching Windows Recycle Bin when enabled) and marks their
    archive_keys in SQLite as IGNORED_OR_DELETED (or MISSING when mark_ignored=False).
    """
    existing_paths: list[Path] = []
    ignored_items: list[dict] = []

    for item in items:
        rel_path = item.get("relative_path", item.get("filename", ""))
        file_path = (folder.path / rel_path).resolve()

        try:
            validate_path_containment(file_path, folder.path)
            if file_path.is_file():
                existing_paths.append(file_path)
        except Exception as e:
            print(f"[Delete] Erro ao apagar {file_path}: {e}")

        if item.get("archive_key") or item.get("filename"):
            ignored_items.append(item)

    if existing_paths:
        if use_trash and sys.platform == "win32" and len(existing_paths) > 1:
            _trash_paths_windows_batch(existing_paths)
        for p in existing_paths:
            if p.exists():
                safe_remove_path(p, use_trash=use_trash)

    if ignored_items:
        if mark_ignored:
            if hasattr(folder.db, "mark_items_as_ignored"):
                folder.db.mark_items_as_ignored(ignored_items)
            else:
                for it in ignored_items:
                    if it.get("archive_key"):
                        folder.db.mark_as_ignored_or_deleted(it["archive_key"])
        elif hasattr(folder.db, "mark_items_as_missing"):
            folder.db.mark_items_as_missing(ignored_items)


def delete_real_subfolder(
    folder: GalleryFolder, rel_subfolder_path: str, use_trash: bool = True
) -> None:
    """
    Removes a real subfolder directory tree from disk (moving to trash when enabled),
    and marks all contained media items in SQLite as IGNORED_OR_DELETED.
    """
    clean_rel = rel_subfolder_path.strip("/\\").replace("\\", "/")
    if not clean_rel:
        raise ValueError("Não é permitido excluir o diretório raiz da galeria.")

    sub_dir = (folder.path / clean_rel).resolve()
    validate_path_containment(sub_dir, folder.path)

    if sub_dir == folder.path.resolve():
        raise ValueError("Não é permitido excluir a pasta raiz da galeria.")

    # Mark all items inside this subfolder as IGNORED_OR_DELETED
    folder.db.mark_path_prefix_as_ignored_or_deleted(clean_rel)

    # Remove the subfolder from disk
    if sub_dir.exists() and sub_dir.is_dir():
        safe_remove_path(sub_dir, use_trash=use_trash)


def rename_real_subfolder(
    folder: GalleryFolder, rel_subfolder_path: str, new_name: str
) -> str:
    """Safely renames a real subfolder on disk and updates SQLite relative_path prefixes."""
    clean_rel = rel_subfolder_path.strip("/\\").replace("\\", "/")
    if not clean_rel:
        raise ValueError("Não é permitido renomear a pasta raiz por aqui.")
    clean_new = sanitize_folder_name(new_name)
    if not clean_new:
        raise ValueError("Nome de subpasta inválido.")

    src_dir = (folder.path / clean_rel).resolve()
    validate_path_containment(src_dir, folder.path)
    if not src_dir.is_dir():
        raise FileNotFoundError(f"Subpasta não encontrada: {clean_rel}")

    dst_dir = (src_dir.parent / clean_new).resolve()
    validate_path_containment(dst_dir, folder.path)
    if dst_dir == src_dir:
        return clean_rel
    if dst_dir.exists():
        raise FileExistsError(f"Já existe uma pasta com o nome '{clean_new}'.")

    src_dir.rename(dst_dir)
    new_rel = dst_dir.relative_to(folder.path.resolve()).as_posix()
    folder.db.rename_path_prefix(clean_rel, new_rel)
    return new_rel


def rename_media_item(folder: GalleryFolder, item: dict, new_name: str) -> dict:
    """Safely renames a media file on disk, updates its cached thumbnail, and updates SQLite."""
    old_rel = str(item.get("relative_path") or item.get("filename") or "").strip("/\\").replace("\\", "/")
    src_path = (folder.path / old_rel).resolve()
    validate_path_containment(src_path, folder.path)
    if not src_path.is_file():
        raise FileNotFoundError(f"Arquivo não encontrado: {old_rel}")

    raw_clean = str(new_name or "").strip()
    if not raw_clean or "/" in raw_clean or "\\" in raw_clean or raw_clean in (".", ".."):
        raise ValueError("Nome de arquivo inválido.")

    orig_suffix = src_path.suffix
    target_filename = raw_clean if (Path(raw_clean).suffix or not orig_suffix) else f"{raw_clean}{orig_suffix}"
    dst_path = (src_path.parent / target_filename).resolve()
    validate_path_containment(dst_path, folder.path)
    if dst_path == src_path:
        return dict(item)
    if dst_path.exists():
        raise FileExistsError(f"Já existe um arquivo com o nome '{target_filename}'.")

    shutil.move(str(src_path), str(dst_path))
    new_rel = dst_path.relative_to(folder.path.resolve()).as_posix()

    akey = str(item.get("archive_key") or "")
    if akey:
        old_thumb = folder.thumbs_dir / get_thumb_filename(akey, src_path.name)
        new_thumb = folder.thumbs_dir / get_thumb_filename(akey, dst_path.name)
        if old_thumb.is_file() and old_thumb != new_thumb and not new_thumb.exists():
            try:
                old_thumb.rename(new_thumb)
            except OSError:
                pass
        folder.db.update_item_path(akey, dst_path.name, new_rel)

    updated = dict(item)
    updated["filename"] = dst_path.name
    updated["relative_path"] = new_rel
    return updated


def move_media_items(
    folder: GalleryFolder,
    items: list[dict],
    target_rel_dir: str = "",
    source_folder: GalleryFolder | None = None
) -> list[dict]:
    """
    Moves files to target_rel_dir (real subfolder) and updates relative_path in SQLite.
    Supports moving across different GalleryFolders.
    """
    src_gallery = source_folder or folder
    target_dir = (folder.path / target_rel_dir).resolve()
    validate_path_containment(target_dir, folder.path)
    target_dir.mkdir(parents=True, exist_ok=True)

    moved_items = []

    for item in items:
        old_rel = item.get("relative_path", item.get("filename", ""))
        src_path = (src_gallery.path / old_rel).resolve()
        validate_path_containment(src_path, src_gallery.path)

        if not src_path.is_file():
            continue

        filename = src_path.name
        dst_path = target_dir / filename

        # Avoid collision if moving to same directory or same-named file exists
        if dst_path != src_path and dst_path.exists():
            stem = src_path.stem
            suffix = src_path.suffix
            counter = 1
            while dst_path.exists():
                dst_path = target_dir / f"{stem}_{counter}{suffix}"
                counter += 1

        if dst_path != src_path:
            shutil.move(str(src_path), str(dst_path))

        new_rel = dst_path.relative_to(folder.path).as_posix()
        p_hash = compute_partial_hash(dst_path)

        # If moved across galleries, mark old item as deleted/moved in source gallery
        archive_key = item.get("archive_key")
        if src_gallery != folder and archive_key:
            src_gallery.db.mark_as_ignored_or_deleted(archive_key)
            archive_key = f"dl_{p_hash[:16]}_{new_rel}"

        # Update or add in destination SQLite
        if archive_key:
            folder.db.add_or_update_item(
                archive_key=archive_key,
                filename=dst_path.name,
                relative_path=new_rel,
                extension=dst_path.suffix.lower(),
                media_type=get_media_type(dst_path.suffix),
                file_size=dst_path.stat().st_size,
                hash_partial=p_hash,
                source_url=item.get("source_url", ""),
                status="PRESENT"
            )
            if item.get("is_favorite"):
                folder.db.set_favorite(archive_key, True)
            if item.get("tags"):
                folder.db.set_tags(archive_key, item.get("tags"))

        updated_item = dict(item)
        updated_item["archive_key"] = archive_key
        updated_item["filename"] = dst_path.name
        updated_item["relative_path"] = new_rel
        moved_items.append(updated_item)

    return moved_items


def copy_media_items(
    folder: GalleryFolder,
    items: list[dict],
    target_rel_dir: str = "",
    source_folder: GalleryFolder | None = None
) -> list[dict]:
    """
    Copies files to target_rel_dir, creating new unique items in SQLite.
    Supports copying across different GalleryFolders.
    """
    src_gallery = source_folder or folder
    target_dir = (folder.path / target_rel_dir).resolve()
    validate_path_containment(target_dir, folder.path)
    target_dir.mkdir(parents=True, exist_ok=True)

    copied_items = []

    for item in items:
        old_rel = item.get("relative_path", item.get("filename", ""))
        src_path = (src_gallery.path / old_rel).resolve()
        validate_path_containment(src_path, src_gallery.path)

        if not src_path.is_file():
            continue

        stem = src_path.stem
        suffix = src_path.suffix
        dst_path = target_dir / f"copy_{stem}{suffix}"
        counter = 1
        while dst_path.exists():
            dst_path = target_dir / f"copy_{stem}_{counter}{suffix}"
            counter += 1

        shutil.copy2(str(src_path), str(dst_path))
        new_rel = dst_path.relative_to(folder.path).as_posix()
        p_hash = compute_partial_hash(dst_path)
        new_archive_key = f"copy_{p_hash[:16]}_{new_rel}"

        folder.db.add_or_update_item(
            archive_key=new_archive_key,
            filename=dst_path.name,
            relative_path=new_rel,
            extension=dst_path.suffix.lower(),
            media_type=get_media_type(dst_path.suffix),
            file_size=dst_path.stat().st_size,
            hash_partial=p_hash,
            source_url=item.get("source_url", ""),
            status="PRESENT"
        )
        if item.get("is_favorite"):
            folder.db.set_favorite(new_archive_key, True)
        if item.get("tags"):
            folder.db.set_tags(new_archive_key, item.get("tags"))

        new_item = dict(item)
        new_item["archive_key"] = new_archive_key
        new_item["filename"] = dst_path.name
        new_item["relative_path"] = new_rel
        copied_items.append(new_item)

    return copied_items


def execute_paste(folder: GalleryFolder, target_rel_dir: str = "") -> list[dict]:
    """
    Executes paste operation using the clipboard singleton state.
    """
    cb = ClipboardManager.get_instance()
    if not cb.has_items():
        return []

    result = []
    if cb.mode == "cut":
        # Can move across or within folders
        result = move_media_items(folder, cb.items, target_rel_dir, source_folder=cb.source_folder)
        cb.clear()
    elif cb.mode == "copy":
        result = copy_media_items(folder, cb.items, target_rel_dir, source_folder=cb.source_folder)

    return result

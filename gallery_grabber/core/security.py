"""
Security and path sanitization utilities for GalleryGrabber.
"""

from pathlib import Path
import re
import os

INVALID_CHARS_REGEX = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
}


def sanitize_folder_name(name: str) -> str:
    """
    Sanitize user-provided folder title to ensure safe filesystem directory creation.
    Prevents path traversal, directory escape, null bytes, and invalid filename characters.
    """
    if not name or not isinstance(name, str):
        raise ValueError("O nome da pasta não pode ser vazio.")

    # Remove null bytes and control chars
    clean = name.replace("\0", "").strip()
    if not clean.strip(". "):
        raise ValueError("O nome da pasta não pode conter apenas pontos e espaços.")

    # Replace invalid path characters with an underscore
    clean = INVALID_CHARS_REGEX.sub("_", clean)

    # Disallow path traversal components
    clean = clean.replace("..", "_")

    # Strip leading/trailing dots and spaces
    clean = clean.strip(". ")

    # Collapse multiple consecutive underscores
    clean = re.sub(r"_+", "_", clean)

    if not clean:
        raise ValueError("O nome da pasta resultante é inválido.")

    # Check for reserved filenames (Windows compatibility)
    stem_upper = clean.split(".")[0].upper()
    if stem_upper in RESERVED_NAMES:
        clean = f"_{clean}_"

    # Limit maximum length to 120 chars for safety
    if len(clean) > 120:
        clean = clean[:120].rstrip(". ")

    return clean


def validate_path_containment(target_path: Path | str, root_path: Path | str) -> Path:
    """
    Ensure that target_path is strictly within root_path directory hierarchy.
    Raises PermissionError or ValueError if path traversal is detected.
    """
    target = Path(target_path).resolve()
    root = Path(root_path).resolve()

    try:
        # relative_to will raise ValueError if target is not inside root
        target.relative_to(root)
    except ValueError as exc:
        raise PermissionError(
            f"Acesso negado: o caminho '{target}' está fora do diretório permitido '{root}'."
        ) from exc

    return target


def sanitize_filename(filename: str) -> str:
    """
    Sanitize a file name (e.g. from gallery-dl or user input).
    Keeps extension while stripping directory delimiters and invalid characters.
    """
    if not filename or not isinstance(filename, str):
        return "untitled_media"

    clean = os.path.basename(filename.replace("\\", "/"))
    clean = INVALID_CHARS_REGEX.sub("_", clean)
    clean = clean.replace("..", "_").strip(". ")

    return clean or "untitled_media"

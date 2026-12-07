"""
GalleryGrabber - Minimalist Desktop Gallery Grabber and Media Viewer.
"""

import json
from pathlib import Path
import sys


def _resolve_version() -> str:
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if getattr(sys, "frozen", False) and meipass:
        candidates.append(Path(meipass) / "build_meta.json")
    candidates.append(Path(__file__).resolve().parent.parent / "build_meta.json")
    for path in candidates:
        try:
            if path.is_file():
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    ver = str(data.get("version") or "").strip()
                    if ver:
                        return ver
        except Exception:
            pass
    return "0.1.0"


__version__ = _resolve_version()

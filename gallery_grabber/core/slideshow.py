"""
Dynamic ephemeral slideshow / playlist resolution and playback ordering helpers.
Expands mixed selections of folders, subfolders, and individual media files in memory
without persisting playlists to disk.
"""

from __future__ import annotations

from pathlib import Path
import random
import re
from typing import Iterable

from gallery_grabber.core.folder import GalleryFolder


SLIDESHOW_ORDER_OPTIONS: list[tuple[str, str]] = [
    ("current", "Ordem atual"),
    ("random", "Aleatório"),
    ("newest", "Mais recentes"),
    ("oldest", "Mais antigos"),
    ("name_asc", "Nome (A–Z)"),
    ("name_desc", "Nome (Z–A)"),
]

SLIDESHOW_INTERVAL_PRESETS: tuple[int, ...] = (3, 5, 8, 12, 20)


def _natural_sort_key(text: str) -> list:
    parts = re.split(r"(\d+)", str(text or "").casefold())
    return [int(p) if p.isdigit() else p for p in parts]


def resolve_item_abs_path(item: dict, fallback_root: Path | None = None) -> Path | None:
    """Resolves the absolute file path for a media item dict."""
    raw_abs = item.get("abs_path")
    if raw_abs:
        return Path(raw_abs).resolve()

    rel_path = item.get("relative_path") or item.get("filename") or ""
    if not rel_path:
        return None

    root = item.get("_folder_root") or fallback_root
    if root is None:
        return None
    return (Path(root) / rel_path).resolve()


def enrich_item_for_slideshow(
    item: dict,
    folder: GalleryFolder | None = None,
    folder_root: Path | None = None,
    folder_db=None,
    folder_title: str = "",
) -> dict:
    """Returns a shallow dict copy enriched with origin folder metadata and resolved abs_path."""
    enriched = dict(item) if isinstance(item, dict) else {k: item[k] for k in item.keys()}
    eff_root = folder.path if folder is not None else (enriched.get("_folder_root") or folder_root)
    if eff_root is not None:
        enriched["_folder_root"] = Path(eff_root).resolve()
    eff_db = folder.db if folder is not None else (enriched.get("_folder_db") or folder_db)
    if eff_db is not None:
        enriched["_folder_db"] = eff_db
    eff_title = (
        folder.title
        if folder is not None
        else (enriched.get("_folder_title") or folder_title or (Path(eff_root).name if eff_root else ""))
    )
    if eff_title:
        enriched["_folder_title"] = eff_title

    abs_path = resolve_item_abs_path(enriched, eff_root)
    if abs_path is not None:
        enriched["abs_path"] = str(abs_path)
    return enriched


def _item_recency_key(item: dict) -> tuple[float, str, str]:
    created = str(item.get("created_at") or "")
    mtime = 0.0
    abs_p = item.get("abs_path")
    if abs_p:
        try:
            mtime = Path(abs_p).stat().st_mtime
        except OSError:
            mtime = 0.0
    return (mtime, created, str(item.get("filename") or "").casefold())


def sort_slideshow_items(
    items: list[dict],
    order: str = "current",
    seed: int | None = None,
) -> list[dict]:
    """Applies the requested ordering mode to a list of enriched slideshow items."""
    out = [dict(it) for it in items]
    mode = (order or "current").strip().lower()
    if mode == "random":
        rng = random.Random(seed)
        rng.shuffle(out)
    elif mode == "newest":
        out.sort(key=_item_recency_key, reverse=True)
    elif mode == "oldest":
        out.sort(key=_item_recency_key, reverse=False)
    elif mode == "name_asc":
        out.sort(key=lambda it: _natural_sort_key(it.get("filename", "")))
    elif mode == "name_desc":
        out.sort(key=lambda it: _natural_sort_key(it.get("filename", "")), reverse=True)
    return out


def collect_slideshow_items(
    folders: Iterable[GalleryFolder] | None = None,
    folder: GalleryFolder | None = None,
    rel_subfolder: str = "",
    subfolders: Iterable[str] | None = None,
    items: Iterable[dict] | None = None,
    order: str = "current",
    seed: int | None = None,
) -> list[dict]:
    """
    Expands folders, subfolders within `folder`, and explicit item dicts into a
    deduplicated list of existing media items ordered by `order`.
    """
    collected: list[dict] = []
    seen_paths: set[str] = set()

    def _append_candidate(raw_item, src_folder: GalleryFolder | None) -> None:
        enriched = enrich_item_for_slideshow(raw_item, folder=src_folder)
        abs_p = resolve_item_abs_path(enriched, src_folder.path if src_folder else None)
        if abs_p is None or not abs_p.is_file():
            return
        abs_key = str(abs_p)
        if abs_key in seen_paths:
            return
        seen_paths.add(abs_key)
        enriched["abs_path"] = abs_key
        collected.append(enriched)

    if folders:
        for f in folders:
            if f is None or not f.path.is_dir():
                continue
            for row in f.db.get_items(status="PRESENT"):
                _append_candidate(row, f)

    if folder is not None and subfolders:
        base_rel = rel_subfolder.strip("/\\").replace("\\", "/")
        prefixes: list[str] = []
        for sname in subfolders:
            clean_sub = str(sname or "").strip("/\\").replace("\\", "/")
            if not clean_sub:
                continue
            full_rel = f"{base_rel}/{clean_sub}".strip("/")
            prefixes.append(f"{full_rel}/")
        if prefixes:
            for row in folder.db.get_items(status="PRESENT"):
                rel_norm = str(row["relative_path"] or "").replace("\\", "/").lstrip("/")
                if any(rel_norm.startswith(p) for p in prefixes):
                    _append_candidate(row, folder)

    if items:
        for it in items:
            _append_candidate(it, folder)

    return sort_slideshow_items(collected, order=order, seed=seed)


class SlideshowOrderManager:
    """
    Stateful index navigator supporting linear & non-repeating Fisher-Yates shuffle
    with exact back-navigation history and repeat-cycle control.
    """

    def __init__(
        self,
        count: int,
        shuffle: bool = False,
        repeat: bool = True,
        seed: int | None = None,
    ):
        self.count = max(0, int(count))
        self.shuffle = bool(shuffle)
        self.repeat = bool(repeat)
        self._rng = random.Random(seed)
        self._history: list[int] = []
        self._pool: list[int] = []
        self._started: bool = False
        self._skip_idx: int | None = None
        self._refill_pool(exclude_idx=None)

    def _refill_pool(self, exclude_idx: int | None = None) -> None:
        self._skip_idx = None
        if self.count <= 0:
            self._pool = []
            return
        candidates = [i for i in range(self.count) if i != exclude_idx]
        if not candidates and self.count == 1:
            candidates = [0]
        self._rng.shuffle(candidates)
        self._pool = candidates

    def reset_for_count(self, count: int, current_idx: int = 0) -> None:
        self.count = max(0, int(count))
        self._history.clear()
        self._started = False
        self._skip_idx = None
        self._refill_pool(exclude_idx=current_idx if 0 <= current_idx < self.count else None)

    def set_shuffle(self, enabled: bool, current_idx: int = 0) -> None:
        self.shuffle = bool(enabled)
        self._history.clear()
        self._started = False
        self._skip_idx = None
        self._refill_pool(exclude_idx=current_idx if 0 <= current_idx < self.count else None)

    def set_repeat(self, enabled: bool) -> None:
        self.repeat = bool(enabled)

    def can_go_prev(self, current_idx: int) -> bool:
        if self.count <= 1:
            return False
        if self.shuffle:
            return bool(self._history)
        return current_idx > 0

    def can_go_next(self, current_idx: int) -> bool:
        if self.count <= 1:
            return False
        if self.repeat:
            return True
        if self.shuffle:
            if self._started:
                return any(i != self._skip_idx for i in self._pool)
            return any(i != current_idx for i in self._pool)
        return current_idx < self.count - 1

    def next_index(self, current_idx: int, advance_history: bool = True) -> int | None:
        if self.count <= 0:
            return None
        if self.count == 1:
            return 0 if self.repeat else None

        if self.shuffle:
            if not self._started:
                self._started = True
                self._skip_idx = current_idx
            while True:
                if not self._pool:
                    if not self.repeat:
                        return None
                    self._refill_pool(exclude_idx=current_idx)
                nxt = self._pool.pop()
                if nxt == self._skip_idx:
                    self._skip_idx = None
                    continue
                if nxt == current_idx and len(self._pool) > 0:
                    continue
                break
            if advance_history and 0 <= current_idx < self.count:
                self._history.append(current_idx)
                if len(self._history) > 1000:
                    self._history.pop(0)
            return nxt

        if current_idx < self.count - 1:
            nxt = current_idx + 1
        elif self.repeat:
            nxt = 0
        else:
            return None

        if advance_history and 0 <= current_idx < self.count:
            self._history.append(current_idx)
            if len(self._history) > 1000:
                self._history.pop(0)
        return nxt

    def prev_index(self, current_idx: int) -> int | None:
        if self.count <= 0:
            return None
        if self.shuffle:
            while self._history:
                prev = self._history.pop()
                if 0 <= prev < self.count and prev != current_idx:
                    return prev
            return None

        if current_idx > 0:
            return current_idx - 1
        if self.repeat and self.count > 1:
            return self.count - 1
        return None

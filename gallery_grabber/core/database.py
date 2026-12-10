"""
SQLite database manager for per-folder metadata and media indexing (.gallery/db.sqlite3).
"""

from pathlib import Path
from datetime import datetime
import hashlib
import os
import re
import sqlite3

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff", ".avif", ".heic"}
GIF_EXTS = {".gif"}
VIDEO_EXTS = {".mp4", ".webm", ".mkv", ".mov", ".avi", ".wmv", ".m4v"}
ALL_SUPPORTED_EXTS = IMAGE_EXTS | GIF_EXTS | VIDEO_EXTS
_TAG_COUNTS_CACHE: dict[tuple[str, str, int, int, int, int], list[tuple[str, int]]] = {}


def get_media_type(extension: str) -> str:
    ext = extension.lower()
    if ext in GIF_EXTS:
        return "gif"
    if ext in VIDEO_EXTS:
        return "video"
    if ext in IMAGE_EXTS:
        return "image"
    return "other"


def normalize_tags(raw: str | list[str] | tuple[str, ...] | None) -> list[str]:
    """Splits, trims, lowercases, and deduplicates tags while preserving order."""
    if raw is None:
        return []
    parts = raw.split(",") if isinstance(raw, str) else list(raw)
    seen: set[str] = set()
    cleaned: list[str] = []
    for part in parts:
        tag = str(part or "").strip().lstrip("#").lower()
        if tag and tag not in seen:
            seen.add(tag)
            cleaned.append(tag)
    return cleaned


def get_physical_subdirectories(folder_path: Path | str, current_rel_dir: str = "") -> list[str]:
    """
    Returns names of real physical subdirectories directly inside folder_path / current_rel_dir.
    Excludes .gallery and hidden directories.
    """
    target = (Path(folder_path) / current_rel_dir).resolve()
    if not target.is_dir():
        return []
    subs = []
    try:
        for item in sorted(target.iterdir()):
            if item.is_dir() and item.name != ".gallery" and not item.name.startswith("."):
                subs.append(item.name)
    except Exception:
        pass
    return subs


def compute_partial_hash(file_path: Path | str) -> str:
    """
    Computes a fast SHA-256 hash using the first 64KB and last 64KB of the file.
    Fast enough to scan 20,000 files in seconds while reliably identifying duplicates/moved files.
    """
    p = Path(file_path)
    if not p.is_file():
        return ""

    hasher = hashlib.sha256()
    size = p.stat().st_size
    chunk_size = 64 * 1024

    try:
        with open(p, "rb") as f:
            # Read head
            hasher.update(f.read(chunk_size))
            if size > chunk_size * 2:
                # Seek and read tail
                f.seek(size - chunk_size)
                hasher.update(f.read(chunk_size))
            hasher.update(str(size).encode("ascii"))
        return hasher.hexdigest()
    except Exception:
        return ""


class FolderDatabase:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_db()

    def get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def init_db(self) -> None:
        with self.get_connection() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS media_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    archive_key TEXT UNIQUE NOT NULL,
                    filename TEXT NOT NULL,
                    relative_path TEXT NOT NULL,
                    extension TEXT NOT NULL,
                    media_type TEXT NOT NULL,
                    file_size INTEGER NOT NULL,
                    hash_partial TEXT,
                    source_url TEXT,
                    status TEXT NOT NULL DEFAULT 'PRESENT',
                    is_seen INTEGER DEFAULT 0,
                    is_favorite INTEGER NOT NULL DEFAULT 0,
                    tags TEXT NOT NULL DEFAULT '',
                    dhash TEXT NOT NULL DEFAULT '',
                    img_width INTEGER NOT NULL DEFAULT 0,
                    img_height INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
            """)
            cols = {row["name"] for row in conn.execute("PRAGMA table_info(media_items)").fetchall()}
            if "is_favorite" not in cols:
                conn.execute("ALTER TABLE media_items ADD COLUMN is_favorite INTEGER NOT NULL DEFAULT 0;")
            if "tags" not in cols:
                conn.execute("ALTER TABLE media_items ADD COLUMN tags TEXT NOT NULL DEFAULT '';")
            if "dhash" not in cols:
                conn.execute("ALTER TABLE media_items ADD COLUMN dhash TEXT NOT NULL DEFAULT '';")
            if "img_width" not in cols:
                conn.execute("ALTER TABLE media_items ADD COLUMN img_width INTEGER NOT NULL DEFAULT 0;")
            if "img_height" not in cols:
                conn.execute("ALTER TABLE media_items ADD COLUMN img_height INTEGER NOT NULL DEFAULT 0;")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_status ON media_items(status);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_media_type ON media_items(media_type);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_relative_path ON media_items(relative_path);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_hash_partial ON media_items(hash_partial);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_filename ON media_items(filename);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_source_url ON media_items(source_url);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_is_favorite ON media_items(is_favorite);")

    def add_or_update_item(
        self,
        archive_key: str,
        filename: str,
        relative_path: str,
        extension: str,
        media_type: str,
        file_size: int,
        hash_partial: str = "",
        source_url: str = "",
        status: str = "PRESENT",
        is_seen: int = 0
    ) -> int:
        now = datetime.now().isoformat()
        with self.get_connection() as conn:
            cursor = conn.execute("""
                INSERT INTO media_items (
                    archive_key, filename, relative_path, extension, media_type,
                    file_size, hash_partial, source_url, status, is_seen,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(archive_key) DO UPDATE SET
                    filename=excluded.filename,
                    relative_path=excluded.relative_path,
                    file_size=excluded.file_size,
                    hash_partial=excluded.hash_partial,
                    source_url=CASE WHEN excluded.source_url != '' THEN excluded.source_url ELSE media_items.source_url END,
                    status=excluded.status,
                    updated_at=excluded.updated_at
            """, (
                archive_key, filename, relative_path, extension.lower(), media_type,
                file_size, hash_partial, source_url, status, is_seen, now, now
            ))
            return cursor.lastrowid

    def get_items(self, status: str = "PRESENT", media_type: str | None = None) -> list[sqlite3.Row]:
        query = "SELECT * FROM media_items WHERE 1=1"
        params = []
        if status:
            query += " AND status = ?"
            params.append(status)
        if media_type:
            query += " AND media_type = ?"
            params.append(media_type)
        query += " ORDER BY id ASC"

        with self.get_connection() as conn:
            return conn.execute(query, params).fetchall()

    def get_recent_items(self, limit: int = 80, only_unseen: bool = False) -> list[sqlite3.Row]:
        """Returns up to `limit` newest PRESENT items ordered by created_at DESC, id DESC."""
        lim = max(1, int(limit))
        query = "SELECT * FROM media_items WHERE status = 'PRESENT'"
        if only_unseen:
            query += " AND is_seen = 0"
        query += " ORDER BY created_at DESC, id DESC LIMIT ?"
        with self.get_connection() as conn:
            return conn.execute(query, (lim,)).fetchall()

    def get_tag_counts(self, status: str = "PRESENT") -> list[tuple[str, int]]:
        """Returns canonicalized `(tag, count)` pairs sorted by frequency descending, then tag."""
        from gallery_grabber.core.tags import _canonical_tag_key

        try:
            st = self.db_path.stat()
            db_mtime, db_size = st.st_mtime_ns, st.st_size
        except OSError:
            db_mtime, db_size = 0, 0
        wal_path = Path(f"{self.db_path}-wal")
        try:
            wst = wal_path.stat()
            wal_mtime, wal_size = wst.st_mtime_ns, wst.st_size
        except OSError:
            wal_mtime, wal_size = 0, 0

        cache_key = (str(self.db_path), status, db_mtime, db_size, wal_mtime, wal_size)
        cached = _TAG_COUNTS_CACHE.get(cache_key)
        if cached is not None:
            return list(cached)

        counts: dict[str, int] = {}
        with self.get_connection() as conn:
            rows = conn.execute(
                "SELECT tags FROM media_items WHERE status = ? AND tags != ''",
                (status,),
            ).fetchall()
        for row in rows:
            per_item: set[str] = set()
            for raw_tag in normalize_tags(row["tags"]):
                canon = _canonical_tag_key(raw_tag)
                if canon:
                    per_item.add(canon)
            for canon in per_item:
                counts[canon] = counts.get(canon, 0) + 1
        result = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        if len(_TAG_COUNTS_CACHE) >= 64:
            _TAG_COUNTS_CACHE.clear()
        _TAG_COUNTS_CACHE[cache_key] = result
        return list(result)

    def get_items_matching_tag_filters(
        self,
        excluded_tags: list[str] | None = None,
        required_tags: list[str] | None = None,
        status: str = "PRESENT",
    ) -> list[dict]:
        """Returns existing items in the folder that would be filtered out by blacklist/whitelist rules."""
        from gallery_grabber.core.tags import evaluate_tag_filters, normalize_tag_rules

        excl = normalize_tag_rules(excluded_tags)
        req = normalize_tag_rules(required_tags)
        if not excl and not req:
            return []

        rows = self.get_items(status=status)
        matched: list[dict] = []
        for row in rows:
            item_tags = normalize_tags(row["tags"])
            allowed, _reason = evaluate_tag_filters(
                item_tags,
                excluded_tags=excl,
                required_tags=req,
            )
            if not allowed:
                matched.append(dict(row))
        return matched

    def get_items_at_level(self, current_rel_dir: str = "", status: str = "PRESENT") -> list[sqlite3.Row]:
        """
        Returns media items located directly at current_rel_dir (not in deeper subfolders).
        """
        clean_rel = current_rel_dir.strip("/\\").replace("\\", "/")
        with self.get_connection() as conn:
            if not clean_rel:
                return conn.execute(r"""
                    SELECT * FROM media_items
                    WHERE status = ? AND relative_path NOT LIKE '%/%' AND relative_path NOT LIKE '%\%'
                    ORDER BY id ASC
                """, (status,)).fetchall()
            else:
                prefix = clean_rel + "/"
                return conn.execute(r"""
                    SELECT * FROM media_items
                    WHERE status = ?
                      AND (relative_path LIKE ? OR relative_path LIKE ?)
                      AND SUBSTR(relative_path, ?) NOT LIKE '%/%'
                      AND SUBSTR(relative_path, ?) NOT LIKE '%\%'
                    ORDER BY id ASC
                """, (status, f"{clean_rel}/%", f"{clean_rel}\\%", len(prefix) + 1, len(prefix) + 1)).fetchall()

    def get_item_by_key(self, archive_key: str) -> sqlite3.Row | None:
        with self.get_connection() as conn:
            return conn.execute(
                "SELECT * FROM media_items WHERE archive_key = ?",
                (archive_key,)
            ).fetchone()

    def get_item_by_path(self, relative_path: str) -> sqlite3.Row | None:
        with self.get_connection() as conn:
            return conn.execute(
                "SELECT * FROM media_items WHERE relative_path = ?",
                (relative_path,)
            ).fetchone()

    def get_item_by_filename(self, filename: str) -> sqlite3.Row | None:
        with self.get_connection() as conn:
            return conn.execute(
                "SELECT * FROM media_items WHERE filename = ?",
                (filename,)
            ).fetchone()

    def find_item(self, filename: str = "", source_url: str = "", archive_key: str = "") -> sqlite3.Row | None:
        """
        Finds a media item by archive_key, filename, or source_url.
        """
        with self.get_connection() as conn:
            if archive_key:
                row = conn.execute("SELECT * FROM media_items WHERE archive_key = ?", (archive_key,)).fetchone()
                if row:
                    return row
            if filename:
                row = conn.execute("SELECT * FROM media_items WHERE filename = ?", (filename,)).fetchone()
                if row:
                    return row
                collapsed = re.sub(r"_+", "_", filename)
                if collapsed != filename:
                    row = conn.execute("SELECT * FROM media_items WHERE filename = ?", (collapsed,)).fetchone()
                    if row:
                        return row
            if source_url:
                row = conn.execute("SELECT * FROM media_items WHERE source_url = ?", (source_url,)).fetchone()
                if row:
                    return row
        return None

    def mark_items_as_ignored(self, items: list[dict]) -> int:
        """
        Marks a list of items (either by archive_key, filename, or creates new record)
        as IGNORED_OR_DELETED.
        """
        now = datetime.now().isoformat()
        count = 0
        with self.get_connection() as conn:
            for item in items:
                fn = item.get("filename", "")
                url = item.get("url", item.get("source_url", ""))
                key = item.get("archive_key", "")
                existing = None
                if key:
                    existing = conn.execute("SELECT * FROM media_items WHERE archive_key = ?", (key,)).fetchone()
                if not existing and fn:
                    existing = conn.execute("SELECT * FROM media_items WHERE filename = ?", (fn,)).fetchone()
                if not existing and url:
                    existing = conn.execute("SELECT * FROM media_items WHERE source_url = ?", (url,)).fetchone()

                if existing:
                    conn.execute(
                        "UPDATE media_items SET status = 'IGNORED_OR_DELETED', updated_at = ? WHERE id = ?",
                        (now, existing["id"])
                    )
                    count += 1
                else:
                    ext = item.get("extension", "")
                    if not ext and fn and "." in fn:
                        ext = "." + fn.split(".")[-1].lower()
                    digest = hashlib.sha256(f"{fn}\0{url}".encode("utf-8")).hexdigest()[:16]
                    clean_key = key or f"ignored_{digest}_{fn}"
                    conn.execute("""
                        INSERT INTO media_items (
                            archive_key, filename, relative_path, extension, media_type,
                            file_size, hash_partial, source_url, status, is_seen,
                            created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'IGNORED_OR_DELETED', 1, ?, ?)
                        ON CONFLICT(archive_key) DO UPDATE SET
                            status = 'IGNORED_OR_DELETED',
                            updated_at = excluded.updated_at
                    """, (
                        clean_key, fn, fn, ext.lower(), get_media_type(ext),
                        item.get("file_size", 0), "", url, now, now
                    ))
                    count += 1
        return count

    def mark_as_ignored_or_deleted(self, archive_key: str) -> None:
        now = datetime.now().isoformat()
        with self.get_connection() as conn:
            conn.execute(
                "UPDATE media_items SET status = 'IGNORED_OR_DELETED', updated_at = ? WHERE archive_key = ?",
                (now, archive_key)
            )

    def mark_items_as_missing(self, items: list[dict]) -> int:
        """Marks matching items as MISSING so they are no longer PRESENT and can be re-downloaded later."""
        now = datetime.now().isoformat()
        count = 0
        with self.get_connection() as conn:
            for item in items:
                fn = item.get("filename", "")
                url = item.get("url", item.get("source_url", ""))
                key = item.get("archive_key", "")
                existing = None
                if key:
                    existing = conn.execute("SELECT id FROM media_items WHERE archive_key = ?", (key,)).fetchone()
                if not existing and fn:
                    existing = conn.execute("SELECT id FROM media_items WHERE filename = ?", (fn,)).fetchone()
                if not existing and url:
                    existing = conn.execute("SELECT id FROM media_items WHERE source_url = ?", (url,)).fetchone()
                if existing:
                    conn.execute(
                        "UPDATE media_items SET status = 'MISSING', updated_at = ? WHERE id = ?",
                        (now, existing["id"]),
                    )
                    count += 1
        return count

    def mark_path_prefix_as_ignored_or_deleted(self, rel_prefix: str) -> int:
        clean_rel = rel_prefix.strip("/\\").replace("\\", "/")
        prefix = f"{clean_rel}/"
        prefix_bs = f"{clean_rel}\\"
        now = datetime.now().isoformat()
        with self.get_connection() as conn:
            cursor = conn.execute(
                r"""
                UPDATE media_items
                SET status = 'IGNORED_OR_DELETED', updated_at = ?
                WHERE relative_path LIKE ? OR relative_path LIKE ? OR relative_path = ?
                """,
                (now, f"{prefix}%", f"{prefix_bs}%", clean_rel)
            )
            return cursor.rowcount

    def update_item_path(
        self, archive_key: str, new_filename: str, new_relative_path: str
    ) -> bool:
        now = datetime.now().isoformat()
        clean_rel = new_relative_path.strip("/\\").replace("\\", "/")
        with self.get_connection() as conn:
            cur = conn.execute(
                "UPDATE media_items SET filename = ?, relative_path = ?, updated_at = ? WHERE archive_key = ?",
                (new_filename, clean_rel, now, archive_key),
            )
            return cur.rowcount > 0

    def rename_path_prefix(self, old_prefix: str, new_prefix: str) -> int:
        old_clean = old_prefix.strip("/\\").replace("\\", "/")
        new_clean = new_prefix.strip("/\\").replace("\\", "/")
        if not old_clean or not new_clean:
            return 0
        now = datetime.now().isoformat()
        updated = 0
        with self.get_connection() as conn:
            rows = conn.execute(
                "SELECT id, relative_path FROM media_items WHERE relative_path LIKE ? OR relative_path = ?",
                (f"{old_clean}/%", old_clean),
            ).fetchall()
            for row in rows:
                rel = str(row["relative_path"] or "").replace("\\", "/")
                if rel == old_clean:
                    new_rel = new_clean
                elif rel.startswith(old_clean + "/"):
                    new_rel = new_clean + rel[len(old_clean):]
                else:
                    continue
                conn.execute(
                    "UPDATE media_items SET relative_path = ?, updated_at = ? WHERE id = ?",
                    (new_rel, now, row["id"]),
                )
                updated += 1
        return updated

    def mark_as_seen(self, archive_key: str) -> None:
        with self.get_connection() as conn:
            conn.execute(
                "UPDATE media_items SET is_seen = 1 WHERE archive_key = ?",
                (archive_key,)
            )

    def set_favorite(self, archive_key: str, is_favorite: bool) -> bool:
        val = 1 if is_favorite else 0
        now = datetime.now().isoformat()
        with self.get_connection() as conn:
            cur = conn.execute(
                "UPDATE media_items SET is_favorite = ?, updated_at = ? WHERE archive_key = ?",
                (val, now, archive_key),
            )
            return cur.rowcount > 0

    def toggle_favorite(self, archive_key: str) -> bool:
        row = self.get_item_by_key(archive_key)
        if not row:
            return False
        new_state = not bool(row["is_favorite"])
        self.set_favorite(archive_key, new_state)
        return new_state

    def get_favorites(self) -> list[sqlite3.Row]:
        with self.get_connection() as conn:
            return conn.execute(
                "SELECT * FROM media_items WHERE status = 'PRESENT' AND is_favorite = 1 "
                "ORDER BY updated_at DESC, id DESC"
            ).fetchall()

    def set_tags(self, archive_key: str, tags: str | list[str] | tuple[str, ...]) -> list[str]:
        norm = normalize_tags(tags)
        joined = ",".join(norm)
        now = datetime.now().isoformat()
        with self.get_connection() as conn:
            conn.execute(
                "UPDATE media_items SET tags = ?, updated_at = ? WHERE archive_key = ?",
                (joined, now, archive_key),
            )
        return norm

    def add_tags(self, archive_key: str, new_tags: str | list[str] | tuple[str, ...]) -> list[str]:
        row = self.get_item_by_key(archive_key)
        existing = normalize_tags(row["tags"] if row else "")
        merged = normalize_tags([*existing, *normalize_tags(new_tags)])
        return self.set_tags(archive_key, merged)

    def update_visual_hashes(self, rows: list[tuple[str, int, int, str]]) -> None:
        """Persists computed perceptual dHash and dimensions for cached duplicate detection."""
        if not rows:
            return
        with self.get_connection() as conn:
            conn.executemany(
                "UPDATE media_items SET dhash = ?, img_width = ?, img_height = ? WHERE archive_key = ?",
                rows,
            )

    def get_all_tags(self) -> list[tuple[str, int]]:
        counts: dict[str, int] = {}
        with self.get_connection() as conn:
            rows = conn.execute(
                "SELECT tags FROM media_items WHERE status = 'PRESENT' AND tags != ''"
            ).fetchall()
        for row in rows:
            for tag in normalize_tags(row["tags"]):
                counts[tag] = counts.get(tag, 0) + 1
        return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))

    def get_stats(self) -> dict:
        """
        Returns stats: total_files, total_size, extensions count, media_type count.
        """
        with self.get_connection() as conn:
            rows = conn.execute(
                "SELECT extension, media_type, COUNT(*) as count, COALESCE(SUM(file_size), 0) as total_size "
                "FROM media_items WHERE status = 'PRESENT' GROUP BY extension, media_type"
            ).fetchall()

        total_files = 0
        total_size = 0
        ext_totals: dict[str, int] = {}
        types_count: dict[str, int] = {}

        for row in rows:
            cnt = int(row["count"] or 0)
            sz = int(row["total_size"] or 0)
            ext = row["extension"]
            mtype = row["media_type"]
            total_files += cnt
            total_size += sz
            ext_totals[ext] = ext_totals.get(ext, 0) + cnt
            types_count[mtype] = types_count.get(mtype, 0) + cnt

        extensions_count = dict(
            sorted(ext_totals.items(), key=lambda kv: (-kv[1], str(kv[0])))
        )
        return {
            "total_files": total_files,
            "total_size": total_size,
            "by_extension": extensions_count,
            "by_type": types_count,
        }

    @staticmethod
    def _emit_sync_progress(progress_callback, done: int, total: int, message: str) -> None:
        if callable(progress_callback):
            try:
                progress_callback(done, total, message)
            except Exception:
                pass

    def sync_disk_files(self, folder_root: Path, progress_callback=None, cancel_check=None) -> dict:
        """
        Recursively scans folder_root (excluding .gallery/), discovers media files,
        updates moved/renamed files using partial hash, and marks missing ones.
        """
        folder_root = Path(folder_root).resolve()
        indexed_count = 0
        updated_count = 0

        self._emit_sync_progress(progress_callback, 0, 0, f"Lendo pasta '{folder_root.name}'...")

        # Snapshot existing items keyed by POSIX relative path
        existing_items = {
            str(row["relative_path"] or "").replace("\\", "/"): row
            for row in self.get_items(status=None)
        }

        # Pass 1: Walk disk and collect valid media files
        disk_files: list[tuple[str, Path, str, str]] = []
        found_relative_paths: set[str] = set()
        for root, dirs, files in os.walk(folder_root, followlinks=False):
            if callable(cancel_check) and cancel_check():
                return {"indexed": 0, "updated": 0, "cancelled": True}
            current_dir = Path(root)
            # Skip .gallery and symlink directories
            dirs[:] = [
                d for d in dirs
                if d != ".gallery" and not (current_dir / d).is_symlink()
            ]

            for filename in files:
                ext = Path(filename).suffix.lower()
                if ext not in ALL_SUPPORTED_EXTS:
                    continue

                full_path = current_dir / filename
                if full_path.is_symlink() or not full_path.is_file():
                    continue
                try:
                    resolved = full_path.resolve()
                    resolved.relative_to(folder_root)
                except ValueError:
                    continue

                rel_path = full_path.relative_to(folder_root).as_posix()
                found_relative_paths.add(rel_path)
                disk_files.append((rel_path, full_path, filename, ext))
                if len(disk_files) % 100 == 0:
                    self._emit_sync_progress(
                        progress_callback,
                        0,
                        0,
                        f"Lendo pasta '{folder_root.name}' ({len(disk_files)} arquivos)...",
                    )

        # Pass 2A: Reconcile exact relative_path matches first so untouched copies keep their DB rows
        now = datetime.now().isoformat()
        upsert_rows: list[tuple] = []
        accounted_keys: set[str] = set()
        unmatched_files: list[tuple[str, Path, str, str]] = []
        for entry in disk_files:
            if callable(cancel_check) and cancel_check():
                return {"indexed": 0, "updated": 0, "cancelled": True}
            rel_path, full_path, filename, ext = entry
            if rel_path in existing_items:
                item = existing_items[rel_path]
                accounted_keys.add(item["archive_key"])
                if item["status"] != "PRESENT" and item["status"] != "IGNORED_OR_DELETED":
                    size = full_path.stat().st_size
                    p_hash = compute_partial_hash(full_path)
                    upsert_rows.append((
                        item["archive_key"],
                        filename,
                        rel_path,
                        ext.lower(),
                        get_media_type(ext),
                        size,
                        p_hash,
                        "",
                        "PRESENT",
                        0,
                        now,
                        now,
                    ))
                    updated_count += 1
            else:
                unmatched_files.append(entry)

        # Pass 2B: Build hash lookup ONLY from existing DB items whose original paths disappeared
        unmatched_by_hash: dict[str, list[sqlite3.Row]] = {}
        for item in existing_items.values():
            if (
                item["archive_key"] not in accounted_keys
                and item["hash_partial"]
                and item["status"] != "IGNORED_OR_DELETED"
            ):
                unmatched_by_hash.setdefault(item["hash_partial"], []).append(item)

        # Pass 2C: Match truly moved/renamed files, or index new/duplicate files distinctly
        total_unmatched = len(unmatched_files)
        for idx, (rel_path, full_path, filename, ext) in enumerate(unmatched_files, start=1):
            if callable(cancel_check) and cancel_check():
                return {"indexed": indexed_count, "updated": updated_count, "cancelled": True}
            if idx == 1 or idx % 20 == 0 or idx == total_unmatched:
                self._emit_sync_progress(
                    progress_callback,
                    idx,
                    total_unmatched,
                    f"Indexando '{folder_root.name}' ({idx}/{total_unmatched})...",
                )
            size = full_path.stat().st_size
            p_hash = compute_partial_hash(full_path)

            candidates = unmatched_by_hash.get(p_hash) if p_hash else None
            if candidates:
                item = candidates.pop(0)
                archive_key = item["archive_key"]
                updated_count += 1
            else:
                archive_key = f"local_{p_hash[:16]}_{rel_path}"
                indexed_count += 1

            accounted_keys.add(archive_key)
            upsert_rows.append((
                archive_key,
                filename,
                rel_path,
                ext.lower(),
                get_media_type(ext),
                size,
                p_hash,
                "",
                "PRESENT",
                0,
                now,
                now,
            ))

        # Pass 3: Mark items whose files are genuinely missing on disk
        missing_ids = [
            item["id"]
            for rel_path, item in existing_items.items()
            if (
                item["archive_key"] not in accounted_keys
                and item["status"] == "PRESENT"
                and rel_path not in found_relative_paths
            )
        ]
        if upsert_rows or missing_ids:
            with self.get_connection() as conn:
                if upsert_rows:
                    conn.executemany("""
                        INSERT INTO media_items (
                            archive_key, filename, relative_path, extension, media_type,
                            file_size, hash_partial, source_url, status, is_seen,
                            created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(archive_key) DO UPDATE SET
                            filename=excluded.filename,
                            relative_path=excluded.relative_path,
                            file_size=excluded.file_size,
                            hash_partial=excluded.hash_partial,
                            source_url=CASE WHEN excluded.source_url != '' THEN excluded.source_url ELSE media_items.source_url END,
                            status=excluded.status,
                            updated_at=excluded.updated_at
                    """, upsert_rows)
                if missing_ids:
                    conn.executemany(
                        "UPDATE media_items SET status = 'MISSING', updated_at = ? WHERE id = ?",
                        [(now, item_id) for item_id in missing_ids],
                    )

        return {"indexed": indexed_count, "updated": updated_count}

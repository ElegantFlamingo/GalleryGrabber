"""
Folder lifecycle and portability management (.gallery/config.json and .gallery/ directory).
"""

from pathlib import Path
from datetime import datetime
import json
import os

from gallery_grabber.core.gdl_bootstrap import VALID_ORGANIZATION_MODES, VALID_TWITTER_CATEGORIES
from gallery_grabber.core.security import sanitize_folder_name, validate_path_containment
from gallery_grabber.core.database import FolderDatabase
from gallery_grabber.core.tags import normalize_excluded_tags

SYNC_PRIORITY_LEVELS: tuple[tuple[str, str], ...] = (
    ("high", "Alta"),
    ("normal", "Normal"),
    ("low", "Baixa"),
)
SYNC_PRIORITY_WEIGHTS: dict[str, int] = {
    "high": 0,
    "normal": 1,
    "low": 2,
}
VALID_SYNC_PRIORITIES: set[str] = set(SYNC_PRIORITY_WEIGHTS.keys())


class GalleryFolder:
    def __init__(self, folder_path: Path | str):
        self.path = Path(folder_path).resolve()
        self.gallery_dir = self.path / ".gallery"
        self.config_path = self.gallery_dir / "config.json"
        self.thumbs_dir = self.gallery_dir / "thumbs"
        self.db_path = self.gallery_dir / "db.sqlite3"

        self.gallery_dir.mkdir(parents=True, exist_ok=True)
        self.thumbs_dir.mkdir(parents=True, exist_ok=True)

        self._db: FolderDatabase | None = None
        self.config: dict = {
            "title": self.path.name,
            "created_at": datetime.now().isoformat(),
            "updated_at": datetime.now().isoformat(),
            "auto_sync_enabled": False,
            "cooldown_minutes": 60,
            "sync_priority": "normal",
            "organization_mode": "auto",
            "twitter_download_mode": "all",
            "twitter_categories": ["media", "tweets", "with_replies"],
            "twitter_organize_by_category": False,
            "excluded_tags": [],
            "required_tags": [],
            "inherit_global_excluded_tags": True,
            "sources": []
        }
        self.load_config()

    @property
    def db(self) -> FolderDatabase:
        if self._db is None:
            self._db = FolderDatabase(self.db_path)
        return self._db

    @property
    def title(self) -> str:
        return self.config.get("title", self.path.name)

    @title.setter
    def title(self, value: str) -> None:
        self.config["title"] = value
        self.save_config()

    @property
    def auto_sync_enabled(self) -> bool:
        return bool(self.config.get("auto_sync_enabled", False))

    @auto_sync_enabled.setter
    def auto_sync_enabled(self, value: bool) -> None:
        self.config["auto_sync_enabled"] = value
        self.save_config()

    @property
    def cooldown_minutes(self) -> int:
        return int(self.config.get("cooldown_minutes", 60))

    @cooldown_minutes.setter
    def cooldown_minutes(self, value: int) -> None:
        self.config["cooldown_minutes"] = max(1, int(value))
        self.save_config()

    @property
    def sync_priority(self) -> str:
        raw = str(self.config.get("sync_priority", "normal") or "normal").strip().lower()
        return raw if raw in VALID_SYNC_PRIORITIES else "normal"

    @sync_priority.setter
    def sync_priority(self, value: str) -> None:
        clean = str(value or "normal").strip().lower()
        self.config["sync_priority"] = clean if clean in VALID_SYNC_PRIORITIES else "normal"
        self.save_config()

    @property
    def sync_priority_weight(self) -> int:
        return SYNC_PRIORITY_WEIGHTS.get(self.sync_priority, 1)

    @property
    def organization_mode(self) -> str:
        raw = str(self.config.get("organization_mode", "auto")).strip().lower()
        return raw if raw in VALID_ORGANIZATION_MODES else "auto"

    @organization_mode.setter
    def organization_mode(self, value: str) -> None:
        clean = str(value or "auto").strip().lower()
        self.config["organization_mode"] = clean if clean in VALID_ORGANIZATION_MODES else "auto"
        self.save_config()

    @property
    def twitter_download_mode(self) -> str:
        raw = str(self.config.get("twitter_download_mode", "all")).strip().lower()
        return raw if raw in {"all", "custom"} else "all"

    @twitter_download_mode.setter
    def twitter_download_mode(self, value: str) -> None:
        clean = str(value or "all").strip().lower()
        self.config["twitter_download_mode"] = clean if clean in {"all", "custom"} else "all"
        self.save_config()

    @property
    def twitter_categories(self) -> list[str]:
        raw = self.config.get("twitter_categories", ["media", "tweets"])
        if not isinstance(raw, list):
            return ["media", "tweets"]
        valid = [str(c).strip().lower() for c in raw if str(c).strip().lower() in VALID_TWITTER_CATEGORIES]
        return valid or ["media", "tweets"]

    @twitter_categories.setter
    def twitter_categories(self, value: list[str]) -> None:
        valid_set = {str(c).strip().lower() for c in (value or []) if str(c).strip().lower() in VALID_TWITTER_CATEGORIES}
        self.config["twitter_categories"] = [c for c in VALID_TWITTER_CATEGORIES if c in valid_set]
        self.save_config()

    @property
    def twitter_organize_by_category(self) -> bool:
        return bool(self.config.get("twitter_organize_by_category", False))

    @twitter_organize_by_category.setter
    def twitter_organize_by_category(self, value: bool) -> None:
        self.config["twitter_organize_by_category"] = bool(value)
        self.save_config()

    @property
    def excluded_tags(self) -> list[str]:
        return normalize_excluded_tags(self.config.get("excluded_tags", []))

    @excluded_tags.setter
    def excluded_tags(self, value: list[str] | str | None) -> None:
        self.config["excluded_tags"] = normalize_excluded_tags(value)
        self.save_config()

    @property
    def required_tags(self) -> list[str]:
        return normalize_excluded_tags(self.config.get("required_tags", []))

    @required_tags.setter
    def required_tags(self, value: list[str] | str | None) -> None:
        self.config["required_tags"] = normalize_excluded_tags(value)
        self.save_config()

    @property
    def inherit_global_excluded_tags(self) -> bool:
        return bool(self.config.get("inherit_global_excluded_tags", True))

    @inherit_global_excluded_tags.setter
    def inherit_global_excluded_tags(self, value: bool) -> None:
        self.config["inherit_global_excluded_tags"] = bool(value)
        self.save_config()

    def get_effective_excluded_tags(self, global_excluded_tags: list[str] | None = None) -> list[str]:
        """Returns folder blacklist merged with global blacklist when inheritance is enabled."""
        if self.inherit_global_excluded_tags and global_excluded_tags:
            return normalize_excluded_tags(list(global_excluded_tags) + list(self.excluded_tags))
        return self.excluded_tags

    @property
    def sources(self) -> list[dict]:
        return self.config.get("sources", [])

    def load_config(self) -> dict:
        if self.config_path.exists():
            try:
                with open(self.config_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    self.config.update(data)
            except Exception as e:
                print(f"[Folder] Erro ao carregar config de {self.path.name}: {e}")
        else:
            self.save_config()
        return self.config

    def save_config(self) -> None:
        self.config["updated_at"] = datetime.now().isoformat()
        tmp_path = self.config_path.with_suffix(".json.tmp")
        try:
            self.config_path.parent.mkdir(parents=True, exist_ok=True)
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(self.config, f, indent=2, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, self.config_path)
        except Exception as e:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            print(f"[Folder] Erro ao salvar config de {self.path.name}: {e}")

    def get_active_source_urls(self) -> list[str]:
        """Returns URLs of sources currently enabled for download & verification."""
        return [
            str(s.get("url") or "").strip()
            for s in self.sources
            if s.get("enabled", True) and str(s.get("url") or "").strip()
        ]

    def add_source(self, url: str) -> bool:
        clean_url = url.strip()
        if not clean_url:
            return False

        current_urls = [s["url"] for s in self.sources]
        if clean_url in current_urls:
            return False

        self.sources.append({
            "url": clean_url,
            "status": "OK",
            "enabled": True,
            "last_checked": None,
            "added_at": datetime.now().isoformat(),
        })
        self.save_config()
        return True

    def add_sources_bulk(self, urls: list[str]) -> int:
        """Adds multiple unique non-empty URLs in one atomic config write."""
        existing = {s.get("url", "") for s in self.sources}
        added = 0
        now_iso = datetime.now().isoformat()
        for raw in urls:
            clean = str(raw or "").strip()
            if not clean or clean in existing:
                continue
            existing.add(clean)
            self.sources.append({
                "url": clean,
                "status": "OK",
                "enabled": True,
                "last_checked": None,
                "added_at": now_iso,
            })
            added += 1
        if added > 0:
            self.save_config()
        return added

    def set_source_enabled(self, url: str, enabled: bool) -> bool:
        clean_url = url.strip()
        for src in self.sources:
            if src.get("url") == clean_url:
                if bool(src.get("enabled", True)) == bool(enabled):
                    return True
                src["enabled"] = bool(enabled)
                self.save_config()
                return True
        return False

    def move_source(self, url: str, delta: int) -> bool:
        clean_url = url.strip()
        sources = self.config.get("sources", [])
        idx = next((i for i, s in enumerate(sources) if s.get("url") == clean_url), -1)
        if idx < 0:
            return False
        target_idx = idx + int(delta)
        if not (0 <= target_idx < len(sources)) or target_idx == idx:
            return False
        sources[idx], sources[target_idx] = sources[target_idx], sources[idx]
        self.save_config()
        return True

    def reorder_sources(self, ordered_urls: list[str]) -> bool:
        """Reorders folder sources to match `ordered_urls` while keeping untouched entries."""
        sources = list(self.config.get("sources", []))
        if len(sources) <= 1:
            return False
        by_url = {str(s.get("url") or ""): s for s in sources}
        reordered: list[dict] = []
        seen: set[str] = set()
        for raw_u in ordered_urls:
            u = str(raw_u or "").strip()
            if u in by_url and u not in seen:
                reordered.append(by_url[u])
                seen.add(u)
        for s in sources:
            u = str(s.get("url") or "")
            if u not in seen:
                reordered.append(s)
                seen.add(u)
        if reordered == sources:
            return False
        self.config["sources"] = reordered
        self.save_config()
        return True

    def edit_source(self, old_url: str, new_url: str) -> bool:
        clean_old = old_url.strip()
        clean_new = new_url.strip()
        if not clean_new:
            return False
        sources = self.config.get("sources", [])
        if clean_new != clean_old and any(s.get("url") == clean_new for s in sources):
            return False
        for src in sources:
            if src.get("url") == clean_old:
                src["url"] = clean_new
                src["status"] = "OK"
                src["last_error"] = ""
                self.save_config()
                return True
        return False

    def remove_source(self, url: str) -> bool:
        clean_url = url.strip()
        initial_len = len(self.sources)
        self.config["sources"] = [s for s in self.sources if s["url"] != clean_url]
        if len(self.config["sources"]) != initial_len:
            self.save_config()
            return True
        return False

    def get_stats(self) -> dict:
        base_stats = self.db.get_stats()
        base_stats["title"] = self.title
        base_stats["created_at"] = self.config.get("created_at")
        base_stats["sources_count"] = len(self.sources)
        base_stats["auto_sync_enabled"] = self.auto_sync_enabled
        base_stats["cooldown_minutes"] = self.cooldown_minutes
        base_stats["sync_priority"] = self.sync_priority
        base_stats["organization_mode"] = self.organization_mode
        return base_stats


_UNSAFE_SYSTEM_DIRS = {
    "/etc", "/usr", "/var", "/bin", "/sbin", "/lib", "/lib64",
    "/proc", "/sys", "/dev", "/boot", "/root", "/tmp",
}


def is_unsafe_link_target(path: Path) -> bool:
    """Rejects filesystem roots, the home directory itself, and system directories."""
    resolved = Path(path).resolve()
    if resolved == resolved.parent:
        return True
    if resolved == Path.home().resolve():
        return True
    return str(resolved) in _UNSAFE_SYSTEM_DIRS


def link_external_folder(
    folder_path: Path | str,
    sync_disk: bool = True,
    progress_callback=None,
    cancel_check=None,
) -> GalleryFolder:
    """Links an existing directory on disk as a GalleryFolder without moving its files."""
    resolved = Path(folder_path).resolve()
    if not resolved.is_dir():
        raise ValueError(f"Diretório inválido ou inexistente: {folder_path}")
    if is_unsafe_link_target(resolved):
        raise ValueError(f"Por segurança, não é permitido vincular esta pasta do sistema: {resolved}")

    folder = GalleryFolder(resolved)
    folder.title = folder.config.get("title") or resolved.name
    folder.save_config()
    folder.db.init_db()
    if sync_disk:
        folder.db.sync_disk_files(
            folder.path,
            progress_callback=progress_callback,
            cancel_check=cancel_check,
        )
    return folder


def discover_folders(
    default_folder: Path | str | None,
    linked_folders: list[Path | str] | None = None,
    prune_callback=None,
) -> list[GalleryFolder]:
    """
    Scans child directories in default_folder plus externally linked folders,
    pruning any linked folder whose directory or .gallery/config.json was removed.
    """
    discovered: list[GalleryFolder] = []
    seen_paths: set[Path] = set()

    if default_folder:
        root = Path(default_folder).resolve()
        if root.is_dir():
            for item in sorted(root.iterdir()):
                if item.is_dir() and not item.name.startswith("."):
                    cfg = item / ".gallery" / "config.json"
                    if cfg.exists():
                        try:
                            discovered.append(GalleryFolder(item))
                            seen_paths.add(item.resolve())
                        except Exception as e:
                            print(f"[Discover] Erro ao carregar {item.name}: {e}")

    for raw_link in linked_folders or []:
        try:
            p = Path(raw_link).resolve()
        except Exception:
            continue
        if p in seen_paths:
            continue
        cfg = p / ".gallery" / "config.json"
        if p.is_dir() and cfg.is_file():
            try:
                discovered.append(GalleryFolder(p))
                seen_paths.add(p)
            except Exception as e:
                print(f"[Discover] Erro ao carregar pasta vinculada {p}: {e}")
        elif callable(prune_callback):
            prune_callback(p)

    return discovered


def create_gallery_folder(
    default_folder: Path | str,
    title: str,
    urls: list[str] | None = None,
    auto_sync: bool = False,
    cooldown_minutes: int = 60,
    organization_mode: str = "auto",
    twitter_download_mode: str = "all",
    twitter_categories: list[str] | None = None,
    twitter_organize_by_category: bool = False,
) -> GalleryFolder:
    """
    Creates a new GalleryFolder inside default_folder with sanitized directory name and initialized database.
    """
    clean_title = sanitize_folder_name(title)
    root = Path(default_folder).resolve()
    target_dir = root / clean_title

    # Prevent path traversal
    validate_path_containment(target_dir, root)

    # If folder already exists, handle uniquely
    counter = 1
    base_target = target_dir
    while target_dir.exists():
        target_dir = root / f"{clean_title}_{counter}"
        counter += 1

    target_dir.mkdir(parents=True, exist_ok=True)
    folder = GalleryFolder(target_dir)
    folder.title = title.strip()
    folder.auto_sync_enabled = auto_sync
    folder.cooldown_minutes = cooldown_minutes
    folder.organization_mode = organization_mode
    folder.twitter_download_mode = twitter_download_mode
    if twitter_categories is not None:
        folder.twitter_categories = twitter_categories
    folder.twitter_organize_by_category = twitter_organize_by_category

    if urls:
        for u in urls:
            folder.add_source(u)

    folder.save_config()
    folder.db.init_db()
    return folder

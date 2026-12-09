"""
Global application settings for GalleryGrabber.
"""

from pathlib import Path
import json
import os
import sys

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "gallerygrabber"
SETTINGS_FILE = CONFIG_DIR / "settings.json"
COOKIES_FILE = CONFIG_DIR / "cookies.txt"
FAVICONS_DIR = CONFIG_DIR / "favicons"

DEFAULT_SETTINGS = {
    "default_folder": None,
    "linked_folders": [],
    "cookies_file": None,
    "cookies_source": None,
    "minimize_to_tray": True,
    "start_with_system": False,
    "notify_on_new_media": True,
    "theme": "dark",
    "language": "pt_BR",
    "view_mode": "real",  # 'real', 'type', 'extension', 'source'
    "window_width": 1280,
    "window_height": 820,
    "window_x": None,
    "window_y": None,
    "window_maximized": False,
    "player_volume": 1.0,
    "player_muted": False,
    "folder_card_width": 240,
    "media_card_width": 180,
    "use_trash": True,
    "auto_check_updates": True,
    "update_repo": "",
    "pending_changelog": None,
    "global_excluded_tags": [],
}


def read_build_meta() -> dict:
    """Reads optional CI-injected build_meta.json (from PyInstaller bundle or repo root)."""
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if getattr(sys, "frozen", False) and meipass:
        candidates.append(Path(meipass) / "build_meta.json")
    candidates.append(Path(__file__).resolve().parents[2] / "build_meta.json")
    for path in candidates:
        try:
            if path.is_file():
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return {}


def _read_dotenv_var(key: str) -> str:
    """Reads an optional key from a local .env file in the project root (without external deps)."""
    try:
        env_path = Path(__file__).resolve().parents[2] / ".env"
        if not env_path.is_file():
            return ""
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == key:
                return v.strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


def _write_private_json_atomic(target: Path, payload: dict) -> None:
    """Atomically writes a JSON file with strict 0o600 permissions from creation."""
    tmp_path = target.with_suffix(".json.tmp")
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            raise
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, target)
        os.chmod(target, 0o600)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


class AppConfig:
    def __init__(self, config_file: Path = SETTINGS_FILE):
        self.config_file = config_file
        self.data: dict = dict(DEFAULT_SETTINGS)
        self.load()

    def load(self) -> dict:
        if self.config_file.exists():
            try:
                with open(self.config_file, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                    self.data.update(loaded)
            except Exception as e:
                print(f"[Config] Erro ao carregar configurações: {e}")
        return self.data

    def save(self) -> None:
        try:
            _write_private_json_atomic(self.config_file, self.data)
        except Exception as e:
            print(f"[Config] Erro ao salvar configurações: {e}")

    @property
    def default_folder(self) -> Path | None:
        folder_str = self.data.get("default_folder")
        if folder_str:
            p = Path(folder_str)
            return p if p.exists() else None
        return None

    @default_folder.setter
    def default_folder(self, path: Path | str | None) -> None:
        if path is None:
            self.data["default_folder"] = None
        else:
            resolved = Path(path).resolve()
            resolved.mkdir(parents=True, exist_ok=True)
            self.data["default_folder"] = str(resolved)
        self.save()

    @property
    def managed_cookies_path(self) -> Path:
        return self.config_file.parent / "cookies.txt"

    @property
    def managed_pixiv_auth_path(self) -> Path:
        return self.config_file.parent / "pixiv_auth.json"

    def _load_oauth_store(self) -> dict[str, dict[str, str]]:
        auth_path = self.managed_pixiv_auth_path
        if not auth_path.is_file():
            return {}
        try:
            payload = json.loads(auth_path.read_text(encoding="utf-8"))
            extractor = payload.get("extractor") if isinstance(payload, dict) else None
            if not isinstance(extractor, dict):
                return {}
            out: dict[str, dict[str, str]] = {}
            for prov, cfg in extractor.items():
                if not isinstance(prov, str) or not isinstance(cfg, dict):
                    continue
                cleaned_cfg = {
                    str(k).strip(): str(v).strip()
                    for k, v in cfg.items()
                    if str(k).strip() and str(v or "").strip()
                }
                if cleaned_cfg:
                    out[prov.strip().lower()] = cleaned_cfg
            return out
        except Exception:
            return {}

    def get_oauth_credentials(self, provider: str) -> dict[str, str]:
        clean_prov = str(provider or "").strip().lower()
        if not clean_prov:
            return {}
        return dict(self._load_oauth_store().get(clean_prov) or {})

    def set_oauth_credentials(self, provider: str, credentials: dict[str, str] | None) -> None:
        clean_prov = str(provider or "").strip().lower()
        if not clean_prov:
            return
        store = self._load_oauth_store()
        cleaned: dict[str, str] = {}
        if isinstance(credentials, dict):
            cleaned = {
                str(k).strip(): str(v).strip()
                for k, v in credentials.items()
                if str(k).strip() and str(v or "").strip()
            }
        if cleaned:
            store[clean_prov] = cleaned
        else:
            store.pop(clean_prov, None)

        auth_path = self.managed_pixiv_auth_path
        if not store:
            try:
                auth_path.unlink(missing_ok=True)
            except OSError:
                pass
            return

        _write_private_json_atomic(auth_path, {"extractor": store})

    def list_configured_oauth_providers(self) -> list[str]:
        return list(self._load_oauth_store().keys())

    @property
    def pixiv_refresh_token(self) -> str | None:
        clean = str(self.get_oauth_credentials("pixiv").get("refresh-token") or "").strip()
        return clean or None

    @property
    def pixiv_auth_file(self) -> Path | None:
        if self._load_oauth_store():
            return self.managed_pixiv_auth_path
        return None

    @property
    def oauth_auth_file(self) -> Path | None:
        return self.pixiv_auth_file

    def set_pixiv_refresh_token(self, token: str | None) -> None:
        clean = (token or "").strip()
        self.set_oauth_credentials("pixiv", {"refresh-token": clean} if clean else None)

    @property
    def cookies_file(self) -> Path | None:
        c_str = self.data.get("cookies_file")
        if c_str:
            p = Path(c_str)
            if p.is_file():
                return p
        fallback = self.config_file.parent / "cookies.txt"
        if fallback.is_file():
            return fallback
        return None

    @cookies_file.setter
    def cookies_file(self, path: Path | str | None) -> None:
        if path is None:
            self.data["cookies_file"] = None
        else:
            self.data["cookies_file"] = str(Path(path).resolve())
        self.save()

    @property
    def favicons_dir(self) -> Path:
        return self.config_file.parent / "favicons"

    @property
    def linked_folders(self) -> list[Path]:
        raw = self.data.get("linked_folders", [])
        if not isinstance(raw, list):
            return []
        return [Path(p) for p in raw if isinstance(p, str) and p.strip()]

    def add_linked_folder(self, path: Path | str) -> bool:
        resolved = str(Path(path).resolve())
        current = [str(Path(p).resolve()) for p in self.linked_folders]
        if resolved in current:
            return False
        current.append(resolved)
        self.data["linked_folders"] = current
        self.save()
        return True

    def remove_linked_folder(self, path: Path | str) -> bool:
        target = str(Path(path).resolve())
        current = [str(Path(p).resolve()) for p in self.linked_folders]
        updated = [p for p in current if p != target]
        if len(updated) == len(current):
            return False
        self.data["linked_folders"] = updated
        self.save()
        return True

    def get(self, key: str, default=None):
        return self.data.get(key, default)

    def set(self, key: str, value) -> None:
        self.data[key] = value
        self.save()

    @property
    def player_volume(self) -> float:
        try:
            val = float(self.data.get("player_volume", 1.0))
        except (TypeError, ValueError):
            val = 1.0
        return max(0.0, min(1.0, val))

    @property
    def player_muted(self) -> bool:
        return bool(self.data.get("player_muted", False))

    def set_player_audio(self, volume: float, muted: bool) -> None:
        self.data["player_volume"] = max(0.0, min(1.0, round(float(volume), 3)))
        self.data["player_muted"] = bool(muted)
        self.save()

    @property
    def slideshow_interval_sec(self) -> int:
        try:
            val = int(self.data.get("slideshow_interval_sec", 5))
        except (TypeError, ValueError):
            val = 5
        return max(1, min(120, val))

    @slideshow_interval_sec.setter
    def slideshow_interval_sec(self, seconds: int) -> None:
        try:
            clean = max(1, min(120, int(seconds)))
        except (TypeError, ValueError):
            clean = 5
        self.data["slideshow_interval_sec"] = clean
        self.save()

    @property
    def minimize_to_tray(self) -> bool:
        return bool(self.data.get("minimize_to_tray", True))

    @minimize_to_tray.setter
    def minimize_to_tray(self, enabled: bool) -> None:
        self.data["minimize_to_tray"] = bool(enabled)
        self.save()

    @property
    def notifications_enabled(self) -> bool:
        return bool(self.data.get("notifications_enabled", True))

    @notifications_enabled.setter
    def notifications_enabled(self, enabled: bool) -> None:
        self.data["notifications_enabled"] = bool(enabled)
        self.save()

    @property
    def auto_sync_paused(self) -> bool:
        return bool(self.data.get("auto_sync_paused", False))

    @auto_sync_paused.setter
    def auto_sync_paused(self, paused: bool) -> None:
        self.data["auto_sync_paused"] = bool(paused)
        self.save()

    @property
    def folder_card_width(self) -> int:
        try:
            val = int(self.data.get("folder_card_width", 240))
        except (TypeError, ValueError):
            val = 240
        return max(150, min(360, val))

    @folder_card_width.setter
    def folder_card_width(self, width: int) -> None:
        try:
            clean = max(150, min(360, int(width)))
        except (TypeError, ValueError):
            clean = 240
        self.data["folder_card_width"] = clean
        self.save()

    @property
    def media_card_width(self) -> int:
        try:
            val = int(self.data.get("media_card_width", 180))
        except (TypeError, ValueError):
            val = 180
        return max(120, min(320, val))

    @media_card_width.setter
    def media_card_width(self, width: int) -> None:
        try:
            clean = max(120, min(320, int(width)))
        except (TypeError, ValueError):
            clean = 180
        self.data["media_card_width"] = clean
        self.save()

    @property
    def use_trash(self) -> bool:
        return bool(self.data.get("use_trash", True))

    @use_trash.setter
    def use_trash(self, enabled: bool) -> None:
        self.data["use_trash"] = bool(enabled)
        self.save()

    @property
    def language(self) -> str:
        from gallery_grabber.core.i18n import normalize_language

        return normalize_language(self.data.get("language"))

    @language.setter
    def language(self, lang: str) -> None:
        from gallery_grabber.core.i18n import normalize_language

        self.data["language"] = normalize_language(lang)
        self.save()

    @property
    def auto_check_updates(self) -> bool:
        return bool(self.data.get("auto_check_updates", True))

    @auto_check_updates.setter
    def auto_check_updates(self, enabled: bool) -> None:
        self.data["auto_check_updates"] = bool(enabled)
        self.save()

    @property
    def update_repo(self) -> str:
        saved = str(self.data.get("update_repo") or "").strip()
        if saved:
            return saved
        env_val = str(os.environ.get("GALLERYGRABBER_UPDATE_REPO") or "").strip()
        if env_val:
            return env_val
        dotenv_val = _read_dotenv_var("GALLERYGRABBER_UPDATE_REPO")
        if dotenv_val:
            return dotenv_val
        meta_repo = str(read_build_meta().get("update_repo") or "").strip()
        if meta_repo:
            return meta_repo
        from gallery_grabber.core.updater import detect_github_repo_from_git
        return detect_github_repo_from_git()

    @update_repo.setter
    def update_repo(self, repo: str) -> None:
        self.data["update_repo"] = str(repo or "").strip()
        self.save()

    @property
    def github_token(self) -> str:
        env_val = str(os.environ.get("GITHUB_TOKEN") or "").strip()
        if env_val:
            return env_val
        return _read_dotenv_var("GITHUB_TOKEN")

    @property
    def pending_changelog(self) -> dict | None:
        raw = self.data.get("pending_changelog")
        if not isinstance(raw, dict):
            return None
        ver = str(raw.get("version") or "").strip()
        if not ver:
            return None
        return {
            "version": ver,
            "notes": str(raw.get("notes") or "").strip(),
            "release_url": str(raw.get("release_url") or "").strip(),
        }

    @pending_changelog.setter
    def pending_changelog(self, value: dict | None) -> None:
        if not isinstance(value, dict) or not str(value.get("version") or "").strip():
            self.data["pending_changelog"] = None
        else:
            self.data["pending_changelog"] = {
                "version": str(value.get("version") or "").strip(),
                "notes": str(value.get("notes") or "").strip(),
                "release_url": str(value.get("release_url") or "").strip(),
            }
        self.save()

    @property
    def last_cookie_browser(self) -> dict | None:
        raw = self.data.get("last_cookie_browser")
        if not isinstance(raw, dict):
            return None
        bid = str(raw.get("id") or "").strip().lower()
        if not bid:
            return None
        return {
            "id": bid,
            "name": str(raw.get("name") or "").strip(),
            "db_path": str(raw.get("db_path") or "").strip(),
            "profile_name": str(raw.get("profile_name") or "").strip(),
        }

    @last_cookie_browser.setter
    def last_cookie_browser(self, value: dict | None) -> None:
        if not isinstance(value, dict) or not str(value.get("id") or "").strip():
            self.data["last_cookie_browser"] = None
        else:
            self.data["last_cookie_browser"] = {
                "id": str(value.get("id") or "").strip().lower(),
                "name": str(value.get("name") or "").strip(),
                "db_path": str(value.get("db_path") or "").strip(),
                "profile_name": str(value.get("profile_name") or "").strip(),
            }
        self.save()

    @property
    def global_excluded_tags(self) -> list[str]:
        from gallery_grabber.core.tags import normalize_excluded_tags

        return normalize_excluded_tags(self.data.get("global_excluded_tags", []))

    @global_excluded_tags.setter
    def global_excluded_tags(self, value: list[str] | str | None) -> None:
        from gallery_grabber.core.tags import normalize_excluded_tags

        self.data["global_excluded_tags"] = normalize_excluded_tags(value)
        self.save()

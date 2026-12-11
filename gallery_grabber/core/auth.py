"""
Authentication Hub for GalleryGrabber (Etapa 5).
Provides:
- Installed browser detection (Firefox, LibreWolf, Zen, Floorp, Chrome, Chromium, Brave, Edge, Vivaldi, Opera, Thorium);
- 1-Click browser cookie extraction (via gallery_dl.cookies with safe sqlite3 WAL fallback);
- Netscape cookies.txt parsing and strict 0600 saving;
- Supported site analysis against gallery-dl extractors (VALID / EXPIRED / NO_LOGIN);
- Favicon caching + deterministic QImage badge fallback + live HTTP session tester (SSRF-safe).
"""

from __future__ import annotations

from functools import lru_cache
import base64
import hashlib
from http.cookiejar import Cookie
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

from PySide6 import QtCore, QtGui
from gallery_dl import cookies as gdl_cookies
from gallery_dl import extractor as gdl_extractor

from gallery_grabber.core.thumbnail_fetcher import (
    DEFAULT_USER_AGENT,
    build_safe_opener,
    fetch_remote_thumbnail_bytes,
    validate_remote_url_safety,
)


SUPPORTED_BROWSER_META: list[dict[str, str]] = [
    {"id": "firefox", "name": "Mozilla Firefox", "family": "firefox"},
    {"id": "librewolf", "name": "LibreWolf", "family": "firefox"},
    {"id": "zen", "name": "Zen Browser", "family": "firefox"},
    {"id": "floorp", "name": "Floorp", "family": "firefox"},
    {"id": "chrome", "name": "Google Chrome", "family": "chromium"},
    {"id": "chromium", "name": "Chromium", "family": "chromium"},
    {"id": "brave", "name": "Brave Browser", "family": "chromium"},
    {"id": "edge", "name": "Microsoft Edge", "family": "chromium"},
    {"id": "vivaldi", "name": "Vivaldi", "family": "chromium"},
    {"id": "opera", "name": "Opera", "family": "chromium"},
    {"id": "thorium", "name": "Thorium", "family": "chromium"},
]

# Known gallery sites with friendly names, auth cookies, and session check URLs.
# Aliases (e.g. twitter.com -> x.com) consolidate cookies under one canonical site entry.
KNOWN_GALLERY_SITES: dict[str, dict] = {
    "x.com": {
        "name": "X (Twitter)",
        "category": "twitter",
        "session_cookies": {"auth_token", "twid"},
        "test_url": "https://x.com/home",
    },
    "twitter.com": {
        "name": "X (Twitter)",
        "category": "twitter",
        "canonical": "x.com",
        "session_cookies": {"auth_token", "twid"},
        "test_url": "https://x.com/home",
    },
    "pixiv.net": {
        "name": "Pixiv",
        "category": "pixiv",
        "session_cookies": {"PHPSESSID", "device_token"},
        "test_url": "https://www.pixiv.net/",
    },
    "patreon.com": {
        "name": "Patreon",
        "category": "patreon",
        "session_cookies": {"session_id"},
        "test_url": "https://www.patreon.com/home",
    },
    "pawchive.pw": {
        "name": "Pawchive",
        "category": "pawchive",
        "session_cookies": {"session", "remember_token", "auth_token"},
        "test_url": "https://pawchive.pw/",
    },
    "kemono.cr": {
        "name": "Kemono",
        "category": "kemono",
        "session_cookies": {"session", "remember_token"},
        "test_url": "https://kemono.cr/",
    },
    "kemono.su": {
        "name": "Kemono",
        "category": "kemono",
        "canonical": "kemono.cr",
        "session_cookies": {"session", "remember_token"},
        "test_url": "https://kemono.cr/",
    },
    "coomer.st": {
        "name": "Coomer",
        "category": "coomer",
        "session_cookies": {"session", "remember_token"},
        "test_url": "https://coomer.st/",
    },
    "coomer.su": {
        "name": "Coomer",
        "category": "coomer",
        "canonical": "coomer.st",
        "session_cookies": {"session", "remember_token"},
        "test_url": "https://coomer.st/",
    },
    "deviantart.com": {
        "name": "DeviantArt",
        "category": "deviantart",
        "session_cookies": {"auth", "auth_secure", "userinfo"},
        "test_url": "https://www.deviantart.com/",
    },
    "furaffinity.net": {
        "name": "FurAffinity",
        "category": "furaffinity",
        "session_cookies": {"a", "b"},
        "test_url": "https://www.furaffinity.net/",
    },
    "instagram.com": {
        "name": "Instagram",
        "category": "instagram",
        "session_cookies": {"sessionid", "ds_user_id"},
        "test_url": "https://www.instagram.com/",
    },
    "reddit.com": {
        "name": "Reddit",
        "category": "reddit",
        "session_cookies": {"reddit_session", "token_v2"},
        "test_url": "https://www.reddit.com/",
    },
    "danbooru.donmai.us": {
        "name": "Danbooru",
        "category": "danbooru",
        "session_cookies": {"_danbooru2_session", "RememberMe", "password_hash", "login"},
        "test_url": "https://danbooru.donmai.us/",
    },
    "gelbooru.com": {
        "name": "Gelbooru",
        "category": "gelbooru",
        "session_cookies": {"user_id", "pass_hash"},
        "test_url": "https://gelbooru.com/",
    },
    "rule34.xxx": {
        "name": "Rule34",
        "category": "rule34",
        "session_cookies": {"user_id", "pass_hash"},
        "test_url": "https://rule34.xxx/",
    },
    "exhentai.org": {
        "name": "ExHentai / E-Hentai",
        "category": "exhentai",
        "session_cookies": {"ipb_member_id", "ipb_pass_hash"},
        "test_url": "https://exhentai.org/",
    },
    "e-hentai.org": {
        "name": "ExHentai / E-Hentai",
        "category": "exhentai",
        "canonical": "exhentai.org",
        "session_cookies": {"ipb_member_id", "ipb_pass_hash"},
        "test_url": "https://e-hentai.org/",
    },
    "newgrounds.com": {
        "name": "Newgrounds",
        "category": "newgrounds",
        "session_cookies": {"ng_session", "NG_GG_username"},
        "test_url": "https://www.newgrounds.com/",
    },
    "subscribestar.com": {
        "name": "SubscribeStar",
        "category": "subscribestar",
        "session_cookies": {"_personalization_id", "auth_token", "_subscribestar_session"},
        "test_url": "https://www.subscribestar.com/",
    },
    "subscribestar.adult": {
        "name": "SubscribeStar Adult",
        "category": "subscribestar",
        "canonical": "subscribestar.com",
        "session_cookies": {"_personalization_id", "auth_token", "_subscribestar_session"},
        "test_url": "https://subscribestar.adult/",
    },
    "fanbox.cc": {
        "name": "Pixiv Fanbox",
        "category": "fanbox",
        "session_cookies": {"FANBOXSESSID"},
        "test_url": "https://www.fanbox.cc/",
    },
    "fantia.jp": {
        "name": "Fantia",
        "category": "fantia",
        "session_cookies": {"_session_id"},
        "test_url": "https://fantia.jp/",
    },
    "boosty.to": {
        "name": "Boosty",
        "category": "boosty",
        "session_cookies": {"auth"},
        "test_url": "https://boosty.to/",
    },
    "aryion.com": {
        "name": "Eka's Portal (Aryion)",
        "category": "aryion",
        "session_cookies": {"phpbb3_rl7a3_sid", "phpbb3_rl7a3_u"},
        "test_url": "https://aryion.com/",
    },
    "archiveofourown.org": {
        "name": "Archive of Our Own (AO3)",
        "category": "ao3",
        "session_cookies": {"remember_user_token", "_otwarchive_session"},
        "test_url": "https://archiveofourown.org/",
    },
    "poipiku.com": {
        "name": "Poipiku",
        "category": "poipiku",
        "session_cookies": {"POIPIKU_LK"},
        "test_url": "https://poipiku.com/",
    },
    "zerochan.net": {
        "name": "Zerochan",
        "category": "zerochan",
        "session_cookies": {"z_id", "z_hash"},
        "test_url": "https://www.zerochan.net/",
    },
    "sankakucomplex.com": {
        "name": "Sankaku Complex",
        "category": "sankaku",
        "session_cookies": {"login", "pass_hash", "_sankakucomplex_session"},
        "test_url": "https://www.sankakucomplex.com/",
    },
    "tumblr.com": {
        "name": "Tumblr",
        "category": "tumblr",
        "session_cookies": {"pfg", "sid"},
        "test_url": "https://www.tumblr.com/",
    },
    "bsky.app": {
        "name": "Bluesky",
        "category": "bluesky",
        "session_cookies": {"auth_token", "session"},
        "test_url": "https://bsky.app/",
    },
    "artstation.com": {
        "name": "ArtStation",
        "category": "artstation",
        "session_cookies": {"PRIVATE-CSRF-TOKEN", "_ArtStation_session"},
        "test_url": "https://www.artstation.com/",
    },
    "wallhaven.cc": {
        "name": "Wallhaven",
        "category": "wallhaven",
        "session_cookies": {"wallhaven_session", "remember_web"},
        "test_url": "https://wallhaven.cc/",
    },
}

GENERIC_SESSION_COOKIE_NAMES: set[str] = {
    "session",
    "sessionid",
    "session_id",
    "phpsessid",
    "auth",
    "auth_token",
    "user_id",
    "userid",
    "pass_hash",
    "remember_token",
    "remember_user_token",
    "sid",
    "token_v2",
    "login",
    "logged_in",
}

NON_AUTH_COOKIE_NAMES: set[str] = {
    "_ga",
    "_gid",
    "_gat",
    "_gcl_au",
    "_fbp",
    "cf_clearance",
    "__cf_bm",
    "theme",
    "lang",
    "locale",
    "guest_id",
    "guest_id_ads",
    "guest_id_marketing",
    "personalization_id",
    "csrf_token",
    "csrftoken",
    "xsrf-token",
    "ct0",
    "kdt",
    "euconsent",
    "cookieconsent",
}

STATUS_LABELS: dict[str, str] = {
    "VALID": "🟢 Autenticado / Cookie Válido",
    "EXPIRED": "🔴 Cookie Expirado / Inválido",
    "NO_LOGIN": "🟡 Apenas Visitado (Sem Login)",
}


@lru_cache(maxsize=1)
def _get_gallery_dl_domain_catalog() -> dict[str, dict]:
    """
    Builds a domain catalog combining KNOWN_GALLERY_SITES and all extractors
    registered inside gallery_dl.extractor.
    """
    catalog: dict[str, dict] = {}

    try:
        for ext_cls in gdl_extractor.extractors():
            category = getattr(ext_cls, "category", "") or ""
            root = getattr(ext_cls, "root", "") or ""
            cdom = getattr(ext_cls, "cookies_domain", None)
            cnames = getattr(ext_cls, "cookies_names", None) or ()

            candidates = []
            for raw in (cdom, root):
                if not raw:
                    continue
                if raw.startswith("http"):
                    host = urllib.parse.urlsplit(raw).hostname or ""
                else:
                    host = raw
                host = host.lstrip(".").lower()
                if host.startswith("www."):
                    host = host[4:]
                if host and "." in host:
                    candidates.append(host)

            for host in candidates:
                entry = catalog.setdefault(
                    host,
                    {
                        "name": category.capitalize() if category else host,
                        "category": category,
                        "session_cookies": set(),
                        "test_url": root or f"https://{host}/",
                    },
                )
                if cnames:
                    entry["session_cookies"].update(cnames)
                if root and not entry.get("test_url"):
                    entry["test_url"] = root
    except Exception:
        pass

    # Overlay curated KNOWN_GALLERY_SITES metadata on top
    for dom, meta in KNOWN_GALLERY_SITES.items():
        base = catalog.get(dom, {})
        merged_cookies = set(base.get("session_cookies", set())) | set(meta.get("session_cookies", set()))
        catalog[dom] = {
            "name": meta["name"],
            "category": meta.get("category", base.get("category", dom)),
            "canonical": meta.get("canonical", dom),
            "session_cookies": merged_cookies,
            "test_url": meta.get("test_url", base.get("test_url", f"https://{dom}/")),
        }

    return catalog


def _resolve_site_for_domain(domain: str) -> tuple[str, dict] | None:
    """
    Matches a cookie domain against KNOWN_GALLERY_SITES and gallery-dl extractors.
    Returns (canonical_domain, site_metadata) or None if not a supported gallery site.
    """
    clean = domain.lstrip(".").lower().strip()
    if not clean or "." not in clean:
        return None
    if clean.startswith("www."):
        clean = clean[4:]

    catalog = _get_gallery_dl_domain_catalog()

    # Walk domain suffixes from most specific to registrable domain (e.g. a.b.com -> b.com)
    parts = clean.split(".")
    for i in range(len(parts) - 1):
        candidate = ".".join(parts[i:])
        if candidate in catalog:
            meta = catalog[candidate]
            canonical = meta.get("canonical", candidate)
            if canonical != candidate and canonical in catalog:
                return canonical, catalog[canonical]
            return canonical, meta

    return None


_LINUX_EXTRA_BROWSER_ROOTS: dict[str, tuple[str, ...]] = {
    "firefox": (
        "~/.var/app/org.mozilla.firefox/.mozilla/firefox",
        "~/snap/firefox/common/.mozilla/firefox",
    ),
    "librewolf": ("~/.var/app/io.gitlab.librewolf-community/.librewolf",),
    "zen": ("~/.var/app/app.zen_browser.zen/.zen",),
    "floorp": ("~/.var/app/one.ablaze.floorp/.floorp",),
    "chrome": ("~/.var/app/com.google.Chrome/config/google-chrome",),
    "chromium": (
        "~/.var/app/org.chromium.Chromium/config/chromium",
        "~/snap/chromium/common/chromium",
    ),
    "brave": (
        "~/.var/app/com.brave.Browser/config/BraveSoftware/Brave-Browser",
        "~/snap/brave/current/.config/BraveSoftware/Brave-Browser",
    ),
    "edge": ("~/.var/app/com.microsoft.Edge/config/microsoft-edge",),
    "vivaldi": ("~/.var/app/com.vivaldi.Vivaldi/config/vivaldi",),
    "opera": (
        "~/.var/app/com.opera.Opera/config/opera",
        "~/snap/opera/current/.config/opera",
    ),
}


def _default_browser_roots(browser_id: str, family: str) -> list[Path]:
    """Returns OS-specific candidate profile root directories for a browser."""
    raw_dirs: list[str] = []
    try:
        if family == "firefox":
            res = gdl_cookies._firefox_browser_directory(browser_id)
            if isinstance(res, str):
                raw_dirs.append(res)
            elif isinstance(res, (tuple, list)):
                raw_dirs.extend(res)
        else:
            settings = gdl_cookies._chromium_browser_settings(browser_id)
            d = settings.get("directory")
            if isinstance(d, str):
                raw_dirs.append(d)
            elif isinstance(d, (tuple, list)):
                raw_dirs.extend(d)
    except Exception:
        pass

    if sys.platform.startswith("linux"):
        raw_dirs.extend(_LINUX_EXTRA_BROWSER_ROOTS.get(browser_id, ()))

    roots: list[Path] = []
    seen: set[Path] = set()
    for p in raw_dirs:
        if not p:
            continue
        expanded = Path(p).expanduser()
        try:
            key = expanded.resolve()
        except OSError:
            key = expanded
        if key not in seen:
            seen.add(key)
            roots.append(expanded)
    return roots


def _infer_profile_name(db_path: Path, family: str) -> str:
    if family == "chromium" and db_path.parent.name == "Network":
        prof_dir = db_path.parent.parent
    else:
        prof_dir = db_path.parent
    return prof_dir.name or "Default"


def _is_flatpak_path(path: Path) -> bool:
    return "/.var/app/" in path.as_posix()


def _find_browser_cookie_dbs(roots: list[Path], family: str) -> list[dict]:
    """Finds all readable cookie DB files under given root directories, sorted by most recent mtime."""
    target_names = ("cookies.sqlite",) if family == "firefox" else ("Cookies",)
    candidates: list[Path] = []

    for root in roots:
        if not root.exists():
            continue
        if root.is_file():
            if root.name in target_names:
                candidates.append(root)
            continue

        # Direct match
        for tname in target_names:
            direct = root / tname
            if direct.is_file():
                candidates.append(direct)
            if family == "chromium":
                net_direct = root / "Network" / tname
                if net_direct.is_file():
                    candidates.append(net_direct)

        # Depth 1 & 2 profile subdirectories (e.g. Profiles/abc.default-release/cookies.sqlite or Default/Network/Cookies)
        try:
            for sub in root.iterdir():
                if not sub.is_dir():
                    continue
                for tname in target_names:
                    f1 = sub / tname
                    if f1.is_file():
                        candidates.append(f1)
                    if family == "chromium":
                        f_net = sub / "Network" / tname
                        if f_net.is_file():
                            candidates.append(f_net)
                    if family == "firefox":
                        try:
                            for nested in sub.iterdir():
                                if nested.is_dir():
                                    f2 = nested / tname
                                    if f2.is_file():
                                        candidates.append(f2)
                        except OSError:
                            pass
        except OSError:
            pass

    unique_items: list[tuple[float, dict]] = []
    seen_resolved: set[Path] = set()
    for cand in candidates:
        try:
            resolved = cand.resolve()
            mtime = cand.stat().st_mtime
        except OSError:
            continue
        if resolved in seen_resolved:
            continue
        seen_resolved.add(resolved)
        unique_items.append((
            mtime,
            {
                "db_path": cand,
                "profile_name": _infer_profile_name(cand, family),
                "is_flatpak": _is_flatpak_path(cand),
            },
        ))

    unique_items.sort(key=lambda item: item[0], reverse=True)
    return [entry for _, entry in unique_items]


def _find_browser_cookie_db(roots: list[Path], family: str) -> Path | None:
    """Finds the most recently modified cookie DB file under given root directories."""
    entries = _find_browser_cookie_dbs(roots, family)
    return entries[0]["db_path"] if entries else None


def detect_installed_browsers(search_roots: dict[str, list[Path] | Path] | None = None) -> list[dict]:
    """
    Detects browsers installed on the system that have readable cookie databases.
    When `search_roots` is provided (for testing), searches only the specified paths.
    Returns list of dicts: {"id", "name", "family", "db_path", "is_flatpak", "profile_name", "profiles"}.
    """
    detected: list[dict] = []

    for meta in SUPPORTED_BROWSER_META:
        b_id = meta["id"]
        family = meta["family"]

        if search_roots is not None:
            if b_id not in search_roots:
                continue
            raw_root = search_roots[b_id]
            roots = [Path(r) for r in (raw_root if isinstance(raw_root, (list, tuple)) else [raw_root])]
        else:
            roots = _default_browser_roots(b_id, family)

        profiles = _find_browser_cookie_dbs(roots, family)
        if profiles and profiles[0]["db_path"].is_file():
            detected.append({
                "id": b_id,
                "name": meta["name"],
                "family": family,
                "db_path": profiles[0]["db_path"],
                "is_flatpak": profiles[0]["is_flatpak"],
                "profile_name": profiles[0]["profile_name"],
                "profiles": profiles,
            })

    return detected


def _normalize_cookie_expiry(expiry) -> int:
    """Normalizes Firefox 140+ millisecond timestamps to Unix seconds."""
    if not expiry:
        return 0
    exp_val = int(float(expiry))
    if exp_val > 10_000_000_000:
        exp_val //= 1000
    return exp_val


def _cookie_obj_to_dict(cookie: Cookie) -> dict:
    domain = cookie.domain or ""
    include_sub = bool(cookie.domain_initial_dot or domain.startswith("."))
    return {
        "domain": domain,
        "include_subdomains": include_sub,
        "path": cookie.path or "/",
        "secure": bool(cookie.secure),
        "expires": _normalize_cookie_expiry(cookie.expires),
        "name": cookie.name or "",
        "value": cookie.value or "",
    }


def _read_firefox_sqlite_safe(db_path: Path) -> list[dict]:
    """
    Reads cookies directly from a Firefox cookies.sqlite database using a temporary copy
    (including WAL/SHM sidecars if present) so locked/open browser DBs can still be read cleanly.
    """
    cookies: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="gg_ff_cookies_") as tmpdir:
        tmp_dir = Path(tmpdir)
        tmp_db = tmp_dir / db_path.name
        shutil.copy2(db_path, tmp_db)
        for ext in ("-wal", "-shm"):
            sidecar = Path(f"{db_path}{ext}")
            if sidecar.is_file():
                shutil.copy2(sidecar, Path(f"{tmp_db}{ext}"))

        conn = sqlite3.connect(str(tmp_db))
        try:
            cur = conn.cursor()
            cur.execute("SELECT name, value, host, path, isSecure, expiry FROM moz_cookies")
            for name, value, host, path, is_secure, expiry in cur.fetchall():
                host_str = str(host or "")
                cookies.append({
                    "domain": host_str,
                    "include_subdomains": host_str.startswith("."),
                    "path": str(path or "/"),
                    "secure": bool(is_secure),
                    "expires": _normalize_cookie_expiry(expiry),
                    "name": str(name or ""),
                    "value": str(value or ""),
                })
        finally:
            conn.close()
    return cookies


def merge_cookies(existing: list[dict], incoming: list[dict]) -> list[dict]:
    """Merges incoming cookies over existing ones by normalized (domain, path, name) key."""
    merged: dict[tuple[str, str, str], dict] = {}
    for cookie in list(existing or []) + list(incoming or []):
        domain = str(cookie.get("domain") or "").strip()
        name = str(cookie.get("name") or "").strip()
        if not domain or not name:
            continue
        path = str(cookie.get("path") or "/") or "/"
        key = (domain.lstrip(".").lower(), path, name)
        merged[key] = dict(cookie)
    return list(merged.values())


def extract_cookies_from_browser(
    browser_id: str,
    output_file: Path,
    db_path: Path | None = None,
    merge: bool = False,
) -> list[dict]:
    """
    Extracts cookies from the specified browser and writes them cleanly to `output_file`
    in Netscape format with strict 0600 permissions. When `merge=True`, retains existing
    cookies for keys not present in the newly extracted set.
    """
    browser_id = browser_id.lower().strip()
    output_file = Path(output_file)
    cookies_list: list[dict] = []

    family = next((m["family"] for m in SUPPORTED_BROWSER_META if m["id"] == browser_id), "firefox")

    # 1. If a specific Firefox DB path was passed directly, inspect whether gallery_dl can load it cleanly
    if db_path is not None and family == "firefox":
        db_path = Path(db_path)
        if not db_path.is_file():
            raise FileNotFoundError(f"Banco de cookies não encontrado: {db_path}")
        try:
            loaded = gdl_cookies.load_cookies((browser_id, str(db_path.parent), None, "all", None))
            cookies_list = [_cookie_obj_to_dict(c) for c in loaded]
        except Exception:
            cookies_list = _read_firefox_sqlite_safe(db_path)
    else:
        profile_arg = None
        if db_path is not None:
            db_path = Path(db_path)
            # For Chromium DB under User Data/Profile/Network/Cookies or Profile/Cookies
            if db_path.parent.name == "Network":
                profile_arg = str(db_path.parent.parent)
            else:
                profile_arg = str(db_path.parent)
        try:
            loaded = gdl_cookies.load_cookies((browser_id, profile_arg, None, "all" if family == "firefox" else None, None))
            cookies_list = [_cookie_obj_to_dict(c) for c in loaded]
        except Exception:
            if family == "firefox" and db_path and db_path.is_file():
                cookies_list = _read_firefox_sqlite_safe(db_path)
            else:
                raise

    if merge and output_file.is_file():
        existing = parse_cookies_txt(output_file)
        cookies_list = merge_cookies(existing, cookies_list)

    save_cookies_netscape(cookies_list, output_file)
    return cookies_list


def parse_cookies_txt(source: Path | str) -> list[dict]:
    """
    Parses a Netscape HTTP Cookie File from a Path or raw string content.
    Supports #HttpOnly_ prefixed domain entries and preserves domain/subdomains/expiry/value.
    """
    if isinstance(source, Path):
        text = source.read_text(encoding="utf-8", errors="replace")
    else:
        # Check if string represents an existing short file path vs raw content
        if "\n" not in source and "\t" not in source and len(source) < 512 and Path(source).is_file():
            text = Path(source).read_text(encoding="utf-8", errors="replace")
        else:
            text = source

    parsed: list[dict] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        http_only = False
        if line.startswith("#HttpOnly_"):
            http_only = True
            line = line[len("#HttpOnly_"):]
        elif line.startswith("#"):
            continue

        parts = line.split("\t")
        if len(parts) < 7:
            continue

        domain, flag, path, secure, expiry_str, name, value = parts[:7]
        try:
            expires = _normalize_cookie_expiry(expiry_str) if expiry_str else 0
        except ValueError:
            expires = 0

        parsed.append({
            "domain": domain.strip(),
            "include_subdomains": flag.strip().upper() == "TRUE" or domain.strip().startswith("."),
            "path": path.strip() or "/",
            "secure": secure.strip().upper() == "TRUE",
            "expires": expires,
            "name": name.strip(),
            "value": value,
            "http_only": http_only,
        })

    return parsed


def _sanitize_cookie_field(val: str) -> str:
    return str(val).replace("\r", "").replace("\n", "").replace("\t", "")


def save_cookies_netscape(cookies: list[dict], target_path: Path) -> Path:
    """
    Writes cookies to `target_path` in Netscape HTTP Cookie File format
    and strictly enforces 0600 file permissions.
    """
    target_path = Path(target_path)
    target_path.parent.mkdir(parents=True, exist_ok=True)

    lines = [
        "# Netscape HTTP Cookie File",
        "# Generated by GalleryGrabber - Keep this file private (mode 0600)",
        "",
    ]

    for c in cookies:
        domain = _sanitize_cookie_field(c.get("domain", ""))
        name = _sanitize_cookie_field(c.get("name", ""))
        value = _sanitize_cookie_field(c.get("value", ""))
        path = _sanitize_cookie_field(c.get("path", "/") or "/")
        if not domain or not name:
            continue

        include_sub = bool(c.get("include_subdomains", domain.startswith(".")))
        flag = "TRUE" if include_sub else "FALSE"
        secure = "TRUE" if c.get("secure", False) else "FALSE"
        expires = int(c.get("expires", 0) or 0)

        prefix = "#HttpOnly_" if c.get("http_only") and not domain.startswith("#HttpOnly_") else ""
        lines.append(f"{prefix}{domain}\t{flag}\t{path}\t{secure}\t{expires}\t{name}\t{value}")

    content = "\n".join(lines) + "\n"

    # Write atomically/securely with strict 0600 creation flags
    fd = os.open(str(target_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
    finally:
        os.chmod(target_path, 0o600)

    return target_path


def import_cookies_txt_file(source_path: Path, target_path: Path, merge: bool = False) -> list[dict]:
    """
    Validates, parses, and saves a user-supplied Netscape cookies.txt file
    into `target_path` with strict 0600 permissions.
    """
    source_path = Path(source_path)
    target_path = Path(target_path)
    if not source_path.is_file():
        raise FileNotFoundError(f"Arquivo cookies.txt não encontrado: {source_path}")

    cookies = parse_cookies_txt(source_path)
    if merge and target_path.is_file():
        existing = parse_cookies_txt(target_path)
        cookies = merge_cookies(existing, cookies)
    save_cookies_netscape(cookies, target_path)
    return cookies


def _is_auth_cookie_for_site(cookie_name: str, site_meta: dict, all_site_cookie_names: set[str]) -> bool:
    """
    Determines whether a cookie represents an authenticated login session for a given site.
    """
    name = cookie_name.strip()
    name_low = name.lower()
    explicit_names = {n.lower() for n in site_meta.get("session_cookies", set())}

    # Special rule for X/Twitter: ct0 alone without auth_token/twid is only a guest CSRF cookie
    if site_meta.get("category") == "twitter" and name_low == "ct0":
        return bool({"auth_token", "twid"} & {n.lower() for n in all_site_cookie_names})

    if name_low in explicit_names:
        return True

    if name_low in NON_AUTH_COOKIE_NAMES:
        return False

    if name_low in GENERIC_SESSION_COOKIE_NAMES:
        return True

    # Heuristic fallback only when cookie isn't generic noise/tracking/csrf
    noise_markers = ("guest", "anon", "csrf", "xsrf", "visitor", "track", "consent", "theme", "lang", "locale", "cf_")
    if any(marker in name_low for marker in noise_markers):
        return False

    auth_markers = ("session", "sessid", "auth", "remember", "user_id", "userid", "pass_hash", "token", "login")
    return any(marker in name_low for marker in auth_markers)


def analyze_cookies(cookies: list[dict], current_time: int | None = None) -> list[dict]:
    """
    Matches cookies against gallery-dl's supported sites and classifies each site's status:
    - VALID (🟢 Autenticado / Cookie Válido)
    - EXPIRED (🔴 Cookie Expirado / Inválido)
    - NO_LOGIN (🟡 Apenas Visitado (Sem Login))
    """
    now = int(current_time if current_time is not None else time.time())
    grouped: dict[str, dict] = {}

    for c in cookies:
        dom = c.get("domain", "")
        resolved = _resolve_site_for_domain(dom)
        if not resolved:
            continue

        canonical_dom, meta = resolved
        bucket = grouped.setdefault(canonical_dom, {"meta": meta, "cookies": []})
        bucket["cookies"].append(c)

    results: list[dict] = []
    for canonical_dom, bucket in grouped.items():
        meta = bucket["meta"]
        site_cookies = bucket["cookies"]
        all_names = {c.get("name", "") for c in site_cookies if c.get("name")}

        valid_auth: list[dict] = []
        expired_auth: list[dict] = []

        for c in site_cookies:
            cname = c.get("name", "")
            if not cname:
                continue
            if _is_auth_cookie_for_site(cname, meta, all_names):
                exp = int(c.get("expires", 0) or 0)
                is_unexpired = (exp == 0) or (exp > now)
                if is_unexpired and str(c.get("value", "")).strip():
                    valid_auth.append(c)
                else:
                    expired_auth.append(c)

        if valid_auth:
            status = "VALID"
            auth_names = sorted({c["name"] for c in valid_auth})
            exp_candidates = [int(c.get("expires", 0) or 0) for c in valid_auth if int(c.get("expires", 0) or 0) > 0]
        elif expired_auth:
            status = "EXPIRED"
            auth_names = sorted({c["name"] for c in expired_auth})
            exp_candidates = [int(c.get("expires", 0) or 0) for c in expired_auth if int(c.get("expires", 0) or 0) > 0]
        else:
            status = "NO_LOGIN"
            auth_names = []
            exp_candidates = []

        earliest_expiry = min(exp_candidates) if exp_candidates else 0

        results.append({
            "domain": canonical_dom,
            "site_name": meta["name"],
            "category": meta.get("category", canonical_dom),
            "status": status,
            "status_label": STATUS_LABELS[status],
            "cookie_count": len(site_cookies),
            "auth_cookie_names": auth_names,
            "earliest_expiry": earliest_expiry,
            "test_url": meta.get("test_url", f"https://{canonical_dom}/"),
            "cookies": site_cookies,
        })

    status_rank = {"VALID": 0, "EXPIRED": 1, "NO_LOGIN": 2}
    results.sort(key=lambda item: (status_rank.get(item["status"], 9), item["site_name"].lower()))
    return results


@lru_cache(maxsize=16)
def _load_cached_cookies_mtime(cookies_path_str: str, mtime_ns: int) -> tuple[dict, ...]:
    return tuple(parse_cookies_txt(Path(cookies_path_str)))


def build_cookie_header_for_url(cookies_file: Path | None, url: str, current_time: int | None = None) -> str:
    """
    Extracts matching unexpired cookies from `cookies_file` for `url`
    and returns a Cookie HTTP header string ("k1=v1; k2=v2").
    """
    if not cookies_file or not Path(cookies_file).is_file() or not url:
        return ""

    try:
        parts = urllib.parse.urlsplit(url)
        host = (parts.hostname or "").lower()
        scheme = (parts.scheme or "").lower()
        if not host:
            return ""

        st = Path(cookies_file).stat()
        cookies = _load_cached_cookies_mtime(str(cookies_file), st.st_mtime_ns)
        now = int(current_time if current_time is not None else time.time())

        pairs: list[str] = []
        seen_names: set[str] = set()
        for c in cookies:
            cdom = str(c.get("domain", "")).lstrip(".").lower()
            if not cdom:
                continue
            if host != cdom and not host.endswith(f".{cdom}"):
                continue
            if c.get("secure") and scheme != "https":
                continue
            exp = int(c.get("expires", 0) or 0)
            if exp > 0 and exp <= now:
                continue
            name = c.get("name", "")
            val = c.get("value", "")
            if name and name not in seen_names:
                seen_names.add(name)
                pairs.append(f"{name}={val}")

        return "; ".join(pairs)
    except Exception:
        return ""


def _create_fallback_badge_icon(domain: str, site_name: str) -> QtGui.QImage:
    """
    Generates a crisp deterministic 32x32 colored badge QImage using QPainter
    for offline / fallback display when a site's favicon isn't cached locally.
    """
    img = QtGui.QImage(32, 32, QtGui.QImage.Format.Format_ARGB32)
    img.fill(QtCore.Qt.GlobalColor.transparent)

    digest = hashlib.sha256(domain.encode("utf-8")).digest()
    hue = int.from_bytes(digest[:2], "big") % 360
    bg_color = QtGui.QColor.fromHsv(hue, 175, 200)

    painter = QtGui.QPainter(img)
    painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
    painter.setBrush(bg_color)
    painter.setPen(QtCore.Qt.PenStyle.NoPen)
    painter.drawRoundedRect(2, 2, 28, 28, 7, 7)

    letter = (site_name.strip()[:1] or domain.strip()[:1] or "?").upper()
    font = QtGui.QFont("Sans Serif", 14, QtGui.QFont.Weight.Bold)
    painter.setFont(font)
    painter.setPen(QtGui.QColor("#ffffff"))
    painter.drawText(QtCore.QRect(0, 0, 32, 32), QtCore.Qt.AlignmentFlag.AlignCenter, letter)
    painter.end()
    return img


_FAVICON_MEM_CACHE: dict[tuple[str, int], QtGui.QImage] = {}


def get_or_create_site_favicon(
    domain: str,
    site_name: str,
    favicons_dir: Path,
    fetch_remote: bool = False,
) -> QtGui.QImage:
    """
    Returns a 32x32 QImage favicon for `domain`, checking in-memory and disk cache first,
    optionally fetching `https://{domain}/favicon.ico` (SSRF-safe),
    and falling back to a crisp generated monogram badge.
    """
    safe_dom = "".join(ch if ch.isalnum() or ch in ".-_" else "_" for ch in domain.lower())
    favicons_dir = Path(favicons_dir)
    favicons_dir.mkdir(parents=True, exist_ok=True)
    cache_path = favicons_dir / f"{safe_dom}.png"

    if cache_path.is_file():
        try:
            mtime_ns = cache_path.stat().st_mtime_ns
        except OSError:
            mtime_ns = 0
        mem_key = (str(cache_path), mtime_ns)
        cached = _FAVICON_MEM_CACHE.get(mem_key)
        if cached is not None and not cached.isNull():
            return cached
        img = QtGui.QImage(str(cache_path))
        if not img.isNull():
            scaled = img.scaled(
                32, 32,
                QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                QtCore.Qt.TransformationMode.SmoothTransformation,
            )
            if len(_FAVICON_MEM_CACHE) >= 256:
                _FAVICON_MEM_CACHE.clear()
            _FAVICON_MEM_CACHE[mem_key] = scaled
            return scaled

    if fetch_remote:
        try:
            favicon_url = f"https://{domain}/favicon.ico"
            raw = fetch_remote_thumbnail_bytes(favicon_url, timeout=3.5)
            img = QtGui.QImage()
            if img.loadFromData(raw) and not img.isNull():
                scaled = img.scaled(
                    32, 32,
                    QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                    QtCore.Qt.TransformationMode.SmoothTransformation,
                )
                scaled.save(str(cache_path), "PNG")
                try:
                    mtime_ns = cache_path.stat().st_mtime_ns
                except OSError:
                    mtime_ns = 0
                if len(_FAVICON_MEM_CACHE) >= 256:
                    _FAVICON_MEM_CACHE.clear()
                _FAVICON_MEM_CACHE[(str(cache_path), mtime_ns)] = scaled
                return scaled
        except Exception:
            pass

    return _create_fallback_badge_icon(domain, site_name)


def test_site_session(site_info: dict, timeout: float = 8.0) -> tuple[bool, str]:
    """
    Tests whether a site's cookies yield a live valid HTTP session against its `test_url`.
    Enforces SSRF IP checks and SafeRedirectHandler.
    Returns (is_valid, status_message).
    """
    cookies = site_info.get("cookies") or []
    if not cookies:
        return False, "Nenhum cookie encontrado para testar."

    if site_info.get("status") == "EXPIRED":
        return False, "Cookie de sessão expirado localmente pela data de validade."

    test_url = site_info.get("test_url", "")
    if not test_url:
        return False, "URL de teste indisponível para este site."

    test_parts = urllib.parse.urlsplit(test_url)
    test_host = (test_parts.hostname or "").lower()
    test_scheme = (test_parts.scheme or "").lower()

    now = int(time.time())
    valid_pairs = []
    seen_names: set[str] = set()
    for c in cookies:
        cdom = str(c.get("domain", "")).lstrip(".").lower()
        if cdom and test_host and test_host != cdom and not test_host.endswith(f".{cdom}"):
            continue
        if c.get("secure") and test_scheme != "https":
            continue
        exp = int(c.get("expires", 0) or 0)
        if exp == 0 or exp > now:
            name = str(c.get("name", "")).replace("\r", "").replace("\n", "")
            val = str(c.get("value", "")).replace("\r", "").replace("\n", "")
            if name and name not in seen_names:
                seen_names.add(name)
                valid_pairs.append(f"{name}={val}")

    if not valid_pairs:
        return False, "Todos os cookies deste site expiraram."

    try:
        validate_remote_url_safety(test_url)
    except Exception as e:
        return False, f"URL bloqueada por segurança: {e}"

    req = urllib.request.Request(test_url, method="GET")
    req.add_header("User-Agent", DEFAULT_USER_AGENT)
    req.add_header("Accept", "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8")
    req.add_header("Cookie", "; ".join(valid_pairs))

    opener = build_safe_opener()
    try:
        with opener.open(req, timeout=timeout) as resp:
            code = getattr(resp, "status", 200)
            final_url = (getattr(resp, "url", "") or "").lower()
            if any(marker in final_url for marker in ("/login", "/signin", "account/login")):
                return False, f"Redirecionado para tela de login (HTTP {code}) — sessão inválida."
            if 200 <= code < 400:
                return True, f"Sessão ativa e respondendo (HTTP {code})."
            return False, f"Servidor respondeu com HTTP {code}."
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return False, f"Sessão recusada ou expirada pelo servidor (HTTP {e.code})."
        return False, f"Erro HTTP {e.code} ao testar conexão."
    except Exception as e:
        return False, f"Falha na conexão: {e}"


PIXIV_AUTH_URL = "https://app-api.pixiv.net/web/v1/login"
PIXIV_TOKEN_URL = "https://oauth.secure.pixiv.net/auth/token"
PIXIV_REDIRECT_URI = "https://app-api.pixiv.net/web/v1/users/auth/pixiv/callback"
PIXIV_OAUTH_USER_AGENT = "PixivAndroidApp/5.0.234 (Android 11; Pixel 5)"


def generate_pixiv_pkce_login() -> tuple[str, str]:
    """
    Generates a PKCE (code_verifier, code_challenge) pair and returns
    (login_url, code_verifier) for Pixiv's OAuth2 web login endpoint.
    """
    code_verifier = secrets.token_urlsafe(32)
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    code_challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    params = urllib.parse.urlencode(
        {
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "client": "pixiv-android",
        }
    )
    return f"{PIXIV_AUTH_URL}?{params}", code_verifier


def extract_pixiv_oauth_code(raw: str) -> str:
    """
    Extracts the authorization `code` from a callback URL, query fragment, or raw code string.
    """
    text = (raw or "").strip().strip('"').strip("'")
    if not text:
        raise ValueError("Cole o código ou a URL de callback do Pixiv.")

    if "?" in text or text.lower().startswith(("http://", "https://", "pixiv://", "callback")):
        parsed = urllib.parse.urlsplit(text)
        query = parsed.query or (text.split("?", 1)[1] if "?" in text else "")
        qs = urllib.parse.parse_qs(query)
        codes = qs.get("code")
        if codes and codes[0].strip():
            return codes[0].strip()
        raise ValueError("Parâmetro 'code' não encontrado na URL de callback informada.")

    if "code=" in text:
        after = text.split("code=", 1)[1]
        token = after.split("&", 1)[0].split("#", 1)[0].strip()
        if token:
            return token
        raise ValueError("Parâmetro 'code' vazio.")

    if any(ch.isspace() for ch in text):
        raise ValueError("Código Pixiv inválido (contém espaços).")

    return text


def exchange_pixiv_oauth_code(code: str, code_verifier: str, timeout: float = 15.0) -> str:
    """
    Exchanges a Pixiv OAuth2 authorization code + PKCE verifier for a permanent refresh_token
    using PixivAppAPI client credentials exposed by gallery_dl.
    """
    clean_code = extract_pixiv_oauth_code(code)
    clean_verifier = (code_verifier or "").strip()
    if not clean_verifier:
        raise ValueError("Verificador PKCE ausente. Gere um novo link de login primeiro.")

    from gallery_dl.extractor.pixiv import PixivAppAPI

    payload = urllib.parse.urlencode(
        {
            "client_id": PixivAppAPI.CLIENT_ID,
            "client_secret": PixivAppAPI.CLIENT_SECRET,
            "code": clean_code,
            "code_verifier": clean_verifier,
            "grant_type": "authorization_code",
            "include_policy": "true",
            "redirect_uri": PIXIV_REDIRECT_URI,
        }
    ).encode("utf-8")

    req = urllib.request.Request(PIXIV_TOKEN_URL, data=payload, method="POST")
    req.add_header("User-Agent", PIXIV_OAUTH_USER_AGENT)
    req.add_header("Content-Type", "application/x-www-form-urlencoded")

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw_body = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw_body)
    except urllib.error.HTTPError as e:
        raw_err = ""
        try:
            raw_err = e.read().decode("utf-8", errors="replace")
            err_data = json.loads(raw_err)
        except Exception:
            err_data = {}
        err_code = str(err_data.get("error") or "").lower()
        detail = (
            err_data.get("error_description")
            or (err_data.get("errors", {}) or {}).get("system", {}).get("message")
            or err_data.get("error")
            or raw_err.strip()
            or str(e)
        )
        if err_code in ("invalid_grant", "invalid_request"):
            raise RuntimeError(
                "Código inválido ou expirado (o código do Pixiv expira em ~30s). "
                "Gere um novo link e tente novamente."
            ) from e
        raise RuntimeError(f"Erro Pixiv OAuth (HTTP {e.code}): {detail}") from e
    except Exception as e:
        raise RuntimeError(f"Falha ao conectar com Pixiv OAuth: {e}") from e

    refresh_token = str(data.get("refresh_token") or "").strip()
    if not refresh_token:
        err_detail = data.get("error_description") or data.get("error") or "erro desconhecido"
        raise RuntimeError(f"Resposta do Pixiv não retornou refresh_token: {err_detail}")

    return refresh_token


OAUTH_API_PROVIDERS: tuple[dict, ...] = (
    {
        "id": "pixiv",
        "name": "Pixiv",
        "domain": "pixiv.net",
        "auth_kind": "OAuth2 PKCE",
        "description": "O Pixiv exige refresh-token OAuth no gallery-dl (cookies do navegador não bastam).",
        "fields": (
            {
                "key": "refresh-token",
                "label": "Refresh Token:",
                "placeholder": "Ou cole o refresh-token manualmente...",
                "secret": True,
                "required": True,
            },
        ),
    },
    {
        "id": "sankaku",
        "name": "Sankaku Complex",
        "domain": "sankakucomplex.com",
        "auth_kind": "API Token Login",
        "description": "Necessário para baixar posts restritos/NSFW no Sankaku (a API ignora cookies do navegador).",
        "fields": (
            {
                "key": "username",
                "label": "Usuário:",
                "placeholder": "Seu usuário ou e-mail do Sankaku",
                "secret": False,
                "required": True,
            },
            {
                "key": "password",
                "label": "Senha:",
                "placeholder": "Sua senha do Sankaku",
                "secret": True,
                "required": True,
            },
        ),
    },
    {
        "id": "deviantart",
        "name": "DeviantArt",
        "domain": "deviantart.com",
        "auth_kind": "OAuth2",
        "description": "OAuth2 da API do DeviantArt para baixar em resolução original e evitar limites.",
        "fields": (
            {
                "key": "client-id",
                "label": "Client ID:",
                "placeholder": "App Client ID",
                "secret": False,
                "required": True,
            },
            {
                "key": "client-secret",
                "label": "Client Secret:",
                "placeholder": "App Client Secret",
                "secret": True,
                "required": True,
            },
            {
                "key": "refresh-token",
                "label": "Refresh Token:",
                "placeholder": "Opcional (se obtido via OAuth)",
                "secret": True,
                "required": False,
            },
        ),
    },
    {
        "id": "reddit",
        "name": "Reddit",
        "domain": "reddit.com",
        "auth_kind": "OAuth2",
        "description": "Token OAuth2 para acessar feeds/subreddits com autenticação da API do Reddit.",
        "fields": (
            {
                "key": "client-id",
                "label": "Client ID:",
                "placeholder": "App Client ID (installed app)",
                "secret": False,
                "required": True,
            },
            {
                "key": "refresh-token",
                "label": "Refresh Token:",
                "placeholder": "Refresh Token OAuth2 do Reddit",
                "secret": True,
                "required": True,
            },
        ),
    },
    {
        "id": "tumblr",
        "name": "Tumblr",
        "domain": "tumblr.com",
        "auth_kind": "OAuth1 / API Key",
        "description": "Credenciais de aplicativo do Tumblr (API Key obrigatória; tokens OAuth1 opcionais).",
        "fields": (
            {
                "key": "api-key",
                "label": "API Key (Consumer Key):",
                "placeholder": "Consumer Key do app Tumblr",
                "secret": True,
                "required": True,
            },
            {
                "key": "api-secret",
                "label": "API Secret:",
                "placeholder": "Consumer Secret (opcional)",
                "secret": True,
                "required": False,
            },
            {
                "key": "access-token",
                "label": "Access Token:",
                "placeholder": "OAuth1 Access Token (opcional)",
                "secret": True,
                "required": False,
            },
            {
                "key": "access-token-secret",
                "label": "Access Token Secret:",
                "placeholder": "OAuth1 Token Secret (opcional)",
                "secret": True,
                "required": False,
            },
        ),
    },
    {
        "id": "bluesky",
        "name": "Bluesky",
        "domain": "bsky.app",
        "auth_kind": "App Password",
        "description": "Usuário/handle e App Password para visualizar posts restritos no Bluesky.",
        "fields": (
            {
                "key": "username",
                "label": "Handle / E-mail:",
                "placeholder": "usuario.bsky.social",
                "secret": False,
                "required": True,
            },
            {
                "key": "password",
                "label": "App Password:",
                "placeholder": "xxxx-xxxx-xxxx-xxxx",
                "secret": True,
                "required": True,
            },
        ),
    },
    {
        "id": "danbooru",
        "name": "Danbooru",
        "domain": "danbooru.donmai.us",
        "auth_kind": "API Key",
        "description": "Usuário e API Key do Danbooru para tags extras, favoritos e maior limite na API.",
        "fields": (
            {
                "key": "username",
                "label": "Usuário:",
                "placeholder": "Seu nome de usuário no Danbooru",
                "secret": False,
                "required": True,
            },
            {
                "key": "api-key",
                "label": "API Key:",
                "placeholder": "API Key gerada no perfil do Danbooru",
                "secret": True,
                "required": True,
            },
        ),
    },
    {
        "id": "gelbooru",
        "name": "Gelbooru",
        "domain": "gelbooru.com",
        "auth_kind": "API Key",
        "description": "User ID e API Key do Gelbooru exigidos pela API para consultas autenticadas.",
        "fields": (
            {
                "key": "user-id",
                "label": "User ID:",
                "placeholder": "ID numérico da conta Gelbooru",
                "secret": False,
                "required": True,
            },
            {
                "key": "api-key",
                "label": "API Key:",
                "placeholder": "API Key da página My Account",
                "secret": True,
                "required": True,
            },
        ),
    },
    {
        "id": "rule34",
        "name": "Rule34",
        "domain": "rule34.xxx",
        "auth_kind": "API Key",
        "description": "User ID e API Key do Rule34 exigidos por api.rule34.xxx para baixar posts pela API.",
        "fields": (
            {
                "key": "user-id",
                "label": "User ID:",
                "placeholder": "ID numérico da conta Rule34",
                "secret": False,
                "required": True,
            },
            {
                "key": "api-key",
                "label": "API Key:",
                "placeholder": "API Key em My Account → Options",
                "secret": True,
                "required": True,
            },
        ),
    },
    {
        "id": "wallhaven",
        "name": "Wallhaven",
        "domain": "wallhaven.cc",
        "auth_kind": "API Key",
        "description": "API Key do Wallhaven necessária para baixar papéis de parede NSFW e coleções privadas.",
        "fields": (
            {
                "key": "api-key",
                "label": "API Key:",
                "placeholder": "API Key das configurações da conta",
                "secret": True,
                "required": True,
            },
        ),
    },
)

_OAUTH_PROVIDERS_BY_ID: dict[str, dict] = {spec["id"]: spec for spec in OAUTH_API_PROVIDERS}


def get_oauth_provider_spec(provider_id: str) -> dict | None:
    return _OAUTH_PROVIDERS_BY_ID.get(str(provider_id or "").strip().lower())


def _safe_json_http_request(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = 10.0,
) -> tuple[int, dict | list | None, str]:
    validate_remote_url_safety(url)
    req = urllib.request.Request(url, data=body, method=method)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    opener = build_safe_opener()
    try:
        with opener.open(req, timeout=timeout) as resp:
            code = int(getattr(resp, "status", 200) or 200)
            raw = resp.read(65536).decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw)
            except Exception:
                parsed = None
            return code, parsed, raw
    except urllib.error.HTTPError as e:
        raw_err = ""
        try:
            raw_err = e.read(16384).decode("utf-8", errors="replace")
            parsed_err = json.loads(raw_err)
        except Exception:
            parsed_err = None
        return int(e.code), parsed_err, raw_err


def test_oauth_provider(
    provider_id: str,
    credentials: dict[str, str] | None,
    timeout: float = 10.0,
) -> tuple[bool, str]:
    """
    Validates OAuth/API credentials against the provider's live authentication/profile endpoint.
    Enforces SSRF IP safety checks and never includes raw secret values in returned messages.
    """
    clean_id = str(provider_id or "").strip().lower()
    spec = get_oauth_provider_spec(clean_id)
    if spec is None:
        return False, "Provedor OAuth não reconhecido."

    creds = {
        str(k).strip(): str(v or "").strip()
        for k, v in (credentials or {}).items()
        if str(k).strip()
    }
    missing = [
        f["label"].rstrip(":")
        for f in spec["fields"]
        if f.get("required") and not creds.get(f["key"])
    ]
    if missing:
        return False, f"Preencha os campos obrigatórios: {', '.join(missing)}."

    try:
        if clean_id == "pixiv":
            from gallery_dl.extractor.pixiv import PixivAppAPI

            payload = urllib.parse.urlencode(
                {
                    "client_id": PixivAppAPI.CLIENT_ID,
                    "client_secret": PixivAppAPI.CLIENT_SECRET,
                    "grant_type": "refresh_token",
                    "refresh_token": creds["refresh-token"],
                    "include_policy": "true",
                }
            ).encode("utf-8")
            code, data, _raw = _safe_json_http_request(
                PIXIV_TOKEN_URL,
                method="POST",
                headers={
                    "User-Agent": PIXIV_OAUTH_USER_AGENT,
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                body=payload,
                timeout=timeout,
            )
            if 200 <= code < 300 and isinstance(data, dict) and (
                data.get("access_token") or (data.get("response") or {}).get("access_token")
            ):
                return True, "Sessão Pixiv OAuth ativa e válida."
            if code in (400, 401, 403):
                return False, "Token OAuth do Pixiv inválido ou expirado. Gere um novo login."
            return False, f"Erro HTTP {code} ao validar Pixiv OAuth."

        if clean_id == "sankaku":
            payload = json.dumps(
                {"login": creds["username"], "password": creds["password"]}
            ).encode("utf-8")
            code, data, _raw = _safe_json_http_request(
                "https://sankakuapi.com/auth/token",
                method="POST",
                headers={
                    "User-Agent": DEFAULT_USER_AGENT,
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                },
                body=payload,
                timeout=timeout,
            )
            if (
                200 <= code < 300
                and isinstance(data, dict)
                and data.get("success")
                and data.get("access_token")
            ):
                return True, "Login Sankaku ativo e válido."
            if code in (400, 401, 403) or (isinstance(data, dict) and data.get("success") is False):
                return False, "Usuário ou senha do Sankaku inválidos."
            return False, f"Erro HTTP {code} ao validar Sankaku."

        if clean_id == "deviantart":
            form: dict[str, str] = {
                "client_id": creds["client-id"],
                "client_secret": creds["client-secret"],
            }
            if creds.get("refresh-token"):
                form["grant_type"] = "refresh_token"
                form["refresh_token"] = creds["refresh-token"]
            else:
                form["grant_type"] = "client_credentials"
            code, data, _raw = _safe_json_http_request(
                "https://www.deviantart.com/oauth2/token",
                method="POST",
                headers={
                    "User-Agent": DEFAULT_USER_AGENT,
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                body=urllib.parse.urlencode(form).encode("utf-8"),
                timeout=timeout,
            )
            if 200 <= code < 300 and isinstance(data, dict) and data.get("access_token"):
                return True, "Credenciais DeviantArt OAuth ativas e válidas."
            if code in (400, 401, 403):
                return False, "Credenciais DeviantArt OAuth inválidas ou expiradas."
            return False, f"Erro HTTP {code} ao validar DeviantArt OAuth."

        if clean_id == "reddit":
            basic = base64.b64encode(f"{creds['client-id']}:".encode("utf-8")).decode("ascii")
            payload = urllib.parse.urlencode(
                {"grant_type": "refresh_token", "refresh_token": creds["refresh-token"]}
            ).encode("utf-8")
            code, data, _raw = _safe_json_http_request(
                "https://www.reddit.com/api/v1/access_token",
                method="POST",
                headers={
                    "Authorization": f"Basic {basic}",
                    "User-Agent": "GalleryGrabber/1.0",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                body=payload,
                timeout=timeout,
            )
            if 200 <= code < 300 and isinstance(data, dict) and data.get("access_token"):
                return True, "Sessão Reddit OAuth ativa e válida."
            if code in (400, 401, 403):
                return False, "Credenciais Reddit OAuth inválidas ou expiradas."
            return False, f"Erro HTTP {code} ao validar Reddit OAuth."

        if clean_id == "tumblr":
            q = urllib.parse.urlencode({"api_key": creds["api-key"]})
            code, data, _raw = _safe_json_http_request(
                f"https://api.tumblr.com/v2/blog/staff.tumblr.com/info?{q}",
                method="GET",
                headers={"User-Agent": DEFAULT_USER_AGENT},
                timeout=timeout,
            )
            if 200 <= code < 300 and isinstance(data, dict) and (data.get("meta") or {}).get("status") == 200:
                return True, "API Key do Tumblr ativa e válida."
            if code in (401, 403):
                return False, "API Key do Tumblr inválida ou expirada."
            return False, f"Erro HTTP {code} ao validar Tumblr."

        if clean_id == "bluesky":
            payload = json.dumps(
                {"identifier": creds["username"], "password": creds["password"]}
            ).encode("utf-8")
            code, data, _raw = _safe_json_http_request(
                "https://bsky.social/xrpc/com.atproto.server.createSession",
                method="POST",
                headers={
                    "User-Agent": DEFAULT_USER_AGENT,
                    "Content-Type": "application/json",
                },
                body=payload,
                timeout=timeout,
            )
            if 200 <= code < 300 and isinstance(data, dict) and data.get("accessJwt"):
                return True, "Sessão Bluesky ativa e válida."
            if code in (400, 401, 403):
                return False, "Handle ou App Password do Bluesky inválidos."
            return False, f"Erro HTTP {code} ao validar Bluesky."

        if clean_id == "danbooru":
            basic = base64.b64encode(
                f"{creds['username']}:{creds['api-key']}".encode("utf-8")
            ).decode("ascii")
            code, data, _raw = _safe_json_http_request(
                "https://danbooru.donmai.us/profile.json",
                method="GET",
                headers={
                    "Authorization": f"Basic {basic}",
                    "User-Agent": "GalleryGrabber/1.0",
                },
                timeout=timeout,
            )
            if 200 <= code < 300 and isinstance(data, dict) and (data.get("id") or data.get("name")):
                return True, "Credenciais Danbooru ativas e válidas."
            if code in (401, 403):
                return False, "Usuário ou API Key do Danbooru inválidos."
            return False, f"Erro HTTP {code} ao validar Danbooru."

        if clean_id in ("gelbooru", "rule34"):
            base_url, label = (
                ("https://gelbooru.com/index.php", "Gelbooru")
                if clean_id == "gelbooru"
                else ("https://api.rule34.xxx/index.php", "Rule34")
            )
            q = urllib.parse.urlencode(
                {
                    "page": "dapi",
                    "s": "post",
                    "q": "index",
                    "json": "1",
                    "limit": "1",
                    "user_id": creds["user-id"],
                    "api_key": creds["api-key"],
                }
            )
            code, data, raw = _safe_json_http_request(
                f"{base_url}?{q}",
                method="GET",
                headers={"User-Agent": DEFAULT_USER_AGENT},
                timeout=timeout,
            )
            low_raw = (raw or "").lower()
            is_err_payload = (
                "missing authentication" in low_raw
                or "invalid api" in low_raw
                or "invalid auth" in low_raw
                or (isinstance(data, dict) and data.get("success") is False)
            )
            if 200 <= code < 300 and isinstance(data, (dict, list)) and not is_err_payload:
                return True, f"Credenciais {label} ativas e válidas."
            if code in (401, 403) or is_err_payload or "invalid" in low_raw:
                return False, f"User ID ou API Key do {label} inválidos."
            return False, f"Erro HTTP {code} ao validar {label}."

        if clean_id == "wallhaven":
            q = urllib.parse.urlencode({"apikey": creds["api-key"]})
            code, data, _raw = _safe_json_http_request(
                f"https://wallhaven.cc/api/v1/settings?{q}",
                method="GET",
                headers={"User-Agent": DEFAULT_USER_AGENT},
                timeout=timeout,
            )
            if 200 <= code < 300 and isinstance(data, dict) and isinstance(data.get("data"), dict):
                return True, "API Key do Wallhaven ativa e válida."
            if code in (401, 403):
                return False, "API Key do Wallhaven inválida ou expirada."
            return False, f"Erro HTTP {code} ao validar Wallhaven."
    except Exception as e:
        return False, f"Falha na conexão ao validar {spec['name']}: {e}"

    return False, f"Não foi possível validar {spec['name']}."

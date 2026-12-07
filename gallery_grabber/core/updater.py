"""
GitHub Releases update checker and local git fast-forward updater.
Uses Python stdlib (`urllib.request`, `json`, `subprocess`) + PySide6 QThread.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
import ssl
import subprocess
import sys
import urllib.error
import urllib.request

from PySide6 import QtCore

from gallery_grabber import __version__

_GITHUB_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def _no_window_kwargs() -> dict[str, int]:
    """Suppresses transient git console windows on Windows."""
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


@dataclass(frozen=True)
class UpdateInfo:
    available: bool
    current_version: str
    latest_version: str
    release_notes: str
    release_url: str
    error: str = ""
    asset_url: str = ""
    asset_name: str = ""


def is_git_checkout(app_root: Path | None = None) -> bool:
    """Returns True only when running from an unfrozen git working copy."""
    if getattr(sys, "frozen", False):
        return False
    root = Path(app_root) if app_root is not None else Path(__file__).resolve().parents[2]
    return (root / ".git").exists()


def _select_platform_asset(assets: list) -> tuple[str, str]:
    """Selects matching downloadable release asset URL and filename for current OS."""
    if not isinstance(assets, list):
        return "", ""
    valid_assets: list[tuple[str, str]] = []
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        url = str(asset.get("browser_download_url") or "").strip()
        name = str(asset.get("name") or "").strip()
        if url.startswith("https://github.com/") and name:
            valid_assets.append((url, name))

    if sys.platform == "win32":
        for url, name in valid_assets:
            low = name.lower()
            if low.endswith(".zip") and "windows" in low:
                return url, name
        for url, name in valid_assets:
            if name.lower().endswith(".zip"):
                return url, name
    else:
        for url, name in valid_assets:
            if name.lower().endswith(".appimage"):
                return url, name
    return "", ""


def parse_semver(version_str: str) -> tuple[int, ...]:
    """Parses semantic version strings (e.g. 'v0.2.1' or '1.0.3-beta') into integer tuples."""
    clean = str(version_str or "").strip().lstrip("vV")
    if not clean:
        return (0,)
    numeric_part = clean.split("-", 1)[0].split("+", 1)[0]
    parts: list[int] = []
    for seg in numeric_part.split("."):
        m = re.match(r"^(\d+)", seg.strip())
        parts.append(int(m.group(1)) if m else 0)
    return tuple(parts) if parts else (0,)


def validate_github_repo(repo: str) -> str:
    """Validates and normalizes a GitHub 'owner/repo' identifier."""
    clean = str(repo or "").strip()
    if clean.startswith("https://github.com/"):
        clean = clean[len("https://github.com/"):].strip("/")
    elif clean.startswith("http://github.com/"):
        clean = clean[len("http://github.com/"):].strip("/")
    elif clean.startswith("git@github.com:"):
        clean = clean[len("git@github.com:"):].strip("/")
    if clean.endswith(".git"):
        clean = clean[:-4]
    if not _GITHUB_REPO_RE.match(clean) or ".." in clean:
        raise ValueError("Informe o repositório no formato válido 'usuario/repositorio'.")
    return clean


def detect_github_repo_from_git(app_root: Path | None = None) -> str:
    """Detects and normalizes `owner/repo` from local `git remote get-url origin`, or returns empty string."""
    root = Path(app_root) if app_root is not None else Path(__file__).resolve().parents[2]
    if not (root / ".git").exists():
        return ""
    try:
        res = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=5,
            **_no_window_kwargs(),
        )
        if res.returncode == 0 and res.stdout.strip():
            return validate_github_repo(res.stdout.strip())
    except Exception:
        pass
    return ""


def _check_git_upstream_updates(app_root: Path, current_version: str, clean_repo: str) -> UpdateInfo | None:
    """Falls back to `git fetch` + `rev-list` when Releases API is unavailable (e.g., private repos)."""
    if not (app_root / ".git").exists():
        return None
    try:
        fetch = subprocess.run(
            ["git", "fetch", "--quiet", "origin"],
            cwd=str(app_root),
            capture_output=True,
            text=True,
            timeout=15,
            **_no_window_kwargs(),
        )
        if fetch.returncode != 0:
            return None
        cnt = subprocess.run(
            ["git", "rev-list", "--count", "HEAD..@{u}"],
            cwd=str(app_root),
            capture_output=True,
            text=True,
            timeout=10,
            **_no_window_kwargs(),
        )
        if cnt.returncode != 0:
            return None
        ahead = int((cnt.stdout or "0").strip())
        if ahead > 0:
            return UpdateInfo(
                available=True,
                current_version=current_version,
                latest_version=f"+{ahead} commit(s)",
                release_notes="",
                release_url=f"https://github.com/{clean_repo}",
                error="",
            )
        return UpdateInfo(
            available=False,
            current_version=current_version,
            latest_version=f"v{current_version}",
            release_notes="",
            release_url=f"https://github.com/{clean_repo}",
            error="",
        )
    except Exception:
        return None


def _build_ssl_context() -> ssl.SSLContext:
    """Builds a verified TLS SSLContext using bundled certifi or distro CA bundle."""
    try:
        import certifi

        ca_file = certifi.where()
        if ca_file and Path(ca_file).is_file():
            return ssl.create_default_context(cafile=ca_file)
    except Exception:
        pass
    for ca_cand in (
        "/etc/ssl/certs/ca-certificates.crt",
        "/etc/pki/tls/certs/ca-bundle.crt",
        "/etc/ssl/ca-bundle.pem",
        "/etc/ssl/cert.pem",
    ):
        if Path(ca_cand).is_file():
            return ssl.create_default_context(cafile=ca_cand)
    return ssl.create_default_context()


def check_for_updates(
    repo: str,
    current_version: str = __version__,
    timeout: float = 8.0,
    token: str = "",
    app_root: Path | None = None,
) -> UpdateInfo:
    """Queries GitHub Releases API (with optional git upstream fallback for private repos)."""
    root = Path(app_root) if app_root is not None else Path(__file__).resolve().parents[2]
    try:
        clean_repo = validate_github_repo(repo)
    except ValueError as exc:
        return UpdateInfo(
            available=False,
            current_version=current_version,
            latest_version="",
            release_notes="",
            release_url="",
            error=str(exc),
        )

    api_url = f"https://api.github.com/repos/{clean_repo}/releases/latest"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"GalleryGrabber/{current_version}",
    }
    clean_token = str(token or "").strip()
    if clean_token:
        headers["Authorization"] = f"Bearer {clean_token}"
    req = urllib.request.Request(api_url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_build_ssl_context()) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403, 404):
            git_info = _check_git_upstream_updates(root, current_version, clean_repo)
            if git_info is not None:
                return git_info
        if exc.code == 404:
            msg = "Nenhuma release publicada encontrada neste repositório."
        else:
            msg = f"Erro HTTP {exc.code} ao consultar GitHub."
        return UpdateInfo(
            available=False,
            current_version=current_version,
            latest_version="",
            release_notes="",
            release_url="",
            error=msg,
        )
    except Exception as exc:
        return UpdateInfo(
            available=False,
            current_version=current_version,
            latest_version="",
            release_notes="",
            release_url="",
            error=f"Falha ao conectar ao GitHub: {exc}",
        )

    latest_tag = str(payload.get("tag_name") or payload.get("name") or "").strip()
    if not latest_tag:
        return UpdateInfo(
            available=False,
            current_version=current_version,
            latest_version="",
            release_notes="",
            release_url=str(payload.get("html_url") or ""),
            error="Resposta do GitHub sem tag de versão.",
        )

    available = parse_semver(latest_tag) > parse_semver(current_version)
    asset_url, asset_name = _select_platform_asset(payload.get("assets") or [])
    return UpdateInfo(
        available=available,
        current_version=current_version,
        latest_version=latest_tag,
        release_notes=str(payload.get("body") or "").strip(),
        release_url=str(payload.get("html_url") or f"https://github.com/{clean_repo}/releases"),
        error="",
        asset_url=asset_url,
        asset_name=asset_name,
    )


def apply_git_update(app_root: Path | None = None) -> tuple[bool, str]:
    """
    Applies an in-place fast-forward update via `git pull --ff-only` when running from a
    clean git checkout with an upstream/remote configured.
    """
    root = Path(app_root) if app_root is not None else Path(__file__).resolve().parents[2]
    if not (root / ".git").exists():
        return False, "Instalação sem repositório git local. Baixe a nova versão pela release do GitHub."

    try:
        rem = subprocess.run(
            ["git", "remote"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=10,
            **_no_window_kwargs(),
        )
        if rem.returncode != 0 or not rem.stdout.strip():
            return False, "Nenhum repositório remoto (origin) configurado neste git."

        status = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=15,
            **_no_window_kwargs(),
        )
        if status.returncode != 0:
            return False, f"Erro ao verificar estado do git: {status.stderr.strip()}"
        if status.stdout.strip():
            return (
                False,
                "Há arquivos rastreados modificados localmente. Faça commit ou descarte antes de atualizar.",
            )

        pull = subprocess.run(
            ["git", "pull", "--ff-only"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=60,
            **_no_window_kwargs(),
        )
        if pull.returncode != 0:
            detail = (pull.stderr or pull.stdout or "").strip()
            return False, f"Falha ao atualizar via git pull: {detail}"
        return True, (pull.stdout.strip() or "Atualizado com sucesso! Reinicie o app para aplicar.")
    except Exception as exc:
        return False, f"Erro inesperado ao atualizar: {exc}"


class UpdateCheckWorker(QtCore.QThread):
    """Runs GitHub update check off the UI thread."""

    completed = QtCore.Signal(object)  # UpdateInfo

    def __init__(self, repo: str, current_version: str = __version__, token: str = "", parent=None):
        super().__init__(parent)
        self._repo = repo
        self._current_version = current_version
        self._token = token

    def run(self) -> None:
        info = check_for_updates(self._repo, current_version=self._current_version, token=self._token)
        self.completed.emit(info)


class UpdateApplyWorker(QtCore.QThread):
    """Runs git pull --ff-only off the UI thread."""

    completed = QtCore.Signal(bool, str)

    def __init__(self, app_root: Path | None = None, parent=None):
        super().__init__(parent)
        self._app_root = app_root

    def run(self) -> None:
        ok, msg = apply_git_update(self._app_root)
        self.completed.emit(ok, msg)

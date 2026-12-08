"""
GitHub Releases update checker and local git fast-forward updater.
Uses Python stdlib (`urllib.request`, `json`, `subprocess`) + PySide6 QThread.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile

from PySide6 import QtCore

from gallery_grabber import __version__
from gallery_grabber.core.security import validate_path_containment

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


def _check_web_latest_release_fallback(
    clean_repo: str,
    current_version: str,
    timeout: float = 8.0,
) -> UpdateInfo | None:
    """
    Rate-limit-free fallback that resolves the latest release tag via GitHub's web redirect
    (`https://github.com/<owner>/<repo>/releases/latest` -> `/releases/tag/<tag>`).
    """
    web_url = f"https://github.com/{clean_repo}/releases/latest"
    req = urllib.request.Request(
        web_url,
        headers={"User-Agent": f"GalleryGrabber/{current_version}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_build_ssl_context()) as resp:
            final_url = str(resp.geturl() or "").strip()
    except Exception:
        return None

    marker = "/releases/tag/"
    if marker not in final_url:
        return None
    latest_tag = final_url.split(marker, 1)[1].split("?", 1)[0].split("#", 1)[0].strip("/")
    if not latest_tag:
        return None

    available = parse_semver(latest_tag) > parse_semver(current_version)
    asset_name = (
        "GalleryGrabber-windows-x86_64.zip"
        if sys.platform == "win32"
        else "GalleryGrabber-x86_64.AppImage"
    )
    return UpdateInfo(
        available=available,
        current_version=current_version,
        latest_version=latest_tag,
        release_notes="",
        release_url=f"https://github.com/{clean_repo}/releases/tag/{latest_tag}",
        error="",
        asset_url=f"https://github.com/{clean_repo}/releases/download/{latest_tag}/{asset_name}",
        asset_name=asset_name,
    )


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
        if exc.code == 403:
            web_info = _check_web_latest_release_fallback(clean_repo, current_version, timeout=timeout)
            if web_info is not None:
                return web_info
        if exc.code in (401, 403, 404):
            git_info = _check_git_upstream_updates(root, current_version, clean_repo)
            if git_info is not None:
                return git_info
        if exc.code == 404:
            msg = "Nenhuma release publicada encontrada neste repositório."
        elif exc.code == 403:
            msg = "Limite temporário da API do GitHub atingido (HTTP 403). Tente novamente em alguns minutos."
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


def download_release_asset(
    asset_url: str,
    dest_path: Path,
    token: str = "",
    on_progress=None,
    cancel_check=None,
    timeout: float = 30.0,
) -> Path:
    """Streams a GitHub release asset to `dest_path` safely via a `.part` temp file."""
    clean_url = str(asset_url or "").strip()
    if not clean_url.startswith("https://github.com/"):
        raise ValueError("URL de download inválida: somente https://github.com/ é permitido.")

    target = Path(dest_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    part_path = target.with_name(target.name + ".part")

    headers = {
        "Accept": "application/octet-stream",
        "User-Agent": f"GalleryGrabber/{__version__}",
    }
    clean_token = str(token or "").strip()
    if clean_token:
        headers["Authorization"] = f"Bearer {clean_token}"
    req = urllib.request.Request(clean_url, headers=headers)

    downloaded = 0
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_build_ssl_context()) as resp:
            try:
                total_hdr = resp.headers.get("Content-Length") if resp.headers else None
                total_bytes = int(total_hdr) if total_hdr else 0
            except (TypeError, ValueError):
                total_bytes = 0

            with open(part_path, "wb") as out:
                while True:
                    if cancel_check is not None and cancel_check():
                        raise InterruptedError("Atualização cancelada pelo usuário.")
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    out.write(chunk)
                    downloaded += len(chunk)
                    if on_progress is not None:
                        on_progress(downloaded, total_bytes)

        if cancel_check is not None and cancel_check():
            raise InterruptedError("Atualização cancelada pelo usuário.")

        os.replace(part_path, target)
        return target
    except Exception:
        part_path.unlink(missing_ok=True)
        raise


def _safe_extract_zip(zip_path: Path, target_dir: Path) -> Path:
    """Extracts a release ZIP while rejecting zip-slip traversal paths."""
    root = Path(target_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            member_name = info.filename
            if not member_name or member_name.endswith("/"):
                if member_name:
                    dir_dest = validate_path_containment(root / member_name, root)
                    dir_dest.mkdir(parents=True, exist_ok=True)
                continue
            dest = validate_path_containment(root / member_name, root)
            dest.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, open(dest, "wb") as dst:
                shutil.copyfileobj(src, dst)

    for exe_cand in root.rglob("GalleryGrabber.exe"):
        if exe_cand.is_file():
            return exe_cand.parent
    return root


def _write_windows_update_script(
    source_dir: Path,
    install_dir: Path,
    exe_path: Path,
    pid: int,
    staging_root: Path,
) -> Path:
    """Creates a PowerShell helper script to swap frozen Windows files once the app exits."""
    script_path = staging_root / "apply_update.ps1"

    def _ps_quote(value: Path | str) -> str:
        return "'" + str(value).replace("'", "''") + "'"

    script_content = (
        f"$parentPid = {int(pid)}\n"
        f"$sourceDir = {_ps_quote(source_dir)}\n"
        f"$installDir = {_ps_quote(install_dir)}\n"
        f"$exePath = {_ps_quote(exe_path)}\n"
        f"$stagingRoot = {_ps_quote(staging_root)}\n"
        "Wait-Process -Id $parentPid -Timeout 30 -ErrorAction SilentlyContinue\n"
        "Start-Sleep -Milliseconds 600\n"
        "$copied = $false\n"
        "for ($i = 0; $i -lt 8; $i++) {\n"
        "    & robocopy $sourceDir $installDir /E /IS /IT /R:3 /W:1 /NFL /NDL /NJH /NJS /NP | Out-Null\n"
        "    if ($LASTEXITCODE -lt 8) {\n"
        "        $copied = $true\n"
        "        break\n"
        "    }\n"
        "    Start-Sleep -Milliseconds 700\n"
        "}\n"
        "if (-not $copied) {\n"
        "    Copy-Item -Path (Join-Path $sourceDir '*') -Destination $installDir -Recurse -Force -ErrorAction SilentlyContinue\n"
        "}\n"
        "Start-Process -FilePath $exePath -WorkingDirectory $installDir\n"
        "Start-Sleep -Seconds 1\n"
        "Remove-Item -LiteralPath $stagingRoot -Recurse -Force -ErrorAction SilentlyContinue\n"
    )
    script_path.write_text(script_content, encoding="utf-8-sig")
    return script_path


def install_update(
    info: UpdateInfo,
    token: str = "",
    on_progress=None,
    cancel_check=None,
    app_root: Path | None = None,
) -> tuple[bool, str, dict | None]:
    """
    Downloads and installs an update in-app (git pull, Linux AppImage atomic replace,
    or staged Windows ZIP swap on restart).
    """
    def _emit(done: int, total: int, text: str) -> None:
        if on_progress is not None:
            on_progress(done, total, text)

    if is_git_checkout(app_root):
        _emit(0, 0, "Atualizando repositório via git pull --ff-only...")
        ok, msg = apply_git_update(app_root)
        restart_info = {"kind": "git", "cmd": [sys.executable, "-m", "gallery_grabber"]} if ok else None
        return ok, msg, restart_info

    asset_url = str(getattr(info, "asset_url", "") or "").strip()
    if not asset_url.startswith("https://github.com/"):
        return False, "Arquivo de atualização não encontrado nesta release.", None

    # Linux AppImage self-update
    appimage_env = str(os.environ.get("APPIMAGE") or "").strip()
    if appimage_env and Path(appimage_env).is_file():
        current_appimage = Path(appimage_env)
        staged = current_appimage.with_name(current_appimage.name + ".new")
        try:
            _emit(0, 0, f"Baixando {info.asset_name or 'AppImage'}...")
            download_release_asset(
                asset_url,
                staged,
                token=token,
                on_progress=lambda d, t: _emit(d, t, "Baixando atualização..."),
                cancel_check=cancel_check,
            )
            os.chmod(staged, 0o755)
            os.replace(staged, current_appimage)
            return True, "Atualização instalada com sucesso!", {"kind": "appimage", "cmd": [str(current_appimage)]}
        except InterruptedError as exc:
            staged.unlink(missing_ok=True)
            return False, str(exc), None
        except Exception as exc:
            staged.unlink(missing_ok=True)
            return False, f"Falha ao instalar AppImage: {exc}", None

    # Windows frozen self-update via staging ZIP + apply_update.ps1
    if sys.platform == "win32" and getattr(sys, "frozen", False):
        staging_root = Path(tempfile.gettempdir()) / f"GalleryGrabber_update_{os.getpid()}"
        try:
            shutil.rmtree(staging_root, ignore_errors=True)
            staging_root.mkdir(parents=True, exist_ok=True)
            zip_dest = staging_root / (info.asset_name or "update.zip")
            _emit(0, 0, f"Baixando {info.asset_name or 'atualização'}...")
            download_release_asset(
                asset_url,
                zip_dest,
                token=token,
                on_progress=lambda d, t: _emit(d, t, "Baixando atualização..."),
                cancel_check=cancel_check,
            )
            _emit(0, 0, "Extraindo arquivos da atualização...")
            extract_dir = staging_root / "extracted"
            source_dir = _safe_extract_zip(zip_dest, extract_dir)
            exe_path = Path(sys.executable).resolve()
            script_path = _write_windows_update_script(
                source_dir=source_dir,
                install_dir=exe_path.parent,
                exe_path=exe_path,
                pid=os.getpid(),
                staging_root=staging_root,
            )
            return (
                True,
                "Atualização pronta para instalar ao reiniciar!",
                {"kind": "windows_script", "script": str(script_path)},
            )
        except InterruptedError as exc:
            shutil.rmtree(staging_root, ignore_errors=True)
            return False, str(exc), None
        except Exception as exc:
            shutil.rmtree(staging_root, ignore_errors=True)
            return False, f"Falha ao preparar atualização no Windows: {exc}", None

    return False, "Não foi possível instalar automaticamente neste formato. Baixe pela página da Release.", None


def trigger_app_restart(restart_info: dict | None) -> bool:
    """Launches the newly updated application instance (or Windows swap helper)."""
    if not isinstance(restart_info, dict):
        return False
    kind = restart_info.get("kind")
    try:
        if kind == "windows_script":
            script = str(restart_info.get("script") or "").strip()
            if not script:
                return False
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) | getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
            )
            subprocess.Popen(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-WindowStyle",
                    "Hidden",
                    "-File",
                    script,
                ],
                creationflags=flags,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
            )
            return True
        cmd = restart_info.get("cmd")
        if isinstance(cmd, list) and cmd:
            subprocess.Popen(cmd, start_new_session=True, close_fds=True, **_no_window_kwargs())
            return True
    except Exception:
        return False
    return False


class UpdateInstallWorker(QtCore.QThread):
    """Downloads and prepares/installs the release update off the UI thread."""

    progress = QtCore.Signal(int, int, str)
    completed = QtCore.Signal(bool, str, object)

    def __init__(self, info: UpdateInfo, token: str = "", app_root: Path | None = None, parent=None):
        super().__init__(parent)
        self._info = info
        self._token = token
        self._app_root = app_root
        self._cancelled = False

    def request_cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        ok, msg, restart_info = install_update(
            self._info,
            token=self._token,
            on_progress=lambda d, t, txt: self.progress.emit(int(d), int(t), str(txt)),
            cancel_check=lambda: self._cancelled,
            app_root=self._app_root,
        )
        self.completed.emit(ok, msg, restart_info)

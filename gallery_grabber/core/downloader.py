"""
gallery-dl background download engine for GalleryGrabber.
Executes gallery-dl safely via QProcess (shell=False) with real-time streaming logs,
per-link status health tracking, automatic name collision prevention, and SQLite indexing.
"""

from pathlib import Path
from datetime import datetime
import json
import os
import re
import shutil
import sys
import subprocess
import urllib.parse
from PySide6 import QtCore

from gallery_grabber.core.folder import GalleryFolder
from gallery_grabber.core.database import compute_partial_hash, get_media_type
from gallery_grabber.core.gdl_bootstrap import (
    FILENAME_FORMAT_STRING,
    GDL_BOOTSTRAP_CODE,
    GG_TAGS_PREFIX,
    expand_twitter_urls_with_categories,
    get_directory_format_for_mode,
    get_gdl_subprocess_prefix,
    is_twitter_account_url,
    normalize_source_url,
)
from gallery_grabber.core.security import sanitize_filename, sanitize_folder_name, validate_path_containment

# Set of disallowed characters that could be abused for command / shell injection
# Parentheses are allowed (valid in RFC 3986 / Danbooru tag URLs); '$' still blocks $(...)
FORBIDDEN_SHELL_CHARS = set(";|`$<>\"'\\{} \t\r\n")


def validate_url(url: str) -> str:
    """
    Validates that a URL is a clean http/https URL.
    Allows '&' strictly as a query/fragment parameter separator while rejecting
    '&&', shell metacharacters, whitespace, and '&' inside netloc/path.
    """
    if not isinstance(url, str):
        raise ValueError("URL deve ser uma string.")

    cleaned = url.strip()
    if not cleaned:
        raise ValueError("URL não pode ser vazia.")

    if not (cleaned.startswith("http://") or cleaned.startswith("https://")):
        raise ValueError("URL deve começar com http:// ou https://.")

    if any(c in cleaned for c in FORBIDDEN_SHELL_CHARS) or "&&" in cleaned:
        raise ValueError(f"URL contém caracteres inválidos ou inseguros: {cleaned}")

    parsed = urllib.parse.urlsplit(cleaned)
    if not parsed.netloc or "&" in parsed.netloc or "&" in parsed.path:
        raise ValueError(f"URL contém caracteres inválidos ou inseguros: {cleaned}")

    return cleaned


def get_gallery_dl_version() -> str:
    """
    Returns the installed gallery-dl version string without spawning a frozen GUI window.
    """
    try:
        import gallery_dl.version as gdl_ver

        ver = str(getattr(gdl_ver, "__version__", "") or "").strip()
        if ver:
            return ver
    except Exception:
        pass
    if getattr(sys, "frozen", False):
        return "Indisponível (empacotado)"
    try:
        run_kwargs: dict = {
            "env": os.environ,
            "capture_output": True,
            "text": True,
            "check": True,
        }
        if sys.platform == "win32":
            run_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        res = subprocess.run(
            [sys.executable, "-m", "gallery_dl", "--version"],
            **run_kwargs,
        )
        return res.stdout.strip()
    except Exception as e:
        return f"Indisponível ({e})"


def _sanitize_qprocess_ld_library_path(q_env: QtCore.QProcessEnvironment) -> None:
    """Removes bundled PySide6/shiboken6 directories from LD_LIBRARY_PATH so ffmpeg links against system libs."""
    ld_path = q_env.value("LD_LIBRARY_PATH", "")
    if not ld_path:
        return
    cleaned = [
        p for p in ld_path.split(os.pathsep)
        if p and "PySide6" not in p and "shiboken6" not in p
    ]
    if cleaned:
        q_env.insert("LD_LIBRARY_PATH", os.pathsep.join(cleaned))
    else:
        q_env.remove("LD_LIBRARY_PATH")


def _resolve_ffmpeg_binary() -> str | None:
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        bundled = exe_dir / ("ffmpeg.exe" if sys.platform == "win32" else "ffmpeg")
        if bundled.is_file():
            return str(bundled)
    return shutil.which("ffmpeg")


def build_pixiv_ugoira_args() -> list[str]:
    """Enables Pixiv Ugoira extraction and lossless-color MP4 conversion when ffmpeg is available."""
    ffmpeg_bin = _resolve_ffmpeg_binary()
    if not ffmpeg_bin:
        return []
    postprocessors = [
        {
            "name": "ugoira",
            "extension": "mp4",
            "ffmpeg-location": ffmpeg_bin,
            "ffmpeg-args": ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart"],
            "libx264-prevent-odd": True,
            "keep-files": False,
        }
    ]
    return [
        "-o",
        "extractor.pixiv.ugoira=true",
        "-o",
        f"extractor.pixiv.postprocessors={json.dumps(postprocessors, ensure_ascii=False)}",
    ]


class GalleryDLDownloader(QtCore.QObject):
    """
    Non-blocking download worker using QProcess.
    Streams logs in real time, processes URLs sequentially, and indexes downloaded files in SQLite.
    """
    log_received = QtCore.Signal(str)              # text line for CMD console
    url_started = QtCore.Signal(str)               # current url being synced
    url_finished = QtCore.Signal(str, bool, str)   # url, success, error_message
    file_downloaded = QtCore.Signal(dict)          # media_item dict
    status_changed = QtCore.Signal(str)            # status text (e.g. "Baixando 1/3...")
    download_finished = QtCore.Signal(bool, int)   # success, total_downloaded_count

    def __init__(self, parent=None):
        super().__init__(parent)
        self.process: QtCore.QProcess | None = None
        self.current_folder: GalleryFolder | None = None
        self.queue: list[str] = []
        self.current_url: str = ""
        self.downloaded_count = 0
        self.is_cancelling = False
        self.current_url_errors: list[str] = []
        self.batch_file: Path | None = None
        self.cookies_file: Path | None = None
        self.pixiv_auth_file: Path | None = None
        self.global_excluded_tags: list[str] = []
        self._stdout_buffer: str = ""
        self._stderr_buffer: str = ""
        self._url_subdir_map: dict[str, str] = {}
        self._url_source_map: dict[str, str] = {}
        self._last_indexed_path_map: dict[Path, Path] = {}

    def is_running(self) -> bool:
        return self.process is not None and self.process.state() != QtCore.QProcess.ProcessState.NotRunning

    def start_download(
        self,
        folder: GalleryFolder,
        urls: list[str] | None = None,
        cookies_file: Path | None = None,
        pixiv_auth_file: Path | None = None,
        extra_args: list[str] | None = None,
        batch_mode: bool = False,
        selected_items: list[dict] | None = None,
        global_excluded_tags: list[str] | None = None,
    ) -> None:
        """
        Starts downloading a list of URLs (or all folder.sources) into folder.path.
        When batch_mode=True, URLs are passed in a single gallery-dl process via --input-file.
        """
        if self.is_running():
            self.log_received.emit("[Aviso] Um download já está em execução.")
            return

        self.current_folder = folder
        self.downloaded_count = 0
        self.is_cancelling = False
        self.pending_selected_items = list(selected_items) if selected_items else []
        self.global_excluded_tags = list(global_excluded_tags or [])

        if urls is None:
            if hasattr(folder, "get_active_source_urls"):
                raw_urls = folder.get_active_source_urls()
            else:
                raw_urls = [s.get("url", "") for s in folder.sources]
        else:
            raw_urls = urls

        # Validate URLs
        valid_urls = []
        for u in raw_urls:
            try:
                valid_urls.append(validate_url(u))
            except ValueError as e:
                self.log_received.emit(f"[gallery-dl][erro] Ignorando URL inválida: {e}")

        if not valid_urls:
            self.log_received.emit("[gallery-dl] Nenhum link válido para baixar.")
            self.download_finished.emit(False, 0)
            return

        self.cookies_file = cookies_file
        self.pixiv_auth_file = pixiv_auth_file
        self.extra_args = extra_args or []

        self._url_subdir_map.clear()
        self._url_source_map.clear()
        self._last_indexed_path_map.clear()

        if batch_mode:
            batch_dir = folder.path / ".gallery"
            batch_dir.mkdir(parents=True, exist_ok=True)
            self.batch_file = batch_dir / "batch_urls.txt"
            batch_text = "\n".join(normalize_source_url(u) for u in valid_urls)
            fd = os.open(str(self.batch_file), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as bf:
                bf.write(batch_text)
            os.chmod(self.batch_file, 0o600)
            self.queue = ["__batch__"]
            self.log_received.emit(f"=== Iniciando download em lote de {len(valid_urls)} item(ns) para '{folder.title}' ===")
        else:
            self.batch_file = None
            expanded_urls: list[str] = []
            for raw_u in valid_urls:
                pairs = expand_twitter_urls_with_categories(
                    [raw_u],
                    mode=folder.twitter_download_mode,
                    categories=folder.twitter_categories,
                    organize_by_category=folder.twitter_organize_by_category,
                )
                for cat_url, sub_dir in pairs:
                    if cat_url not in expanded_urls:
                        expanded_urls.append(cat_url)
                    self._url_subdir_map[cat_url] = sub_dir
                    self._url_source_map[cat_url] = raw_u
            self.queue = expanded_urls
            self.log_received.emit(f"=== Iniciando download de {len(expanded_urls)} link(s) para '{folder.title}' ===")

        self.process_next_url()

    def process_next_url(self) -> None:
        """
        Pops the next URL from queue and launches a gallery-dl process for it.
        """
        if not self.queue or self.is_cancelling or not self.current_folder:
            self.finish_all(success=not self.is_cancelling)
            return

        self.current_url = self.queue.pop(0)
        self.current_url_errors = []
        self._stdout_buffer = ""
        self._stderr_buffer = ""
        source_key = self._url_source_map.get(self.current_url, self.current_url)
        self.url_started.emit(source_key)
        self.status_changed.emit(f"Baixando: {self.current_url}")
        self.log_received.emit(f"\n>>> Conectando a {self.current_url}...")

        # Setup QProcess
        self.process = QtCore.QProcess(self)
        self.process.setProcessChannelMode(QtCore.QProcess.ProcessChannelMode.SeparateChannels)

        # Inherit current python environment (scrubbing PySide6/shiboken6 from LD_LIBRARY_PATH for ffmpeg)
        q_env = QtCore.QProcessEnvironment.systemEnvironment()
        _sanitize_qprocess_ld_library_path(q_env)
        if hasattr(self.current_folder, "get_effective_excluded_tags"):
            excluded = self.current_folder.get_effective_excluded_tags(self.global_excluded_tags)
        else:
            excluded = getattr(self.current_folder, "excluded_tags", None) or []
        if excluded:
            q_env.insert("GG_EXCLUDED_TAGS", json.dumps(excluded, ensure_ascii=False))
        else:
            q_env.remove("GG_EXCLUDED_TAGS")
        required = getattr(self.current_folder, "required_tags", None) or []
        if required:
            q_env.insert("GG_REQUIRED_TAGS", json.dumps(required, ensure_ascii=False))
        else:
            q_env.remove("GG_REQUIRED_TAGS")
        if not self.batch_file and getattr(self.current_folder, "db_path", None):
            q_env.insert("GG_FOLDER_DB_PATH", str(self.current_folder.db_path))
        else:
            q_env.remove("GG_FOLDER_DB_PATH")
        self.process.setProcessEnvironment(q_env)

        # Build gallery-dl command line arguments (without shell, strictly argv list)
        target_subdir = self._url_subdir_map.get(self.current_url, "")
        target_base_dir = (
            self.current_folder.path / target_subdir if target_subdir else self.current_folder.path
        )
        if target_subdir:
            validate_path_containment(target_base_dir, self.current_folder.path)
            target_base_dir.mkdir(parents=True, exist_ok=True)

        if target_subdir:
            dir_fmt = None
        elif (
            self.current_folder.twitter_organize_by_category
            and is_twitter_account_url(self.current_url)
        ):
            dir_fmt = ["{_gg_twitter_cat_dir:?//}"]
        else:
            dir_fmt = get_directory_format_for_mode(self.current_folder.organization_mode)
        if dir_fmt is None:
            dir_args = ["-D", str(target_base_dir)]
        else:
            dir_args = [
                "-d", str(target_base_dir),
                "-o", f"directory={json.dumps(dir_fmt, ensure_ascii=False)}",
            ]

        args = [
            *get_gdl_subprocess_prefix(),
            *dir_args,
            "-f", FILENAME_FORMAT_STRING,
            "-o", "cookies-update=false",
            "-o", "extractor.pixiv.tags=original",
            *build_pixiv_ugoira_args(),
            "--windows-filenames",
            "--no-input"
        ]

        if self.cookies_file and self.cookies_file.is_file():
            args.extend(["--cookies", str(self.cookies_file)])

        if self.pixiv_auth_file and self.pixiv_auth_file.is_file():
            args.extend(["--config", str(self.pixiv_auth_file)])

        if self.extra_args:
            args.extend(self.extra_args)

        if self.batch_file and self.batch_file.is_file():
            args.extend(["--input-file", str(self.batch_file)])
        else:
            args.append(normalize_source_url(self.current_url))

        self.process.readyReadStandardOutput.connect(self._on_stdout)
        self.process.readyReadStandardError.connect(self._on_stderr)
        self.process.finished.connect(self._on_process_finished)

        # Launch python with gallery_dl module directly without shell
        self.process.start(sys.executable, args)

    def _pop_matching_selected_item(self, file_path: Path) -> dict | None:
        pending = getattr(self, "pending_selected_items", None)
        if not pending:
            return None

        fname = file_path.name
        fstem = file_path.stem

        for idx, it in enumerate(pending):
            raw_target = it.get("filename") or ""
            if raw_target and sanitize_filename(raw_target) == fname:
                return pending.pop(idx)

        for idx, it in enumerate(pending):
            u = it.get("url") or ""
            if not u:
                continue
            url_name = Path(urllib.parse.urlsplit(u).path).name
            url_stem = Path(url_name).stem if url_name else ""
            if (url_name and url_name == fname) or (url_stem and url_stem in fstem):
                return pending.pop(idx)

        return pending.pop(0)

    def _drop_skipped_selected_item(self, skipped_path_line: str) -> None:
        pending = getattr(self, "pending_selected_items", None)
        if not pending:
            return
        skipped_name = Path(skipped_path_line[1:].strip()).name
        if not skipped_name:
            return
        for idx, it in enumerate(pending):
            raw_target = it.get("filename") or ""
            u = it.get("url") or ""
            url_name = Path(urllib.parse.urlsplit(u).path).name if u else ""
            if (raw_target and sanitize_filename(raw_target) == skipped_name) or (url_name and url_name == skipped_name):
                pending.pop(idx)
                return

    def _drop_failed_selected_item(self, err_line: str) -> None:
        pending = getattr(self, "pending_selected_items", None)
        if not pending:
            return
        for idx, it in enumerate(pending):
            u = it.get("url") or ""
            if u and (u in err_line or normalize_source_url(u) in err_line):
                pending.pop(idx)
                return

    def _on_stdout(self, flush: bool = False) -> None:
        if self.process is not None and hasattr(self.process, "readAllStandardOutput"):
            chunk = self.process.readAllStandardOutput().data().decode("utf-8", errors="replace")
            if chunk:
                self._stdout_buffer += chunk

        if flush:
            raw_lines = self._stdout_buffer.splitlines()
            self._stdout_buffer = ""
        else:
            if "\n" not in self._stdout_buffer and "\r" not in self._stdout_buffer:
                return
            parts = self._stdout_buffer.splitlines(keepends=True)
            if parts and not parts[-1].endswith(("\n", "\r")):
                self._stdout_buffer = parts.pop()
            else:
                self._stdout_buffer = ""
            raw_lines = [p.rstrip("\r\n") for p in parts]

        lines = raw_lines

        for raw_line in lines:
            line = raw_line.strip()
            if not line:
                continue

            if line.startswith(GG_TAGS_PREFIX):
                self._handle_tags_marker(line[len(GG_TAGS_PREFIX):])
                continue

            if line.startswith("#"):
                clean_msg = line.lstrip("#").strip()
                self.log_received.emit(f"[Já existe] {clean_msg}" if clean_msg else line)
                self._drop_skipped_selected_item(line)
                continue

            self.log_received.emit(line)

            # Check if line corresponds to a downloaded file
            # Format: gallery-dl stdout prints the file path on success
            potential_file = Path(line).resolve()
            if potential_file.is_file() and self.current_folder:
                try:
                    orig_resolved = potential_file
                    validate_path_containment(potential_file, self.current_folder.path)
                    src_url = self.current_url

                    # If downloading from selection dialog with metadata
                    meta = self._pop_matching_selected_item(potential_file)
                    if meta is not None:
                        target_dir = potential_file.parent
                        raw_subdir = str(meta.get("target_subdir") or "").strip()
                        if raw_subdir:
                            if "/" in raw_subdir or "\\" in raw_subdir or ".." in raw_subdir:
                                self.log_received.emit(
                                    f"[Downloader][aviso] Subpasta de destino insegura ignorada: {raw_subdir}"
                                )
                            else:
                                safe_subdir = sanitize_folder_name(raw_subdir)
                                candidate_dir = (self.current_folder.path / safe_subdir).resolve()
                                validate_path_containment(candidate_dir, self.current_folder.path)
                                candidate_dir.mkdir(parents=True, exist_ok=True)
                                target_dir = candidate_dir

                        final_name = potential_file.name
                        raw_target = str(meta.get("filename") or "")
                        has_traversal = (
                            not raw_target
                            or "/" in raw_target
                            or "\\" in raw_target
                            or ".." in raw_target
                        )
                        if raw_target and has_traversal:
                            self.log_received.emit(
                                f"[Downloader][aviso] Nome de destino inseguro ignorado: {raw_target}"
                            )
                        elif raw_target:
                            target_name = sanitize_filename(raw_target)
                            if target_name:
                                if (
                                    target_name.lower().endswith(".zip")
                                    and potential_file.suffix.lower() != ".zip"
                                ):
                                    target_name = f"{Path(target_name).stem}{potential_file.suffix}"
                                final_name = target_name

                        target_file = (target_dir / final_name).resolve()
                        validate_path_containment(target_file, self.current_folder.path)
                        if target_file != potential_file:
                            if target_file.exists() and target_dir != potential_file.parent:
                                idx = 1
                                while True:
                                    alt_file = (
                                        target_dir / f"{target_file.stem}_{idx}{target_file.suffix}"
                                    ).resolve()
                                    validate_path_containment(alt_file, self.current_folder.path)
                                    if not alt_file.exists():
                                        target_file = alt_file
                                        break
                                    idx += 1
                            if not target_file.exists():
                                potential_file.rename(target_file)
                                potential_file = target_file
                                self._last_indexed_path_map[orig_resolved] = target_file
                        src_url = meta.get("url") or meta.get("source_url") or self.current_url

                    item = self._index_downloaded_file(potential_file, source_url=src_url)
                    if item:
                        if meta is not None and meta.get("tags"):
                            merged = self.current_folder.db.add_tags(item["archive_key"], meta["tags"])
                            item["tags"] = ",".join(merged)
                        self.downloaded_count += 1
                        self.file_downloaded.emit(item)
                except Exception as e:
                    print(f"[Downloader] Erro ao indexar arquivo {line}: {e}")

    def _handle_tags_marker(self, raw_json: str) -> None:
        if not self.current_folder:
            return
        try:
            payload = json.loads(raw_json)
            if not isinstance(payload, dict):
                return
            raw_path = str(payload.get("path") or "").strip()
            tags = payload.get("tags")
            if not raw_path or not isinstance(tags, list) or not tags:
                return

            resolved = Path(raw_path).resolve()
            resolved = self._last_indexed_path_map.get(resolved, resolved)
            validate_path_containment(resolved, self.current_folder.path)
            rel_path = resolved.relative_to(self.current_folder.path).as_posix()

            row = (
                self.current_folder.db.get_item_by_path(rel_path)
                or self.current_folder.db.get_item_by_filename(resolved.name)
            )
            if row is not None:
                self.current_folder.db.add_tags(row["archive_key"], tags)
        except Exception as exc:
            self.log_received.emit(f"[Downloader][aviso] Falha ao salvar tags do item: {exc}")

    def _on_stderr(self, flush: bool = False) -> None:
        if self.process is not None and hasattr(self.process, "readAllStandardError"):
            chunk = self.process.readAllStandardError().data().decode("utf-8", errors="replace")
            if chunk:
                self._stderr_buffer += chunk

        if flush:
            lines = self._stderr_buffer.splitlines()
            self._stderr_buffer = ""
        else:
            if "\n" not in self._stderr_buffer and "\r" not in self._stderr_buffer:
                return
            parts = self._stderr_buffer.splitlines(keepends=True)
            if parts and not parts[-1].endswith(("\n", "\r")):
                self._stderr_buffer = parts.pop()
            else:
                self._stderr_buffer = ""
            lines = [p.rstrip("\r\n") for p in parts]

        for raw_line in lines:
            line = raw_line.strip()
            if not line:
                continue

            self.log_received.emit(f"[CMD] {line}")
            if "[error]" in line.lower() or "error:" in line.lower():
                self.current_url_errors.append(line)
                self._drop_failed_selected_item(line)

    def _on_process_finished(self, exit_code: int, exit_status: QtCore.QProcess.ExitStatus) -> None:
        self._on_stdout(flush=True)
        self._on_stderr(flush=True)
        was_cancelled = self.is_cancelling
        success = (exit_code == 0) and not was_cancelled
        error_msg = "; ".join(self.current_url_errors) if self.current_url_errors else ("Cancelado" if was_cancelled else "")
        detail_err = error_msg or f"Código de saída {exit_code}"

        # Update link status in folder configuration
        source_key = self._url_source_map.get(self.current_url, self.current_url)
        if self.current_folder:
            for s in self.current_folder.sources:
                if s["url"] == source_key:
                    if was_cancelled:
                        s["status"] = "PARTIAL"
                        s["last_error"] = ""
                        s["full_sync_completed"] = False
                    elif success and not self.batch_file:
                        s["status"] = "OK"
                        s["last_error"] = ""
                        s["full_sync_completed"] = True
                    else:
                        s["status"] = "ERROR"
                        s["last_error"] = detail_err[:400]
                        s.setdefault("full_sync_completed", False)
                    s["last_checked"] = datetime.now().isoformat()
            self.current_folder.save_config()

        self.url_finished.emit(source_key, success, "PARTIAL" if was_cancelled else error_msg)

        if success:
            self.log_received.emit(f"✓ Link {self.current_url} concluído com sucesso.")
        elif was_cancelled:
            self.log_received.emit(f"⏸ Link {self.current_url} interrompido parcialmente (verificação continuará completa).")
        else:
            self.log_received.emit(f"✗ Link {self.current_url} finalizou com código {exit_code}: {error_msg}")

        # Continue with next URL in queue
        if not self.is_cancelling and self.queue:
            self.process_next_url()
        else:
            self.finish_all(success=not self.is_cancelling)

    def _index_downloaded_file(self, file_path: Path, source_url: str = "") -> dict | None:
        """
        Indexes a newly downloaded file into SQLite (.gallery/db.sqlite3).
        """
        if not self.current_folder:
            return None

        rel_path = file_path.relative_to(self.current_folder.path).as_posix()
        p_hash = compute_partial_hash(file_path)
        size = file_path.stat().st_size
        ext = file_path.suffix.lower()

        # Archive key includes relative path so identical files across subfolders stay distinct
        archive_key = f"dl_{p_hash[:16]}_{rel_path}"
        final_source_url = source_url or self.current_url

        self.current_folder.db.add_or_update_item(
            archive_key=archive_key,
            filename=file_path.name,
            relative_path=rel_path,
            extension=ext,
            media_type=get_media_type(ext),
            file_size=size,
            hash_partial=p_hash,
            source_url=final_source_url,
            status="PRESENT",
            is_seen=0
        )

        item = self.current_folder.db.get_item_by_key(archive_key)
        return dict(item) if item else None

    def stop(self) -> None:
        """
        Cancels the active download gracefully.
        """
        if not self.is_running():
            return

        self.is_cancelling = True
        self.queue.clear()
        self.log_received.emit("[Downloader] Interrompendo download...")

        if self.process:
            self.process.terminate()
            if not self.process.waitForFinished(400):
                self.process.kill()
                self.process.waitForFinished(200)

    def finish_all(self, success: bool) -> None:
        if self.batch_file:
            try:
                self.batch_file.unlink(missing_ok=True)
            except Exception:
                pass
            self.batch_file = None
        self.status_changed.emit("Ocioso")
        self.log_received.emit(f"\n=== Sincronização concluída. Total de novos arquivos baixados: {self.downloaded_count} ===")
        self.download_finished.emit(success, self.downloaded_count)

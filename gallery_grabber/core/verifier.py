"""
Verification and Scanning Engine for GalleryGrabber.
Provides:
- "Verificar Conteúdos Novos" (with Early Abort, ignoring PRESENT & IGNORED_OR_DELETED);
- "Reescanear Toda a Pasta (Baixar Faltantes)" (with disk synchronization and detection of MISSING/DELETED);
- Live streaming progress and graceful "Parar e Ver Resultados" control.
"""

from datetime import datetime
import json
from pathlib import Path
import sys
from PySide6 import QtCore

from gallery_dl import formatter, path as gdl_path, util
from gallery_grabber.core.folder import GalleryFolder
from gallery_grabber.core.database import normalize_tags
from gallery_grabber.core.downloader import validate_url
from gallery_grabber.core.gdl_bootstrap import (
    FILENAME_FORMAT_STRING,
    GDL_BOOTSTRAP_CODE,
    expand_twitter_urls_with_categories,
    get_gdl_subprocess_prefix,
    get_twitter_category_folder,
    normalize_source_url,
)
from gallery_grabber.core.security import sanitize_filename, sanitize_folder_name
from gallery_grabber.core.tags import (
    evaluate_tag_filters,
    extract_tags_from_metadata,
    is_english_or_latin_tag,
)

GALLERY_DL_VERIFIER_BOOTSTRAP = GDL_BOOTSTRAP_CODE


class GalleryDLVerifier(QtCore.QObject):
    """
    QProcess-based verification worker that extracts remote gallery metadata
    using gallery-dl --resolve-json (-J) with child DataJob stdout forwarding.
    """
    log_received = QtCore.Signal(str)
    progress_updated = QtCore.Signal(int, str)       # found_count, status_message
    item_found = QtCore.Signal(dict)                 # found_item
    scan_finished = QtCore.Signal(list, bool)        # found_items_list, was_stopped_early

    def __init__(self, parent=None):
        super().__init__(parent)
        self.process: QtCore.QProcess | None = None
        self.folder: GalleryFolder | None = None
        self.mode: str = "check_new"  # "check_new" or "rescan_missing"
        self.queue: list[str] = []
        self.current_url: str = ""
        self.found_items: list[dict] = []
        self.found_keys: set[str] = set()
        self.is_cancelling: bool = False
        self.early_abort_threshold: int = 5
        self.consecutive_known: int = 0
        self.cookies_file: Path | None = None
        self.pixiv_auth_file: Path | None = None
        self.global_excluded_tags: list[str] = []
        self._stdout_buffer: str = ""
        self._is_active: bool = False
        self._visited_urls: set[str] = set()
        self._parent_url_map: dict[str, str] = {}
        self._url_subdir_map: dict[str, str] = {}
        self._found_count_by_root: dict[str, int] = {}
        self._current_url_early_aborted: bool = False

        try:
            self._formatter = formatter.parse(FILENAME_FORMAT_STRING, util.NONE)
        except Exception:
            self._formatter = None

    def is_running(self) -> bool:
        return self.process is not None and self.process.state() != QtCore.QProcess.ProcessState.NotRunning

    def start_scan(
        self,
        folder: GalleryFolder,
        mode: str = "check_new",
        urls: list[str] | None = None,
        cookies_file: Path | None = None,
        pixiv_auth_file: Path | None = None,
        early_abort_threshold: int = 5,
        global_excluded_tags: list[str] | None = None,
    ) -> None:
        """
        Starts scanning/verifying the folder sources.
        mode="check_new": Early abort upon encountering already downloaded/ignored content.
        mode="rescan_missing": Full scan after syncing physical disk files, identifying missing/deleted items.
        """
        if self.is_running():
            self.log_received.emit("[Aviso] Uma verificação já está em andamento.")
            return

        self.folder = folder
        self.mode = mode
        self.found_items.clear()
        self.found_keys.clear()
        self.is_cancelling = False
        self.early_abort_threshold = early_abort_threshold
        self.consecutive_known = 0
        self.cookies_file = cookies_file
        self.pixiv_auth_file = pixiv_auth_file
        self.global_excluded_tags = list(global_excluded_tags or [])
        self._stdout_buffer = ""
        self._is_active = True
        self._visited_urls.clear()
        self._parent_url_map.clear()
        self._url_subdir_map.clear()
        self._found_count_by_root.clear()
        self._current_url_early_aborted = False

        # In rescan/sync_tags modes, first synchronize physical disk files so moved files are recognized
        if self.mode in ("rescan_missing", "sync_tags"):
            self.log_received.emit(">>> Sincronizando arquivos locais antes da varredura...")
            self.folder.db.sync_disk_files(self.folder.path)

        if urls is None:
            if hasattr(folder, "get_active_source_urls"):
                raw_urls = folder.get_active_source_urls()
            else:
                raw_urls = [s.get("url", "") for s in folder.sources]
        else:
            raw_urls = urls

        valid_urls = []
        for u in raw_urls:
            try:
                valid_urls.append(validate_url(u))
            except ValueError as e:
                self.log_received.emit(f"[gallery-dl][erro] Ignorando URL inválida: {e}")

        if not valid_urls:
            self.log_received.emit("[gallery-dl] Nenhum link válido para verificar.")
            self.scan_finished.emit([], False)
            return

        expanded_urls: list[str] = []
        parent_map: dict[str, str] = {}
        root_counts: dict[str, int] = {}
        for raw_u in valid_urls:
            root_counts[raw_u] = 0
            pairs = expand_twitter_urls_with_categories(
                [raw_u],
                mode=folder.twitter_download_mode,
                categories=folder.twitter_categories,
                organize_by_category=folder.twitter_organize_by_category,
            )
            for cat_url, sub_dir in pairs:
                if cat_url not in expanded_urls:
                    expanded_urls.append(cat_url)
                parent_map[cat_url] = raw_u
                if sub_dir:
                    self._url_subdir_map[cat_url] = sub_dir

        self.queue = expanded_urls
        self._parent_url_map = parent_map
        self._found_count_by_root = root_counts
        mode_labels = {
            "check_new": "Verificação de Conteúdos Novos",
            "rescan_missing": "Reescaneamento de Arquivos Faltantes",
            "sync_tags": "Importação de Tags dos Sites",
        }
        mode_label = mode_labels.get(mode, "Verificação")
        self.log_received.emit(f"=== Iniciando {mode_label} ({len(expanded_urls)} link(s)) ===")
        self.progress_updated.emit(0, f"Iniciando {mode_label}...")
        self.process_next_url()

    def _can_early_abort_current_url(self) -> bool:
        """
        Determines whether Early Abort is safe for the current URL.
        Disabled when the source's previous sync was interrupted (PARTIAL) or incomplete.
        """
        if not self.folder:
            return False
        root_url = self._parent_url_map.get(self.current_url, self.current_url)
        for s in self.folder.sources:
            if s.get("url") == root_url:
                return s.get("status") == "OK" and s.get("full_sync_completed", True) is True
        return True

    def process_next_url(self) -> None:
        if not self.queue or self.is_cancelling or not self.folder:
            self.finish_scan()
            return

        self.current_url = self.queue.pop(0)
        self.consecutive_known = 0
        self._current_url_early_aborted = False
        self._visited_urls.add(self.current_url)
        self._stdout_buffer = ""
        remaining_count = len(self.queue) + 1
        self.progress_updated.emit(
            len(self.found_items),
            f"Verificando link: {self.current_url} ({remaining_count} restante(s))..."
        )
        self.log_received.emit(f"\n>>> Verificando {self.current_url}...")

        self.process = QtCore.QProcess(self)
        self.process.setProcessChannelMode(QtCore.QProcess.ProcessChannelMode.SeparateChannels)

        q_env = QtCore.QProcessEnvironment.systemEnvironment()
        self.process.setProcessEnvironment(q_env)

        args = [
            *get_gdl_subprocess_prefix(),
            "-J",
            "-o", "output.jsonl=true",
            "-o", "cookies-update=false",
            "-o", "extractor.pixiv.tags=original",
            "--windows-filenames",
            "--no-input",
            "-f", FILENAME_FORMAT_STRING
        ]

        if self.cookies_file and self.cookies_file.is_file():
            args.extend(["--cookies", str(self.cookies_file)])

        if self.pixiv_auth_file and self.pixiv_auth_file.is_file():
            args.extend(["--config", str(self.pixiv_auth_file)])

        args.append(normalize_source_url(self.current_url))

        self.process.readyReadStandardOutput.connect(self._on_stdout)
        self.process.readyReadStandardError.connect(self._on_stderr)
        self.process.finished.connect(self._on_process_finished)

        self.process.start(sys.executable, args)

    def _on_stdout(self) -> None:
        if not self.process:
            return

        raw_bytes = self.process.readAllStandardOutput().data()
        self._stdout_buffer += raw_bytes.decode("utf-8", errors="replace")

        dec = json.JSONDecoder()
        buf = self._stdout_buffer
        idx = 0
        length = len(buf)

        while idx < length:
            # Skip whitespace and commas
            while idx < length and buf[idx] in " \t\r\n,":
                idx += 1
            if idx >= length:
                break

            # Handle bracket cases
            if buf[idx] == "[":
                # Lookahead past whitespace
                p = idx + 1
                while p < length and buf[p] in " \t\r\n":
                    p += 1
                if p < length and buf[p] in ("[", "{"):
                    # Outer array wrapper (e.g. "[ [3, ..."): skip outer bracket
                    idx = p
                    continue
                elif p < length and buf[p] == "]":
                    # Empty list or end of list
                    idx = p + 1
                    continue
                elif p < length and not (buf[p].isdigit() or buf[p] == "-"):
                    # Bracketed log message like "[gallery-dl][warning]"
                    nl = buf.find("\n", idx)
                    if nl == -1:
                        # Wait for full log line
                        break
                    line = buf[idx:nl].strip()
                    idx = nl + 1
                    if line:
                        self.log_received.emit(line)
                    continue

            # Try to decode JSON object/array
            if buf[idx] in ("[", "{"):
                try:
                    obj, end_idx = dec.raw_decode(buf, idx)
                    idx = end_idx
                    self._handle_decoded_json(obj)
                    continue
                except json.JSONDecodeError:
                    # Incomplete JSON object, wait for more data from stream
                    break
            elif buf[idx] == "]":
                idx += 1
                continue
            else:
                # Regular log line
                nl = buf.find("\n", idx)
                if nl == -1:
                    break
                line = buf[idx:nl].strip()
                idx = nl + 1
                if line and line not in (",", "[", "]"):
                    self.log_received.emit(line)

        self._stdout_buffer = buf[idx:]

    def _handle_decoded_json(self, obj: object) -> None:
        if not isinstance(obj, list):
            return
        if len(obj) >= 3 and obj[0] == message_url_code():
            self._process_remote_item(obj[1], obj[2])
        elif len(obj) >= 2 and obj[0] == message_queue_code():
            queued_url = obj[1]
            if isinstance(queued_url, str):
                try:
                    clean_queued = validate_url(queued_url)
                except ValueError:
                    return
                if clean_queued not in self._visited_urls and clean_queued not in self.queue:
                    root_url = self._parent_url_map.get(self.current_url, self.current_url)
                    self._parent_url_map[clean_queued] = root_url
                    inherited_sub = self._url_subdir_map.get(self.current_url, "")
                    if not inherited_sub and self.folder and self.folder.twitter_organize_by_category:
                        inherited_sub = get_twitter_category_folder(clean_queued)
                    if inherited_sub:
                        self._url_subdir_map[clean_queued] = inherited_sub
                    self.queue.insert(0, clean_queued)
                    self.log_received.emit(f"[Verifier] Seguindo sub-galeria: {clean_queued}")
        elif len(obj) >= 2 and obj[0] == -1 and isinstance(obj[1], dict):
            err_name = obj[1].get("error", "Erro")
            err_msg = obj[1].get("message", "")
            self.log_received.emit(f"[gallery-dl][erro] {err_name}: {err_msg}")

    def _on_stderr(self) -> None:
        if not self.process:
            return
        data = self.process.readAllStandardError().data().decode("utf-8", errors="replace")
        for line in data.splitlines():
            line = line.strip()
            if line:
                self.log_received.emit(f"[CMD] {line}")

    def _derive_filename(self, download_url: str, metadata: dict) -> tuple[str, str]:
        """Derives target filename and normalized extension matching DownloadJob output."""
        ext_map = getattr(gdl_path, "EXTENSION_MAP", {})
        raw_ext = (metadata.get("extension") or "").lower()
        mapped_ext = ext_map.get(raw_ext, raw_ext)
        meta_for_fmt = dict(metadata)
        if mapped_ext:
            meta_for_fmt["extension"] = mapped_ext

        filename = ""
        if self._formatter:
            try:
                fmt_res = self._formatter.format_map(meta_for_fmt)
                if fmt_res:
                    filename = sanitize_filename(fmt_res)
            except Exception:
                filename = ""

        if not filename:
            raw_fn = meta_for_fmt.get("filename", "")
            raw_fmt_ext = meta_for_fmt.get("extension", "")
            filename = sanitize_filename(f"{raw_fn}.{raw_fmt_ext}" if raw_fmt_ext else raw_fn)

        if not filename:
            filename = sanitize_filename(Path(download_url).name or "unnamed_media")

        return filename, mapped_ext

    def _record_found_item(
        self,
        dedup_key: str,
        filename: str,
        download_url: str,
        metadata: dict,
        mapped_ext: str,
        root_source_url: str,
        is_previously_deleted: bool,
        progress_suffix: str,
    ) -> None:
        self.found_keys.add(dedup_key)
        thumb_url = resolve_thumbnail_url(download_url, metadata, root_source_url)
        target_subdir = ""
        if self.folder and self.folder.twitter_organize_by_category:
            raw_sub = (
                self._url_subdir_map.get(self.current_url, "")
                or str(metadata.get("_gg_twitter_cat_dir") or "").strip()
                or get_twitter_category_folder(self.current_url)
            )
            if raw_sub:
                try:
                    target_subdir = sanitize_folder_name(raw_sub)
                except Exception:
                    target_subdir = ""
        item_dict = {
            "filename": filename,
            "url": download_url,
            "page_url": metadata.get("_url", download_url),
            "thumbnail_url": thumb_url,
            "headers": metadata.get("_http_headers") or {},
            "extension": mapped_ext,
            "file_size": metadata.get("filesize", 0),
            "source_url": root_source_url,
            "is_previously_deleted": is_previously_deleted,
            "category": metadata.get("category", ""),
            "target_subdir": target_subdir,
            "tags": extract_tags_from_metadata(metadata),
        }
        self.found_items.append(item_dict)
        self._found_count_by_root[root_source_url] = self._found_count_by_root.get(root_source_url, 0) + 1
        self.item_found.emit(item_dict)
        self.progress_updated.emit(
            len(self.found_items),
            f"Encontrados {len(self.found_items)} {progress_suffix}"
        )

    def _process_remote_item(self, download_url: str, metadata: dict) -> None:
        if self.is_cancelling or self._current_url_early_aborted or not self.folder:
            return

        filename, mapped_ext = self._derive_filename(download_url, metadata)

        if self.mode != "sync_tags":
            if hasattr(self.folder, "get_effective_excluded_tags"):
                effective_excluded = self.folder.get_effective_excluded_tags(self.global_excluded_tags)
            else:
                effective_excluded = getattr(self.folder, "excluded_tags", None) or []
            required = getattr(self.folder, "required_tags", None) or []
            if effective_excluded or required:
                item_tags = extract_tags_from_metadata(metadata, english_only=False)
                allowed, reason = evaluate_tag_filters(
                    item_tags,
                    excluded_tags=effective_excluded,
                    required_tags=required,
                )
                if not allowed:
                    self.log_received.emit(f"[Tag filtrada] {filename} ({reason})")
                    return

        # Deduplicate within the current scan session
        dedup_key = f"{filename}_{download_url}"
        if dedup_key in self.found_keys:
            return

        root_source_url = self._parent_url_map.get(self.current_url, self.current_url)

        # Check existing item in database (avoid matching unrelated items by root gallery URL)
        existing = self.folder.db.find_item(
            filename=filename,
            source_url=download_url if download_url != root_source_url else "",
        )

        if self.mode == "check_new":
            if existing and existing["status"] in ("PRESENT", "IGNORED_OR_DELETED"):
                self.consecutive_known += 1
                if self.consecutive_known >= self.early_abort_threshold:
                    if self._can_early_abort_current_url():
                        self._current_url_early_aborted = True
                        self.log_received.emit(
                            f"[Early Abort] Encontrados {self.early_abort_threshold} itens já sincronizados consecutivos. "
                            f"Interrompendo verificação antecipada para o link {self.current_url}."
                        )
                        self._stop_current_process()
                    elif self.consecutive_known == self.early_abort_threshold:
                        self.log_received.emit(
                            "[Verifier] Download anterior deste link foi interrompido/incompleto — "
                            "continuando verificação completa após itens já baixados..."
                        )
                return

            self.consecutive_known = 0
            self._record_found_item(
                dedup_key=dedup_key,
                filename=filename,
                download_url=download_url,
                metadata=metadata,
                mapped_ext=mapped_ext,
                root_source_url=root_source_url,
                is_previously_deleted=False,
                progress_suffix="novo(s) item(ns)...",
            )

        elif self.mode == "sync_tags":
            if existing and existing["status"] == "PRESENT":
                tags = extract_tags_from_metadata(metadata)
                cleaned_existing = [
                    t for t in normalize_tags(existing["tags"] or "")
                    if is_english_or_latin_tag(t)
                ]
                combined = normalize_tags([*cleaned_existing, *tags])
                if tags or (cleaned_existing != normalize_tags(existing["tags"] or "")):
                    merged = self.folder.db.set_tags(existing["archive_key"], combined)
                    item_key = f"tag_sync_{existing['archive_key']}"
                    if item_key not in self.found_keys:
                        self.found_keys.add(item_key)
                        self.found_items.append({
                            "archive_key": existing["archive_key"],
                            "filename": existing["filename"],
                            "tags": merged,
                            "source_url": root_source_url,
                        })
                        self.progress_updated.emit(
                            len(self.found_items),
                            f"Tags importadas para {len(self.found_items)} arquivo(s)...",
                        )
            return

        elif self.mode == "rescan_missing":
            if existing and existing["status"] == "PRESENT":
                # File is already physically present in the folder or a subfolder
                return

            is_prev_deleted = (existing is not None and existing["status"] == "IGNORED_OR_DELETED")
            self._record_found_item(
                dedup_key=dedup_key,
                filename=filename,
                download_url=download_url,
                metadata=metadata,
                mapped_ext=mapped_ext,
                root_source_url=root_source_url,
                is_previously_deleted=is_prev_deleted,
                progress_suffix="item(ns) faltante(s)...",
            )

    def _stop_current_process(self) -> None:
        if self.process and self.process.state() != QtCore.QProcess.ProcessState.NotRunning:
            self.process.terminate()
            if not self.process.waitForFinished(1000):
                self.process.kill()
        if self.process:
            self._on_stdout()

    def _on_process_finished(self, exit_code: int, exit_status: QtCore.QProcess.ExitStatus) -> None:
        self._on_stdout()
        finished_url = self.current_url
        root_url = self._parent_url_map.get(finished_url, finished_url)
        was_early_aborted = self._current_url_early_aborted

        if (
            self.folder
            and self.mode != "sync_tags"
            and exit_code == 0
            and not self.is_cancelling
            and not was_early_aborted
            and self._found_count_by_root.get(root_url, 0) == 0
        ):
            has_pending_same_root = any(
                self._parent_url_map.get(q_url, q_url) == root_url
                for q_url in self.queue
            )
            if not has_pending_same_root:
                updated = False
                for s in self.folder.sources:
                    if s.get("url") == root_url:
                        s["status"] = "OK"
                        s["full_sync_completed"] = True
                        s["last_checked"] = datetime.now().isoformat()
                        updated = True
                if updated:
                    self.folder.save_config()

        if not self.is_cancelling and self.queue:
            self.process_next_url()
        else:
            self.finish_scan()

    def stop(self) -> None:
        """
        Gracefully stops verification and preserves whatever items were found so far.
        """
        if not self.is_running() and not self.queue:
            return

        self.is_cancelling = True
        self.queue.clear()
        self.log_received.emit("[Verifier] Verificação interrompida pelo usuário. Processando resultados encontrados...")
        self._stop_current_process()
        self.finish_scan()

    def finish_scan(self) -> None:
        if not self._is_active:
            return
        self._is_active = False
        was_stopped = self.is_cancelling
        self.is_cancelling = False
        self.progress_updated.emit(len(self.found_items), "Verificação finalizada.")
        self.log_received.emit(f"=== Verificação finalizada. Total de itens encontrados: {len(self.found_items)} ===")
        self.scan_finished.emit(self.found_items, was_stopped)


def message_url_code() -> int:
    """Returns the gallery-dl Message.Url code (constant 3)."""
    return 3


def message_queue_code() -> int:
    """Returns the gallery-dl Message.Queue code (constant 6)."""
    return 6


def resolve_thumbnail_url(download_url: str, metadata: dict, current_url: str = "") -> str:
    """
    Extracts or computes the best remote thumbnail URL for an item.
    - Honors explicit thumbnail / preview_url fields;
    - Maps known CDN paths (Pawchive, Kemono, Coomer) to their fast thumbnail endpoints;
    - Ignores archive formats (.zip, .rar, etc.) where downloading is prohibitive;
    - Defaults to download_url for normal image files.
    """
    ext = (metadata.get("extension") or "").lower()
    item_type = (metadata.get("type") or "").lower()
    if item_type == "archive" or ext in ("zip", "rar", "7z", "tar", "gz"):
        return ""

    explicit = metadata.get("thumbnail") or metadata.get("preview_url")
    if explicit:
        return explicit

    path_val = metadata.get("path") or ""
    server_val = metadata.get("server") or ""
    all_context = f"{download_url} {current_url} {server_val}".lower()

    if path_val and "pawchive" in all_context:
        clean = path_val if path_val.startswith("/") else f"/{path_val}"
        return f"https://img.pawchive.pw/thumbnail/data{clean}"

    if path_val and "kemono" in all_context:
        clean = path_val if path_val.startswith("/") else f"/{path_val}"
        host = "img.kemono.su" if "kemono.su" in all_context else "img.kemono.cr"
        return f"https://{host}/thumbnail/data{clean}"

    if path_val and "coomer" in all_context:
        clean = path_val if path_val.startswith("/") else f"/{path_val}"
        host = "img.coomer.su" if "coomer.su" in all_context else "img.coomer.st"
        return f"https://{host}/thumbnail/data{clean}"

    if ext in ("png", "jpg", "jpeg", "webp", "gif", "avif", "bmp"):
        return download_url

    return ""

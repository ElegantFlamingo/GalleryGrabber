"""
Multi-folder global download queue manager for GalleryGrabber (Phase 4).
Supports queuing multiple folders/batches, pause/resume, reordering, individual cancellation,
and per-domain rate-limit cooldown skipping so other domains continue downloading cleanly.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import re
import time
import urllib.parse
import uuid
from PySide6 import QtCore

from gallery_grabber.core.downloader import GalleryDLDownloader
from gallery_grabber.core.folder import GalleryFolder


_RATE_LIMIT_RE = re.compile(
    r"(?:\bhttp\s*429\b|\b429\s+too\s+many\s+requests\b|\brate[\s_-]*limit(?:ed|ing)?\b|\btoo\s+many\s+requests\b)",
    re.IGNORECASE,
)
_STATUS_429_LINE_RE = re.compile(r"\[(?:error|warning)\][^\n]*\b429\b", re.IGNORECASE)


def _is_rate_limit_message(text: str) -> bool:
    """Matches genuine HTTP 429 / rate-limit errors without false positives on filenames or IDs."""
    msg = (text or "").strip()
    if not msg:
        return False
    return bool(_RATE_LIMIT_RE.search(msg) or _STATUS_429_LINE_RE.search(msg))


@dataclass
class DownloadJob:
    job_id: str
    folder: GalleryFolder
    urls: list[str] | None = None
    batch_mode: bool = False
    selected_items: list[dict] | None = None
    source_label: str = "Manual"
    domain: str = ""
    status: str = "queued"  # queued | running | paused | rate_limited | done | failed | cancelled
    downloaded_count: int = 0
    error_message: str = ""
    created_at: str = field(default_factory=lambda: datetime.now().strftime("%H:%M:%S"))
    retry_after: float = 0.0
    priority: int = 1


def extract_primary_domain(folder: GalleryFolder, urls: list[str] | None = None) -> str:
    """Extracts the primary normalized domain from job URLs or folder sources."""
    candidates: list[str] = list(urls) if urls else [
        str(src.get("url") or "") for src in getattr(folder, "sources", [])
    ]
    for raw in candidates:
        clean = (raw or "").strip()
        if not clean:
            continue
        try:
            host = (urllib.parse.urlsplit(clean).hostname or "").lower()
        except Exception:
            continue
        if not host:
            continue
        host = host.removeprefix("www.")
        if host == "twitter.com":
            host = "x.com"
        return host
    return ""


class DownloadQueueManager(QtCore.QObject):
    """Coordinates sequential/smart execution across queued folder & batch download jobs."""

    queue_changed = QtCore.Signal()
    job_started = QtCore.Signal(object)          # DownloadJob
    job_finished = QtCore.Signal(object)         # DownloadJob
    log_received = QtCore.Signal(str)
    status_changed = QtCore.Signal(str, bool)    # status message, is_active

    _PENDING_STATES = ("queued", "paused", "rate_limited")

    def __init__(
        self,
        downloader: GalleryDLDownloader,
        cookies_provider=None,
        pixiv_auth_provider=None,
        global_excluded_tags_provider=None,
        rate_limit_cooldown: float = 120.0,
        parent=None,
    ):
        super().__init__(parent)
        self.downloader = downloader
        self._cookies_provider = cookies_provider
        self._pixiv_auth_provider = pixiv_auth_provider
        self._global_excluded_tags_provider = global_excluded_tags_provider
        self._rate_limit_cooldown = float(rate_limit_cooldown)
        self.jobs: list[DownloadJob] = []
        self.active_job: DownloadJob | None = None
        self.is_paused: bool = False
        self._domain_cooldowns: dict[str, float] = {}

        self._cooldown_timer = QtCore.QTimer(self)
        self._cooldown_timer.setInterval(2000)
        self._cooldown_timer.timeout.connect(self._on_cooldown_tick)

        self.downloader.file_downloaded.connect(self._on_file_downloaded)
        self.downloader.url_finished.connect(self._on_url_finished)
        self.downloader.log_received.connect(self._on_log_received)
        self.downloader.download_finished.connect(self._on_download_finished)

    def _find_duplicate_active_job(self, folder: GalleryFolder, urls: list[str] | None) -> DownloadJob | None:
        target_path = folder.path.resolve()
        target_urls = tuple(urls) if urls is not None else None
        for job in self.jobs:
            if job.status not in (*self._PENDING_STATES, "running"):
                continue
            if job.folder.path.resolve() == target_path:
                existing_urls = tuple(job.urls) if job.urls is not None else None
                if existing_urls == target_urls:
                    return job
        return None

    def enqueue(
        self,
        folder: GalleryFolder,
        urls: list[str] | None = None,
        batch_mode: bool = False,
        selected_items: list[dict] | None = None,
        source_label: str = "Manual",
    ) -> DownloadJob:
        existing = self._find_duplicate_active_job(folder, urls)
        if existing is not None:
            return existing

        prio = int(getattr(folder, "sync_priority_weight", 1))
        job = DownloadJob(
            job_id=uuid.uuid4().hex[:10],
            folder=folder,
            urls=list(urls) if urls is not None else None,
            batch_mode=batch_mode,
            selected_items=list(selected_items) if selected_items is not None else None,
            source_label=source_label,
            domain=extract_primary_domain(folder, urls),
            status="paused" if self.is_paused else "queued",
            priority=prio,
        )
        insert_idx = len(self.jobs)
        for idx, existing_job in enumerate(self.jobs):
            if existing_job.status in self._PENDING_STATES and existing_job.priority > prio:
                insert_idx = idx
                break
        self.jobs.insert(insert_idx, job)
        self.log_received.emit(f"[Fila] Adicionado '{folder.title}' ({source_label}).")
        self.queue_changed.emit()
        self.dispatch_next()
        return job

    def _on_cooldown_tick(self) -> None:
        now = time.monotonic()
        expired = [dom for dom, until in self._domain_cooldowns.items() if now >= until]
        for dom in expired:
            del self._domain_cooldowns[dom]
        if expired:
            for job in self.jobs:
                if job.status == "rate_limited" and job.domain not in self._domain_cooldowns:
                    job.status = "queued"
                    job.retry_after = 0.0
            self.queue_changed.emit()
            self.dispatch_next()
        elif not any(j.status == "rate_limited" for j in self.jobs):
            self._cooldown_timer.stop()

    def mark_domain_rate_limited(self, domain: str, cooldown_seconds: float | None = None) -> None:
        clean_dom = (domain or "").strip().lower()
        if not clean_dom:
            return
        duration = self._rate_limit_cooldown if cooldown_seconds is None else float(cooldown_seconds)
        until = time.monotonic() + max(1.0, duration)
        self._domain_cooldowns[clean_dom] = until
        self.log_received.emit(
            f"[Fila][Rate Limit] '{clean_dom}' em espera por {int(round(duration))}s; outros sites seguem normalmente."
        )
        for job in self.jobs:
            if job.status in ("queued", "paused") and job.domain == clean_dom:
                job.status = "rate_limited"
                job.retry_after = until
        if not self._cooldown_timer.isActive():
            self._cooldown_timer.start()
        self.queue_changed.emit()

    def dispatch_next(self) -> DownloadJob | None:
        if self.is_paused or self.active_job is not None or self.downloader.is_running():
            return None

        now = time.monotonic()
        has_rate_limited = False
        chosen: DownloadJob | None = None

        pending = [
            (idx, job)
            for idx, job in enumerate(self.jobs)
            if job.status in self._PENDING_STATES
        ]
        pending.sort(key=lambda pair: (pair[1].priority, pair[0]))

        for _idx, job in pending:
            cooldown_until = self._domain_cooldowns.get(job.domain, 0.0) if job.domain else 0.0
            if cooldown_until > now:
                job.status = "rate_limited"
                job.retry_after = cooldown_until
                has_rate_limited = True
                continue
            if job.status == "rate_limited":
                job.retry_after = 0.0
            chosen = job
            break

        if chosen is not None:
            chosen.status = "running"
            chosen.retry_after = 0.0
            self.active_job = chosen
            cookies_file = self._cookies_provider() if callable(self._cookies_provider) else None
            pixiv_auth_file = self._pixiv_auth_provider() if callable(self._pixiv_auth_provider) else None
            self.job_started.emit(chosen)
            self.queue_changed.emit()
            self.status_changed.emit(f"Baixando '{chosen.folder.title}'...", True)
            dl_kwargs = {
                "urls": chosen.urls,
                "cookies_file": cookies_file,
                "batch_mode": chosen.batch_mode,
                "selected_items": chosen.selected_items,
            }
            if callable(self._global_excluded_tags_provider):
                dl_kwargs["global_excluded_tags"] = self._global_excluded_tags_provider()
            if pixiv_auth_file is not None:
                dl_kwargs["pixiv_auth_file"] = pixiv_auth_file
            self.downloader.start_download(chosen.folder, **dl_kwargs)
            return chosen

        if has_rate_limited:
            if not self._cooldown_timer.isActive():
                self._cooldown_timer.start()
            self.queue_changed.emit()
            self.status_changed.emit("Aguardando limite de taxa...", True)
        else:
            self._cooldown_timer.stop()
            self.status_changed.emit("Status: Ocioso", False)
        return None

    def _on_file_downloaded(self, _item: dict) -> None:
        if self.active_job is not None:
            self.active_job.downloaded_count += 1
            self.queue_changed.emit()

    def _on_url_finished(self, _url: str, success: bool, error: str) -> None:
        if not success and error and error != "PARTIAL" and self.active_job is not None:
            self.active_job.error_message = error
            if self.active_job.domain and _is_rate_limit_message(error):
                self.mark_domain_rate_limited(self.active_job.domain)

    def _on_log_received(self, line: str) -> None:
        if self.active_job is None or not self.active_job.domain:
            return
        if _is_rate_limit_message(line):
            self.mark_domain_rate_limited(self.active_job.domain)

    def _on_download_finished(self, success: bool, count: int) -> None:
        job = self.active_job
        self.active_job = None
        if job is not None:
            job.downloaded_count = max(job.downloaded_count, int(count))
            if job.status == "cancelled":
                pass
            elif self.is_paused and not success:
                job.status = "paused"
            elif success:
                job.status = "done"
            else:
                job.status = "failed"
            self.job_finished.emit(job)
        self.queue_changed.emit()
        if not self.is_paused:
            self.dispatch_next()
        else:
            self.status_changed.emit("Fila pausada", self.has_pending_or_active())

    def pause_queue(self) -> None:
        if self.is_paused:
            return
        self.is_paused = True
        for job in self.jobs:
            if job.status == "queued":
                job.status = "paused"
        self.log_received.emit("[Fila] Fila pausada.")
        self.queue_changed.emit()
        self.status_changed.emit("Fila pausada", self.has_pending_or_active())

    def resume_queue(self) -> None:
        if not self.is_paused:
            return
        self.is_paused = False
        for job in self.jobs:
            if job.status == "paused":
                job.status = "queued"
        self.log_received.emit("[Fila] Fila retomada.")
        self.queue_changed.emit()
        self.dispatch_next()

    def move_job(self, job_id: str, delta: int) -> bool:
        idx = next((i for i, j in enumerate(self.jobs) if j.job_id == job_id), -1)
        if idx < 0:
            return False
        job = self.jobs[idx]
        if job.status not in self._PENDING_STATES:
            return False

        step = -1 if delta < 0 else 1
        target_idx = idx + step
        while 0 <= target_idx < len(self.jobs):
            if self.jobs[target_idx].status in self._PENDING_STATES:
                self.jobs[idx], self.jobs[target_idx] = self.jobs[target_idx], self.jobs[idx]
                self.queue_changed.emit()
                return True
            target_idx += step
        return False

    def cancel_job(self, job_id: str) -> bool:
        job = next((j for j in self.jobs if j.job_id == job_id), None)
        if job is None:
            return False
        if job is self.active_job:
            job.status = "cancelled"
            self.downloader.stop()
            self.queue_changed.emit()
            return True
        if job.status in self._PENDING_STATES:
            job.status = "cancelled"
            self.queue_changed.emit()
            return True
        return False

    def clear_finished(self) -> int:
        before = len(self.jobs)
        self.jobs = [j for j in self.jobs if j.status not in ("done", "failed", "cancelled")]
        removed = before - len(self.jobs)
        if removed:
            self.queue_changed.emit()
        return removed

    def has_pending_or_active(self) -> bool:
        return any(j.status in (*self._PENDING_STATES, "running") for j in self.jobs)

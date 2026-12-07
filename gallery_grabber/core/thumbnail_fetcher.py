"""
Secure Remote Thumbnail Fetcher for GalleryGrabber.
Provides SSRF-protected, Content-Type validated HTTP image downloading
with anti-403 headers, redirect validation, and disk caching.
"""

import os
import hashlib
import http.client
import ipaddress
import socket
import threading
import urllib.request
import urllib.parse
import urllib.error
from pathlib import Path
from PySide6 import QtCore, QtGui


# Default safe headers to bypass hotlink / CDN 403 blocks
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)
MAX_THUMBNAIL_BYTES = 25 * 1024 * 1024  # 25 MB limit
ALLOWED_CUSTOM_HEADERS = {"referer", "origin", "accept-language", "cookie", "x-requested-with"}


class SecurityError(Exception):
    """Raised when an SSRF or unsafe network target is detected."""
    pass


def _is_disallowed_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    ):
        return True
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        return _is_disallowed_ip(mapped)
    return False


def validate_remote_url_safety(url: str) -> str:
    """
    Validates URL scheme and resolves destination IP addresses, ensuring that
    private, loopback, link-local, and reserved IP ranges are strictly blocked (SSRF defense).
    Returns the first validated IP address string.
    """
    if not isinstance(url, str) or not url.strip():
        raise ValueError("URL não pode ser vazia.")

    parts = urllib.parse.urlsplit(url.strip())
    if parts.scheme not in ("http", "https"):
        raise SecurityError(f"Protocolo inseguro '{parts.scheme}'. Apenas http:// e https:// são permitidos.")

    hostname = parts.hostname
    if not hostname:
        raise SecurityError("URL não possui um nome de host válido.")

    port = parts.port or (443 if parts.scheme == "https" else 80)

    try:
        addr_infos = socket.getaddrinfo(hostname, port, socket.AF_UNSPEC, socket.SOCK_STREAM)
    except Exception as e:
        raise SecurityError(f"Falha na resolução DNS do host '{hostname}': {e}")

    first_valid_ip = ""
    for family, _, _, _, sockaddr in addr_infos:
        ip_str = sockaddr[0]
        try:
            ip = ipaddress.ip_address(ip_str)
        except ValueError:
            raise SecurityError(f"Endereço IP inválido retornado pelo DNS: {ip_str}")

        if _is_disallowed_ip(ip):
            raise SecurityError(f"Acesso bloqueado ao IP de rede privada/local: {ip}")

        if not first_valid_ip:
            first_valid_ip = ip_str

    if not first_valid_ip:
        raise SecurityError(f"Nenhum endereço IP válido resolvido para '{hostname}'.")

    return first_valid_ip


def _pin_validated_ip_on_request(req: urllib.request.Request, validated_ip: str) -> None:
    parts = urllib.parse.urlsplit(req.full_url)
    host = (parts.hostname or "").lower()
    port = parts.port or (443 if parts.scheme == "https" else 80)
    setattr(req, "_gg_pinned_target", (host, port, validated_ip))


def _make_pinned_create_connection(pinned_target: tuple[str, int, str] | None):
    def _create_connection(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None):
        host, port = address
        host_low = (host or "").lower()
        target_ip: str | None = None
        if pinned_target and pinned_target[0] == host_low and pinned_target[1] == port:
            target_ip = pinned_target[2]
        if not target_ip:
            target_ip = validate_remote_url_safety(f"http://{host}:{port}/")
        return socket.create_connection((target_ip, port), timeout, source_address)

    return _create_connection


class _PinnedHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        pinned = getattr(req, "_gg_pinned_target", None)

        class _Conn(http.client.HTTPConnection):
            def __init__(self, host, port=None, **kwargs):
                super().__init__(host, port=port, **kwargs)
                self._create_connection = _make_pinned_create_connection(pinned)

        return self.do_open(_Conn, req)


class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        pinned = getattr(req, "_gg_pinned_target", None)
        ctx = self._context

        class _Conn(http.client.HTTPSConnection):
            def __init__(self, host, port=None, **kwargs):
                super().__init__(host, port=port, context=ctx, **kwargs)
                self._create_connection = _make_pinned_create_connection(pinned)

        return self.do_open(_Conn, req)


class SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """
    HTTP redirect handler that enforces SSRF safety checks before following redirects
    and strips sensitive auth headers (Cookie / Authorization) on cross-domain redirects.
    """
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validated_ip = validate_remote_url_safety(newurl)
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None:
            old_host = (urllib.parse.urlsplit(req.full_url).hostname or "").lower()
            new_host = (urllib.parse.urlsplit(new_req.full_url).hostname or "").lower()
            if new_host != old_host:
                for hdr_dict in (new_req.headers, getattr(new_req, "unredirected_hdrs", {})):
                    for key in list(hdr_dict.keys()):
                        if key.lower() in ("cookie", "authorization", "proxy-authorization"):
                            del hdr_dict[key]
            _pin_validated_ip_on_request(new_req, validated_ip)
        return new_req


def build_safe_opener() -> urllib.request.OpenerDirector:
    """Builds an opener with pinned-IP SSRF handlers and cross-domain-safe redirects."""
    return urllib.request.build_opener(_PinnedHTTPHandler(), _PinnedHTTPSHandler(), SafeRedirectHandler())


def fetch_remote_thumbnail_bytes(
    url: str,
    referer: str = "",
    headers: dict | None = None,
    cache_dir: Path | None = None,
    timeout: float = 10.0
) -> bytes:
    """
    Fetches remote thumbnail bytes safely.
    Validates scheme and IPs against SSRF, pins resolved IP, validates image Content-Type,
    and caches image data on disk when cache_dir is provided.
    """
    pinned_ip = validate_remote_url_safety(url)

    # Check disk cache
    cache_file = None
    if cache_dir:
        cache_dir = Path(cache_dir)
        cache_dir.mkdir(parents=True, exist_ok=True)
        url_hash = hashlib.sha256(url.encode("utf-8")).hexdigest()
        cache_file = cache_dir / f"{url_hash}.bin"
        if cache_file.exists():
            try:
                return cache_file.read_bytes()
            except Exception:
                pass

    req = urllib.request.Request(url)
    _pin_validated_ip_on_request(req, pinned_ip)
    user_agent = DEFAULT_USER_AGENT
    if "pawchive" in url or "kemono" in url or "coomer" in url:
        user_agent = "gallery-dl/1.32.19"
    if headers and "User-Agent" in headers:
        user_agent = str(headers["User-Agent"]).replace("\r", "").replace("\n", "")

    req.add_header("User-Agent", user_agent)
    req.add_header("Accept", "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8")
    req.add_header("Accept-Encoding", "identity")

    if headers:
        for k, v in headers.items():
            if k.lower() in ALLOWED_CUSTOM_HEADERS:
                clean_val = str(v).replace("\r", "").replace("\n", "").strip()
                if clean_val:
                    req.add_header(k, clean_val)

    if not req.has_header("Referer"):
        if referer:
            req.add_header("Referer", str(referer).replace("\r", "").replace("\n", ""))
        else:
            parts = urllib.parse.urlsplit(url)
            req.add_header("Referer", f"{parts.scheme}://{parts.netloc}/")

    opener = build_safe_opener()

    with opener.open(req, timeout=timeout) as resp:
        content_type = resp.headers.get("Content-Type", "").lower()
        if not (content_type.startswith("image/") or content_type == "application/octet-stream" or not content_type):
            raise ValueError(f"Content-Type inválido ou não é imagem: '{content_type}'")

        # Read data with safety limit
        chunks = []
        total_read = 0
        while True:
            chunk = resp.read(64 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
            total_read += len(chunk)
            if total_read > MAX_THUMBNAIL_BYTES:
                raise ValueError(f"Tamanho da imagem excedeu o limite máximo ({MAX_THUMBNAIL_BYTES} bytes).")

        data = b"".join(chunks)

        if cache_file:
            try:
                cache_file.write_bytes(data)
            except Exception:
                pass

        return data


class ThumbnailWorkerSignals(QtCore.QObject):
    finished = QtCore.Signal(str, QtGui.QImage)  # url, image
    failed = QtCore.Signal(str, str)             # url, error_message


class RemoteThumbnailWorker(QtCore.QRunnable):
    """
    Asynchronous QRunnable worker to fetch and render a QImage without freezing Qt UI.
    Uses thread-safe QImage (QPixmap must not be created outside the main GUI thread).
    """
    def __init__(
        self,
        url: str,
        referer: str = "",
        headers: dict | None = None,
        cache_dir: Path | None = None,
        max_size: tuple[int, int] = (160, 120),
        cancel_event: threading.Event | None = None,
    ):
        super().__init__()
        self.url = url
        self.referer = referer
        self.headers = headers or {}
        self.cache_dir = cache_dir
        self.max_size = max_size
        self.cancel_event = cancel_event
        self.signals = ThumbnailWorkerSignals()

    def _is_cancelled(self) -> bool:
        return self.cancel_event is not None and self.cancel_event.is_set()

    def run(self) -> None:
        if self._is_cancelled():
            return
        try:
            raw_bytes = fetch_remote_thumbnail_bytes(
                self.url,
                referer=self.referer,
                headers=self.headers,
                cache_dir=self.cache_dir
            )
            if self._is_cancelled():
                return

            buf = QtCore.QBuffer()
            buf.setData(raw_bytes)
            buf.open(QtCore.QIODevice.OpenModeFlag.ReadOnly)
            reader = QtGui.QImageReader(buf)
            reader.setAutoTransform(True)
            orig_size = reader.size()
            if orig_size.isValid() and not orig_size.isEmpty():
                reader.setScaledSize(
                    orig_size.scaled(
                        self.max_size[0],
                        self.max_size[1],
                        QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                    )
                )
            img = reader.read()

            if self._is_cancelled():
                return
            if not img.isNull():
                if img.width() > self.max_size[0] or img.height() > self.max_size[1]:
                    img = img.scaled(
                        self.max_size[0],
                        self.max_size[1],
                        QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                        QtCore.Qt.TransformationMode.SmoothTransformation,
                    )
                try:
                    self.signals.finished.emit(self.url, img)
                except Exception:
                    pass
            else:
                try:
                    self.signals.failed.emit(self.url, "Dados de imagem inválidos ou corrompidos.")
                except Exception:
                    pass
        except Exception as e:
            if self._is_cancelled():
                return
            try:
                self.signals.failed.emit(self.url, str(e))
            except Exception:
                pass

"""Zero-dependency local HTTP server for the ytdlp_app Web GUI.

Binds to loopback (127.0.0.1) by default. With ``--lan`` it listens on every
interface and remote clients must enter a 6-digit PIN (rate limited per IP)
before they get an auth cookie; the browser on this machine never needs it, but
whatever reaches the server through a proxy on this machine does. Host headers
are verified and a per-session CSRF token guards all mutating endpoints. Video
uploads stream directly to disk, and Server-Sent Events (SSE) carry real-time job
progress and logs.
"""

from __future__ import annotations

import contextlib
import ipaddress
import json
import mimetypes
import os
import platform
import queue
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
from dataclasses import dataclass, field, replace
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .._version import __version__
from ..archive_audit import apply_repair, audit_all, plan_repair
from ..config import normalize_user_path, save_settings, to_config_path
from ..exceptions import ValidationError
from ..gif import (
    PRESET_SPECS,
    VIDEO_EXTENSIONS,
    GifOptions,
    GifPreset,
    probe_video,
    validate_local_video,
)
from ..models import ContainerChoice, DownloadMode, ProfileChoice, UserConfig
from ..notify import NotificationEvent, dispatch_notification
from ..planning import ensure_within
from ..redact import redact_secrets, register_proxy
from ..settings import ALLOWED_MAX_HEIGHTS, AUDIO_FORMATS, GIF_DITHERS, AppSettings, SettingsIssue
from ..system import (
    deno_available,
    ffmpeg_available,
    impersonation_available,
    refresh_tool_cache,
    yt_dlp_available,
    ytdlp_version,
)
from ..validators import validate_url
from .check import check_url
from .jobs import JobManager
from .qr import make_qr_svg

if TYPE_CHECKING:
    from collections.abc import Iterator

    from ..models import AppPaths

STATIC_DIR = Path(__file__).parent / "static"

#: Default localhost bind address and preferred starting port.
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765

#: Maximum JSON API body size (256 KiB).
_MAX_JSON_BYTES = 256 * 1024

#: Chunk size for streaming uploads and media files.
_STREAM_CHUNK = 64 * 1024

#: Maximum local video upload size (4 GiB).
_MAX_UPLOAD_BYTES = 4 * 1024**3

#: Uploads and preview handles kept in memory: older ones are evicted so a
#: long-running server cannot accumulate temporary files and handles forever.
_MAX_UPLOADS = 16
_MAX_PREVIEWS = 64

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
#: Shared address space (CGNAT), which Tailscale uses. The ipaddress module does not count
#: it as private.
_TAILSCALE_NET = ipaddress.IPv4Network("100.64.0.0/10")
#: Headers a reverse proxy adds. One that rewrites Host to the upstream address (nginx
#: does by default) is told from the local browser by these alone.
_PROXY_HEADERS = (
    "Forwarded",
    "Via",
    "X-Forwarded-For",
    "X-Forwarded-Host",
    "X-Forwarded-Proto",
    "X-Real-IP",
    "CF-Connecting-IP",
    "Tailscale-User-Login",
)
_AUTH_COOKIE_NAME = "ytdlp_auth"
_PIN_MAX_FAILURES = 10
#: How long stopping the server waits for cancelled jobs (exec's interrupt and
#: terminate graces are 5 s each, plus the kill wait).
_JOB_STOP_TIMEOUT = 15.0
_PIN_WINDOW_SECONDS = 300.0
_TOOL_REFRESH_SECONDS = 15.0
_IGNORED_IFACE_PREFIXES = ("lo", "docker", "br-", "veth", "virbr", "cni", "flannel", "kube")
_JOB_FILE_RE = re.compile(r"^/api/jobs/(\w+)/files/([0-9]{1,4})(/reveal)?$")
_IP_ADDR_RE = re.compile(r"^\d+:\s+(\S+)\s+inet\s+(\d+\.\d+\.\d+\.\d+)/\d+")

_PIN_PAGE_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>yt-dlp Studio — Unlock</title>
  <link rel="icon" href="/static/favicon.svg" type="image/svg+xml" />
  <style>
    * { box-sizing: border-box; }
    body {
      margin: 0; min-height: 100vh; display: grid; place-items: center; padding: 20px;
      background: #0c0f15; color: #edf2f7;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    }
    .box {
      width: min(360px, 100%); background: #141923; border: 1px solid #263044;
      border-radius: 14px; padding: 26px 22px; text-align: center;
      box-shadow: 0 16px 40px rgba(0,0,0,0.4);
    }
    h1 { margin: 0 0 6px; font-size: 20px; }
    p { margin: 0 0 18px; color: #94a3b8; font-size: 13.5px; }
    input {
      width: 100%; padding: 12px; font-size: 24px; letter-spacing: 0.3em; text-align: center;
      border-radius: 10px; border: 1px solid #374663; background: #1b2230; color: #fff;
      font-family: ui-monospace, Menlo, Consolas, monospace; outline: none;
    }
    input:focus { border-color: #38bdf8; }
    button {
      margin-top: 14px; width: 100%; padding: 11px; border: none; border-radius: 10px;
      background: linear-gradient(135deg, #38bdf8, #818cf8); color: #fff;
      font-size: 15px; font-weight: 700; cursor: pointer;
    }
    .err { margin-top: 12px; color: #f87171; font-size: 13px; min-height: 18px; }
  </style>
</head>
<body>
  <div class="box">
    <h1>yt-dlp Studio</h1>
    <p>Enter the 6-digit PIN shown on your computer to connect from this device.</p>
    <form id="f">
      <input id="pin" type="text" inputmode="numeric" pattern="[0-9]*" maxlength="12"
             placeholder="000000" autocomplete="one-time-code" autofocus required />
      <button type="submit">Unlock</button>
      <div id="err" class="err">__PIN_ERROR__</div>
    </form>
  </div>
  <script>
    const form = document.getElementById("f");
    const pinInput = document.getElementById("pin");
    const err = document.getElementById("err");
    async function unlock(pin) {
      err.textContent = "";
      try {
        const res = await fetch("/api/auth/pin", {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({pin})
        });
        const data = await res.json().catch(() => ({}));
        if (res.ok) { location.replace("/"); }
        else { err.textContent = data.error || "Invalid PIN"; }
      } catch { err.textContent = "Connection error"; }
    }
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      unlock(pinInput.value.trim());
    });
    // QR quick links carry the PIN in the fragment, which is never sent to the
    // server in a request line or log; clear it before submitting it by POST.
    const initialPin = new URLSearchParams(location.hash.slice(1)).get("pin");
    if (initialPin) {
      pinInput.value = initialPin;
      history.replaceState(null, "", location.pathname + location.search);
      unlock(initialPin);
    }
  </script>
</body>
</html>
"""


def _extract_host(host_header: str) -> str:
    raw = host_header.strip().lower()
    return raw[1:].split("]", 1)[0] if raw.startswith("[") else raw.split(":", 1)[0]


def _same_secret(supplied: str, expected: str) -> bool:
    """Compare in constant time; compare_digest itself refuses non-ASCII text."""
    # surrogatepass: JSON may carry a lone surrogate, which plain UTF-8 cannot encode.
    return secrets.compare_digest(
        supplied.encode("utf-8", "surrogatepass"), expected.encode("utf-8", "surrogatepass")
    )


def _is_loopback_ip(ip_text: str) -> bool:
    if ip_text in _LOOPBACK_HOSTS:
        return True
    try:
        addr = ipaddress.ip_address(ip_text)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        return addr.ipv4_mapped.is_loopback
    return addr.is_loopback


def _is_allowed_host(host_header: str, *, allow_lan: bool) -> bool:
    """Validate HTTP Host header to prevent DNS rebinding."""
    if not host_header:
        return True
    host = _extract_host(host_header)
    if host in _LOOPBACK_HOSTS:
        return True
    if not allow_lan:
        return False
    if host.endswith((".local", ".ts.net")):
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv4Address) and addr in _TAILSCALE_NET:
        return True
    return addr.is_loopback or addr.is_private or addr.is_link_local


def _blocked_remote_target(url: str) -> bool:
    """Whether a URL points at loopback, a private LAN or another local-range address.

    Remote (non-loopback) Web GUI clients may download from the public internet, but
    must not use yt-dlp's generic extractor to reach services on this machine or its
    local network. A host that cannot be resolved is left for yt-dlp to reject.
    """
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if not host:
        return True
    if host in _LOOPBACK_HOSTS or host.endswith(".localhost"):
        return True
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return False
    for info in infos:
        addr_text = str(info[4][0]).split("%", 1)[0]
        try:
            addr = ipaddress.ip_address(addr_text)
        except ValueError:
            continue
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        if (
            addr.is_loopback
            or addr.is_private
            or addr.is_link_local
            or addr.is_reserved
            or addr.is_multicast
            or addr.is_unspecified
            or (isinstance(addr, ipaddress.IPv4Address) and addr in _TAILSCALE_NET)
        ):
            return True
    return False


def _discover_linux_ipv4() -> list[tuple[str, str]]:
    """Return ``[(iface, ip), ...]`` from ``ip -4 -o addr show`` on Linux/WSL."""
    ip_bin = shutil.which("ip")
    if not ip_bin:
        return []
    try:
        res = subprocess.run(
            [ip_bin, "-4", "-o", "addr", "show"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if res.returncode != 0:
        return []
    found: list[tuple[str, str]] = []
    for line in res.stdout.splitlines():
        m = _IP_ADDR_RE.match(line.strip())
        if m:
            found.append((m.group(1), m.group(2)))
    return found


def _discover_windows_wifi_ip_from_wsl() -> str | None:
    """Best-effort lookup of the Windows host LAN IP when running inside WSL2."""
    ps = shutil.which("powershell.exe")
    if not ps:
        return None
    script = (
        "Get-NetIPAddress -AddressFamily IPv4 | "
        "Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' "
        "-and $_.InterfaceAlias -notlike '*WSL*' -and $_.InterfaceAlias -notlike '*WARP*' "
        "-and $_.InterfaceAlias -notlike '*Tailscale*' } | "
        "Select-Object -First 1 -ExpandProperty IPAddress"
    )
    try:
        res = subprocess.run(
            [ps, "-NoProfile", "-InputFormat", "None", "-Command", script],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=4,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    ip_str = res.stdout.strip().splitlines()[-1].strip() if res.stdout.strip() else ""
    try:
        ipaddress.IPv4Address(ip_str)
        return ip_str
    except ValueError:
        return None


def _default_outbound_ip() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 80))
            ip = str(s.getsockname()[0])
        return ip if not ip.startswith("127.") else None
    except OSError:
        return None


def discover_phone_endpoints(port: int, pin: str) -> tuple[list[dict[str, Any]], str | None]:
    """Find reachable Tailscale and LAN URLs for phones, plus optional WSL portproxy hint."""
    wsl = _is_wsl()
    endpoints: list[dict[str, Any]] = []
    seen_ips: set[str] = set()
    wsl_nat_ip: str | None = None

    def add_ep(kind: str, label: str, ip: str, *, include_qr: bool = True) -> None:
        if ip in seen_ips:
            return
        seen_ips.add(ip)
        base = f"http://{ip}:{port}/"
        # Fragment, not query: the PIN never reaches server logs or the HTTP request line.
        quick = f"http://{ip}:{port}/#pin={pin}"
        endpoints.append(
            {
                "kind": kind,
                "label": label,
                "ip": ip,
                "url": base,
                "quick_url": quick,
                "qr_svg": make_qr_svg(quick) if include_qr else None,
            }
        )

    if os.name == "posix":
        tailscale_ips: list[str] = []
        lan_ips: list[str] = []
        for iface, ip_str in _discover_linux_ipv4():
            if any(iface.startswith(p) for p in _IGNORED_IFACE_PREFIXES):
                continue
            try:
                addr = ipaddress.IPv4Address(ip_str)
            except ValueError:
                continue
            if addr.is_loopback or addr.is_link_local:
                continue
            if iface.startswith("tailscale") or addr in _TAILSCALE_NET:
                tailscale_ips.append(ip_str)
            elif wsl and iface == "eth0" and ip_str.startswith("172."):
                wsl_nat_ip = ip_str
            elif addr.is_private:
                lan_ips.append(ip_str)

        for ip_str in tailscale_ips:
            add_ep("tailscale", "Tailscale (Wi-Fi & Mobile Data)", ip_str)
        for ip_str in lan_ips:
            add_ep("lan", "Local Wi-Fi (LAN)", ip_str)
    else:
        primary = _default_outbound_ip()
        if primary:
            addr = ipaddress.IPv4Address(primary)
            if addr in _TAILSCALE_NET:
                add_ep("tailscale", "Tailscale (Wi-Fi & Mobile Data)", primary)
            else:
                add_ep("lan", "Local Wi-Fi (LAN)", primary)

    portproxy_hint: str | None = None
    if wsl and wsl_nat_ip:
        win_ip = _discover_windows_wifi_ip_from_wsl()
        if win_ip:
            add_ep("wsl_wifi", "Windows Wi-Fi (needs portproxy below)", win_ip)
        portproxy_hint = (
            f"netsh interface portproxy add v4tov4 listenaddress=0.0.0.0 listenport={port} "
            f"connectaddress={wsl_nat_ip} connectport={port} && "
            f'netsh advfirewall firewall add rule name="yt-dlp Studio" dir=in action=allow '
            f"protocol=TCP localport={port}"
        )

    return endpoints, portproxy_hint


@dataclass
class WebAppState:
    """Shared mutable state for a running Web GUI server instance."""

    paths: AppPaths
    cfg: dict[str, Any]
    user_config: UserConfig
    settings: AppSettings
    portable: bool = False
    allow_lan: bool = False
    access_pin: str = field(default_factory=lambda: f"{secrets.randbelow(1_000_000):06d}")
    auth_cookie_value: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    bound_port: int = DEFAULT_PORT
    session_token: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    jobs: JobManager = field(default_factory=JobManager)
    lock: threading.Lock = field(default_factory=threading.Lock)
    uploads: dict[str, tuple[Path, str]] = field(default_factory=dict)
    previews: dict[str, Path] = field(default_factory=dict)
    failed_pins: dict[str, list[float]] = field(default_factory=dict)
    tools_refreshed_at: float = 0.0
    #: serve_web_gui opened a server that already ran instead of starting this one.
    reused_running: bool = False
    shutdown_requested: threading.Event = field(default_factory=threading.Event)
    #: Ends a running "Check URL" when the server stops.
    stop_checks: threading.Event = field(default_factory=threading.Event)
    #: One check at a time: each one sends requests to the site.
    check_lock: threading.Lock = field(default_factory=threading.Lock)

    def rotate_pin(self) -> str:
        """Generate a fresh 6-digit PIN and invalidate previously authenticated remote cookies."""
        new_pin = f"{secrets.randbelow(1_000_000):06d}"
        with self.lock:
            self.access_pin = new_pin
            self.auth_cookie_value = secrets.token_urlsafe(24)
            self.failed_pins.clear()
        return new_pin

    def _prune_failed_pins_locked(self, now: float) -> None:
        """Drop expired attempts and IPs, so the map cannot grow without bound."""
        stale = [
            ip
            for ip, attempts in self.failed_pins.items()
            if not attempts or now - attempts[-1] >= _PIN_WINDOW_SECONDS
        ]
        for ip in stale:
            del self.failed_pins[ip]

    def try_pin(self, client_ip: str, supplied: str) -> bool | None:
        """Whether ``supplied`` is the PIN; None, without looking, for a rate-limited client.

        The limit is checked and the failure counted under one lock: requests sent at
        the same time must not all pass the check before the first one is counted.
        """
        now = time.monotonic()
        with self.lock:
            self._prune_failed_pins_locked(now)
            recent = [
                t for t in self.failed_pins.get(client_ip, []) if now - t < _PIN_WINDOW_SECONDS
            ]
            if len(recent) >= _PIN_MAX_FAILURES:
                return None
            if _same_secret(supplied, self.access_pin):
                self.failed_pins.pop(client_ip, None)
                return True
            self.failed_pins[client_ip] = [*recent, now]
            return False

    def phone_payload(self) -> dict[str, Any]:
        with self.lock:
            allow_lan = self.allow_lan
            pin = self.access_pin
            port = self.bound_port
        endpoints, wsl_hint = discover_phone_endpoints(port, pin) if allow_lan else ([], None)
        return {
            "allow_lan": allow_lan,
            "pin": pin if allow_lan else None,
            "port": port,
            "is_wsl": _is_wsl(),
            "endpoints": endpoints,
            "wsl_portproxy_cmd": wsl_hint,
        }

    @property
    def gifs_dir(self) -> Path:
        return self.user_config.videos_dir / "GIFs"

    @property
    def uploads_dir(self) -> Path:
        return self.paths.app_dir / "cache" / "web_uploads"

    def cleanup(self) -> None:
        """Stop active jobs, wait for them to end, then remove temporary uploads.

        The worker threads are daemons: returning at once would end the process
        while they still stop their yt-dlp/ffmpeg and delete their work folders.
        """
        self.stop_checks.set()
        self.jobs.cancel_all()
        self.jobs.wait_for_jobs(_JOB_STOP_TIMEOUT)
        with self.lock:
            self.uploads.clear()
            self.previews.clear()
        shutil.rmtree(self.uploads_dir, ignore_errors=True)

    def register_preview(self, path: Path) -> str:
        """Register a validated local video for Range-capable preview playback."""
        pid = uuid.uuid4().hex[:12]
        with self.lock:
            self.previews[pid] = path
            while len(self.previews) > _MAX_PREVIEWS:
                self.previews.pop(next(iter(self.previews)))
        return pid

    def register_upload(self, upload_id: str, dest: Path, original_name: str) -> list[Path]:
        """Record an uploaded file and return old upload paths evicted to stay bounded."""
        evicted: list[Path] = []
        with self.lock:
            self.uploads[upload_id] = (dest, original_name)
            while len(self.uploads) > _MAX_UPLOADS:
                old_id = next(iter(self.uploads))
                old_path, _name = self.uploads.pop(old_id)
                for pid, preview_path in list(self.previews.items()):
                    if preview_path == old_path:
                        del self.previews[pid]
                evicted.append(old_path)
        return evicted

    def status_payload(self) -> dict[str, Any]:
        # Refresh at most every few seconds: with a separate yt-dlp executable this
        # lookup spawns a process, and status is polled often by the browser.
        now = time.monotonic()
        with self.lock:
            if now - self.tools_refreshed_at >= _TOOL_REFRESH_SECONDS:
                refresh_tool_cache()
                self.tools_refreshed_at = now
        with self.lock:
            vdir = str(self.user_config.videos_dir)
            mdir = str(self.user_config.music_dir)
            gdir = str(self.gifs_dir)
            allow_lan = self.allow_lan
            settings_dict = self.settings.to_dict()
            # Mask proxy credentials for display while letting user replace it cleanly.
            if settings_dict["download"]["proxy"]:
                settings_dict["download"]["proxy_display"] = redact_secrets(
                    settings_dict["download"]["proxy"]
                )
            else:
                settings_dict["download"]["proxy_display"] = ""
            # Never expose raw notification tokens in status JSON.
            notif = settings_dict["notifications"]
            notif["has_ntfy_token"] = bool(notif.get("ntfy_token"))
            notif["has_telegram_token"] = bool(notif.get("telegram_bot_token"))
            notif["ntfy_token"] = ""
            notif["telegram_bot_token"] = ""
        return {
            "version": __version__,
            "allow_lan": allow_lan,
            "tools": {
                "yt_dlp": yt_dlp_available(),
                "yt_dlp_version": ytdlp_version(),
                "ffmpeg": ffmpeg_available(),
                "deno": deno_available(),
                "impersonation": impersonation_available(),
            },
            "folders": {
                "videos_dir": vdir,
                "music_dir": mdir,
                "gifs_dir": gdir,
                "config_file": str(self.paths.config_file),
            },
            "settings": settings_dict,
            "choices": {
                "audio_formats": list(AUDIO_FORMATS),
                "max_heights": [None, *ALLOWED_MAX_HEIGHTS],
                "dithers": list(GIF_DITHERS),
                "gif_presets": [
                    {
                        "id": spec.preset.value,
                        "label": spec.label,
                        "description": spec.description,
                        "fps": spec.fps,
                        "width": spec.width,
                        "max_colors": spec.max_colors,
                        "dither": spec.dither,
                    }
                    for spec in PRESET_SPECS.values()
                ],
            },
        }

    def list_gifs(self) -> list[dict[str, Any]]:
        gifs_dir = self.gifs_dir
        if not gifs_dir.is_dir():
            return []
        items: list[dict[str, Any]] = []
        for entry in gifs_dir.iterdir():
            if not entry.is_file() or entry.suffix.lower() != ".gif":
                continue
            if entry.name.startswith("."):
                continue
            try:
                stat = entry.stat()
            except OSError:
                continue
            if stat.st_size <= 0:
                # Empty placeholder claimed by an in-flight or crashed conversion.
                continue
            encoded = urllib.parse.quote(entry.name)
            items.append(
                {
                    "name": entry.name,
                    "path": str(entry),
                    "size_bytes": stat.st_size,
                    "mtime": stat.st_mtime,
                    "url": f"/api/gifs/{encoded}",
                    "download_url": f"/api/gifs/{encoded}?download=1",
                }
            )
        items.sort(key=lambda item: float(item["mtime"]), reverse=True)
        return items


class _WebHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], state: WebAppState) -> None:
        self.app_state = state
        if _is_ipv6_literal(server_address[0]):
            self.address_family = socket.AF_INET6
        super().__init__(server_address, _RequestHandler)

    def server_bind(self) -> None:
        if self.address_family == socket.AF_INET6:
            # "::" stands for every interface, IPv4 included. Linux does that by default,
            # Windows does not; a system that cannot keeps to IPv6.
            with contextlib.suppress(OSError, AttributeError):
                self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()


class _RequestHandler(BaseHTTPRequestHandler):
    server: _WebHTTPServer

    def log_message(self, format: str, *args: Any) -> None:
        # Keep terminal quiet unless there is an explicit server error.
        del format, args

    @property
    def state(self) -> WebAppState:
        return self.server.app_state

    def _check_host(self) -> bool:
        if not _is_allowed_host(self.headers.get("Host", ""), allow_lan=self.state.allow_lan):
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden host header"})
            return False
        return True

    def _client_ip(self) -> str:
        addr = str(self.client_address[0]) if self.client_address else ""
        # How a server bound to "::" sees an IPv4 client.
        return addr.removeprefix("::ffff:") if "." in addr else addr

    def _is_local_client(self) -> bool:
        """Whether the request comes from a program on this machine, for itself.

        A connection from loopback is not enough: a reverse proxy here (``tailscale
        serve``, nginx, a tunnel) connects from loopback too, on behalf of anyone. The
        request must also be addressed to loopback and carry no proxy's header.
        """
        return (
            _is_loopback_ip(self._client_ip())
            and _extract_host(self.headers.get("Host", "")) in _LOOPBACK_HOSTS
            and not any(name in self.headers for name in _PROXY_HEADERS)
        )

    def _is_authenticated(self) -> bool:
        """Local clients need no PIN; every other one needs the auth cookie."""
        if self._is_local_client():
            return True
        if not self.state.allow_lan:
            return False
        raw_cookie = self.headers.get("Cookie", "")
        if not raw_cookie:
            return False
        jar: SimpleCookie = SimpleCookie()
        try:
            jar.load(raw_cookie)
        except Exception:
            return False
        morsel = jar.get(_AUTH_COOKIE_NAME)
        if morsel is None:
            return False
        with self.state.lock:
            expected = self.state.auth_cookie_value
        return _same_secret(morsel.value, expected)

    def _status(self) -> dict[str, Any]:
        """The status, and whether this client may use what only works on this computer."""
        return {**self.state.status_payload(), "local_client": self._is_local_client()}

    def _require_auth(self) -> bool:
        if self._is_authenticated():
            return True
        self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "PIN authentication required"})
        return False

    def _auth_cookie_header(self) -> str:
        with self.state.lock:
            val = self.state.auth_cookie_value
        return f"{_AUTH_COOKIE_NAME}={val}; HttpOnly; SameSite=Strict; Path=/"

    def _send_pin_page(self, error_msg: str = "", status: int = HTTPStatus.UNAUTHORIZED) -> None:
        html = _PIN_PAGE_HTML.replace("__PIN_ERROR__", error_msg)
        self._send_bytes(status, html.encode("utf-8"), "text/html; charset=utf-8")

    def _check_csrf(self) -> bool:
        token = self.headers.get("X-Session-Token", "")
        if not token or not _same_secret(token, self.state.session_token):
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "Invalid or missing session token"})
            return False
        return True

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _send_bytes(
        self,
        status: int,
        data: bytes,
        content_type: str,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _read_json(self) -> dict[str, Any] | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid Content-Length"})
            return None
        if length < 0 or length > _MAX_JSON_BYTES:
            self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "Payload too large"})
            return None
        raw = self.rfile.read(length) if length else b"{}"
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON body"})
            return None
        if not isinstance(parsed, dict):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Expected a JSON object"})
            return None
        return parsed

    def _serve_file(
        self,
        path: Path,
        *,
        content_type: str | None = None,
        download: bool = False,
    ) -> None:
        if not path.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "File not found"})
            return
        size = path.stat().st_size
        ctype = content_type or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        range_header = self.headers.get("Range")

        start = 0
        end = size - 1
        status = HTTPStatus.OK
        if range_header and range_header.startswith("bytes=") and size > 0:
            spec = range_header[6:].split(",", 1)[0].strip()
            low_s, _, high_s = spec.partition("-")
            try:
                if low_s:
                    start = int(low_s)
                    end = int(high_s) if high_s else size - 1
                elif high_s:
                    suffix_len = int(high_s)
                    start = max(0, size - suffix_len)
                    end = size - 1
                if start < 0 or start >= size or end < start:
                    self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
                end = min(end, size - 1)
                status = HTTPStatus.PARTIAL_CONTENT
            except ValueError:
                start, end, status = 0, size - 1, HTTPStatus.OK

        to_send = max(0, end - start + 1) if size > 0 else 0
        try:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(to_send))
            if status == HTTPStatus.PARTIAL_CONTENT:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            if download:
                safe_name = urllib.parse.quote(path.name)
                self.send_header(
                    "Content-Disposition",
                    f"attachment; filename*=UTF-8''{safe_name}",
                )
            self.end_headers()
            if to_send > 0:
                with path.open("rb") as f:
                    f.seek(start)
                    remaining = to_send
                    while remaining > 0:
                        chunk = f.read(min(_STREAM_CHUNK, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def do_GET(self) -> None:
        if not self._check_host():
            return
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        if path == "/":
            if not self._is_authenticated():
                self._send_pin_page(status=HTTPStatus.OK)
                return

            html_file = STATIC_DIR / "index.html"
            html = html_file.read_text(encoding="utf-8").replace(
                "__SESSION_TOKEN__", self.state.session_token
            )
            self._send_bytes(HTTPStatus.OK, html.encode("utf-8"), "text/html; charset=utf-8")
            return

        if path.startswith("/static/"):
            rel = urllib.parse.unquote(path[len("/static/") :])
            if "\x00" in rel:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid static path"})
                return
            try:
                target = ensure_within(STATIC_DIR, STATIC_DIR / rel)
            except ValidationError:
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Invalid static path"})
                return
            self._serve_file(target)
            return

        if not self._require_auth():
            return

        if path == "/api/phone":
            self._send_json(HTTPStatus.OK, self.state.phone_payload())
            return

        if path == "/api/status":
            self._send_json(HTTPStatus.OK, self._status())
            return

        if path == "/api/settings":
            self._send_json(HTTPStatus.OK, self._status())
            return

        if path == "/api/jobs":
            self._send_json(HTTPStatus.OK, {"jobs": self.state.jobs.list_jobs()})
            return

        if path.startswith("/api/jobs/") and path.endswith("/events"):
            job_id = path[len("/api/jobs/") : -len("/events")].strip("/")
            self._handle_job_events(job_id)
            return

        job_file = _JOB_FILE_RE.match(path)
        if job_file and not job_file[3]:
            # The number stands for a path the job recorded; the client never names one.
            output = self.state.jobs.output_path(job_file[1], int(job_file[2]))
            if output is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "File not found"})
                return
            self._serve_file(output, download=query.get("download", ["0"])[0] == "1")
            return

        if path.startswith("/api/jobs/"):
            job_id = path[len("/api/jobs/") :].strip("/")
            job = self.state.jobs.get_job(job_id)
            if job is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Job not found"})
                return
            self._send_json(HTTPStatus.OK, {"job": job})
            return

        if path == "/api/gifs":
            self._send_json(HTTPStatus.OK, {"gifs": self.state.list_gifs()})
            return

        if path.startswith("/api/gifs/"):
            name = urllib.parse.unquote(path[len("/api/gifs/") :])
            if not name or any(char in name for char in "/\\\x00"):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid GIF name"})
                return
            gifs_dir = self.state.gifs_dir
            try:
                target = ensure_within(gifs_dir, gifs_dir / name)
            except ValidationError:
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden path"})
                return
            download = query.get("download", ["0"])[0] == "1"
            self._serve_file(target, content_type="image/gif", download=download)
            return

        if path.startswith("/api/preview/"):
            pid = path[len("/api/preview/") :].strip("/")
            with self.state.lock:
                video_path = self.state.previews.get(pid)
            if video_path is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Preview not found"})
                return
            self._serve_file(video_path)
            return

        if path == "/api/audit":
            with self.state.lock:
                roots = [self.state.user_config.videos_dir, self.state.user_config.music_dir]
            reports = audit_all(self.state.paths.archives_dir, roots)
            self._send_json(
                HTTPStatus.OK,
                {
                    "archives": [
                        {
                            "name": r.archive.name,
                            "total": len(r.findings),
                            "present": r.present,
                            "missing": r.missing,
                            "unverified": r.unverified,
                            "unavailable": r.unavailable,
                            "missing_ids": list(r.missing_ids[:25]),
                        }
                        for r in reports
                    ]
                },
            )
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    def do_POST(self) -> None:
        if not self._check_host():
            return
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path

        # PIN authentication endpoint is intentionally accessible before CSRF/cookie auth.
        if path == "/api/auth/pin":
            body = self._read_json()
            if body is None:
                return
            self._handle_pin_login(body)
            return

        if not self._require_auth() or not self._check_csrf():
            return

        if path == "/api/upload":
            self._handle_upload()
            return

        body = self._read_json()
        if body is None:
            return

        if path == "/api/phone/rotate-pin":
            self.state.rotate_pin()
            self._send_json(HTTPStatus.OK, self.state.phone_payload())
            return

        if path == "/api/notifications/test":
            self._handle_test_notification()
            return

        if path == "/api/probe":
            self._handle_probe(body)
            return

        if path == "/api/check-url":
            self._handle_check_url(body)
            return

        if path == "/api/jobs/clear":
            self.state.jobs.clear_history()
            self._send_json(HTTPStatus.OK, {"ok": True})
            return

        if path == "/api/jobs/download":
            self._handle_start_download(body)
            return

        if path == "/api/jobs/local-gif":
            self._handle_start_local_gif(body)
            return

        if path.startswith("/api/jobs/") and path.endswith("/cancel"):
            job_id = path[len("/api/jobs/") : -len("/cancel")].strip("/")
            if not self.state.jobs.cancel_job(job_id):
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Job not found"})
                return
            self._send_json(HTTPStatus.OK, {"ok": True})
            return

        if path.startswith("/api/jobs/") and path.endswith("/retry"):
            self._handle_retry(path[len("/api/jobs/") : -len("/retry")].strip("/"))
            return

        job_file = _JOB_FILE_RE.match(path)
        if job_file and job_file[3]:
            self._handle_reveal(job_file[1], int(job_file[2]))
            return

        if path == "/api/settings":
            self._handle_update_settings(body)
            return

        if path == "/api/audit/repair":
            self._handle_audit_repair()
            return

        if path == "/api/shutdown":
            self._send_json(HTTPStatus.OK, {"ok": True})
            self.state.shutdown_requested.set()
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    def do_DELETE(self) -> None:
        if not self._check_host() or not self._require_auth() or not self._check_csrf():
            return
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        if path.startswith("/api/gifs/"):
            name = urllib.parse.unquote(path[len("/api/gifs/") :])
            if not name or any(char in name for char in "/\\\x00"):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid GIF name"})
                return
            gifs_dir = self.state.gifs_dir
            try:
                target = ensure_within(gifs_dir, gifs_dir / name)
            except ValidationError:
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden path"})
                return
            if not target.is_file() or target.suffix.lower() != ".gif":
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "GIF not found"})
                return
            try:
                target.unlink()
            except OSError as ex:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(ex)})
                return
            self._send_json(HTTPStatus.OK, {"ok": True})
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    # -- endpoint handlers ---------------------------------------------------

    def _handle_job_events(self, job_id: str) -> None:
        snapshot, q = self.state.jobs.subscribe(job_id)
        if snapshot is None:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Job not found"})
            return
        try:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()

            init_payload = json.dumps({"type": "snapshot", "job": snapshot}, ensure_ascii=False)
            self.wfile.write(f"data: {init_payload}\n\n".encode())
            self.wfile.flush()

            while True:
                try:
                    event = q.get(timeout=15.0)
                except queue.Empty:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                    continue
                if event is None:
                    break
                encoded = json.dumps(event, ensure_ascii=False)
                self.wfile.write(f"data: {encoded}\n\n".encode())
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        finally:
            self.state.jobs.unsubscribe(job_id, q)

    def _handle_upload(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid Content-Length"})
            return
        if length <= 0:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Empty upload"})
            return
        if length > _MAX_UPLOAD_BYTES:
            self._send_json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "File exceeds 4 GB limit"}
            )
            return

        raw_name = urllib.parse.unquote(self.headers.get("X-Filename", "video.mp4"))
        original_name = Path(raw_name).name or "video.mp4"
        suffix = Path(original_name).suffix.lower() or ".mp4"
        if suffix not in VIDEO_EXTENSIONS:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": f"Unsupported video extension {suffix!r}"},
            )
            return

        upload_id = uuid.uuid4().hex[:12]
        uploads_dir = self.state.uploads_dir
        uploads_dir.mkdir(parents=True, exist_ok=True)
        dest = uploads_dir / f"{upload_id}{suffix}"
        try:
            remaining = length
            with dest.open("wb") as f:
                while remaining > 0:
                    chunk = self.rfile.read(min(_STREAM_CHUNK, remaining))
                    if not chunk:
                        break
                    f.write(chunk)
                    remaining -= len(chunk)
        except OSError as ex:
            dest.unlink(missing_ok=True)
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(ex)})
            return
        if remaining > 0:
            dest.unlink(missing_ok=True)
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Upload incomplete"})
            return

        for old_path in self.state.register_upload(upload_id, dest, original_name):
            with contextlib.suppress(OSError):
                old_path.unlink(missing_ok=True)
        preview_id = self.state.register_preview(dest)
        info = probe_video(dest)
        self._send_json(
            HTTPStatus.OK,
            {
                "upload_id": upload_id,
                "filename": original_name,
                "preview_url": f"/api/preview/{preview_id}",
                "info": info.to_dict()
                if info
                else {"name": original_name, "size_bytes": dest.stat().st_size},
            },
        )

    def _handle_probe(self, body: dict[str, Any]) -> None:
        if not self._is_local_client():
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {"error": "Local file paths are only allowed on this computer."},
            )
            return
        raw_path = str(body.get("path", "")).strip()
        try:
            video_path = validate_local_video(raw_path, self.state.paths.app_dir)
        except ValidationError as ex:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(ex)})
            return
        preview_id = self.state.register_preview(video_path)
        info = probe_video(video_path)
        self._send_json(
            HTTPStatus.OK,
            {
                "path": str(video_path),
                "filename": video_path.name,
                "preview_url": f"/api/preview/{preview_id}",
                "info": info.to_dict()
                if info
                else {"name": video_path.name, "path": str(video_path)},
            },
        )

    def _parse_gif_options(self, data: dict[str, Any]) -> GifOptions:
        preset_raw = str(data.get("preset", "balanced")).strip().lower()
        start = str(data.get("start") or "").strip() or None
        end = str(data.get("end") or "").strip() or None
        keep_source = bool(data.get("keep_source", False))
        loop_raw = data.get("loop", 0)
        try:
            loop = int(loop_raw) if not isinstance(loop_raw, bool) else 0
        except (TypeError, ValueError) as ex:
            raise ValidationError("Invalid loop count") from ex

        if preset_raw == "custom":
            try:
                fps = int(data.get("fps", 15))
            except (TypeError, ValueError) as ex:
                raise ValidationError("FPS must be a whole number (1-60)") from ex
            raw_width = data.get("width")
            if raw_width in (None, "", "orig", "original"):
                width: int | None = None
            else:
                try:
                    width = int(raw_width)
                except (TypeError, ValueError) as ex:
                    raise ValidationError("Width must be 64-1920 or blank for original") from ex
            dither = str(data.get("dither") or "sierra2_4a").strip()
            try:
                max_colors = int(data.get("max_colors", 256))
            except (TypeError, ValueError) as ex:
                raise ValidationError("Max colors must be a whole number (2-256)") from ex
            return GifOptions(
                fps=fps,
                width=width,
                start=start,
                end=end,
                max_colors=max_colors,
                dither=dither,
                loop=loop,
                keep_source=keep_source,
            )

        return GifOptions.from_preset(
            GifPreset(preset_raw),
            start=start,
            end=end,
            loop=loop,
            keep_source=keep_source,
        )

    def _may_download_from(self, raw_url: str) -> bool:
        """Whether this client may have ``raw_url`` downloaded; answers the request if not."""
        if self._is_local_client():
            return True
        try:
            checked_url = validate_url(raw_url)
        except ValidationError as ex:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(ex)})
            return False
        if _blocked_remote_target(checked_url):
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {
                    "error": (
                        "Remote clients may not download from local or private network addresses."
                    )
                },
            )
            return False
        return True

    def _handle_retry(self, job_id: str) -> None:
        if self.state.jobs.get_job(job_id) is None:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Job not found"})
            return
        request = self.state.jobs.retry_request(job_id)
        if request is None:
            self._send_json(HTTPStatus.CONFLICT, {"error": "This job cannot be retried."})
            return
        if not self._may_download_from(request.raw_url):
            return
        with self.state.lock:
            config = self.state.user_config
            settings = self.state.settings
            paths = self.state.paths
        try:
            job = self.state.jobs.retry(job_id, config=config, paths=paths, settings=settings)
        except ValidationError as ex:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(ex)})
            return
        self._send_json(HTTPStatus.ACCEPTED, {"job": job.to_dict(include_logs=False)})

    def _handle_reveal(self, job_id: str, number: int) -> None:
        if not self._is_local_client():
            self._send_json(
                HTTPStatus.FORBIDDEN, {"error": "Folders only open on the computer itself."}
            )
            return
        output = self.state.jobs.output_path(job_id, number)
        if output is None:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "File not found"})
            return
        if not open_folder(output.parent):
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": f"The folder could not be opened: {output.parent}"},
            )
            return
        self._send_json(HTTPStatus.OK, {"ok": True})

    def _handle_check_url(self, body: dict[str, Any]) -> None:
        raw_url = str(body.get("url", "")).strip()
        mode_raw = str(body.get("mode", "mp4")).strip().lower()
        try:
            mode = DownloadMode(mode_raw)
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Unknown mode: {mode_raw!r}"})
            return
        if not self._may_download_from(raw_url):
            return
        if not self.state.check_lock.acquire(blocking=False):
            self._send_json(HTTPStatus.CONFLICT, {"error": "Another link is being checked."})
            return
        try:
            found = check_url(
                raw_url,
                mode=mode,
                playlist_all=bool(body.get("playlist_all", False)),
                config=self.state.user_config,
                archives_dir=self.state.paths.archives_dir,
                settings=self.state.settings,
                cancel=self.state.stop_checks,
            )
        except ValidationError as ex:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": redact_secrets(str(ex))})
            return
        finally:
            self.state.check_lock.release()
        self._send_json(HTTPStatus.OK, found)

    def _handle_start_download(self, body: dict[str, Any]) -> None:
        raw_url = str(body.get("url", "")).strip()
        mode_raw = str(body.get("mode", "mp4")).strip().lower()
        try:
            mode = DownloadMode(mode_raw)
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Unknown mode: {mode_raw!r}"})
            return

        if not self._may_download_from(raw_url):
            return

        playlist_all = bool(body.get("playlist_all", False))
        profile_raw = str(body.get("mp4_profile", "compatibility")).strip().lower()
        mp4_profile = (
            ProfileChoice.QUALITY if profile_raw == "quality" else ProfileChoice.COMPATIBILITY
        )
        container_raw = str(body.get("container", "mkv")).strip().lower()
        remux_container = ContainerChoice.MP4 if container_raw == "mp4" else ContainerChoice.MKV

        gif_options: GifOptions | None = None
        allow_long = False
        if mode == DownloadMode.GIF:
            try:
                raw_gif = body.get("gif")
                gif_data = raw_gif if isinstance(raw_gif, dict) else {}
                gif_options = self._parse_gif_options(gif_data)
                allow_long = gif_data.get("allow_long") is True
            except (ValidationError, ValueError) as ex:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(ex)})
                return

        with self.state.lock:
            config = self.state.user_config
            settings = self.state.settings
            paths = self.state.paths

        try:
            job = self.state.jobs.start_download(
                raw_url=raw_url,
                mode=mode,
                config=config,
                paths=paths,
                settings=settings,
                playlist_all=playlist_all,
                mp4_profile=mp4_profile,
                remux_container=remux_container,
                gif_options=gif_options,
                allow_long_gif=allow_long,
                only=_picked_ids(body.get("only")),
            )
        except ValidationError as ex:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(ex)})
            return

        self._send_json(HTTPStatus.ACCEPTED, {"job": job.to_dict(include_logs=False)})

    def _handle_start_local_gif(self, body: dict[str, Any]) -> None:
        upload_id = str(body.get("upload_id") or "").strip()
        source_path_raw = str(body.get("path") or "").strip()
        display_name: str | None = None

        if upload_id:
            with self.state.lock:
                entry = self.state.uploads.get(upload_id)
            if entry is None or not entry[0].is_file():
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Uploaded video not found"})
                return
            source, display_name = entry
        elif source_path_raw:
            if not self._is_local_client():
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {
                        "error": (
                            "Local file paths are only allowed on this computer; "
                            "upload the video instead."
                        )
                    },
                )
                return
            try:
                source = validate_local_video(source_path_raw, self.state.paths.app_dir)
            except ValidationError as ex:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(ex)})
                return
            display_name = source.name
        else:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "Provide either an uploaded file or a local video path"},
            )
            return

        try:
            raw_gif = body.get("gif")
            gif_data = raw_gif if isinstance(raw_gif, dict) else body
            options = self._parse_gif_options(gif_data)
        except (ValidationError, ValueError) as ex:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(ex)})
            return

        with self.state.lock:
            config = self.state.user_config
            paths = self.state.paths
            notifications = self.state.settings.notifications

        try:
            job = self.state.jobs.start_local_gif(
                source=source,
                options=options,
                config=config,
                paths=paths,
                display_name=display_name,
                notifications=notifications,
                allow_long=gif_data.get("allow_long") is True,
            )
        except ValidationError as ex:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(ex)})
            return
        self._send_json(HTTPStatus.ACCEPTED, {"job": job.to_dict(include_logs=False)})

    def _handle_pin_login(self, body: dict[str, Any]) -> None:
        if not self.state.allow_lan:
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "Remote access is disabled"})
            return
        supplied = str(body.get("pin") or "").strip()
        accepted = self.state.try_pin(self._client_ip(), supplied)
        if accepted is None:
            self._send_json(
                HTTPStatus.TOO_MANY_REQUESTS,
                {"error": "Too many failed attempts. Wait a few minutes."},
            )
            return
        if not accepted:
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Invalid PIN"})
            return
        payload = json.dumps({"ok": True}).encode("utf-8")
        self._send_bytes(
            HTTPStatus.OK,
            payload,
            "application/json; charset=utf-8",
            extra_headers={"Set-Cookie": self._auth_cookie_header()},
        )

    def _handle_test_notification(self) -> None:
        with self.state.lock:
            notif_settings = self.state.settings.notifications
        if not notif_settings.has_channel:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "Configure an ntfy topic or Telegram bot token + chat ID first."},
            )
            return
        event = NotificationEvent(
            title="yt-dlp Studio Test",
            message="Phone notifications are connected and working!",
            status="test",
            mode="test",
        )
        results = dispatch_notification(notif_settings, event, force=True)
        items = [{"channel": ch, "ok": ok, "detail": detail} for ch, ok, detail in results]
        any_ok = any(ok for _, ok, _ in results)
        self._send_json(
            HTTPStatus.OK if any_ok else HTTPStatus.BAD_GATEWAY,
            {"ok": any_ok, "results": items},
        )

    def _handle_update_settings(self, body: dict[str, Any]) -> None:
        with self.state.lock:
            base = self.state.paths.config_file.parent
            new_vdir = self.state.user_config.videos_dir
            new_mdir = self.state.user_config.music_dir

            folders = body.get("folders")
            if isinstance(folders, dict):
                v_raw = folders.get("videos_dir")
                m_raw = folders.get("music_dir")
                try:
                    if isinstance(v_raw, str) and v_raw.strip() and "\x00" not in v_raw:
                        new_vdir = normalize_user_path(v_raw.strip(), base)
                    if isinstance(m_raw, str) and m_raw.strip() and "\x00" not in m_raw:
                        new_mdir = normalize_user_path(m_raw.strip(), base)
                except ValidationError as ex:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(ex)})
                    return

            saved = self.state.settings.to_dict()
            merged = self.state.settings.to_dict()
            incoming = body.get("settings")
            if isinstance(incoming, dict):
                for section_key, section_val in incoming.items():
                    if section_key in merged and isinstance(section_val, dict):
                        updated_section = dict(merged[section_key])
                        # Keep existing secrets unchanged when frontend sends masked placeholder.
                        incoming_values = dict(section_val)
                        if section_key == "download" and incoming_values.get("proxy") == "__KEEP__":
                            incoming_values.pop("proxy", None)
                        if section_key == "notifications":
                            for secret_key in ("ntfy_token", "telegram_bot_token"):
                                if incoming_values.get(secret_key) == "__KEEP__":
                                    incoming_values.pop(secret_key, None)
                        updated_section.update(incoming_values)
                        merged[section_key] = updated_section

            issues: list[SettingsIssue] = []
            validated = AppSettings.from_dict(merged, issues)
            # An unusable value must not cost the user the one saved before: keep that one,
            # not the default from_dict falls back to.
            for number, issue in enumerate(issues):
                section_key, _, key = issue.field.partition(".")
                if issue.fallback is not None and key in saved.get(section_key, {}):
                    merged[section_key][key] = saved[section_key][key]
                    # Not the value itself: it may be a token or a proxy password.
                    issues[number] = replace(issue, fallback="the saved value")
            if issues:
                validated = AppSettings.from_dict(merged)

            # Memory follows only once the file is written.
            new_cfg = {
                **self.state.cfg,
                "videos_dir": to_config_path(new_vdir, base),
                "music_dir": to_config_path(new_mdir, base),
            }
            try:
                new_vdir.mkdir(parents=True, exist_ok=True)
                new_mdir.mkdir(parents=True, exist_ok=True)
                save_settings(self.state.paths.config_file, new_cfg, validated)
            except OSError as ex:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(ex)})
                return

            self.state.cfg.update(new_cfg)
            self.state.user_config = UserConfig(
                app=self.state.user_config.app,
                videos_dir=new_vdir,
                music_dir=new_mdir,
                saved_at=self.state.cfg.get("saved_at"),
            )
            self.state.settings = validated
            register_proxy(validated.download.proxy)

        self._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "issues": [
                    {"field": i.field, "problem": i.problem, "fallback": i.fallback} for i in issues
                ],
                "status": self._status(),
            },
        )

    def _handle_audit_repair(self) -> None:
        with self.state.lock:
            roots = [self.state.user_config.videos_dir, self.state.user_config.music_dir]
        reports = audit_all(self.state.paths.archives_dir, roots)
        repaired: list[dict[str, Any]] = []
        try:
            for report in reports:
                plan = plan_repair(report)
                if not plan.remove:
                    continue
                result = apply_repair(plan, self.state.paths.archives_dir)
                if result.removed:
                    repaired.append(
                        {
                            "archive": result.archive.name,
                            "removed": len(result.removed),
                            "backup": str(result.backup) if result.backup else None,
                        }
                    )
        except OSError as ex:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(ex)})
            return
        self._send_json(HTTPStatus.OK, {"ok": True, "repaired": repaired})


def create_server(
    state: WebAppState, *, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT
) -> _WebHTTPServer:
    """Bind the Web GUI server, falling back to an ephemeral port if ``port`` is in use."""
    state.jobs.use_history(state.paths.logs_dir / "web_history.json")
    try:
        return _WebHTTPServer((host, port), state)
    except OSError:
        if port == 0:
            raise
        return _WebHTTPServer((host, 0), state)


def _picked_ids(raw: object) -> tuple[str, ...]:
    """The ids of a download request's "only"; a request without it asks for everything."""
    if raw is None:
        return ()
    if not isinstance(raw, list) or not raw or not all(isinstance(i, str) for i in raw):
        raise ValidationError("Pick at least one video.")
    return tuple(dict.fromkeys(raw))


def _is_wsl() -> bool:
    """Return True when running inside Windows Subsystem for Linux."""
    if os.name != "posix":
        return False
    if os.environ.get("WSL_DISTRO_NAME") or os.environ.get("WSL_INTEROP"):
        return True
    return "microsoft" in platform.release().lower()


def open_url_in_browser(url: str) -> bool:
    """Open ``url`` in the user's desktop browser, including Windows browsers from WSL."""
    if _is_wsl():
        cmd_exe = shutil.which("cmd.exe")
        if cmd_exe:
            try:
                subprocess.Popen(
                    [cmd_exe, "/c", "start", "", url],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return True
            except OSError:
                pass
        explorer = shutil.which("explorer.exe")
        if explorer:
            try:
                subprocess.Popen(
                    [explorer, url],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return True
            except OSError:
                pass
    try:
        return bool(webbrowser.open(url))
    except Exception:
        return False


def open_folder(folder: Path) -> bool:
    """Show ``folder`` in the desktop's file manager; from WSL, in the Windows one."""
    if not folder.is_dir():
        return False
    if sys.platform == "win32":
        try:
            os.startfile(folder)
        except OSError:
            return False
        return True
    command: list[str] | None = None
    explorer = shutil.which("explorer.exe") if _is_wsl() else None
    if explorer:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            windows_path = subprocess.check_output(
                ["wslpath", "-w", str(folder)], text=True, timeout=10
            )
            command = [explorer, windows_path.strip()]
    if command is None:
        opener = shutil.which("xdg-open")
        if opener is None:
            return False
        command = [opener, str(folder)]
    try:
        # In a session of its own: Ctrl+C in the server's terminal must not close it.
        subprocess.Popen(
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return False
    return True


def is_gui_running(host: str, port: int, *, timeout: float = 0.5) -> bool:
    """Return True if a ytdlp_app Web GUI server is already answering on ``host:port``."""
    return running_gui_status(host, port, timeout=timeout) is not None


def running_gui_status(host: str, port: int, *, timeout: float = 0.5) -> dict[str, Any] | None:
    """The status of the Web GUI server answering on ``host:port``, or None without one."""
    if port <= 0:
        return None
    url = f"{gui_url(host, port)}api/status"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            if resp.status != HTTPStatus.OK:
                return None
            data = json.loads(resp.read(_MAX_JSON_BYTES).decode("utf-8"))
    except (OSError, ValueError, urllib.error.URLError):
        return None
    if isinstance(data, dict) and "tools" in data and "version" in data:
        return data
    return None


@contextlib.contextmanager
def _stop_on_signals(server: _WebHTTPServer) -> Iterator[list[int]]:
    """Turn SIGTERM and SIGHUP into an orderly stop; yields the signals received.

    Left to their default they end the process on the spot: yt-dlp and ffmpeg run in
    process groups of their own and would go on without it, and the uploads would stay.
    A signal that is ignored (SIGHUP under nohup) stays ignored. Windows ends a process
    without asking it; its job object takes the children along.
    """
    received: list[int] = []
    if sys.platform == "win32" or threading.current_thread() is not threading.main_thread():
        yield received
        return

    def stop(signum: int, _frame: object) -> None:
        received.append(signum)
        # shutdown() waits for serve_forever, which this handler interrupted.
        threading.Thread(target=server.shutdown, daemon=True).start()

    previous = {
        number: signal.signal(number, stop)
        for number in (signal.SIGTERM, signal.SIGHUP)
        if signal.getsignal(number) not in (signal.SIG_IGN, None)
    }
    try:
        yield received
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def browser_address(host: str) -> str:
    """The address to open for a server bound to ``host`` (loopback if to every interface)."""
    return DEFAULT_HOST if host in ("0.0.0.0", "::", "") else host


def _is_ipv6_literal(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).version == 6
    except ValueError:
        return False


def gui_url(host: str, port: int) -> str:
    """The address of the page served on ``host:port``; an IPv6 literal goes in brackets."""
    return f"http://[{host}]:{port}/" if _is_ipv6_literal(host) else f"http://{host}:{port}/"


def serve_web_gui(
    state: WebAppState,
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    open_browser: bool = True,
    on_ready: Any | None = None,
    reuse_running: bool = True,
) -> int:
    """Start the local Web GUI server and block until Ctrl+C, a signal or a shutdown request.

    When ``reuse_running`` is True and an instance is already listening on ``host:port``,
    opens that URL in the browser instead of spawning a duplicate server.
    """
    local_check_host = browser_address(host)
    if reuse_running and port > 0 and is_gui_running(local_check_host, port):
        state.reused_running = True
        url = gui_url(local_check_host, port)
        if callable(on_ready):
            on_ready(url)
        if open_browser:
            open_url_in_browser(url)
        return 0

    server = create_server(state, host=host, port=port)
    raw_host, actual_port = server.server_address[:2]
    actual_host = raw_host.decode("ascii") if isinstance(raw_host, bytes | bytearray) else raw_host
    state.bound_port = int(actual_port)
    url = gui_url(browser_address(actual_host), int(actual_port))
    if callable(on_ready):
        on_ready(url)
    if open_browser:
        threading.Timer(0.25, lambda: open_url_in_browser(url)).start()
    with _stop_on_signals(server) as received:
        try:
            server.serve_forever(poll_interval=0.25)
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
            state.cleanup()
    if received:
        # Everything is stopped; now end the way the sender of the signal expects.
        signal.raise_signal(received[0])
    return 0

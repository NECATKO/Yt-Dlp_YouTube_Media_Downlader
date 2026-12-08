"""Phone push notifications via ntfy and Telegram Bot API (stdlib only).

Designed to be best-effort: a failed notification (offline machine, wrong token,
rate limit) never interrupts or fails a download or GIF conversion.
"""

from __future__ import annotations

import http.client
import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .redact import redact_secrets

if TYPE_CHECKING:
    from collections.abc import Callable

    from .settings import NotificationSettings

_NOTIFY_TIMEOUT = 8.0

_STATUS_TAG = {
    "completed": "white_check_mark",
    "partial": "warning",
    "failed": "x",
    "banned": "octagonal_sign",
    "test": "bell",
}

_STATUS_PRIORITY = {
    "completed": "default",
    "partial": "default",
    "failed": "high",
    "banned": "high",
    "test": "default",
}

_STATUS_EMOJI = {
    "completed": "✅",
    "partial": "⚠️",
    "failed": "❌",
    "banned": "🛑",
    "test": "🔔",
}


@dataclass(frozen=True, slots=True)
class NotificationEvent:
    """One notification message to send to configured phone channels."""

    title: str
    message: str
    status: str = "completed"
    mode: str = ""


def _ntfy_url(server: str, topic: str) -> str:
    """Resolve an ntfy server + topic (or a full topic URL) into the POST URL."""
    cleaned = topic.strip()
    if cleaned.lower().startswith(("http://", "https://")):
        return cleaned
    base = server.strip().rstrip("/")
    return f"{base}/{urllib.parse.quote(cleaned.lstrip('/'), safe='/')}"


def send_ntfy(
    settings: NotificationSettings,
    event: NotificationEvent,
    *,
    opener: Callable[..., Any] = urllib.request.urlopen,
) -> tuple[bool, str]:
    """Send one notification via ntfy. Returns ``(ok, detail)``."""
    if not settings.ntfy_topic:
        return False, "ntfy topic is not configured"
    url = _ntfy_url(settings.ntfy_server, settings.ntfy_topic)
    # HTTP headers must be ASCII/latin-1 safe.
    safe_title = event.title.encode("ascii", errors="ignore").decode("ascii").strip() or "yt-dlp"
    headers = {
        "Title": safe_title,
        "Priority": _STATUS_PRIORITY.get(event.status, "default"),
        "Tags": _STATUS_TAG.get(event.status, "bell"),
        "Content-Type": "text/plain; charset=utf-8",
        "User-Agent": "ytdlp-downloader",
    }
    if settings.ntfy_token:
        headers["Authorization"] = f"Bearer {settings.ntfy_token}"

    req = urllib.request.Request(
        url,
        data=event.message.encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with opener(req, timeout=_NOTIFY_TIMEOUT) as resp:
            status = getattr(resp, "status", 200)
            if 200 <= status < 300:
                return True, f"ntfy delivered (HTTP {status})"
            return False, f"ntfy returned HTTP {status}"
    except urllib.error.HTTPError as ex:
        return False, f"ntfy HTTP {ex.code}: {ex.reason}"
    except (OSError, ValueError, http.client.HTTPException) as ex:
        # HTTPException: InvalidURL (a bad port, a space in the topic URL) and other
        # protocol errors; ValueError: a UnicodeError for a non-ASCII character in
        # the URL or the token header.
        return False, f"ntfy error: {redact_secrets(str(ex))}"


def send_telegram(
    settings: NotificationSettings,
    event: NotificationEvent,
    *,
    opener: Callable[..., Any] = urllib.request.urlopen,
) -> tuple[bool, str]:
    """Send one notification via Telegram Bot API. Returns ``(ok, detail)``."""
    if not settings.telegram_bot_token or not settings.telegram_chat_id:
        return False, "Telegram bot token or chat ID is not configured"

    emoji = _STATUS_EMOJI.get(event.status, "🔔")
    text = f"{emoji} {event.title}\n{event.message}"
    url = f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage"
    payload = json.dumps(
        {"chat_id": settings.telegram_chat_id, "text": text},
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "ytdlp-downloader",
        },
        method="POST",
    )
    try:
        with opener(req, timeout=_NOTIFY_TIMEOUT) as resp:
            status = getattr(resp, "status", 200)
            if 200 <= status < 300:
                return True, "Telegram message sent"
            return False, f"Telegram returned HTTP {status}"
    except urllib.error.HTTPError as ex:
        return False, f"Telegram HTTP {ex.code}: {ex.reason}"
    except (OSError, ValueError, http.client.HTTPException) as ex:
        return False, f"Telegram error: {redact_secrets(str(ex))}"


def dispatch_notification(
    settings: NotificationSettings,
    event: NotificationEvent,
    *,
    force: bool = False,
    opener: Callable[..., Any] = urllib.request.urlopen,
) -> list[tuple[str, bool, str]]:
    """Send ``event`` to every configured channel allowed by ``settings``.

    Returns a list of ``(channel_name, ok, detail)`` tuples.
    """
    if not force:
        if not settings.enabled:
            return []
        if event.status == "completed" and not settings.notify_on_success:
            return []
        if event.status in ("partial", "failed", "banned") and not settings.notify_on_failure:
            return []

    results: list[tuple[str, bool, str]] = []
    if settings.ntfy_topic:
        ok, detail = send_ntfy(settings, event, opener=opener)
        results.append(("ntfy", ok, detail))
    if settings.telegram_bot_token and settings.telegram_chat_id:
        ok, detail = send_telegram(settings, event, opener=opener)
        results.append(("telegram", ok, detail))
    return results


def notify_async(settings: NotificationSettings, event: NotificationEvent) -> None:
    """Fire notifications in a daemon thread so callers never block."""
    if not settings.enabled or not settings.has_channel:
        return
    threading.Thread(
        target=dispatch_notification,
        args=(settings, event),
        name="phone-notify",
        daemon=True,
    ).start()


__all__ = [
    "NotificationEvent",
    "dispatch_notification",
    "notify_async",
    "send_ntfy",
    "send_telegram",
]

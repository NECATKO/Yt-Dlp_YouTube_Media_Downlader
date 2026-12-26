"""What a link holds, asked before anything is downloaded (the Web GUI's "Check URL")."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..exceptions import PlaylistError, ValidationError
from ..exec import find_ban_signal, run_capture
from ..i18n import t
from ..models import DownloadMode
from ..netctx import LISTING_TIMEOUT_SECONDS, NetworkContext
from ..planning import plan_targets
from ..playlist import (
    PlaylistListing,
    channel_id_from_url,
    channel_root_url,
    fetch_info,
    get_playlist_id,
    is_channel_url,
    is_playlist_url,
    is_video_id,
    is_whole_list_url,
    listing_from_info,
    read_archive_ids,
)
from ..redact import register_proxy
from ..run_notes import reason_in_text
from ..system import deno_available, yt_dlp_available
from ..validators import validate_url

if TYPE_CHECKING:
    import threading
    from pathlib import Path

    from ..models import UserConfig
    from ..settings import AppSettings


def _describe_video(info: dict[str, Any]) -> str:
    parts = [t("check_single")]
    if info.get("live_status") == "is_live":
        parts.append(t("check_live"))
    elif info.get("live_status") == "is_upcoming":
        parts.append(t("check_upcoming"))
    elif info.get("duration_string"):
        parts.append(str(info["duration_string"]))
    return " · ".join(parts)


def _pickable(listing: PlaylistListing, done: dict[str, set[str]]) -> list[dict[str, Any]]:
    """The videos of a YouTube list for the page to choose from, each once.

    ``done`` holds the ids already downloaded in each mode: the page can change the mode
    without asking the site again.
    """
    videos = {entry.id: entry for entry in listing.entries if is_video_id(entry.id)}
    return [
        {
            "id": entry.id,
            "title": entry.title,
            "duration": entry.duration,
            "short": entry.is_short,
            "done": [mode for mode, ids in done.items() if entry.id in ids],
        }
        for entry in videos.values()
    ]


def _downloaded(
    url: str,
    listing: PlaylistListing,
    config: UserConfig,
    settings: AppSettings,
    archives_dir: Path,
) -> dict[str, set[str]]:
    """The ids in the download archive of this list, for each mode that takes a list."""
    is_channel = is_channel_url(url)
    key = get_playlist_id(url)
    if is_channel:
        key = channel_id_from_url(url) or listing.channel_id or key
    return {
        str(mode): read_archive_ids(
            plan_targets(
                mode=mode,
                is_playlist=True,
                is_channel=is_channel,
                key=key,
                config=config,
                settings=settings,
                archives_dir=archives_dir,
                legacy_key=get_playlist_id(url) if is_channel else None,
            ).archive_path
        )
        for mode in (DownloadMode.VIDEO, DownloadMode.AUDIO, DownloadMode.ARCHIVE)
    }


def check_url(
    raw_url: str,
    *,
    mode: DownloadMode,
    playlist_all: bool,
    config: UserConfig,
    settings: AppSettings,
    archives_dir: Path,
    cancel: threading.Event,
) -> dict[str, Any]:
    """Look a link up the way a download with the same choices would, without downloading.

    Returns:
        ``title``, ``channel``, ``detail`` (the number of videos, or the length of the one
        video), ``note``, what stands in the way of a download or changes it ("" if nothing),
        ``items``, the videos of a playlist or channel to pick from, and ``tab``.

    Raises:
        ValidationError: The link cannot be used; the text says why.
    """
    entered = validate_url(raw_url)
    archive = mode == DownloadMode.ARCHIVE
    url = (channel_root_url(entered) or entered) if archive else entered
    whole = is_whole_list_url(url)
    as_list = whole or (is_playlist_url(url) and playlist_all and mode != DownloadMode.GIF)

    if not yt_dlp_available():
        raise ValidationError("yt-dlp not found. Please run the installer first.")
    register_proxy(settings.download.proxy)
    network = NetworkContext(settings, deno_available())
    try:
        info = fetch_info(
            url,
            network.listing_args(archive=archive),
            lambda cmd: run_capture(cmd, timeout=LISTING_TIMEOUT_SECONDS, cancel=cancel),
            whole_list=as_list,
        )
    except KeyboardInterrupt:
        raise ValidationError("Operation cancelled.") from None
    except PlaylistError as ex:
        if find_ban_signal(str(ex)) is not None:
            raise ValidationError(t("check_blocked")) from ex
        raise ValidationError(reason_in_text(str(ex))) from ex

    note = ""
    if whole and mode == DownloadMode.GIF:
        note = t("check_gif_list")
    elif url != entered:
        note = t("archive_channel_scope", entered=entered, effective=url)
    # Another site's link can turn out to be a list as well.
    is_list = as_list or isinstance(info.get("entries"), list)
    listing = listing_from_info(url, info) if is_list else None
    items: list[dict[str, Any]] = []
    if listing is not None and as_list and mode != DownloadMode.GIF:
        items = _pickable(listing, _downloaded(url, listing, config, settings, archives_dir))
    title = info.get("title") or url
    channel = info.get("channel") or info.get("uploader") or ""
    return {
        "title": str(title),
        "channel": "" if channel == title else str(channel),
        "detail": listing.describe() if listing is not None else _describe_video(info),
        "note": note,
        "items": items,
        # Archive mode takes the whole channel for this link, the other modes one tab.
        "tab": (channel_root_url(entered) or entered) != entered,
    }

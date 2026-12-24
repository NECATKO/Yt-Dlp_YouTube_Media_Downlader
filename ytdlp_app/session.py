"""Interactive session management for ytdlp_app.

This module handles the main application loop, user interaction, and
download process coordination.
"""

from __future__ import annotations

import re
import shutil
from datetime import datetime
from enum import IntEnum
from typing import TYPE_CHECKING, TypeVar

from .archive_audit import run_menu as run_archive_tools
from .evidence import MediaIndex, locate
from .exceptions import ValidationError
from .exec import BAN_RETURN_CODE, run_capture, run_cmd_tee
from .gif import (
    MAX_FPS,
    MAX_WIDTH,
    MIN_FPS,
    MIN_WIDTH,
    GifCancelledError,
    GifError,
    GifOptions,
    GifPreset,
    convert_video_to_gif,
    format_timestamp,
    is_single_video_url_for_gif,
    keep_gif_source,
    long_gif,
    looks_like_local_video,
    parse_timestamp,
    probe_video,
    resolve_gif_output_path,
    validate_local_video,
)
from .i18n import t
from .logging_utils import Colors, append_log, log_error, now_stamp, paint
from .models import (
    AppPaths,
    ContainerChoice,
    DownloadMode,
    DownloadPlan,
    GifPresetChoice,
    ModeChoice,
    PlaylistChoice,
    PlaylistEntry,
    ProfileChoice,
    UserConfig,
)
from .netctx import LISTING_TIMEOUT_SECONDS, NetworkContext
from .notify import NotificationEvent, notify_async
from .outcome import RunOutcome, RunStatus, StageReport, describe, evaluate, read_manifest
from .planning import plan_targets
from .playlist import (
    PlaylistListing,
    channel_id_from_url,
    channel_root_url,
    fetch_listing,
    get_playlist_id,
    is_channel_url,
    is_playlist_url,
    is_whole_list_url,
    is_youtube_host,
    read_archive_ids,
    video_id_from_url,
)
from .preflight import ListingStatus, confirm_disk_space, format_size, guarded_listing
from .redact import redact_secrets, register_proxy
from .run_notes import read_run_notes
from .settings import AppSettings
from .system import (
    MIN_YTDLP_VERSION,
    deno_available,
    ffmpeg_available,
    impersonation_available,
    refresh_tool_cache,
    yt_dlp_available,
    ytdlp_too_old,
    ytdlp_version,
)
from .validators import validate_url
from .yt_dlp import CommandBuilder

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable
    from pathlib import Path

    from .exec import OutputSink
    from .gif import GifResult, VideoInfo
    from .preflight import GuardedListing
    from .ui import UI

_T = TypeVar("_T")

#: Typed at the URL prompt to open the archive tools (check, repair, download again).
ARCHIVE_TOOLS_SHORTCUT = "a"

#: Typed at the URL prompt to convert a local video file to an animated GIF.
GIF_TOOLS_SHORTCUT = "g"

#: Typed at the URL prompt to launch the browser-based local Web GUI.
WEB_GUI_SHORTCUTS = frozenset({"w", "gui"})

#: The compatibility profile asks for H.264, which YouTube mostly serves up to 1080p.
COMPAT_MAX_HEIGHT = 1080

#: The mode menu, in the order its options are shown.
_MODE_BY_CHOICE = {
    ModeChoice.VIDEO: DownloadMode.VIDEO,
    ModeChoice.AUDIO: DownloadMode.AUDIO,
    ModeChoice.ARCHIVE: DownloadMode.ARCHIVE,
    ModeChoice.GIF: DownloadMode.GIF,
}

#: Video extensions looked for when finding the source downloaded for a GIF run.
_GIF_WORK_VIDEO_EXTS = frozenset({".mp4", ".mkv", ".webm", ".mov", ".m4v", ".avi", ".ts", ".flv"})


class CycleOutcome(IntEnum):
    """Result of one interactive cycle, including its process exit status."""

    CONTINUE = -1
    EXIT_SUCCESS = 0
    EXIT_FAILURE = 1
    INTERRUPTED = 130


class InteractiveSession:
    """Manages an interactive download session."""

    def __init__(
        self,
        ui: UI,
        config: UserConfig,
        paths: AppPaths,
        settings: AppSettings | None = None,
        *,
        sink: OutputSink | None = None,
        cancel: threading.Event | None = None,
    ) -> None:
        """Initialize the session.

        Args:
            ui: The UI interface.
            config: User configuration.
            paths: Application paths.
            settings: Advanced settings from config.json; defaults when omitted.
            sink: Where the yt-dlp output is shown; None is the console.
            cancel: Set from another thread to stop the running command, listing,
                as Ctrl+C would. Cleared at the start of each
                cycle. None leaves Ctrl+C as the only way to cancel.
        """
        self.ui = ui
        self.config = config
        self.paths = paths
        # Whether any cycle of this session failed or left items undone. A later clean
        # cycle does not undo it: the exit code describes the whole session.
        self.had_failure = False
        self.settings = settings if settings is not None else AppSettings()
        self.sink = sink
        self.cancel = cancel
        self.log_path: Path | None = None
        # Anything logged or shown must not reveal the proxy password.
        register_proxy(self.settings.download.proxy)

    def analyze_log_for_error(self, log_path: Path) -> str:
        """Read the log to find a user-friendly error cause."""
        if not log_path.exists():
            return t("error_log_missing")

        try:
            # yt-dlp redraws its progress bar with bare carriage returns and
            # run_cmd_tee writes them through verbatim, so splitting on "\n"
            # alone (or letting universal newlines treat "\r" as a terminator)
            # buries the real error under hundreds of progress fragments.
            raw = log_path.read_text(encoding="utf-8", errors="replace")
            lines = [ln.strip() for ln in re.split(r"[\r\n]+", raw) if ln.strip()]

            # Classify on the diagnostic lines rather than a positional window:
            # a long download can push the real error thousands of progress
            # fragments back from the end of the file.
            failures = [ln for ln in lines if "ERROR:" in ln or "WARNING:" in ln]
            content = "\n".join(failures or lines[-200:])

            if "is not a valid URL" in content:
                return t("error_invalid_url")
            # Checked before "Video unavailable": yt-dlp reports a copyright
            # takedown as an unavailable video with the reason appended, and the
            # specific cause is the more useful message.
            if "copyright" in content.lower():
                return t("error_copyright")
            if "Video unavailable" in content:
                return t("error_unavailable")
            if "Private video" in content:
                return t("error_private")
            if "members-only" in content or "members only" in content:
                return t("error_members_only")
            if "HTTP Error 403" in content:
                return t("error_forbidden")
            if "Sign in to confirm your age" in content:
                return t("error_age_restricted")
            if "Unsupported URL" in content:
                return t("error_unsupported_url")
            if "not available in your country" in content or "geo restricted" in content.lower():
                return t("error_region_blocked")
            if (
                "Name or service not known" in content
                or "Temporary failure in name resolution" in content
            ):
                return t("error_network")

            # Nothing matched a known cause: quote the last raw ERROR verbatim.
            for line in reversed(failures):
                if "ERROR:" in line:
                    detail = line.split("ERROR:", 1)[1].strip()
                    return t("error_details", detail=detail)

            return t("error_download_generic")
        except Exception:
            return t("error_log_unreadable")

    def handle_error(self, log_path: Path | None) -> bool:
        """Display a friendly error message and ask to continue.

        Returns:
            True if user wants to exit, False if they want to continue/retry.
        """
        friendly_msg = self.analyze_log_for_error(log_path) if log_path else t("error_system")

        self.ui.print(f"\n{Colors.RED}{Colors.BOLD}{t('download_failed')}{Colors.RESET}")
        self.ui.print(f"{Colors.YELLOW}{t('error_reason', reason=friendly_msg)}{Colors.RESET}")
        if log_path:
            self.ui.print(f"\n{Colors.WHITE}{t('error_log_hint')}{Colors.RESET}")
            self.ui.print(f"{Colors.WHITE}{log_path}{Colors.RESET}")

        return self.ui.prompt_exit_on_failure()

    def report_ban(self) -> None:
        """Tell the user YouTube is blocking us and how to resume."""
        self.ui.print(f"\n{Colors.RED}{Colors.BOLD}{t('ban_detected_title')}{Colors.RESET}")
        self.ui.print(f"{Colors.YELLOW}{t('ban_detected_detail')}{Colors.RESET}")
        self.ui.print(f"{Colors.CYAN}{t('ban_retry_hint')}{Colors.RESET}")
        if self.log_path:
            self.ui.print(f"\n{Colors.WHITE}{t('error_log_hint')}{Colors.RESET}")
            self.ui.print(f"{Colors.WHITE}{self.log_path}{Colors.RESET}")

    def _stop_after_ban(self) -> CycleOutcome:
        """Report a ban and let the user choose between exiting and a new URL."""
        self.had_failure = True
        self.report_ban()
        if self.ui.prompt_exit_on_failure():
            return CycleOutcome.EXIT_FAILURE
        return CycleOutcome.CONTINUE

    def _list_playlist(self, fetch: Callable[[], _T], *, archive_mode: bool) -> GuardedListing[_T]:
        """Warn that reading a big listing is slow, then run the request."""
        warning = t("preflight_listing_warning")
        if archive_mode:
            wait = f"{self.settings.archive.sleep_requests:g}"
            warning += t("preflight_listing_warning_wait", seconds=wait)
        self.ui.print(paint(warning, Colors.CYAN))
        return guarded_listing(fetch, self.log_path)

    def _audio_label(self) -> str:
        """How the chosen audio format is named to the user ("MP3", "OPUS", "source format")."""
        fmt = self.settings.audio.audio_format
        return t("audio_format_best") if fmt == "best" else fmt.upper()

    def _channel_key(self, url: str, listing: PlaylistListing | None) -> str:
        """The identifier a channel's archive is keyed by: its real channel id.

        A channel is keyed by its channel id, so the handle URL, the /channel/ URL and any
        tab URL of one channel all resume one archive. The id comes from the URL when it
        carries one, otherwise from the listing.
        """
        channel_id = channel_id_from_url(url) or (listing.channel_id if listing else None)
        if channel_id is None:
            # Not fatal: fall back to the identifier in the URL, which still
            # resumes correctly as long as the same URL is used again.
            channel_id = get_playlist_id(url)
            self.ui.print(
                f"{paint(t('label_warning'), Colors.YELLOW, Colors.BOLD)} "
                f"{paint(t('archive_channel_id_fallback', id=channel_id), Colors.YELLOW)}"
            )
        return channel_id

    def run_loop(self) -> int:
        """Run the main interactive loop.

        Returns:
            The session's exit code: 0 when every cycle went well, 1 when any cycle
            failed or left items undone (even if a later one succeeded), 130 when the
            user cancelled.
        """
        while True:
            # A cancel belongs to the cycle it was given in.
            if self.cancel is not None:
                self.cancel.clear()
            # The try sits inside the loop so that a failed cycle can return to
            # the URL prompt when the user asks to keep going.
            try:
                outcome = self._process_one_cycle()
                if outcome == CycleOutcome.EXIT_SUCCESS and self.had_failure:
                    return int(CycleOutcome.EXIT_FAILURE)
                if outcome != CycleOutcome.CONTINUE:
                    return int(outcome)
            except (KeyboardInterrupt, EOFError):
                # EOF means stdin is gone (piped or closed); prompting again --
                # which is what the generic handler below would do -- can only
                # raise the same error.
                self.ui.print(f"\n>>> {t('status_cancelled')} (Ctrl+C).")
                return int(CycleOutcome.INTERRUPTED)
            except Exception as ex:
                self.had_failure = True
                log_error(self.log_path, t("error_unexpected"), ex)
                self.ui.print(t("error_check_logs"))
                if self.handle_error(self.log_path):
                    return 1

    def _ask_url(self) -> str | None:
        """Prompt for a URL until a usable one is given.

        Also accepts shortcuts for archive tools (``a``), local video to GIF (``g``),
        Web GUI (``w``), or a dragged/typed path to an existing local video file.

        Returns:
            The validated URL, or None when the user asked to exit.
        """
        while True:
            raw = self.ui.ask_text("\n" + t("prompt_url"))
            if not raw:
                self.ui.print(t("error_no_url"))
                return None
            lowered = raw.strip().lower()
            if lowered == ARCHIVE_TOOLS_SHORTCUT:
                run_archive_tools(self.ui, self.paths, self.config)
                continue
            if lowered == GIF_TOOLS_SHORTCUT:
                self._run_local_gif_flow()
                continue
            if lowered in WEB_GUI_SHORTCUTS:
                self._launch_web_gui()
                continue
            local_video = looks_like_local_video(raw, self.paths.app_dir)
            if local_video is not None:
                self._run_local_gif_flow(initial_path=local_video)
                continue
            try:
                # Guards against input yt-dlp would misread, most importantly a
                # leading "-", which it would take as a command-line flag.
                return validate_url(raw)
            except ValidationError:
                self.ui.print(
                    f"{paint(t('label_error'), Colors.RED, Colors.BOLD)} "
                    f"{paint(t('error_url_invalid_input'), Colors.RED)}"
                )

    def _launch_web_gui(self) -> None:
        """Start the local Web GUI server until the user stops it."""
        from .config import load_config  # noqa: PLC0415
        from .web.server import WebAppState, serve_web_gui  # noqa: PLC0415

        cfg = load_config(self.paths.config_file)
        state = WebAppState(
            paths=self.paths,
            cfg=cfg,
            user_config=self.config,
            settings=self.settings,
        )
        try:
            serve_web_gui(
                state,
                on_ready=lambda url: self.ui.print(paint(t("web_starting", url=url), Colors.CYAN)),
            )
        finally:
            # The settings page saves config.json and replaces these objects;
            # the next download from this prompt must use what was saved.
            self.config = state.user_config
            self.settings = state.settings
            register_proxy(self.settings.download.proxy)
        self.ui.print(paint(t("web_stopped"), Colors.YELLOW))

    def _ask_gif_options(self, *, allow_keep_source: bool = False) -> GifOptions:
        """Prompt the user for GIF preset (or custom FPS/width) and optional trim range."""
        # The preset saved in settings.gif.preset comes first, so "1" picks it.
        labels = {
            GifPresetChoice.BALANCED: t("gif_preset_balanced"),
            GifPresetChoice.SMALL: t("gif_preset_small"),
            GifPresetChoice.HIGH: t("gif_preset_high"),
            GifPresetChoice.CUSTOM: t("gif_preset_custom"),
        }
        saved = {
            "balanced": GifPresetChoice.BALANCED,
            "small": GifPresetChoice.SMALL,
            "high": GifPresetChoice.HIGH,
        }.get(self.settings.gif.preset, GifPresetChoice.BALANCED)
        order = [saved, *(c for c in GifPresetChoice if c is not saved)]
        choice = order[self.ui.pick(t("gif_prompt_preset"), [labels[c] for c in order]) - 1]

        custom_fps: int | None = None
        custom_width: int | None = None
        width_chosen = False
        if choice == GifPresetChoice.CUSTOM:
            default_fps = self.settings.gif.fps
            while True:
                raw_fps = self.ui.ask_text(t("gif_prompt_fps", default=default_fps))
                if not raw_fps:
                    custom_fps = default_fps
                    break
                try:
                    val = int(raw_fps)
                    if MIN_FPS <= val <= MAX_FPS:
                        custom_fps = val
                        break
                except ValueError:
                    pass
                self.ui.print(paint(t("gif_invalid_fps"), Colors.RED))

            default_w = self.settings.gif.width
            default_w_label = str(default_w) if default_w is not None else "orig"
            while True:
                raw_w = self.ui.ask_text(t("gif_prompt_width", default=default_w_label))
                if not raw_w:
                    custom_width = default_w
                    width_chosen = True
                    break
                if raw_w.lower() in {"orig", "original", "none"}:
                    custom_width = None
                    width_chosen = True
                    break
                try:
                    wval = int(raw_w)
                    if MIN_WIDTH <= wval <= MAX_WIDTH:
                        custom_width = wval
                        width_chosen = True
                        break
                except ValueError:
                    pass
                self.ui.print(paint(t("gif_invalid_width"), Colors.RED))

        start: str | None = None
        start_sec: float | None = None
        while True:
            raw_start = self.ui.ask_text(t("gif_prompt_start"))
            if not raw_start:
                break
            try:
                start_sec = parse_timestamp(raw_start)
                start = raw_start
                break
            except ValidationError as ex:
                self.ui.print(paint(t("gif_invalid_time", reason=ex), Colors.RED))

        end: str | None = None
        while True:
            raw_end = self.ui.ask_text(t("gif_prompt_end"))
            if not raw_end:
                break
            try:
                end_sec = parse_timestamp(raw_end)
                if start_sec is not None and end_sec <= start_sec:
                    self.ui.print(paint(t("gif_invalid_range"), Colors.RED))
                    continue
                end = raw_end
                break
            except ValidationError as ex:
                self.ui.print(paint(t("gif_invalid_time", reason=ex), Colors.RED))

        keep_source = self.settings.gif.keep_source
        if allow_keep_source:
            keep_pick = self.ui.pick(
                t("gif_prompt_keep_source"),
                [t("gif_keep_source_no"), t("gif_keep_source_yes")],
            )
            keep_source = keep_pick == 2

        if choice == GifPresetChoice.CUSTOM:
            assert custom_fps is not None and width_chosen
            return GifOptions(
                fps=custom_fps,
                width=custom_width,
                start=start,
                end=end,
                dither=self.settings.gif.dither,
                loop=self.settings.gif.loop,
                keep_source=keep_source,
            )

        preset_map = {
            GifPresetChoice.BALANCED: GifPreset.BALANCED,
            GifPresetChoice.SMALL: GifPreset.SMALL,
            GifPresetChoice.HIGH: GifPreset.HIGH,
        }
        return GifOptions.from_preset(
            preset_map[choice],
            start=start,
            end=end,
            loop=self.settings.gif.loop,
            keep_source=keep_source,
        )

    def _confirm_gif_length(self, info: VideoInfo | None, options: GifOptions) -> bool:
        """Ask before making a very long or large GIF; False when the user declines."""
        estimate = long_gif(info, options)
        if estimate is None:
            return True
        self.ui.print(
            paint(t("gif_long_warning", estimate=estimate.describe()), Colors.YELLOW, Colors.BOLD)
        )
        choices = [t("gif_long_continue"), t("gif_long_cancel")]
        if self.ui.pick(t("gif_long_prompt"), choices) == 1:
            return True
        self.ui.print(paint(t("gif_long_cancelled"), Colors.YELLOW))
        return False

    def _run_local_gif_flow(self, *, initial_path: Path | None = None) -> None:
        """Interactively convert a local video file into an animated GIF."""
        refresh_tool_cache()
        self.ui.print_panel(t("gif_local_title"), color=Colors.MAGENTA)

        if not ffmpeg_available():
            self.ui.print(
                f"{paint(t('label_error'), Colors.RED, Colors.BOLD)} "
                f"{paint(t('gif_requires_ffmpeg'), Colors.RED)}"
            )
            return

        source: Path | None = None
        if initial_path is not None:
            try:
                source = validate_local_video(str(initial_path), self.paths.app_dir)
            except ValidationError as ex:
                self.ui.print(f"{paint(t('label_error'), Colors.RED, Colors.BOLD)} {ex}")
                return
        else:
            while True:
                raw_file = self.ui.ask_text(t("gif_prompt_file"))
                if not raw_file:
                    return
                try:
                    source = validate_local_video(raw_file, self.paths.app_dir)
                    break
                except ValidationError as ex:
                    self.ui.print(f"{paint(t('label_error'), Colors.RED, Colors.BOLD)} {ex}")

        info = probe_video(source)
        if info is not None:
            res = f"{info.width}x{info.height}" if info.width and info.height else "unknown"
            dur = format_timestamp(info.duration) if info.duration else "unknown"
            self.ui.print(
                paint(
                    t(
                        "gif_video_info",
                        name=source.name,
                        resolution=res,
                        duration=dur,
                        size=format_size(info.size_bytes),
                    ),
                    Colors.CYAN,
                )
            )

        options = self._ask_gif_options(allow_keep_source=False)
        if not self._confirm_gif_length(info, options):
            return
        gifs_dir = self.config.videos_dir / "GIFs"
        gifs_dir.mkdir(parents=True, exist_ok=True)
        self.paths.logs_dir.mkdir(parents=True, exist_ok=True)
        log_path = self.paths.logs_dir / f"gif_local_{now_stamp()}.log"
        self.log_path = log_path

        self.ui.print(paint(t("gif_converting", summary=options.summary()), Colors.MAGENTA))
        try:
            result = convert_video_to_gif(
                source,
                gifs_dir,
                options,
                log_path=log_path,
                sink=self.sink,
                cancel=self.cancel,
            )
        except GifCancelledError:
            self.ui.print(f"\n>>> {t('status_cancelled')}")
            return
        except (GifError, ValidationError, OSError) as ex:
            self.had_failure = True
            self.ui.print(
                f"{paint(t('label_error'), Colors.RED, Colors.BOLD)} "
                f"{paint(t('gif_failed', reason=ex), Colors.RED)}"
            )
            return

        self.ui.print(
            paint(
                t("gif_saved", path=result.output, size=format_size(result.size_bytes)),
                Colors.GREEN,
                Colors.BOLD,
            )
        )
        self.ui.print(f"{t('info_log')} {log_path}")
        notify_async(
            self.settings.notifications,
            NotificationEvent(
                title="yt-dlp: GIF Ready",
                message=f"{result.output.name} ({format_size(result.size_bytes)})",
                status="completed",
                mode="gif",
            ),
        )

    def _run_url_gif_cycle(self, url: str, deno_ok: bool) -> CycleOutcome:
        """Download a video URL and convert it to an animated GIF."""
        if not is_single_video_url_for_gif(url):
            self.ui.print(
                f"{paint(t('label_error'), Colors.RED, Colors.BOLD)} "
                f"{paint(t('gif_single_video_only'), Colors.RED)}"
            )
            return CycleOutcome.CONTINUE
        if not ffmpeg_available():
            self.had_failure = True
            self.ui.print(
                f"{paint(t('label_error'), Colors.RED, Colors.BOLD)} "
                f"{paint(t('gif_requires_ffmpeg'), Colors.RED)}"
            )
            return CycleOutcome.CONTINUE

        options = self._ask_gif_options(allow_keep_source=True)
        # An end time tells the length now; the rest is known once the video is here.
        asked = long_gif(None, options) is not None
        if asked and not self._confirm_gif_length(None, options):
            return CycleOutcome.CONTINUE
        gifs_dir = self.config.videos_dir / "GIFs"
        gifs_dir.mkdir(parents=True, exist_ok=True)
        self.paths.logs_dir.mkdir(parents=True, exist_ok=True)

        log_path = self.paths.logs_dir / f"yt-dlp_gif_single_{now_stamp()}.log"
        self.log_path = log_path

        if not confirm_disk_space(self.ui, gifs_dir, log_path):
            return CycleOutcome.CONTINUE

        work_dir = gifs_dir / f".work_{now_stamp()}"
        work_dir.mkdir(parents=True, exist_ok=True)
        section = options.download_section_spec
        download_cap = options.recommended_download_height(self.settings.video.max_height)

        cmd_builder = CommandBuilder(
            url=url,
            output_template=str(work_dir / self.settings.output.single_video_template),
            archive_path=work_dir / "gif_work.txt",
            is_playlist=False,
            use_deno=deno_ok,
            settings=self.settings,
            app_dir=self.paths.app_dir,
        )
        cmd = cmd_builder.build_gif_source(
            section=section, max_height=download_cap, use_archive=False
        )

        self.ui.print(
            f"{paint('### ' + t('gif_url_title'), Colors.MAGENTA, Colors.BOLD)} "
            f"{paint(t('gif_url_desc', summary=options.summary()), Colors.CYAN)}"
        )
        append_log(
            log_path,
            f"\n[{datetime.now().isoformat(timespec='seconds')}] URL_GIF url={url} "
            f"options={options.summary()} section={section}\n",
        )

        keep_work_dir = False
        kept: Path | None = None
        keep_error: OSError | None = None
        result: GifResult | None = None
        try:
            rc = run_cmd_tee(cmd, log_path, stop_on_ban=True, sink=self.sink, cancel=self.cancel)
            if rc == 130 or (self.cancel is not None and self.cancel.is_set()):
                return CycleOutcome.INTERRUPTED
            if rc == BAN_RETURN_CODE:
                return self._stop_after_ban()

            manifest = read_manifest(cmd_builder.manifest_path)
            downloaded = [p for p in manifest.values() if p.is_file()]
            if not downloaded:
                downloaded = sorted(
                    p
                    for p in work_dir.rglob("*")
                    if p.is_file() and p.suffix.lower() in _GIF_WORK_VIDEO_EXTS
                )
            if not downloaded:
                self.had_failure = True
                self.ui.print(
                    f"{paint(t('label_error'), Colors.RED, Colors.BOLD)} "
                    f"{paint(t('gif_no_source_downloaded'), Colors.RED)}"
                )
                stop = self.handle_error(log_path)
                return CycleOutcome.EXIT_FAILURE if stop else CycleOutcome.CONTINUE

            source_video = downloaded[0]
            conv_opts = options.without_trim() if section else options
            if asked or self._confirm_gif_length(probe_video(source_video), conv_opts):
                output_path = resolve_gif_output_path(
                    source_video, gifs_dir, trim_tag=options.trim_tag
                )
                self.ui.print(paint(t("gif_converting", summary=options.summary()), Colors.MAGENTA))
                result = convert_video_to_gif(
                    source_video,
                    gifs_dir,
                    conv_opts,
                    log_path=log_path,
                    sink=self.sink,
                    cancel=self.cancel,
                    output_path=output_path,
                )

            if options.keep_source:
                # The GIF is made (or declined) by now: a failed move is reported on its
                # own, and the source stays in the work folder, not deleted with it.
                try:
                    kept = keep_gif_source(
                        source_video,
                        self.config.videos_dir / "Downloaded Videos",
                        trim_tag=options.trim_tag,
                    )
                except OSError as ex:
                    keep_error = ex
                    keep_work_dir = True
        except GifCancelledError:
            return CycleOutcome.INTERRUPTED
        except (GifError, ValidationError, OSError) as ex:
            self.had_failure = True
            self.ui.print(
                f"{paint(t('label_error'), Colors.RED, Colors.BOLD)} "
                f"{paint(t('gif_failed', reason=ex), Colors.RED)}"
            )
            stop = self.ui.prompt_exit_on_failure()
            return CycleOutcome.EXIT_FAILURE if stop else CycleOutcome.CONTINUE
        finally:
            if not keep_work_dir:
                shutil.rmtree(work_dir, ignore_errors=True)

        if result is not None:
            self.ui.print(
                paint(
                    t("gif_saved", path=result.output, size=format_size(result.size_bytes)),
                    Colors.GREEN,
                    Colors.BOLD,
                )
            )
        if kept is not None:
            self.ui.print(paint(t("gif_source_kept", path=kept), Colors.CYAN))
        if keep_error is not None:
            self.ui.print(
                paint(
                    t("gif_source_not_kept", reason=keep_error, path=source_video),
                    Colors.YELLOW,
                )
            )
        if result is None:
            return CycleOutcome.CONTINUE
        self.ui.print(f"{t('info_log')} {log_path}")
        notify_async(
            self.settings.notifications,
            NotificationEvent(
                title="yt-dlp: GIF Ready",
                message=f"{result.output.name} ({format_size(result.size_bytes)})",
                status="completed",
                mode="gif",
            ),
        )
        self.ui.print(f"{t('info_config')} {self.paths.config_file}")

        next_action = self.ui.pick(
            t("prompt_next"),
            [t("action_download"), t("action_exit")],
        )
        return CycleOutcome.CONTINUE if next_action == 1 else CycleOutcome.EXIT_SUCCESS

    def _process_one_cycle(self) -> CycleOutcome:
        """Process one download cycle and preserve its exit semantics."""
        self.log_path = None

        # Tool availability is cached; drop it each cycle so a user who installs
        # a missing tool mid-session stops being warned about it.
        refresh_tool_cache()

        # 1) URL
        url = self._ask_url()
        if url is None:
            return CycleOutcome.EXIT_SUCCESS

        # 2) Mode selection
        mode_choice = self.ui.pick(
            t("prompt_mode"),
            [
                t("mode_video"),
                t("mode_audio", format=self._audio_label()),
                t("mode_archive"),
                t("mode_gif"),
            ],
        )
        mode = _MODE_BY_CHOICE[ModeChoice(mode_choice)]
        archive_mode = mode == DownloadMode.ARCHIVE
        # Archive mode keeps a whole channel, and yt-dlp lists only the tab a tab URL
        # names: from here on (listing, archive key, download) the channel URL is used.
        entered_url = url
        if archive_mode:
            url = channel_root_url(url) or url
            if url != entered_url:
                self.ui.print(
                    paint(
                        t("archive_channel_scope", entered=entered_url, effective=url), Colors.CYAN
                    )
                )
        if mode == DownloadMode.AUDIO and self.settings.audio.cover_kept_beside:
            self.ui.print(paint(t("audio_wav_cover_note"), Colors.YELLOW))

        # 3) Pre-flight checks
        deno_ok = deno_available()

        if not yt_dlp_available():
            self.ui.print(
                f"{paint(t('label_error'), Colors.RED, Colors.BOLD)} "
                f"{paint(t('error_ytdlp_not_found'), Colors.RED)}"
            )
            return CycleOutcome.EXIT_FAILURE

        # An older yt-dlp rejects options every command passes; say so before starting
        # rather than fail with its usage message. An unknown version is let through.
        version = ytdlp_version()
        if ytdlp_too_old(version):
            self.had_failure = True
            message = t("error_ytdlp_too_old", version=version, minimum=MIN_YTDLP_VERSION)
            self.ui.print(
                f"{paint(t('label_error'), Colors.RED, Colors.BOLD)} {paint(message, Colors.RED)}"
            )
            return CycleOutcome.EXIT_FAILURE

        if not ffmpeg_available():
            self.ui.print(
                f"\n{paint(t('label_warning'), Colors.YELLOW, Colors.BOLD)} "
                f"{paint(t('error_ffmpeg_not_found'), Colors.YELLOW)}\n"
                f"{paint('- ' + t('warn_ffmpeg_mp3'), Colors.WHITE)}\n"
                f"{paint('- ' + t('warn_ffmpeg_mp4'), Colors.WHITE)}\n"
                f"{paint(t('warn_ffmpeg_fix'), Colors.CYAN)}\n"
            )

        if not deno_ok:
            self.ui.print(
                f"\n{paint(t('label_warning'), Colors.YELLOW, Colors.BOLD)} "
                f"{paint(t('warn_deno_missing'), Colors.YELLOW)}\n"
                f"{paint('- ' + t('warn_deno_detail'), Colors.WHITE)}\n"
                f"{paint('- ' + t('warn_deno_fix'), Colors.CYAN)}\n"
            )

        if archive_mode and impersonation_available() is False:
            # Without it every subtitle request fails with HTTP 429, which the
            # ban guard cannot tell apart from a real block.
            self.ui.print(
                f"\n{paint(t('label_warning'), Colors.YELLOW, Colors.BOLD)} "
                f"{paint(t('warn_impersonation_missing'), Colors.YELLOW)}\n"
                f"{paint('- ' + t('warn_impersonation_detail'), Colors.WHITE)}\n"
                f"{paint('- ' + t('warn_impersonation_fix'), Colors.CYAN)}\n"
            )

        if mode == DownloadMode.GIF:
            return self._run_url_gif_cycle(url, deno_ok)

        # 4) Playlist vs single video
        youtube = is_youtube_host(url)
        if not youtube:
            self.ui.print(paint(t("notice_non_youtube"), Colors.YELLOW))
        # Another site's URL is never a playlist here: the listing and the
        # archive naming rest on YouTube's URL forms (see playlist.is_playlist_url).
        playlist_like = is_playlist_url(url)
        # Archiving a channel always means the whole channel: there is no
        # "this video" in a channel URL to fall back to.
        channel_archive = archive_mode and is_channel_url(url)
        force_single = False
        if is_whole_list_url(url) and not channel_archive:
            # There is no "only this video" to offer, and the list may be long.
            choice = self.ui.pick(
                t("prompt_playlist_only"), [t("playlist_full"), t("playlist_cancel")]
            )
            if choice != PlaylistChoice.ALL:
                return CycleOutcome.CONTINUE
        elif playlist_like and not channel_archive:
            what = self.ui.pick(
                t("prompt_playlist"),
                [
                    t("playlist_full"),
                    t("playlist_single"),
                ],
            )
            if what == PlaylistChoice.SINGLE:
                force_single = True

        is_playlist = playlist_like and (not force_single)
        is_channel = is_playlist and is_channel_url(url)
        playlist_id = get_playlist_id(url) if is_playlist else None

        # 5) MP4 profile
        mp4_profile: ProfileChoice | None = None
        remux_container: ContainerChoice | None = None
        if mode == DownloadMode.VIDEO:
            mp4_profile = ProfileChoice(
                self.ui.pick(
                    t("prompt_mp4_profile"),
                    [
                        t("profile_compatibility"),
                        t("profile_quality"),
                    ],
                )
            )
            if mp4_profile == ProfileChoice.QUALITY:
                remux_container = ContainerChoice(
                    self.ui.pick(
                        t("prompt_container"),
                        [
                            t("container_mkv"),
                            t("container_mp4"),
                        ],
                    )
                )

        # 6) Directories, and the playlist listing that names the archive
        self.paths.archives_dir.mkdir(parents=True, exist_ok=True)
        self.paths.logs_dir.mkdir(parents=True, exist_ok=True)

        log_path = (
            self.paths.logs_dir
            / f"yt-dlp_{mode}_{'playlist' if is_playlist else 'single'}_{now_stamp()}.log"
        )
        self.log_path = log_path

        network = NetworkContext(self.settings, deno_ok)

        # One flat listing names the items the run is judged against and, for a channel, the
        # archive file name (its real channel id), so there is no separate channel request.
        # A single item sends none.
        listing: PlaylistListing | None = None
        if is_playlist:
            guarded = self._list_playlist(
                lambda: fetch_listing(
                    url,
                    network.listing_args(archive=archive_mode),
                    lambda cmd: run_capture(
                        cmd, timeout=LISTING_TIMEOUT_SECONDS, cancel=self.cancel
                    ),
                ),
                archive_mode=archive_mode,
            )
            if guarded.status is ListingStatus.INTERRUPTED:
                return CycleOutcome.INTERRUPTED
            if guarded.status is ListingStatus.BAN:
                # YouTube is already blocking us; the guard has logged it.
                return self._stop_after_ban()
            if guarded.status is ListingStatus.FAILED:
                self.had_failure = True
                self.ui.print(f"{t('playlist_fetch_failed')}\n{redact_secrets(guarded.error)}\n")
                if archive_mode:
                    channel_id_known = is_channel_url(url) and channel_id_from_url(url) is not None
                    if not channel_id_known:
                        # A channel archive must be keyed by its real channel id, and
                        # a playlist/archive listing is what the run is judged against.
                        # Never fall back to a handle-keyed archive or continue blind.
                        return (
                            CycleOutcome.EXIT_FAILURE
                            if self.ui.prompt_exit_on_failure()
                            else CycleOutcome.CONTINUE
                        )
                elif self.ui.prompt_exit_on_failure():
                    return CycleOutcome.EXIT_FAILURE
            listing = guarded.value

        key = playlist_id
        if is_channel:
            key = self._channel_key(url, listing)
        try:
            targets = plan_targets(
                mode=mode,
                is_playlist=is_playlist,
                is_channel=is_channel,
                key=key,
                config=self.config,
                settings=self.settings,
                archives_dir=self.paths.archives_dir,
                legacy_key=get_playlist_id(url) if is_channel else None,
            )
        except ValidationError as ex:
            self.ui.print(f"{paint(t('label_error'), Colors.RED, Colors.BOLD)} {ex}")
            return CycleOutcome.CONTINUE
        base_dir, output_template, archive_path = (
            targets.base_dir,
            targets.output_template,
            targets.archive_path,
        )
        base_dir.mkdir(parents=True, exist_ok=True)

        self._print_summary_panel(
            mode,
            is_playlist,
            base_dir,
            output_template,
            archive_path,
            deno_ok,
            mp4_profile,
        )

        append_log(
            log_path,
            (
                "\n" + "=" * 80 + "\n"
                f"[{datetime.now().isoformat(timespec='seconds')}] START\n"
                + (f"entered_url={entered_url}\n" if entered_url != url else "")
                + f"mode={mode} is_playlist={is_playlist} url={url}\n"
                f"base_dir={base_dir}\n"
                f"output_template={output_template}\n"
                f"archive_path={archive_path}\n"
                f"ffmpeg_available={ffmpeg_available()} "
                f"yt_dlp_available={yt_dlp_available()} deno_available={deno_ok}\n"
                + "=" * 80
                + "\n"
            ),
        )

        # 7) Command Builder
        cmd_builder = CommandBuilder(
            url=url,
            output_template=output_template,
            archive_path=archive_path,
            is_playlist=is_playlist,
            use_deno=deno_ok,
            settings=self.settings,
            app_dir=self.paths.app_dir,
        )

        plan = DownloadPlan(
            url=url,
            mode=mode,
            is_playlist=is_playlist,
            playlist_id=playlist_id,
            mp4_profile=mp4_profile,
            remux_container=remux_container,
            base_dir=base_dir,
            output_template=output_template,
            archive_path=archive_path,
            log_path=log_path,
        )

        # 8) Resolution cap and free-space check.
        entries: list[PlaylistEntry] = listing.entries if listing is not None else []
        if not confirm_disk_space(self.ui, base_dir, log_path):
            return CycleOutcome.CONTINUE
        if mp4_profile == ProfileChoice.COMPATIBILITY:
            # YouTube serves H.264 up to 1080p; anything above would be re-encoded.
            saved = self.settings.video.max_height
            cmd_builder.set_max_height(min(saved or COMPAT_MAX_HEIGHT, COMPAT_MAX_HEIGHT))

        # 9) DOWNLOAD, judged by what it left behind rather than by an exit code
        archive_before = read_archive_ids(archive_path)
        report = self._execute_download(plan, cmd_builder)
        expected_ids: list[str] | None
        if plan.is_playlist:
            expected_ids = [e.id for e in entries if e.id] if listing else None
        else:
            # A single video's id comes from its URL, so a rerun the archive skipped is
            # checked against that video's file rather than taken on trust.
            single_id = video_id_from_url(url)
            expected_ids = [single_id] if single_id else None
        media = MediaIndex([plan.base_dir])
        outcome = evaluate(
            stage_codes=report.codes,
            archive_before=archive_before,
            archive_after=read_archive_ids(archive_path),
            manifest=read_manifest(cmd_builder.manifest_path),
            expected_ids=expected_ids,
            banned=report.banned,
            cancelled=report.cancelled,
            locate=lambda ident, path: locate(ident, path, mode=mode, index=media).status,
            notes=read_run_notes(log_path, entries, single=not is_playlist),
        )
        append_log(
            log_path,
            f"\n[INFO {datetime.now().isoformat(timespec='seconds')}] "
            f"DOWNLOAD_FINISHED status={outcome.status} stage_codes={list(report.codes)} "
            f"completed={outcome.completed} already_present={outcome.already_present} "
            f"failed={list(outcome.failed)} missing={list(outcome.missing)} "
            f"failed_unknown={outcome.failed_unknown} unverified={outcome.unverified} "
            f"postponed={list(outcome.postponed)} unavailable={list(outcome.unavailable)}\n",
        )

        status = outcome.status
        if status in (RunStatus.SUCCESS, RunStatus.PARTIAL, RunStatus.FAILED, RunStatus.BANNED):
            status_key = {
                RunStatus.SUCCESS: "completed",
                RunStatus.PARTIAL: "partial",
                RunStatus.FAILED: "failed",
                RunStatus.BANNED: "banned",
            }[status]
            lines = [text for _kind, text in describe(outcome)]
            notify_async(
                self.settings.notifications,
                NotificationEvent(
                    title=f"yt-dlp: {str(mode).upper()} {status_key.title()}",
                    message=f"{url}\n" + "\n".join(lines[:2]),
                    status=status_key,
                    mode=str(mode),
                ),
            )
        if status is RunStatus.CANCELLED:
            return CycleOutcome.INTERRUPTED
        if status is RunStatus.BANNED:
            return self._stop_after_ban()
        if status is RunStatus.FAILED:
            self.had_failure = True
            self._print_outcome(outcome)
            if outcome.missing:
                # Recorded as done, file gone: only the archive tools bring it back.
                self.ui.print(paint(t("archive_records_note"), Colors.CYAN))
            if not outcome.failed and not outcome.failed_unknown:
                # The outcome said it all: there is no download error to explain.
                stop = self.ui.prompt_exit_on_failure()
            else:
                stop = self.handle_error(log_path)
            return CycleOutcome.EXIT_FAILURE if stop else CycleOutcome.CONTINUE

        # 10) Report
        self._print_outcome(outcome)

        self.ui.print(f"{t('info_log')} {log_path}")
        self.ui.print(f"{t('info_config')} {self.paths.config_file}")

        # What "already in the archive" means when the target changes.
        if outcome.already_present or outcome.unverified or outcome.missing:
            self.ui.print(paint(t("archive_records_note"), Colors.CYAN))

        partial = status is RunStatus.PARTIAL
        if partial:
            self.had_failure = True
        next_action = self.ui.pick(
            t("prompt_next"),
            [t("action_download"), t("action_exit")],
        )
        if next_action == 1:
            return CycleOutcome.CONTINUE
        # Leaving after a run that left items undone must not look like a clean exit.
        return CycleOutcome.EXIT_FAILURE if partial else CycleOutcome.EXIT_SUCCESS

    def _print_outcome(self, outcome: RunOutcome) -> None:
        """Show the success, partial-success or failure lines of a run."""
        colors = {
            "ok": (Colors.GREEN, Colors.BOLD),
            "warn": (Colors.YELLOW, Colors.BOLD),
            "error": (Colors.RED, Colors.BOLD),
            "info": (Colors.WHITE,),
        }
        self.ui.print("")
        for kind, text in describe(outcome):
            self.ui.print(paint(text, *colors[kind]))

    def _print_summary_panel(
        self,
        mode: DownloadMode,
        is_playlist: bool,
        base_dir: Path,
        output_template: str,
        archive_path: Path,
        deno_ok: bool,
        mp4_profile: ProfileChoice | None,
    ) -> None:
        """Print session summary before download using a panel."""
        lines = []
        lines.append(f"{paint(t('info_mode'), Colors.YELLOW)} {paint(mode, Colors.GREEN)}")
        lines.append(
            f"{paint(t('info_is_playlist'), Colors.YELLOW)} {paint(is_playlist, Colors.CYAN)}"
        )
        lines.append(
            f"{paint(t('info_output_folder'), Colors.YELLOW)} {paint(base_dir, Colors.WHITE)}"
        )
        lines.append(
            f"{paint(t('info_output_template'), Colors.YELLOW)} "
            f"{paint(output_template, Colors.WHITE)}"
        )
        lines.append(
            f"{paint(t('info_archive_file'), Colors.YELLOW)} {paint(archive_path, Colors.WHITE)}"
        )
        lines.append(
            f"{paint(t('info_log_file'), Colors.YELLOW)} {paint(self.log_path, Colors.WHITE)}"
        )

        deno_status = (
            f"{Colors.GREEN}{t('label_yes')}{Colors.RESET}"
            if deno_ok
            else f"{Colors.RED}{t('label_no')}{Colors.RESET}"
        )
        lines.append(f"{paint(t('info_deno'), Colors.YELLOW)} {deno_status}")

        if mode == DownloadMode.VIDEO:
            profile_name = (
                t("profile_compatibility_short")
                if mp4_profile == ProfileChoice.COMPATIBILITY
                else t("profile_quality_short")
            )
            lines.append(
                f"{paint(t('info_profile'), Colors.YELLOW)} {paint(profile_name, Colors.MAGENTA)}"
            )
        elif mode == DownloadMode.ARCHIVE:
            pacing = self.settings.archive
            waits = t(
                "info_archive_waits_value",
                requests=f"{pacing.sleep_requests:g}",
                low=f"{pacing.sleep_interval:g}",
                high=f"{max(pacing.max_sleep_interval, pacing.sleep_interval):g}",
                subtitles=f"{pacing.sleep_subtitles:g}",
            )
            lines.append(
                f"{paint(t('info_archive_waits'), Colors.YELLOW)} {paint(waits, Colors.MAGENTA)}"
            )

        self.ui.print_panel("\n".join(lines), title=t("summary_title"), color=Colors.BLUE)

    def _execute_download(self, plan: DownloadPlan, cmd_builder: CommandBuilder) -> StageReport:
        """Run the download command(s) and report how each stage ended.

        Whether the items are done is judged afterwards from the archive and the files
        (see outcome.evaluate); this only says what ran, and whether it was cut short.
        """
        log_path = self.log_path
        if not log_path:
            self.ui.print(t("error_log_uninitialized"))
            return StageReport((1,))

        codes: list[int] = []

        def run(cmd: list[str]) -> int:
            rc = run_cmd_tee(
                cmd,
                log_path,
                stop_on_ban=True,
                ban_side_files=plan.mode == DownloadMode.ARCHIVE,
                sink=self.sink,
                cancel=self.cancel,
            )
            codes.append(rc)
            return rc

        def report() -> StageReport:
            return StageReport(
                tuple(codes),
                banned=BAN_RETURN_CODE in codes,
                cancelled=130 in codes,
            )

        if plan.mode == DownloadMode.ARCHIVE:
            self.ui.print(
                f"{paint('### ' + t('archive_title'), Colors.MAGENTA, Colors.BOLD)} "
                f"{paint(t('archive_desc'), Colors.CYAN)}"
            )
            run(cmd_builder.build_archive())
            return report()

        if plan.mode == DownloadMode.VIDEO:
            if plan.mp4_profile == ProfileChoice.COMPATIBILITY:
                self.ui.print(
                    f"{paint('### ' + t('compat_title'), Colors.BLUE, Colors.BOLD)} "
                    f"{paint(t('compat_desc'), Colors.CYAN)}"
                )
                run(cmd_builder.build_mp4_compatibility())
            elif plan.remux_container == ContainerChoice.MKV:
                self.ui.print(
                    f"{paint('### ' + t('quality_title'), Colors.MAGENTA, Colors.BOLD)} "
                    f"{paint(t('quality_mkv_desc'), Colors.GREEN)}"
                )
                run(cmd_builder.build_mp4_quality_mkv())
            else:
                self.ui.print(
                    f"{paint('### ' + t('quality_title'), Colors.MAGENTA, Colors.BOLD)} "
                    f"{paint(t('quality_mp4_desc'), Colors.GREEN)}"
                )
                run(cmd_builder.build_mp4_quality_remux())
            return report()

        label = self._audio_label()
        self.ui.print(
            f"{paint('### ' + t('audio_title', format=label), Colors.GREEN, Colors.BOLD)} "
            f"{paint(t('audio_desc', format=label), Colors.CYAN)}"
        )
        run(cmd_builder.build_mp3())
        return report()

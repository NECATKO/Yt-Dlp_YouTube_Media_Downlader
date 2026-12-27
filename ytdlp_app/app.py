from __future__ import annotations

import argparse
import contextlib
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, TextIO

from ._version import __version__
from .archive_audit import cli_entry as audit_command
from .config import (
    default_dirs,
    ensure_dirs_interactive,
    load_config,
    load_settings,
    migrate_config,
    normalize_user_path,
    save_config,
    save_settings,
    to_config_path,
)
from .exceptions import ValidationError
from .i18n import t
from .logging_utils import Colors, log_error, now_stamp, paint
from .models import AppPaths, UserConfig
from .redact import register_proxy
from .session import InteractiveSession
from .ui import ConsoleUI

if TYPE_CHECKING:
    from collections.abc import Sequence

    from .settings import SettingsIssue
    from .ui import UI

_APP_DIR_NAME = "ytdlp-downloader"


def _installed_data_dir() -> Path:
    """Return a writable per-user data directory for an installed package."""
    if sys.platform == "win32":
        root = os.environ.get("LOCALAPPDATA")
        base = Path(root).expanduser() if root else Path.home() / "AppData" / "Local"
    else:
        root = os.environ.get("XDG_DATA_HOME")
        base = Path(root).expanduser() if root else Path.home() / ".local" / "share"
    return base / _APP_DIR_NAME


def _portable_app_dir() -> Path | None:
    """Return the app folder when launched as the portable app (downloader.py)."""
    try:
        argv0 = Path(sys.argv[0]) if sys.argv else None
        if argv0 and argv0.name.lower() == "downloader.py":
            return argv0.resolve().parent
    except (OSError, RuntimeError):
        pass
    return None


def _resolve_app_dir() -> Path:
    """Keep portable state beside downloader.py; installed state stays per-user."""
    return _portable_app_dir() or _installed_data_dir()


def make_streams_forgiving(*streams: TextIO | Any) -> None:
    """Make console output replace what the terminal cannot encode instead of raising.

    Video titles are in any language, and a terminal in a legacy code page (a Windows
    console outside the launcher's UTF-8 mode, ``LANG=C``) cannot show every character. A
    stray "?" is a better failure than an UnicodeEncodeError in the middle of a download.
    """
    for stream in streams:
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            with contextlib.suppress(OSError, ValueError):
                reconfigure(errors="replace")


def _print_settings_issues(ui: UI, issues: Sequence[SettingsIssue]) -> None:
    """Tell the user which settings could not be used, by name."""
    for issue in issues:
        if issue.fallback is None:
            text = t("settings_issue_warning", field=issue.field, problem=issue.problem)
        else:
            text = t(
                "settings_issue_invalid",
                field=issue.field,
                problem=issue.problem,
                fallback=issue.fallback,
            )
        ui.print(paint(text, Colors.YELLOW))


def _folders_for_audit(
    cfg: dict[str, Any], app_dir: Path, portable_dir: Path | None
) -> tuple[Path, Path]:
    """The download folders as configured, or the defaults, without asking anything."""
    default_videos, default_music = default_dirs(portable_dir)

    def pick(key: str, fallback: Path) -> Path:
        value = cfg.get(key)
        if isinstance(value, str) and value.strip() and "\x00" not in value:
            with contextlib.suppress(ValidationError):
                return normalize_user_path(value.strip(), app_dir)
        return fallback

    return pick("videos_dir", default_videos), pick("music_dir", default_music)


def _gui_command(
    argv: Sequence[str],
    *,
    cfg: dict[str, Any],
    paths: AppPaths,
    app_name: str,
    portable_dir: Path | None,
    ui: UI,
) -> int:
    """Launch the browser-based local Web GUI."""
    from .web.server import (  # noqa: PLC0415
        DEFAULT_HOST,
        DEFAULT_PORT,
        WebAppState,
        browser_address,
        gui_url,
        open_url_in_browser,
        running_gui_status,
        serve_web_gui,
    )

    parser = argparse.ArgumentParser(
        prog="downloader.py gui",
        description="Start the local browser-based Web GUI.",
    )
    parser.add_argument(
        "--host", default=None, help="Bind host (default: 127.0.0.1, or 0.0.0.0 with --lan)"
    )
    parser.add_argument(
        "--port", type=int, default=DEFAULT_PORT, help="Bind port (default: 8765, 0 = auto)"
    )
    parser.add_argument(
        "--lan",
        action="store_true",
        help="Allow phone/network access over Tailscale or LAN (protected by a 6-digit PIN)",
    )
    parser.add_argument(
        "--pin",
        default=None,
        help="Custom PIN for phone/LAN access (default: random 6-digit PIN when --lan is set)",
    )
    parser.add_argument(
        "--no-browser", action="store_true", help="Do not open the web browser automatically"
    )
    parsed = parser.parse_args(list(argv))
    if parsed.pin is not None:
        pin = str(parsed.pin).strip()
        if len(pin) != 6 or not pin.isdigit():
            ui.print(
                paint(
                    "--pin must be exactly 6 digits (0-9), for example --pin 482913.",
                    Colors.RED,
                    Colors.BOLD,
                )
            )
            return 2

    bind_host = (
        parsed.host if parsed.host is not None else ("0.0.0.0" if parsed.lan else DEFAULT_HOST)
    )
    allow_lan = bool(parsed.lan or bind_host not in {"127.0.0.1", "localhost", "::1"})

    # A server that already runs is opened as it is: options cannot change it, so do not
    # pretend that they did.
    running = running_gui_status(browser_address(bind_host), parsed.port)
    if running is not None:
        url = gui_url(browser_address(bind_host), parsed.port)
        if allow_lan and not running.get("allow_lan"):
            ui.print(paint(t("web_running_without_lan", url=url), Colors.RED, Colors.BOLD))
            return 1
        ui.print(paint(t("web_already_running", url=url), Colors.CYAN))
        if allow_lan:
            ui.print(paint(t("web_running_pin_hint"), Colors.YELLOW))
        if parsed.pin is not None:
            ui.print(paint(t("web_running_pin_ignored"), Colors.YELLOW))
        if not parsed.no_browser:
            open_url_in_browser(url)
        return 0

    videos, music = _folders_for_audit(cfg, paths.app_dir, portable_dir)
    videos.mkdir(parents=True, exist_ok=True)
    music.mkdir(parents=True, exist_ok=True)

    issues: list[SettingsIssue] = []
    settings = load_settings(cfg, issues)
    _print_settings_issues(ui, issues)
    register_proxy(settings.download.proxy)

    # Persist defaults on first GUI launch so the settings editor sees a complete config.json.
    if "videos_dir" not in cfg or "music_dir" not in cfg:
        base = paths.config_file.parent
        cfg = {
            **cfg,
            "app": app_name,
            "videos_dir": to_config_path(videos, base),
            "music_dir": to_config_path(music, base),
            "saved_at": datetime.now().isoformat(timespec="seconds"),
        }
        with contextlib.suppress(OSError):
            save_config(paths.config_file, cfg)
    if "settings" not in cfg:
        with contextlib.suppress(OSError):
            save_settings(paths.config_file, cfg, settings)

    user_config = UserConfig(
        app=str(cfg.get("app") or app_name),
        videos_dir=videos,
        music_dir=music,
        saved_at=(cfg.get("saved_at") or None),
    )
    state = WebAppState(
        paths=paths,
        cfg=cfg,
        user_config=user_config,
        settings=settings,
        portable=portable_dir is not None,
        allow_lan=allow_lan,
    )
    if parsed.pin is not None:
        state.access_pin = str(parsed.pin).strip()

    def announce(url: str) -> None:
        ui.print(paint(t("web_starting", url=url), Colors.CYAN))
        if allow_lan:
            phone = state.phone_payload()
            ui.print(paint(f"Phone access PIN: {phone['pin']}", Colors.YELLOW, Colors.BOLD))
            for ep in phone["endpoints"]:
                ui.print(paint(f"  {ep['label']}: {ep['quick_url']}", Colors.GREEN))

    code = serve_web_gui(
        state,
        host=bind_host,
        port=parsed.port,
        open_browser=not parsed.no_browser,
        on_ready=announce,
    )
    if not state.reused_running:
        ui.print(paint(t("web_stopped"), Colors.YELLOW))
    return code


def run(argv: Sequence[str] | None = None) -> int:
    make_streams_forgiving(sys.stdout, sys.stderr)
    args = list(sys.argv[1:] if argv is None else argv)
    app_name = "yt-dlp-downloader"
    portable_dir = _portable_app_dir()
    app_dir = _resolve_app_dir()
    if portable_dir is not None:
        # Imported here, not at module level: the package __init__ imports this
        # module, and "python -m ytdlp_app.portable" would otherwise find the
        # module it is about to run already imported (runpy warns about that).
        from .portable import configure_environment  # noqa: PLC0415

        # Before anything looks for ffmpeg/Deno or launches yt-dlp: the bundled
        # tools and the in-folder caches must be what every child process sees.
        configure_environment(portable_dir)
    paths = AppPaths(
        app_dir=app_dir,
        config_file=app_dir / "config.json",
        logs_dir=app_dir / "logs",
        archives_dir=app_dir / "archives",
    )
    app_dir.mkdir(parents=True, exist_ok=True)

    ui = ConsoleUI()

    try:
        # 0) config: load or create paths (once)
        cfg = load_config(paths.config_file)
        migration_notes = migrate_config(cfg)

        if args and args[0] == "audit":
            # The archive check: no prompts, nothing changed without --apply.
            videos, music = _folders_for_audit(cfg, app_dir, portable_dir)
            return audit_command(args[1:], paths, UserConfig(app_name, videos, music))

        if args and args[0] in {"gui", "--gui", "web"}:
            return _gui_command(
                args[1:],
                cfg=cfg,
                paths=paths,
                app_name=app_name,
                portable_dir=portable_dir,
                ui=ui,
            )

        if args and args[0] == "shortcut":
            from .shortcut import create_desktop_shortcut  # noqa: PLC0415

            # The launchers sit beside the package, not in the current folder.
            launcher_dir = portable_dir or Path(__file__).resolve().parent.parent
            try:
                shortcut_path = create_desktop_shortcut(launcher_dir)
            except (OSError, RuntimeError, subprocess.SubprocessError) as ex:
                ui.print(paint(str(ex), Colors.RED))
                return 1
            ui.print(paint(f"Desktop shortcut created: {shortcut_path}", Colors.GREEN, Colors.BOLD))
            return 0

        if migration_notes:
            ui.print(paint(t("config_migrated", count=len(migration_notes)), Colors.CYAN))

        ui.print_panel(
            t("app_version", version=__version__),
            title=t("app_title"),
            color=Colors.CYAN,
        )

        videos_base, music_base, _cfg = ensure_dirs_interactive(
            ui,
            cfg,
            config_file=paths.config_file,
            app_name=app_name,
            portable=portable_dir is not None,
        )
        user_config = UserConfig(
            app=str(_cfg.get("app") or app_name),
            videos_dir=videos_base,
            music_dir=music_base,
            saved_at=(_cfg.get("saved_at") or None),
        )

        issues: list[SettingsIssue] = []
        settings = load_settings(_cfg, issues)
        _print_settings_issues(ui, issues)
        register_proxy(settings.download.proxy)

        if "settings" not in _cfg:
            # Settings are changed by editing config.json: write the defaults out once
            # so every option is there to be found. A read-only folder is not fatal.
            with contextlib.suppress(OSError):
                save_settings(paths.config_file, _cfg, settings)

        session = InteractiveSession(ui, user_config, paths, settings)
        return session.run_loop()

    except (KeyboardInterrupt, EOFError):
        ui.print(f"\n>>> {t('status_cancelled')} (Ctrl+C).")
        return 130
    except Exception as ex:
        # If something crashes before session loop or outside of it there is no
        # session log yet, so open a dedicated crash log to keep the traceback.
        crash_log = paths.logs_dir / f"crash_{now_stamp()}.log"
        log_error(crash_log, t("error_unexpected"), ex)
        return 1

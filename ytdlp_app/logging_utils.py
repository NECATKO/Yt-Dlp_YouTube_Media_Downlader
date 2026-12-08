"""Logging and console output utilities for ytdlp_app.

This module provides colorized console output, syntax highlighting for
yt-dlp command output, and logging functions for session logs.
"""

from __future__ import annotations

import os
import re
import sys
import traceback
from datetime import datetime
from typing import TYPE_CHECKING, TextIO

from .redact import redact_secrets

if TYPE_CHECKING:
    from pathlib import Path


class Colors:
    """ANSI color codes for terminal output.

    These codes work on most modern terminals. On Windows,
    ANSI support is enabled automatically at module load time.
    """

    RESET = "\033[0m"
    BOLD = "\033[1m"
    RED = "\033[91m"
    GREEN = "\033[92m"
    YELLOW = "\033[93m"
    BLUE = "\033[94m"
    MAGENTA = "\033[95m"
    CYAN = "\033[96m"
    WHITE = "\033[97m"


#: ANSI SGR (colour/style) sequences; they take no columns on screen.
_ANSI_SGR = re.compile(r"\x1b\[[0-9;]*m")


def strip_ansi(text: str) -> str:
    """Remove colour and style escape sequences from text."""
    return _ANSI_SGR.sub("", text)


def colors_enabled(stream: TextIO | None = None) -> bool:
    """Whether escape codes belong in what is written to a stream.

    Follows the usual conventions: ``NO_COLOR`` (any non-empty value) turns colour
    off, ``FORCE_COLOR`` turns it on even when redirected, ``TERM=dumb`` is off, and
    otherwise colour is used only when the stream is an interactive terminal.
    Redirected output (a file, a pipe, a CI log) is therefore plain text.
    """
    if os.environ.get("NO_COLOR"):
        return False
    force = os.environ.get("FORCE_COLOR")
    if force and force != "0":
        return True
    if os.environ.get("TERM") == "dumb":
        return False
    target = stream if stream is not None else sys.stdout
    try:
        return bool(target.isatty())
    except (AttributeError, ValueError):
        return False


def console_print(
    *values: object,
    sep: str = " ",
    end: str = "\n",
    file: TextIO | None = None,
    flush: bool = False,
) -> None:
    """print() that drops colour codes unless the destination is a colour terminal."""
    stream = file if file is not None else sys.stdout
    text = sep.join(str(value) for value in values)
    if not colors_enabled(stream):
        text = strip_ansi(text)
    print(text, end=end, file=stream, flush=flush)


def paint(text: object, *codes: str) -> str:
    """Wrap text in ANSI codes and reset afterwards.

    Keeps colorized f-strings readable: paint(x, Colors.YELLOW) instead of
    f"{Colors.YELLOW}{x}{Colors.RESET}".

    Args:
        text: The value to render (stringified).
        *codes: ANSI codes to apply, e.g. Colors.BOLD, Colors.RED.

    Returns:
        The text wrapped in the given codes and a trailing reset.
    """
    if not codes:
        return str(text)
    return f"{''.join(codes)}{text}{Colors.RESET}"


def _enable_windows_ansi() -> None:
    """Enable ANSI escape codes on Windows terminals.

    Windows 10+ supports ANSI codes but requires enabling
    VIRTUAL_TERMINAL_PROCESSING mode on the console.
    """
    if sys.platform == "win32":
        try:
            # Imported lazily: ctypes.windll only exists on Windows.
            import ctypes  # noqa: PLC0415

            kernel32 = ctypes.windll.kernel32
            # Enable VIRTUAL_TERMINAL_PROCESSING
            kernel32.SetConsoleMode(kernel32.GetStdHandle(-11), 7)
        except Exception:
            pass


_enable_windows_ansi()


def now_stamp() -> str:
    """Get the current timestamp in YYYYMMDD-HHMMSS format.

    Returns:
        A string timestamp suitable for filenames.
    """
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def colorize_command(cmd: list[str]) -> str:
    """
    Apply syntax highlighting to command arguments.
    Highlights command name, flags, and values differently.
    """
    if not cmd:
        return ""

    result = []
    for i, arg in enumerate(cmd):
        if i == 0:
            # Command name - bold cyan
            result.append(f"{Colors.CYAN}{Colors.BOLD}{arg}{Colors.RESET}")
        elif arg.startswith("-"):
            # Flags/options - yellow
            result.append(f"{Colors.YELLOW}{arg}{Colors.RESET}")
        elif arg.startswith("http"):
            # URLs - bold magenta
            result.append(f"{Colors.MAGENTA}{Colors.BOLD}{arg}{Colors.RESET}")
        elif "\\" in arg or "/" in arg:
            # File paths - white
            result.append(f"{Colors.WHITE}{arg}{Colors.RESET}")
        else:
            # Values - green
            result.append(f"{Colors.GREEN}{arg}{Colors.RESET}")

    return " ".join(result)


#: Single-pass tokenizer for colorize_line(). Ordering matters: longer or more specific
#: tokens (URLs, speeds, item counters) precede shorter ones (sizes, paths, bare words),
#: so one pass never corrupts ANSI codes inserted by an earlier substitution.
_COLORIZE_RE = re.compile(
    r"(?P<tag_download>\[download\])"
    r"|(?P<tag_error>\[error\]|ERROR:)"
    r"|(?P<tag_warning>\[warning\]|WARNING:)"
    r"|(?P<tag_info>\[info\])"
    r"|(?P<tag_tool>\[(?:youtube|generic|ExtractAudio|Merger|ffmpeg|gif)\])"
    r"|(?P<tag_meta>\[(?:Metadata|ThumbnailsConvertor|EmbedThumbnail|VideoConvertor)\])"
    r"|(?P<url>https?://[^\s]+)"
    r"|(?P<item_progress>Downloading item\s+(\d+)\s+of\s+(\d+))"
    r"|(?P<speed>\b\d+(?:\.\d+)?\s?(?:B|KiB|MiB|GiB|KB|MB|GB)/s\b)"
    r"|(?P<size>\b\d+(?:\.\d+)?\s?(?:B|KiB|MiB|GiB|TiB|KB|MB|GB|TB)\b)"
    r"|(?P<percent>(?<!\w)\d+(?:\.\d+)?%)"
    r"|(?P<eta>\bETA\b)"
    r"|(?P<time>\b\d{1,2}:\d{2}(?::\d{2})?\b)"
    r"|(?P<status_ok>\b(?:Downloading|Extracting|Converting|Merging|Processing|Finished|Complete)\b)"
    r"|(?P<status_err>\b(?:Failed|Error|Skipping)\b)"
    r"|(?P<path>(?:[A-Za-z]:\\[^\s:]+|(?<![\w:/])/[^\s:]+))",
    re.IGNORECASE,
)

_ITEM_PROGRESS_RE = re.compile(r"^(Downloading item\s+)(\d+)(\s+of\s+)(\d+)$", re.IGNORECASE)

_SECTION_HEADERS = (
    "[ExtractAudio]",
    "[Metadata]",
    "[EmbedThumbnail]",
    "[ThumbnailsConvertor]",
    "[Merger]",
    "[FixupM3u8]",
    "[VideoConvertor]",
    "[exec]",
    "[gif]",
)

_TOKEN_STYLES: dict[str, tuple[str, ...]] = {
    "tag_download": (Colors.GREEN,),
    "tag_error": (Colors.RED, Colors.BOLD),
    "tag_warning": (Colors.YELLOW,),
    "tag_info": (Colors.CYAN,),
    "tag_tool": (Colors.BLUE,),
    "tag_meta": (Colors.MAGENTA,),
    "url": (Colors.CYAN, Colors.BOLD),
    "speed": (Colors.MAGENTA,),
    "size": (Colors.CYAN,),
    "percent": (Colors.GREEN, Colors.BOLD),
    "eta": (Colors.YELLOW,),
    "time": (Colors.BLUE,),
    "status_ok": (Colors.GREEN,),
    "status_err": (Colors.RED,),
    "path": (Colors.WHITE,),
}


def _style_match(match: re.Match[str]) -> str:
    kind = match.lastgroup
    token = match.group(0)
    if kind == "item_progress":
        parts = _ITEM_PROGRESS_RE.match(token)
        if parts:
            return (
                f"{Colors.GREEN}{parts.group(1)}{Colors.RESET}"
                f"{Colors.CYAN}{Colors.BOLD}{parts.group(2)}{Colors.RESET}"
                f"{parts.group(3)}"
                f"{Colors.YELLOW}{Colors.BOLD}{parts.group(4)}{Colors.RESET}"
            )
    if kind is not None and kind in _TOKEN_STYLES:
        return paint(token, *_TOKEN_STYLES[kind])
    return token


def colorize_line(line: str) -> str:
    """Apply granular syntax highlighting to yt-dlp and ffmpeg output in one pass."""
    if not line.strip():
        return line

    prefix = (
        "\n"
        if any(header in line for header in _SECTION_HEADERS) or "[download] Destination:" in line
        else ""
    )
    return prefix + _COLORIZE_RE.sub(_style_match, line)


def append_log(log_path: Path | None, text: str) -> None:
    """Append text to a log file (best-effort, never raises).

    This function is designed to never crash the application,
    silently ignoring any errors that occur during logging.

    Args:
        log_path: Path to the log file, or None to skip logging.
        text: The text to append to the log.
    """
    try:
        if not log_path:
            return
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8", errors="ignore") as f:
            # Whatever the caller passes, a proxy password never lands in a log.
            f.write(redact_secrets(text))
    except Exception:
        # logging must never crash the app
        pass


def _append_log(log_path: Path | None, text: str) -> None:
    """Alias for append_log (backward compatibility)."""
    append_log(log_path, text)


def log_error(log_path: Path | None, title: str, ex: BaseException | None = None) -> None:
    """Log an error with optional exception details.

    Prints a readable error message to console and writes full
    details including traceback to the log file.

    Args:
        log_path: Path to the log file, or None to skip file logging.
        title: Short description of the error.
        ex: Optional exception to include in the log.
    """
    stamp = datetime.now().isoformat(timespec="seconds")
    header = f"\n[ERROR {stamp}] {redact_secrets(title)}\n"
    console_print(header.strip())
    if log_path:
        console_print(f"(details written to {log_path})")

    details = header
    if ex is not None:
        details += f"Exception: {type(ex).__name__}: {redact_secrets(str(ex))}\n"
        details += "Traceback:\n"
        details += "".join(traceback.format_exception(type(ex), ex, ex.__traceback__))
    details += "\n"

    append_log(log_path, details)


def log_info(log_path: Path | None, message: str) -> None:
    """Log an informational message with timestamp.

    Args:
        log_path: Path to the log file, or None to skip logging.
        message: The message to log.
    """
    stamp = datetime.now().isoformat(timespec="seconds")
    append_log(log_path, f"[INFO {stamp}] {message}\n")

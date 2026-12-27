"""Video-to-GIF conversion engine powered by FFmpeg 2-pass palette generation.

Handles both local video files and freshly downloaded videos with consistent
validation, preset quality profiles, optional start/end trimming, and clean
cancellation.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import shutil
import stat
import tempfile
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from .exceptions import ValidationError, YtDlpWrapperError
from .exec import run_capture, run_cmd_tee
from .i18n import t
from .playlist import is_whole_list_url
from .preflight import format_size
from .settings import GIF_DITHERS, GifSettings
from .system import ffmpeg_available

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable

    from .exec import OutputSink
    from .models import CaptureRunner

#: Minimum and maximum FPS accepted for GIF output.
MIN_FPS: Final = 1
MAX_FPS: Final = 60

#: Minimum and maximum target width in pixels (None keeps source width).
MIN_WIDTH: Final = 64
MAX_WIDTH: Final = 1920

#: Minimum and maximum palette colors.
MIN_COLORS: Final = 2
MAX_COLORS: Final = 256

#: A GIF beyond either limit is only made when the user says so. GIF is meant for a few
#: seconds: with a blank end time a whole episode became a file of 3.4 GiB.
LONG_GIF_SECONDS: Final = 60
LARGE_GIF_BYTES: Final = 200 * 1024**2

#: Bytes per pixel and frame, taken from that file (41,854 frames of 720x405). Real GIFs
#: differ by several times either way: this only tells megabytes from gigabytes.
_GIF_BYTES_PER_PIXEL: Final = 0.3

#: Common local video file extensions accepted for direct GIF conversion.
VIDEO_EXTENSIONS: Final[frozenset[str]] = frozenset(
    {
        ".mp4",
        ".mkv",
        ".webm",
        ".mov",
        ".m4v",
        ".avi",
        ".flv",
        ".wmv",
        ".ts",
        ".mts",
        ".m2ts",
        ".mpg",
        ".mpeg",
        ".ogv",
        ".3gp",
        ".gif",
    }
)

_TIMESTAMP_PART_RE = re.compile(r"^\d+(?:\.\d+)?$")


class GifError(YtDlpWrapperError):
    """Raised when GIF conversion fails."""


class GifCancelledError(GifError):
    """Raised when GIF conversion is cancelled by the user."""


class GifPreset(StrEnum):
    """Named quality presets for GIF conversion."""

    SMALL = "small"
    BALANCED = "balanced"
    HIGH = "high"


@dataclass(frozen=True, slots=True)
class PresetSpec:
    """Parameters defining a named GIF quality preset."""

    preset: GifPreset
    label: str
    description: str
    fps: int
    width: int
    max_colors: int
    dither: str


#: Preset definitions from smallest file size to highest fidelity.
PRESET_SPECS: Final[dict[GifPreset, PresetSpec]] = {
    GifPreset.SMALL: PresetSpec(
        preset=GifPreset.SMALL,
        label="Small",
        description="Compact file size (10 FPS, 360px, 128 colors)",
        fps=10,
        width=360,
        max_colors=128,
        dither="bayer:bayer_scale=4",
    ),
    GifPreset.BALANCED: PresetSpec(
        preset=GifPreset.BALANCED,
        label="Balanced",
        description="Recommended quality and size (15 FPS, 480px, 256 colors)",
        fps=15,
        width=480,
        max_colors=256,
        dither="sierra2_4a",
    ),
    GifPreset.HIGH: PresetSpec(
        preset=GifPreset.HIGH,
        label="High quality",
        description="Crisp motion and detail (20 FPS, 720px, 256 colors)",
        fps=20,
        width=720,
        max_colors=256,
        dither="floyd_steinberg",
    ),
}


@dataclass(frozen=True, slots=True)
class VideoInfo:
    """Metadata read from a video file with ffprobe."""

    path: Path
    duration: float | None
    width: int | None
    height: int | None
    fps: float | None
    codec: str | None
    size_bytes: int

    def to_dict(self) -> dict[str, Any]:
        """Serialize metadata for JSON APIs."""
        return {
            "name": self.path.name,
            "path": str(self.path),
            "duration": round(self.duration, 3) if self.duration is not None else None,
            "duration_formatted": (
                format_timestamp(self.duration) if self.duration is not None else None
            ),
            "width": self.width,
            "height": self.height,
            "fps": round(self.fps, 2) if self.fps is not None else None,
            "codec": self.codec,
            "size_bytes": self.size_bytes,
        }


@dataclass(frozen=True, slots=True)
class GifResult:
    """Outcome of a successful video-to-GIF conversion."""

    source: Path
    output: Path
    size_bytes: int
    width: int | None = None
    height: int | None = None
    duration: float | None = None
    fps: int = 15

    def to_dict(self) -> dict[str, Any]:
        """Serialize conversion result for JSON APIs."""
        return {
            "source": str(self.source),
            "output": str(self.output),
            "filename": self.output.name,
            "size_bytes": self.size_bytes,
            "width": self.width,
            "height": self.height,
            "duration": round(self.duration, 3) if self.duration is not None else None,
            "fps": self.fps,
        }


def parse_timestamp(raw: str) -> float:
    """Parse a timestamp string (SS, MM:SS, or HH:MM:SS, with optional decimals) to seconds.

    Raises:
        ValidationError: If the string is malformed, negative, or non-finite.
    """
    text = raw.strip()
    if not text:
        raise ValidationError("Timestamp cannot be empty")
    if text.startswith("-"):
        raise ValidationError(f"Timestamp cannot be negative: {raw!r}")

    parts = text.split(":")
    if len(parts) > 3:
        raise ValidationError(f"Invalid timestamp format: {raw!r}")
    for part in parts:
        if not _TIMESTAMP_PART_RE.match(part):
            raise ValidationError(f"Invalid timestamp format: {raw!r}")

    values = [float(p) for p in parts]
    if any(not math.isfinite(v) for v in values):
        raise ValidationError(f"Invalid timestamp: {raw!r}")

    if len(values) == 1:
        total = values[0]
    elif len(values) == 2:
        minutes, seconds = values
        if seconds >= 60:
            raise ValidationError(f"Seconds must be under 60 in MM:SS format: {raw!r}")
        total = minutes * 60 + seconds
    else:
        hours, minutes, seconds = values
        if minutes >= 60 or seconds >= 60:
            raise ValidationError(f"Minutes and seconds must be under 60 in HH:MM:SS: {raw!r}")
        total = hours * 3600 + minutes * 60 + seconds

    if not math.isfinite(total) or total < 0:
        raise ValidationError(f"Invalid timestamp: {raw!r}")
    return total


def format_timestamp(seconds: float) -> str:
    """Render seconds as ``MM:SS`` or ``HH:MM:SS`` (keeping fractional part when non-integer)."""
    clamped = max(0.0, seconds)
    whole = int(clamped)
    frac = clamped - whole
    hours, rem = divmod(whole, 3600)
    minutes, secs = divmod(rem, 60)
    frac_str = f"{frac:.2f}"[1:].rstrip("0").rstrip(".") if frac >= 0.005 else ""
    if hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}{frac_str}"
    return f"{minutes:02d}:{secs:02d}{frac_str}"


def _format_sec_arg(seconds: float) -> str:
    """Format a second count cleanly for ffmpeg arguments."""
    return f"{seconds:.3f}".rstrip("0").rstrip(".")


@dataclass(frozen=True, slots=True)
class GifOptions:
    """Validated parameters for a single GIF conversion."""

    fps: int = 15
    width: int | None = 480
    start: str | None = None
    end: str | None = None
    max_colors: int = 256
    dither: str = "sierra2_4a"
    loop: int = 0
    keep_source: bool = False

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        """Validate all fields, raising ValidationError on unusable inputs."""
        if isinstance(self.fps, bool) or not isinstance(self.fps, int):
            raise ValidationError(f"FPS must be an integer between {MIN_FPS} and {MAX_FPS}")
        if not MIN_FPS <= self.fps <= MAX_FPS:
            raise ValidationError(f"FPS must be between {MIN_FPS} and {MAX_FPS}, got {self.fps}")

        if self.width is not None:
            if isinstance(self.width, bool) or not isinstance(self.width, int):
                raise ValidationError(f"Width must be an integer ({MIN_WIDTH}-{MAX_WIDTH}) or None")
            if not MIN_WIDTH <= self.width <= MAX_WIDTH:
                raise ValidationError(
                    f"Width must be between {MIN_WIDTH} and {MAX_WIDTH}, got {self.width}"
                )

        if isinstance(self.max_colors, bool) or not isinstance(self.max_colors, int):
            raise ValidationError(f"max_colors must be between {MIN_COLORS} and {MAX_COLORS}")
        if not MIN_COLORS <= self.max_colors <= MAX_COLORS:
            raise ValidationError(f"max_colors must be between {MIN_COLORS} and {MAX_COLORS}")

        if self.dither not in GIF_DITHERS:
            raise ValidationError(f"Unsupported dither mode: {self.dither!r}")

        if isinstance(self.loop, bool) or not isinstance(self.loop, int) or self.loop < -1:
            raise ValidationError("Loop count must be -1 (no loop), 0 (forever), or positive")

        start_sec = parse_timestamp(self.start) if self.start else None
        end_sec = parse_timestamp(self.end) if self.end else None
        if start_sec is not None and end_sec is not None and end_sec <= start_sec:
            raise ValidationError(
                f"End time ({self.end}) must be greater than start time ({self.start})"
            )

    @classmethod
    def from_preset(
        cls,
        preset: GifPreset | str,
        *,
        start: str | None = None,
        end: str | None = None,
        loop: int = 0,
        keep_source: bool = False,
    ) -> GifOptions:
        """Create GifOptions from a named preset."""
        try:
            key = GifPreset(preset)
        except ValueError as ex:
            raise ValidationError(f"Unknown GIF preset: {preset!r}") from ex
        spec = PRESET_SPECS[key]
        return cls(
            fps=spec.fps,
            width=spec.width,
            start=start.strip() if start and start.strip() else None,
            end=end.strip() if end and end.strip() else None,
            max_colors=spec.max_colors,
            dither=spec.dither,
            loop=loop,
            keep_source=keep_source,
        )

    @classmethod
    def from_settings(
        cls,
        settings: GifSettings,
        *,
        start: str | None = None,
        end: str | None = None,
    ) -> GifOptions:
        """Create GifOptions from saved GifSettings: the saved preset, loop and keep-source.

        ``fps``, ``width`` and ``dither`` in the settings are the defaults of a *custom*
        GIF, offered when the user picks one; the default GIF is the saved preset.
        """
        return cls.from_preset(
            settings.preset,
            start=start,
            end=end,
            loop=settings.loop,
            keep_source=settings.keep_source,
        )

    @property
    def start_seconds(self) -> float | None:
        return parse_timestamp(self.start) if self.start else None

    @property
    def end_seconds(self) -> float | None:
        return parse_timestamp(self.end) if self.end else None

    @property
    def clip_duration(self) -> float | None:
        """Expected clip duration in seconds when both start and end (or end alone) are set."""
        s = self.start_seconds
        e = self.end_seconds
        if e is None:
            return None
        return e - (s or 0.0)

    @property
    def trim_tag(self) -> str | None:
        """Short filename suffix describing the trim window, or None when untrimmed."""
        s = self.start_seconds
        e = self.end_seconds
        if s is None and e is None:
            return None
        s_str = _format_sec_arg(s) if s is not None else "0"
        e_str = _format_sec_arg(e) if e is not None else "end"
        return f"{s_str}s-{e_str}s"

    @property
    def download_section_spec(self) -> str | None:
        """yt-dlp ``--download-sections`` argument for the trim window, or None."""
        s = self.start_seconds
        e = self.end_seconds
        if s is None and e is None:
            return None
        s_str = _format_sec_arg(s) if s is not None else "0"
        e_str = _format_sec_arg(e) if e is not None else "inf"
        return f"*{s_str}-{e_str}"

    def without_trim(self) -> GifOptions:
        """Return a copy with start/end cleared (used when yt-dlp already trimmed the clip)."""
        return GifOptions(
            fps=self.fps,
            width=self.width,
            start=None,
            end=None,
            max_colors=self.max_colors,
            dither=self.dither,
            loop=self.loop,
            keep_source=self.keep_source,
        )

    def video_filter(self) -> str:
        """Build the ffmpeg fps + non-upscaling lanczos scale filter chain."""
        parts = [f"fps={self.fps}"]
        if self.width is not None:
            parts.append(f"scale=min({self.width}\\,iw):-1:flags=lanczos")
        return ",".join(parts)

    def ffmpeg_seek_args(self) -> list[str]:
        """Build input-side ``-ss`` / ``-t`` seeking flags for ffmpeg."""
        args: list[str] = []
        s = self.start_seconds
        e = self.end_seconds
        if s is not None:
            args.extend(["-ss", _format_sec_arg(s)])
        if e is not None:
            duration = e - (s or 0.0)
            args.extend(["-t", _format_sec_arg(duration)])
        return args

    def recommended_download_height(self, saved_cap: int | None = None) -> int | None:
        """Reasonable max source video height so GIF mode avoids downloading 4K unnecessarily."""
        if self.width is None:
            return saved_cap
        # Target slightly above GIF width for crisp downscaling without wasting bandwidth.
        target = 720 if self.width <= 480 else 1080
        return min(saved_cap, target) if saved_cap is not None else target

    def summary(self) -> str:
        """Human-readable one-line summary of the GIF settings."""
        width_text = f"{self.width}px" if self.width is not None else "original width"
        parts = [f"{self.fps} FPS", width_text, f"{self.max_colors} colors"]
        if self.start or self.end:
            parts.append(f"trim {self.start or '0:00'}-{self.end or 'end'}")
        return ", ".join(parts)


@dataclass(frozen=True, slots=True)
class GifEstimate:
    """How long a GIF would be and, when the frame size is known, roughly how big."""

    duration: float
    size_bytes: int | None = None

    def describe(self) -> str:
        """``34:52 long, roughly 3.4 GB``."""
        text = t("gif_estimate_length", length=format_timestamp(self.duration))
        if self.size_bytes is None:
            return text
        return t("gif_estimate_size", length=text, size=format_size(self.size_bytes))


def estimate_gif(info: VideoInfo | None, options: GifOptions) -> GifEstimate | None:
    """Estimate the GIF ``options`` would make of a video; None when its length is unknown.

    ``info`` is None for a video that is not downloaded yet: an end time in the options
    still tells the length.
    """
    total = info.duration if info is not None else None
    end = options.end_seconds
    if total is not None:
        end = min(end, total) if end is not None else total
    if end is None:
        return None
    duration = max(0.0, end - (options.start_seconds or 0.0))
    if info is None or not info.width or not info.height:
        return GifEstimate(duration)
    width = min(options.width or info.width, info.width)
    height = info.height * width / info.width
    # Frames ffmpeg repeats to reach a higher rate than the video's cost next to nothing.
    fps = min(options.fps, info.fps or options.fps)
    return GifEstimate(duration, int(duration * fps * width * height * _GIF_BYTES_PER_PIXEL))


def long_gif(info: VideoInfo | None, options: GifOptions) -> GifEstimate | None:
    """The estimate of a GIF that needs the user's yes first, or None for an ordinary one."""
    estimate = estimate_gif(info, options)
    if estimate is None:
        return None
    if estimate.duration > LONG_GIF_SECONDS or (estimate.size_bytes or 0) > LARGE_GIF_BYTES:
        return estimate
    return None


_WIN_DRIVE_RE = re.compile(r"^([A-Za-z]):[\\/](.*)$")


def clean_local_path(raw: str) -> str:
    """Strip whitespace and surrounding quotes; map Windows drive paths on WSL."""
    text = raw.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        text = text[1:-1].strip()
    if os.name == "posix":
        match = _WIN_DRIVE_RE.match(text)
        if match:
            drive = match.group(1).lower()
            mnt = Path("/mnt") / drive
            if mnt.is_dir():
                rest = match.group(2).replace("\\", "/")
                return str(mnt / rest)
    return text


def looks_like_local_video(raw: str, base: Path | None = None) -> Path | None:
    """Return a Path if ``raw`` points to an existing local file (not an HTTP URL), else None."""
    cleaned = clean_local_path(raw)
    if not cleaned or "\x00" in cleaned or cleaned.startswith("-"):
        return None
    low = cleaned.lower()
    if low.startswith(("http://", "https://")):
        return None
    try:
        candidate = Path(cleaned).expanduser()
        if base is not None and not candidate.is_absolute():
            candidate = base / candidate
        if candidate.is_file():
            return candidate
    except (OSError, RuntimeError):  # RuntimeError: "~name" of an unknown account
        return None
    return None


def validate_local_video(raw: str, base: Path | None = None) -> Path:
    """Validate that ``raw`` refers to an existing local video file.

    Raises:
        ValidationError: When the path is empty, invalid, missing, or not a video file.
    """
    cleaned = clean_local_path(raw)
    if not cleaned:
        raise ValidationError("Video file path cannot be empty")
    if "\x00" in cleaned:
        raise ValidationError("Video file path contains null bytes")
    try:
        candidate = Path(cleaned).expanduser()
    except RuntimeError as ex:
        raise ValidationError(f"Unknown home folder in path: {cleaned}") from ex
    if base is not None and not candidate.is_absolute():
        candidate = base / candidate
    try:
        exists = candidate.is_file()
    except OSError as ex:
        raise ValidationError(f"Cannot access file: {cleaned}") from ex
    if not exists:
        raise ValidationError(f"Video file not found: {candidate}")
    if candidate.suffix.lower() not in VIDEO_EXTENSIONS:
        raise ValidationError(
            f"Unsupported video file extension {candidate.suffix!r} "
            f"(expected a video such as .mp4, .mkv, .webm, .mov)"
        )
    return candidate.resolve()


def _parse_rate(value: Any) -> float | None:
    """Parse an ffprobe rational frame rate like ``'30000/1001'``."""
    if not isinstance(value, str) or not value:
        return None
    if "/" in value:
        num_s, _, den_s = value.partition("/")
        try:
            num, den = float(num_s), float(den_s)
        except ValueError:
            return None
        return num / den if den > 0 and num > 0 else None
    try:
        val = float(value)
    except ValueError:
        return None
    return val if val > 0 else None


def probe_video(path: Path, *, runner: CaptureRunner | None = None) -> VideoInfo | None:
    """Read basic video metadata with ffprobe; returns None if probing is unavailable."""
    try:
        size_bytes = path.stat().st_size
    except OSError:
        return None

    execute = runner or (lambda cmd: run_capture(cmd, timeout=20))
    rc, stdout, _stderr = execute(
        [
            "ffprobe",
            "-v",
            "quiet",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ]
    )
    if rc != 0 or not stdout.strip():
        return None
    try:
        data = json.loads(stdout)
    except ValueError:
        return None

    streams = data.get("streams") or []
    video_stream = next(
        (
            s
            for s in streams
            if s.get("codec_type") == "video"
            and not (s.get("disposition") or {}).get("attached_pic")
        ),
        None,
    )
    fmt = data.get("format") or {}

    duration: float | None = None
    for candidate in (
        fmt.get("duration"),
        video_stream.get("duration") if video_stream else None,
    ):
        if candidate is not None:
            try:
                val = float(candidate)
            except (TypeError, ValueError):
                continue
            if math.isfinite(val) and val > 0:
                duration = val
                break

    width = int(video_stream["width"]) if video_stream and video_stream.get("width") else None
    height = int(video_stream["height"]) if video_stream and video_stream.get("height") else None
    fps = (
        _parse_rate(video_stream.get("avg_frame_rate"))
        or _parse_rate(video_stream.get("r_frame_rate"))
        if video_stream
        else None
    )
    codec = (
        str(video_stream.get("codec_name"))
        if video_stream and video_stream.get("codec_name")
        else None
    )
    return VideoInfo(
        path=path,
        duration=duration,
        width=width,
        height=height,
        fps=fps,
        codec=codec,
        size_bytes=size_bytes,
    )


def resolve_gif_output_path(
    source: Path,
    output_dir: Path | None = None,
    *,
    trim_tag: str | None = None,
) -> Path:
    """Pick a unique ``.gif`` output path without overwriting existing files."""
    folder = output_dir if output_dir is not None else source.parent
    stem = source.stem
    if trim_tag:
        stem = f"{stem}_{trim_tag}"
    candidate = folder / f"{stem}.gif"
    counter = 1
    while candidate.exists():
        candidate = folder / f"{stem}_{counter}.gif"
        counter += 1
    return candidate


def keep_gif_source(source: Path, keep_dir: Path, *, trim_tag: str | None = None) -> Path:
    """Move a GIF's downloaded source into ``keep_dir`` under a name of its own.

    The source is video only (GIFs are silent) and, with a trim, just the clip. Named
    like a video mode download (``Title [id].mp4``) it would pass for one: the archive
    check would count it, and yt-dlp would skip a later video download of the same
    URL as already there. The ``(GIF source ...)`` mark keeps ``[id]`` from ending the
    name, so neither happens. Raises OSError when the move fails.
    """
    keep_dir.mkdir(parents=True, exist_ok=True)
    mark = f"GIF source {trim_tag}" if trim_tag else "GIF source"
    kept = keep_dir / f"{source.stem} ({mark}){source.suffix}"
    counter = 1
    while kept.exists():
        kept = keep_dir / f"{source.stem} ({mark} {counter}){source.suffix}"
        counter += 1
    shutil.move(str(source), str(kept))
    return kept


def is_single_video_url_for_gif(url: str) -> bool:
    """False for a playlist or channel URL that names no single video.

    A GIF is made from one video. ``--no-playlist`` picks the video of a
    ``watch?v=...&list=...`` URL, but a ``/playlist`` or channel URL would download
    every video it lists, only for the first one to be used.
    """
    return not is_whole_list_url(url)


def _claim_output_path(preferred: Path) -> Path:
    """Reserve ``preferred`` (or the first free ``<stem>_<n>.gif``) atomically.

    The name was picked before the conversion started; another job may have taken
    it since. ``O_EXCL`` creates the file only if nobody else has, so the caller can
    then move its finished GIF over that empty placeholder without replacing a GIF
    of another job.
    """
    candidate = preferred
    counter = 1
    while True:
        try:
            fd = os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666)
        except FileExistsError:
            candidate = preferred.with_name(f"{preferred.stem}_{counter}{preferred.suffix}")
            counter += 1
            continue
        os.close(fd)
        return candidate


def build_palette_cmd(source: Path, palette: Path, options: GifOptions) -> list[str]:
    """Build FFmpeg pass-1 command that generates an optimized color palette PNG."""
    vf = f"{options.video_filter()},palettegen=max_colors={options.max_colors}:stats_mode=diff"
    return [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-v",
        "warning",
        "-stats",
        *options.ffmpeg_seek_args(),
        "-i",
        str(source),
        "-vf",
        vf,
        "-frames:v",
        "1",
        str(palette),
    ]


def build_gif_cmd(source: Path, palette: Path, output: Path, options: GifOptions) -> list[str]:
    """Build FFmpeg pass-2 command that encodes the animated GIF using the generated palette."""
    lavfi = (
        f"{options.video_filter()} [x]; "
        f"[x][1:v] paletteuse=dither={options.dither}:diff_mode=rectangle"
    )
    return [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-v",
        "warning",
        "-stats",
        *options.ffmpeg_seek_args(),
        "-i",
        str(source),
        "-i",
        str(palette),
        "-lavfi",
        lavfi,
        "-loop",
        str(options.loop),
        "-f",
        "gif",
        str(output),
    ]


def convert_video_to_gif(
    source: Path,
    output_dir: Path | None,
    options: GifOptions,
    *,
    log_path: Path | None = None,
    sink: OutputSink | None = None,
    cancel: threading.Event | None = None,
    runner: Callable[..., int] | None = None,
    output_path: Path | None = None,
) -> GifResult:
    """Convert ``source`` to an animated GIF using a 2-pass FFmpeg palette pipeline.

    Pass 1 analyses the clip to build an optimal color palette; Pass 2 renders the
    GIF into a temporary sibling file and atomically renames it into place so a
    failed or cancelled run never leaves a corrupt ``.gif`` behind.

    Raises:
        GifCancelledError: The conversion was cancelled.
        GifError: FFmpeg is unavailable or either pass failed.
    """
    options.validate()
    if not source.is_file():
        raise GifError(f"Source video does not exist: {source}")
    if not ffmpeg_available():
        raise GifError("ffmpeg not found. Please install ffmpeg first.")

    target = (
        output_path
        if output_path is not None
        else resolve_gif_output_path(source, output_dir, trim_tag=options.trim_tag)
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    # A work file of its own: two conversions aiming at the same name (the Web GUI
    # runs jobs side by side) must not write into, or delete, each other's file.
    fd, work_name = tempfile.mkstemp(
        prefix=f".{target.stem}.", suffix=".tmp.gif", dir=target.parent
    )
    os.close(fd)
    work = Path(work_name)

    def _run(cmd: list[str]) -> int:
        if runner is not None:
            return runner(cmd, log_path, sink=sink, cancel=cancel)
        if log_path is not None:
            return run_cmd_tee(cmd, log_path, sink=sink, cancel=cancel)
        rc, _out, _err = run_capture(cmd, cancel=cancel)
        return rc

    with tempfile.TemporaryDirectory(prefix="ytdlp_gif_") as tmp_dir:
        palette = Path(tmp_dir) / "palette.png"
        try:
            if sink is not None:
                sink.write("[gif] Pass 1/2: Generating optimal color palette...")
            rc1 = _run(build_palette_cmd(source, palette, options))
            if rc1 == 130 or (cancel is not None and cancel.is_set()):
                raise GifCancelledError("GIF conversion cancelled")
            if rc1 != 0 or not palette.is_file():
                raise GifError(f"FFmpeg palette generation failed (exit code {rc1})")

            if sink is not None:
                sink.write("[gif] Pass 2/2: Encoding animated GIF...")
            rc2 = _run(build_gif_cmd(source, palette, work, options))
            if rc2 == 130 or (cancel is not None and cancel.is_set()):
                raise GifCancelledError("GIF conversion cancelled")
            if rc2 != 0 or not work.is_file() or work.stat().st_size == 0:
                raise GifError(f"FFmpeg GIF encoding failed (exit code {rc2})")

            target = _claim_output_path(target)
            # mkstemp made the work file private. The placeholder has the mode any new file
            # gets here (umask, folder defaults); os.umask cannot be read without setting it.
            with contextlib.suppress(OSError):
                work.chmod(stat.S_IMODE(target.stat().st_mode))
            try:
                work.replace(target)
            except OSError:
                target.unlink(missing_ok=True)  # our empty placeholder, not a GIF
                raise
        finally:
            work.unlink(missing_ok=True)

    info = probe_video(target)
    return GifResult(
        source=source,
        output=target,
        size_bytes=target.stat().st_size,
        width=info.width if info else None,
        height=info.height if info else None,
        duration=info.duration if info else None,
        fps=options.fps,
    )


__all__ = [
    "LARGE_GIF_BYTES",
    "LONG_GIF_SECONDS",
    "MAX_COLORS",
    "MAX_FPS",
    "MAX_WIDTH",
    "MIN_COLORS",
    "MIN_FPS",
    "MIN_WIDTH",
    "PRESET_SPECS",
    "VIDEO_EXTENSIONS",
    "GifCancelledError",
    "GifError",
    "GifEstimate",
    "GifOptions",
    "GifPreset",
    "GifResult",
    "PresetSpec",
    "VideoInfo",
    "build_gif_cmd",
    "build_palette_cmd",
    "clean_local_path",
    "convert_video_to_gif",
    "estimate_gif",
    "format_timestamp",
    "long_gif",
    "looks_like_local_video",
    "parse_timestamp",
    "probe_video",
    "resolve_gif_output_path",
    "validate_local_video",
]

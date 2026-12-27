"""Background job runner and SSE event hub for the local Web GUI."""

from __future__ import annotations

import contextlib
import queue
import re
import shutil
import threading
import time
import urllib.parse
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..atomic import atomic_write_text
from ..evidence import EvidenceStatus, MediaIndex, locate
from ..exceptions import ValidationError
from ..exec import BAN_RETURN_CODE, run_capture, run_cmd_tee
from ..gif import (
    LONG_GIF_SECONDS,
    GifCancelledError,
    GifError,
    GifOptions,
    GifResult,
    convert_video_to_gif,
    is_single_video_url_for_gif,
    keep_gif_source,
    long_gif,
    parse_timestamp,
    probe_video,
    resolve_gif_output_path,
)
from ..i18n import t
from ..logging_utils import append_log, now_stamp, strip_ansi
from ..models import ContainerChoice, DownloadMode, ProfileChoice
from ..netctx import LISTING_TIMEOUT_SECONDS, NetworkContext
from ..notify import NotificationEvent, notify_async
from ..outcome import RunStatus, StageReport, describe, evaluate, read_manifest
from ..planning import plan_targets
from ..playlist import (
    PlaylistListing,
    channel_id_from_url,
    channel_root_url,
    fetch_listing,
    get_playlist_id,
    is_channel_url,
    is_playlist_url,
    is_video_id,
    is_whole_list_url,
    read_archive_ids,
    video_id_from_url,
)
from ..preflight import (
    MIN_FREE_BYTES,
    ListingStatus,
    format_size,
    free_bytes,
    guarded_listing,
)
from ..redact import redact_secrets, register_proxy
from ..run_notes import failure_reason, item_failure_reason, read_run_notes
from ..system import (
    MIN_YTDLP_VERSION,
    deno_available,
    ffmpeg_available,
    impersonation_available,
    refresh_tool_cache,
    yt_dlp_available,
    ytdlp_too_old,
    ytdlp_version,
)
from ..validators import validate_url
from ..yt_dlp import CommandBuilder
from .history import MAX_LOG_LINES, read_history, write_history

if TYPE_CHECKING:
    from collections.abc import Callable

    from ..evidence import Evidence
    from ..gif import VideoInfo
    from ..models import AppPaths, UserConfig
    from ..settings import AppSettings, NotificationSettings

#: Share of a GIF job's progress window given to the palette pass (the encode is slower).
_PALETTE_SHARE = 0.25

#: Maximum number of log lines retained in memory per job.
_MAX_JOB_LOGS = 500

#: Most files of a download offered on the page; a channel can have thousands.
_MAX_OUTPUT_FILES = 50

#: How a job must have ended for a retry to make sense.
_RETRY_STATUSES = frozenset({"partial", "failed", "banned", "cancelled"})

#: Matches yt-dlp progress percentages such as "[download]  42.5% of ...".
_YTDLP_PCT_RE = re.compile(r"\[download\]\s+(\d+(?:\.\d+)?)%")

#: Which item of a playlist yt-dlp is at. A channel nests one playlist per tab.
_YTDLP_ITEM_RE = re.compile(r"^\[download\] Downloading item (\d+) of (\d+)$")
_YTDLP_LIST_START = "[download] Downloading playlist: "
_YTDLP_LIST_END = "[download] Finished downloading playlist: "

#: The formats of an item, each a file of its own: "Downloading 1 format(s): 299+140".
_YTDLP_FORMATS_RE = re.compile(r"^\[info\] .*: Downloading \d+ format\(s\): (\S+)")
_YTDLP_FILE_RE = re.compile(
    r"^\[download\] (?:Destination: (?P<new>.+)|.+ has already been downloaded$)"
)
_SUBTITLE_EXTS = frozenset({".vtt", ".srt", ".ttml", ".ass", ".json3", ".srv1", ".srv2", ".srv3"})

#: Share of an item's progress given to its first file (the video); the sound is far smaller.
_FIRST_FILE_SHARE = 0.85

_YTDLP_SPEED_RE = re.compile(r" at\s+(\d\S*/s)")
_YTDLP_ETA_RE = re.compile(r" ETA\s+(\d[\d:]*)")

#: The id at the end of a file name: "Title [dQw4w9WgXcQ]".
_ID_SUFFIX_RE = re.compile(r"\s*\[[\w-]{11}\]$")

#: Matches ffmpeg progress timestamp "time=00:01:23.45".
_FFMPEG_TIME_RE = re.compile(r"time=(\d+:\d{2}:\d{2}(?:\.\d+)?)")

#: Matches ffmpeg video file extensions when scanning a temporary work folder.
_TEMP_VIDEO_EXTS = frozenset({".mp4", ".mkv", ".webm", ".mov", ".m4v", ".avi", ".ts", ".flv"})


def _iso_now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _safe_stem(name: str) -> str:
    """Turn a user-supplied filename into a safe file stem for GIF output."""
    stem = Path(name).stem.strip()
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", stem).strip(" .")
    return cleaned[:140] if cleaned else "video"


@dataclass(frozen=True, slots=True)
class DownloadRequest:
    """What a download job was asked for, kept so that it can be asked for again."""

    raw_url: str
    mode: DownloadMode
    playlist_all: bool = False
    mp4_profile: ProfileChoice = ProfileChoice.COMPATIBILITY
    remux_container: ContainerChoice = ContainerChoice.MKV
    gif_options: GifOptions | None = None
    allow_long_gif: bool = False
    #: The ids to download from a list; empty for all of it.
    only: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any] | None:
        """What the history file keeps; None for a GIF, whose options are not kept."""
        if self.mode == DownloadMode.GIF:
            return None
        return {
            "raw_url": self.raw_url,
            "mode": str(self.mode),
            "playlist_all": self.playlist_all,
            "mp4_profile": int(self.mp4_profile),
            "remux_container": int(self.remux_container),
            "only": list(self.only),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DownloadRequest:
        return cls(
            raw_url=str(data["raw_url"]),
            mode=DownloadMode(data["mode"]),
            playlist_all=bool(data["playlist_all"]),
            mp4_profile=ProfileChoice(data["mp4_profile"]),
            remux_container=ContainerChoice(data["remux_container"]),
            only=tuple(str(ident) for ident in data["only"]),
        )


#: What the history file keeps of a job as it is.
_SAVED_FIELDS = (
    *("id", "kind", "mode", "title", "name", "thumb_id", "status", "stage", "progress"),
    *("created_at", "finished_at", "summary", "error", "log_path", "output_files"),
    "outputs_left_out",
)


@dataclass
class JobRecord:
    """State and output history for a single Web GUI background job."""

    id: str
    kind: str
    mode: str
    title: str
    #: The name of the video, playlist or channel once it is known; the title is its link.
    name: str = ""
    #: The YouTube video whose picture stands for the job.
    thumb_id: str | None = None
    status: str = "running"
    stage: str = "Starting..."
    progress: float | None = None
    #: What stands beside the stage: the playlist item, the speed and the time left.
    detail: str = ""
    created_at: str = field(default_factory=_iso_now)
    finished_at: str | None = None
    logs: list[str] = field(default_factory=list)
    summary: list[dict[str, str]] = field(default_factory=list)
    error: str | None = None
    log_path: str | None = None
    output_files: list[dict[str, Any]] = field(default_factory=list)
    #: Finished files that are not in output_files, because there are too many.
    outputs_left_out: int = 0
    #: None for a job that cannot be asked for again.
    request: DownloadRequest | None = field(default=None, repr=False)
    cancel: threading.Event = field(default_factory=threading.Event, repr=False)

    @property
    def can_retry(self) -> bool:
        return self.request is not None and self.status in _RETRY_STATUSES

    def to_dict(self, *, include_logs: bool = True) -> dict[str, Any]:
        """Serialize job state for JSON responses."""
        data: dict[str, Any] = {
            "id": self.id,
            "kind": self.kind,
            "mode": self.mode,
            "title": self.title,
            "name": self.name,
            "thumb_id": self.thumb_id,
            "status": self.status,
            "stage": self.stage,
            "progress": round(self.progress, 1) if self.progress is not None else None,
            "detail": self.detail,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
            "summary": list(self.summary),
            "error": self.error,
            "log_path": self.log_path,
            "output_files": list(self.output_files),
            "outputs_left_out": self.outputs_left_out,
            "can_retry": self.can_retry,
        }
        if include_logs:
            data["logs"] = list(self.logs)
        return data

    def to_saved(self) -> dict[str, Any]:
        """The job as the history file keeps it."""
        data = {name: getattr(self, name) for name in _SAVED_FIELDS}
        data["logs"] = self.logs[-MAX_LOG_LINES:]
        data["request"] = self.request.to_dict() if self.request is not None else None
        return data

    @classmethod
    def from_saved(cls, data: dict[str, Any]) -> JobRecord:
        """Rebuild a job; raises KeyError, TypeError or ValueError for a damaged one."""
        request = data["request"]
        return cls(
            **{name: data[name] for name in _SAVED_FIELDS},
            logs=[str(line) for line in data["logs"]],
            request=DownloadRequest.from_dict(request) if request is not None else None,
        )


class WebJobSink:
    """OutputSink that forwards command output and parsed progress into a JobRecord."""

    def __init__(
        self,
        manager: JobManager,
        job_id: str,
        *,
        progress_offset: float = 0.0,
        progress_span: float = 100.0,
        expected_duration: float | None = None,
        channel_total: int | None = None,
    ) -> None:
        self._manager = manager
        self._job_id = job_id
        self.progress_offset = progress_offset
        self.progress_span = progress_span
        self.expected_duration = expected_duration
        # The window set by the job; the two ffmpeg GIF passes each take a slice of it.
        self._window = (progress_offset, progress_span)
        # Where yt-dlp is: [item, items] of each playlist it is in, the outermost first, and
        # the file of the current item. Its percentages start again at 0 for every file.
        self._lists: list[list[int]] = []
        # yt-dlp counts each tab of a channel (Videos, Shorts, Live) from 1 again: the videos
        # of the whole channel, and those in the tabs already done.
        self._channel_total = channel_total
        self._tabs_done = 0
        self._files = 1
        self._file = -1
        self._side_file = False

    def _download_position(self, fraction: float) -> float:
        """Overall progress when ``fraction`` of the current file is done."""
        file = max(self._file, 0)
        if self._files > 1:
            rest = (1.0 - _FIRST_FILE_SHARE) / (self._files - 1)
            start = 0.0 if file == 0 else _FIRST_FILE_SHARE + (file - 1) * rest
            fraction = start + fraction * (_FIRST_FILE_SHARE if file == 0 else rest)
        for item, items in reversed(self._lists):
            if items:
                fraction = (item - 1 + fraction) / items
        return self.progress_offset + min(fraction, 1.0) * self.progress_span

    def _follow_download(self, line: str) -> float | None:
        """Keep track of the item and file yt-dlp is at; the progress where that moves it."""
        if line.startswith(_YTDLP_LIST_START):
            self._lists.append([0, 0])
        elif line.startswith(_YTDLP_LIST_END):
            if self._lists:
                _item, items = self._lists.pop()
                if self._lists:
                    self._tabs_done += items
        elif match := _YTDLP_ITEM_RE.match(line):
            if not self._lists:
                self._lists.append([0, 0])
            self._lists[-1] = [int(match[1]), int(match[2])]
            self._files, self._file, self._side_file = 1, -1, False
            return self._download_position(0.0)
        elif match := _YTDLP_FORMATS_RE.match(line):
            self._files, self._file, self._side_file = match[1].count("+") + 1, -1, False
        elif match := _YTDLP_FILE_RE.match(line):
            self._side_file = Path(match["new"] or "").suffix.lower() in _SUBTITLE_EXTS
            if not self._side_file:
                self._file = min(self._file + 1, self._files - 1)
        return None

    def _detail(self, line: str) -> str:
        parts = []
        item, items = self._lists[-1] if self._lists else (0, 0)
        if self._channel_total:
            if len(self._lists) > 1:
                item += self._tabs_done
                items = max(self._channel_total, self._tabs_done + items)
            elif items != self._channel_total:
                items = 0  # The number of a tab, not of a video.
        if items > 1:
            parts.append(f"Item {item} of {items}")
        if _YTDLP_PCT_RE.search(line):
            if speed := _YTDLP_SPEED_RE.search(line):
                parts.append(speed[1])
            if eta := _YTDLP_ETA_RE.search(line):
                parts.append(f"ETA {eta[1]}")
        return " · ".join(parts)

    def set_window(
        self,
        *,
        offset: float,
        span: float,
        stage: str | None = None,
        expected_duration: float | None = None,
    ) -> None:
        """Adjust how raw command progress maps onto overall job progress."""
        self.progress_offset = offset
        self.progress_span = span
        self._window = (offset, span)
        if expected_duration is not None:
            self.expected_duration = expected_duration
        if stage is not None:
            self._manager._update_job(self._job_id, stage=stage, progress=offset)

    def _parse_progress(self, plain: str) -> float | None:
        # Both passes report ffmpeg's time=, over the same clip: without a slice each,
        # the palette pass would fill the whole bar and the encode could not move it.
        base, span = self._window
        if "[gif] Pass 1/2" in plain:
            self.progress_offset, self.progress_span = base, span * _PALETTE_SHARE
            self._manager._update_job(self._job_id, stage="Pass 1/2: Generating color palette...")
            return None
        if "[gif] Pass 2/2" in plain:
            self.progress_offset = base + span * _PALETTE_SHARE
            self.progress_span = span * (1.0 - _PALETTE_SHARE)
            self._manager._update_job(self._job_id, stage="Pass 2/2: Encoding animated GIF...")
            return self.progress_offset

        match_pct = _YTDLP_PCT_RE.search(plain)
        if match_pct:
            if self._side_file:
                return None
            return self._download_position(min(float(match_pct.group(1)) / 100.0, 1.0))
        moved = self._follow_download(plain)
        if moved is not None:
            return moved

        if self.expected_duration and self.expected_duration > 0:
            match_time = _FFMPEG_TIME_RE.search(plain)
            if match_time:
                try:
                    secs = parse_timestamp(match_time.group(1))
                except ValidationError:
                    return None
                frac = min(max(secs / self.expected_duration, 0.0), 1.0)
                return self.progress_offset + frac * self.progress_span
        return None

    def write(self, text: str, *, end: str = "\n") -> None:
        del end
        plain = redact_secrets(strip_ansi(text))
        for raw_line in plain.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            pct = self._parse_progress(line)
            self._manager._append_log(self._job_id, line, progress=pct, detail=self._detail(line))

    def progress(self, line: str) -> None:
        plain = redact_secrets(strip_ansi(line)).strip()
        if not plain:
            return
        pct = self._parse_progress(plain)
        self._manager._emit_progress(self._job_id, plain, progress=pct, detail=self._detail(plain))


def _refuse_long_gif(info: VideoInfo | None, options: GifOptions) -> None:
    """Raise ValidationError when the GIF would be long or huge: the page has no prompt."""
    estimate = long_gif(info, options)
    if estimate is not None:
        raise ValidationError(t("gif_long_refused", estimate=estimate.describe()))


def _gif_output_payload(result: GifResult) -> dict[str, Any]:
    data = result.to_dict()
    data["kind"] = "gif"
    encoded = urllib.parse.quote(result.output.name)
    data["url"] = f"/api/gifs/{encoded}"
    data["download_url"] = f"/api/gifs/{encoded}?download=1"
    return data


def _media_output_payload(job_id: str, number: int, path: Path) -> dict[str, Any]:
    url = f"/api/jobs/{job_id}/files/{number}"
    size: int | None = None
    with contextlib.suppress(OSError):
        size = path.stat().st_size
    return {
        "kind": "media",
        "filename": path.name,
        "output": str(path),
        "size_bytes": size,
        "url": url,
        "download_url": f"{url}?download=1",
    }


class JobManager:
    """Runs downloads and GIF conversions in background threads with SSE updates.

    Jobs of one kind run one at a time, in the order they were asked for. Side by side,
    downloads would defeat the pacing that keeps YouTube from blocking the user, and write
    to the same archive file. Converting a local file asks YouTube nothing and has a line
    of its own.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        #: Notified (with _lock held) when a line moves or a job is cancelled.
        self._line_moved = threading.Condition(self._lock)
        #: Job ids by kind, the running one first.
        self._lines: dict[str, list[str]] = {}
        #: Waiting jobs that must not start because the one before them was blocked.
        self._blocked: set[str] = set()
        self._jobs: dict[str, JobRecord] = {}
        self._order: list[str] = []
        self._subscribers: dict[str, list[queue.Queue[dict[str, Any] | None]]] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._history_path: Path | None = None
        #: One writer at a time, and never with _lock held: writing waits for the disk.
        self._history_lock = threading.Lock()

    def use_history(self, path: Path) -> None:
        """Show the jobs saved in ``path`` and save every job that ends there from now on."""
        with self._lock:
            self._history_path = path
            for data in read_history(path):
                try:
                    job = JobRecord.from_saved(data)
                except (KeyError, TypeError, ValueError):
                    continue
                if job.id not in self._jobs:
                    self._jobs[job.id] = job
                    self._order.append(job.id)

    def _save_history(self) -> None:
        with self._history_lock:
            with self._lock:
                path = self._history_path
                saved = [
                    job.to_saved()
                    for job in (self._jobs[jid] for jid in self._order)
                    if job.finished_at is not None
                ]
            if path is not None:
                # Without a history file the download itself is still fine.
                with contextlib.suppress(OSError):
                    write_history(path, saved)

    def clear_history(self) -> None:
        """Forget every job that has ended. The downloaded files stay."""
        with self._lock:
            for jid in [jid for jid in self._order if self._jobs[jid].finished_at is not None]:
                # A worker still leaving its line needs its record.
                if any(jid in line for line in self._lines.values()):
                    continue
                self._order.remove(jid)
                del self._jobs[jid]
        self._save_history()

    def _spawn(
        self,
        job_id: str,
        body: Callable[[], None],
        notifications: NotificationSettings | None,
    ) -> None:
        """Run ``body`` in a worker thread, when its turn comes, that always ends the job.

        Whatever ``body`` raises (a folder that cannot be created, a listing that
        fails in an unforeseen way), the job is marked failed instead of staying
        "running" forever with nobody left to finish it.
        """

        def run() -> None:
            ran = False
            try:
                ran = self._wait_for_turn(job_id)
                if ran:
                    body()
            except Exception as ex:  # the job must end, whatever went wrong
                self._fail_unfinished(job_id, ex, notifications)
            finally:
                self._leave_line(job_id, ran=ran)

        thread = threading.Thread(target=run, name=f"job-{job_id}", daemon=True)
        with self._lock:
            for jid in [jid for jid, old in self._threads.items() if not old.is_alive()]:
                del self._threads[jid]
            self._threads[job_id] = thread
            job = self._jobs[job_id]
            line = self._lines.setdefault(job.kind, [])
            line.append(job_id)
            if len(line) > 1:
                job.status = "queued"
                job.stage = "Waiting for the jobs before it (one runs at a time)..."
            # Under the lock: a thread listed but not started looks like a finished one.
            thread.start()

    def _wait_for_turn(self, job_id: str) -> bool:
        """Block until the job is first in its line; False if it ended while waiting."""
        with self._lock:
            job = self._jobs[job_id]
            line = self._lines[job.kind]
            while line[0] != job_id and not job.cancel.is_set() and job_id not in self._blocked:
                self._line_moved.wait()
            blocked = job_id in self._blocked
            if not blocked and not (job.status == "queued" and job.cancel.is_set()):
                if job.status == "queued":
                    job.status = "running"
                    job.stage = "Starting..."
                    self._broadcast_locked(
                        job_id, {"type": "status", "status": job.status, "stage": job.stage}
                    )
                return True
        if blocked:
            self._finish_job(
                job_id,
                status="banned",
                stage="Not started",
                error=(
                    "Not started: YouTube temporarily blocked the download before it. "
                    "Try again later."
                ),
            )
        else:
            self._finish_job(
                job_id,
                status="cancelled",
                stage="Cancelled",
                summary=[{"kind": "warn", "text": "Cancelled before it started."}],
            )
        return False

    def _leave_line(self, job_id: str, *, ran: bool) -> None:
        """Let the next job run, or none of those waiting if this one was blocked."""
        with self._lock:
            job = self._jobs[job_id]
            line = self._lines[job.kind]
            line.remove(job_id)
            self._blocked.discard(job_id)
            if ran and job.status == "banned":
                self._blocked.update(line)
            self._line_moved.notify_all()

    def _fail_unfinished(
        self, job_id: str, ex: Exception, notifications: NotificationSettings | None
    ) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            unfinished = job is not None and job.status in ("queued", "running")
        if not unfinished:
            return
        detail = f"{type(ex).__name__}: {ex}"
        self._append_log(job_id, f"Unexpected error: {detail}")
        self._finish_job(
            job_id,
            status="failed",
            stage="Failed",
            error=f"Unexpected error: {detail}",
            notifications=notifications,
        )

    def wait_for_jobs(self, timeout: float) -> bool:
        """Wait up to ``timeout`` seconds for every worker thread; True if all ended."""
        deadline = time.monotonic() + timeout
        with self._lock:
            threads = list(self._threads.values())
        for thread in threads:
            thread.join(max(0.0, deadline - time.monotonic()))
        with self._lock:
            for jid, thread in list(self._threads.items()):
                if not thread.is_alive():
                    del self._threads[jid]
            return not self._threads

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._jobs[jid].to_dict(include_logs=False) for jid in reversed(self._order)]

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return job.to_dict(include_logs=True) if job else None

    def output_path(self, job_id: str, number: int) -> Path | None:
        """The path of a job's output file ``number``, or None if it has no such file."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or number >= len(job.output_files):
                return None
            return Path(job.output_files[number]["output"])

    def retry_request(self, job_id: str) -> DownloadRequest | None:
        """What a retry of this job would ask for, or None if it cannot be retried."""
        with self._lock:
            job = self._jobs.get(job_id)
            return job.request if job is not None and job.can_retry else None

    def retry(
        self, job_id: str, *, config: UserConfig, paths: AppPaths, settings: AppSettings
    ) -> JobRecord:
        """Start a new job for what an unsuccessful one was asked, with today's settings.

        What the first one finished is in the download archive and is not fetched again.

        Raises:
            ValidationError: The job cannot be retried.
        """
        request = self.retry_request(job_id)
        if request is None:
            raise ValidationError("This job cannot be retried.")
        return self._start_request(request, config=config, paths=paths, settings=settings)

    def cancel_job(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return False
            job.cancel.set()
            if job.status == "running":
                job.stage = "Cancelling..."
                self._broadcast_locked(
                    job_id, {"type": "status", "status": job.status, "stage": job.stage}
                )
            self._line_moved.notify_all()
            return True

    def cancel_all(self) -> None:
        with self._lock:
            for job in self._jobs.values():
                job.cancel.set()
            self._line_moved.notify_all()

    def subscribe(
        self, job_id: str
    ) -> tuple[dict[str, Any] | None, queue.Queue[dict[str, Any] | None]]:
        q: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=256)
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None, q
            snapshot = job.to_dict(include_logs=True)
            if job.status in ("queued", "running"):
                self._subscribers.setdefault(job_id, []).append(q)
            else:
                q.put_nowait(None)
            return snapshot, q

    def unsubscribe(self, job_id: str, q: queue.Queue[dict[str, Any] | None]) -> None:
        with self._lock:
            subs = self._subscribers.get(job_id)
            if subs and q in subs:
                subs.remove(q)

    def _broadcast_locked(self, job_id: str, event: dict[str, Any] | None) -> None:
        subs = self._subscribers.get(job_id, [])
        for q in list(subs):
            with contextlib.suppress(queue.Full):
                q.put_nowait(event)

    def _broadcast_terminal_locked(self, job_id: str, event: dict[str, Any]) -> None:
        """Deliver the final event and the end-of-stream marker to every subscriber.

        A slow client's queue may be full of log lines; those are dropped (oldest
        first) to make room, because a client that misses the end waits forever.
        """
        for q in list(self._subscribers.get(job_id, [])):
            for item in (event, None):
                while True:
                    try:
                        q.put_nowait(item)
                        break
                    except queue.Full:
                        with contextlib.suppress(queue.Empty):
                            q.get_nowait()

    def _append_log(
        self, job_id: str, line: str, *, progress: float | None = None, detail: str = ""
    ) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            job.logs.append(line)
            if len(job.logs) > _MAX_JOB_LOGS:
                del job.logs[: len(job.logs) - _MAX_JOB_LOGS]
            if progress is not None:
                job.progress = max(job.progress or 0.0, min(progress, 99.5))
            job.detail = detail
            self._broadcast_locked(
                job_id,
                {
                    "type": "log",
                    "line": line,
                    "detail": detail,
                    "progress": round(job.progress, 1) if job.progress is not None else None,
                    "stage": job.stage,
                },
            )

    def _emit_progress(
        self, job_id: str, line: str, *, progress: float | None = None, detail: str = ""
    ) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            if progress is not None:
                job.progress = max(job.progress or 0.0, min(progress, 99.5))
            job.detail = detail
            self._broadcast_locked(
                job_id,
                {
                    "type": "progress",
                    "line": line,
                    "detail": detail,
                    "progress": round(job.progress, 1) if job.progress is not None else None,
                    "stage": job.stage,
                },
            )

    def _warn_low_disk_space(self, job_id: str, base_dir: Path, log_path: Path) -> None:
        """Log the console's low-space warning; the GUI has no prompt to ask, so it continues."""
        try:
            free = free_bytes(base_dir)
        except OSError:
            return
        if free >= MIN_FREE_BYTES:
            return
        message = t("disk_low_warning", needed=format_size(MIN_FREE_BYTES), free=format_size(free))
        self._append_log(job_id, message)
        append_log(log_path, f"\n[INFO {_iso_now()}] Low disk space: free {free} bytes\n")

    def _update_job(
        self,
        job_id: str,
        *,
        stage: str | None = None,
        progress: float | None = None,
        log_path: Path | None = None,
        name: str = "",
        thumb_id: str | None = None,
    ) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            job.name = name or job.name
            job.thumb_id = thumb_id or job.thumb_id
            if stage is not None:
                job.stage = stage
            if progress is not None:
                job.progress = progress
            if log_path is not None:
                job.log_path = str(log_path)
            self._broadcast_locked(
                job_id,
                {
                    "type": "status",
                    "status": job.status,
                    "stage": job.stage,
                    "progress": round(job.progress, 1) if job.progress is not None else None,
                    "name": job.name,
                    "thumb_id": job.thumb_id,
                },
            )

    def _finish_job(
        self,
        job_id: str,
        *,
        status: str,
        stage: str,
        summary: list[dict[str, str]] | None = None,
        error: str | None = None,
        output_files: list[dict[str, Any]] | None = None,
        outputs_left_out: int = 0,
        notifications: NotificationSettings | None = None,
    ) -> None:
        notify_event: NotificationEvent | None = None
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            job.status = status
            job.stage = stage
            job.detail = ""
            job.finished_at = _iso_now()
            if status == "completed":
                job.progress = 100.0
            if summary is not None:
                job.summary = summary
            if error is not None:
                job.error = redact_secrets(error)
            if output_files is not None:
                job.output_files = output_files
                job.outputs_left_out = outputs_left_out
                if not job.name and output_files:
                    # "Title [id].mp4", the file of a single video.
                    job.name = _ID_SUFFIX_RE.sub("", Path(output_files[0]["filename"]).stem)
            payload = {"type": "done", "job": job.to_dict(include_logs=False)}
            self._broadcast_terminal_locked(job_id, payload)
            self._subscribers.pop(job_id, None)

            if notifications is not None and status in ("completed", "partial", "failed", "banned"):
                mode_label = job.mode.upper() if job.mode else "JOB"
                title_map = {
                    "completed": f"yt-dlp Studio: {mode_label} Ready",
                    "partial": f"yt-dlp Studio: {mode_label} Partial",
                    "failed": f"yt-dlp Studio: {mode_label} Failed",
                    "banned": "yt-dlp Studio: YouTube Rate Limited",
                }
                detail_lines = [s["text"] for s in job.summary]
                if job.error and job.error not in detail_lines:
                    detail_lines.append(job.error)
                body = f"{job.name or job.title}\n" + "\n".join(detail_lines[:3])
                notify_event = NotificationEvent(
                    title=title_map[status],
                    message=body.strip(),
                    status=status,
                    mode=job.mode,
                )

        self._save_history()
        if notifications is not None and notify_event is not None:
            notify_async(notifications, notify_event)

    def _create_job(
        self, kind: str, mode: str, title: str, request: DownloadRequest | None = None
    ) -> JobRecord:
        job_id = uuid.uuid4().hex[:12]
        job = JobRecord(id=job_id, kind=kind, mode=mode, title=title, request=request)
        with self._lock:
            self._jobs[job_id] = job
            self._order.append(job_id)
        return job

    def start_local_gif(
        self,
        *,
        source: Path,
        options: GifOptions,
        config: UserConfig,
        paths: AppPaths,
        display_name: str | None = None,
        notifications: NotificationSettings | None = None,
        allow_long: bool = False,
    ) -> JobRecord:
        """Start converting a local video file to an animated GIF.

        Raises:
            ValidationError: The GIF would be very long or large and ``allow_long`` is off.
        """
        options.validate()
        info = probe_video(source)
        if not allow_long:
            _refuse_long_gif(info, options)
        title = display_name or source.name
        job = self._create_job("local_gif", "gif", title)

        def worker() -> None:
            refresh_tool_cache()
            gifs_dir = config.videos_dir / "GIFs"
            gifs_dir.mkdir(parents=True, exist_ok=True)
            paths.logs_dir.mkdir(parents=True, exist_ok=True)
            log_path = paths.logs_dir / f"gif_local_{now_stamp()}.log"
            self._update_job(job.id, log_path=log_path)
            self._warn_low_disk_space(job.id, gifs_dir, log_path)

            if not ffmpeg_available():
                self._finish_job(
                    job.id,
                    status="failed",
                    stage="Failed",
                    error="ffmpeg not found. Install ffmpeg or run the installer first.",
                    notifications=notifications,
                )
                return

            expected_dur = options.clip_duration
            if expected_dur is None and info and info.duration:
                expected_dur = max(0.1, info.duration - (options.start_seconds or 0.0))

            stem_source = Path(f"{_safe_stem(display_name)}.mp4") if display_name else source
            output_path = resolve_gif_output_path(stem_source, gifs_dir, trim_tag=options.trim_tag)
            sink = WebJobSink(
                self,
                job.id,
                progress_offset=0.0,
                progress_span=98.0,
                expected_duration=expected_dur,
            )

            append_log(
                log_path,
                f"[{_iso_now()}] LOCAL_GIF source={source} output={output_path} "
                f"options={options.summary()}\n",
            )
            self._append_log(job.id, f"Source: {title}")
            self._append_log(job.id, f"Options: {options.summary()}")
            self._update_job(job.id, stage="Pass 1/2: Generating color palette...", progress=5.0)

            try:
                result = convert_video_to_gif(
                    source,
                    gifs_dir,
                    options,
                    log_path=log_path,
                    sink=sink,
                    cancel=job.cancel,
                    output_path=output_path,
                )
            except GifCancelledError:
                self._finish_job(
                    job.id,
                    status="cancelled",
                    stage="Cancelled",
                    summary=[{"kind": "warn", "text": "GIF conversion cancelled."}],
                )
                return
            except (GifError, ValidationError, OSError) as ex:
                self._finish_job(
                    job.id,
                    status="failed",
                    stage="Failed",
                    error=str(ex),
                    notifications=notifications,
                )
                return

            payload = _gif_output_payload(result)
            self._append_log(job.id, f"Saved GIF: {result.output}")
            self._finish_job(
                job.id,
                status="completed",
                stage="Completed",
                summary=[
                    {
                        "kind": "ok",
                        "text": f"GIF created: {result.output.name}",
                    }
                ],
                output_files=[payload],
                notifications=notifications,
            )

        self._spawn(job.id, worker, notifications)
        return job

    def start_download(
        self,
        *,
        raw_url: str,
        mode: DownloadMode,
        config: UserConfig,
        paths: AppPaths,
        settings: AppSettings,
        playlist_all: bool = False,
        mp4_profile: ProfileChoice = ProfileChoice.COMPATIBILITY,
        remux_container: ContainerChoice = ContainerChoice.MKV,
        gif_options: GifOptions | None = None,
        allow_long_gif: bool = False,
        only: tuple[str, ...] = (),
    ) -> JobRecord:
        """Start a URL download job (Video, Audio, Archive, or URL -> GIF).

        Raises:
            ValidationError: The request cannot be run as asked.
        """
        request = DownloadRequest(
            raw_url=raw_url,
            mode=mode,
            playlist_all=playlist_all,
            mp4_profile=mp4_profile,
            remux_container=remux_container,
            gif_options=gif_options,
            allow_long_gif=allow_long_gif,
            only=only,
        )
        return self._start_request(request, config=config, paths=paths, settings=settings)

    def _start_request(
        self,
        request: DownloadRequest,
        *,
        config: UserConfig,
        paths: AppPaths,
        settings: AppSettings,
    ) -> JobRecord:
        mode = request.mode
        url = validate_url(request.raw_url)
        if mode == DownloadMode.GIF:
            if not is_single_video_url_for_gif(url):
                raise ValidationError(
                    "GIF mode takes a single video. Enter the URL of one video, "
                    "not a playlist or a channel."
                )
            opts = request.gif_options or GifOptions.from_settings(settings.gif)
            opts.validate()
            if not request.allow_long_gif:
                _refuse_long_gif(None, opts)
        else:
            opts = None
            channel_archive = mode == DownloadMode.ARCHIVE and is_channel_url(url)
            if is_whole_list_url(url) and not request.playlist_all and not channel_archive:
                raise ValidationError(t("playlist_refused"))
        if request.only and (
            mode == DownloadMode.GIF
            or not (request.playlist_all and is_playlist_url(url))
            or not all(is_video_id(ident) for ident in request.only)
        ):
            raise ValidationError("Videos can only be picked from a YouTube playlist or channel.")

        job = self._create_job("download", str(mode), url, request)
        job.thumb_id = request.only[0] if request.only else video_id_from_url(url)

        def worker() -> None:
            refresh_tool_cache()
            register_proxy(settings.download.proxy)

            if not yt_dlp_available():
                self._finish_job(
                    job.id,
                    status="failed",
                    stage="Failed",
                    error="yt-dlp not found. Please run the installer first.",
                    notifications=settings.notifications,
                )
                return
            version = ytdlp_version()
            if ytdlp_too_old(version):
                self._finish_job(
                    job.id,
                    status="failed",
                    stage="Failed",
                    error=(
                        f"yt-dlp {version} is too old; minimum required is {MIN_YTDLP_VERSION}."
                    ),
                    notifications=settings.notifications,
                )
                return
            if mode == DownloadMode.GIF and not ffmpeg_available():
                self._finish_job(
                    job.id,
                    status="failed",
                    stage="Failed",
                    error="GIF conversion requires ffmpeg. Install ffmpeg first.",
                    notifications=settings.notifications,
                )
                return
            if not deno_available():
                self._append_log(job.id, t("warn_deno_missing"))
            if mode != DownloadMode.GIF and not ffmpeg_available():
                self._append_log(job.id, t("error_ffmpeg_not_found"))
            if mode == DownloadMode.ARCHIVE and impersonation_available() is False:
                self._append_log(job.id, t("warn_impersonation_missing"))

            if mode == DownloadMode.GIF:
                assert opts is not None
                self._run_url_gif_job(
                    job,
                    url=url,
                    options=opts,
                    allow_long=request.allow_long_gif,
                    config=config,
                    paths=paths,
                    settings=settings,
                )
            else:
                self._run_standard_download_job(
                    job,
                    url=url,
                    mode=mode,
                    config=config,
                    paths=paths,
                    settings=settings,
                    playlist_all=request.playlist_all,
                    mp4_profile=request.mp4_profile,
                    remux_container=request.remux_container,
                    only=request.only,
                )

        self._spawn(job.id, worker, settings.notifications)
        return job

    def _run_url_gif_job(
        self,
        job: JobRecord,
        *,
        url: str,
        options: GifOptions,
        allow_long: bool,
        config: UserConfig,
        paths: AppPaths,
        settings: AppSettings,
    ) -> None:
        gifs_dir = config.videos_dir / "GIFs"
        gifs_dir.mkdir(parents=True, exist_ok=True)
        paths.logs_dir.mkdir(parents=True, exist_ok=True)
        log_path = paths.logs_dir / f"yt-dlp_gif_single_{now_stamp()}.log"
        self._update_job(job.id, stage="Downloading video for GIF...", log_path=log_path)
        self._warn_low_disk_space(job.id, gifs_dir, log_path)

        work_dir = gifs_dir / f".work_{job.id}"
        work_dir.mkdir(parents=True, exist_ok=True)
        deno_ok = deno_available()
        section = options.download_section_spec
        download_cap = options.recommended_download_height(settings.video.max_height)

        sink = WebJobSink(self, job.id, progress_offset=0.0, progress_span=55.0)
        builder = CommandBuilder(
            url=url,
            output_template=str(work_dir / settings.output.single_video_template),
            archive_path=work_dir / "gif_work.txt",
            is_playlist=False,
            use_deno=deno_ok,
            settings=settings,
            app_dir=paths.app_dir,
        )
        # Without an end time the length is known only to YouTube, so yt-dlp checks it
        # there: better than downloading an episode first and refusing it afterwards.
        max_duration = None
        if not allow_long and options.end_seconds is None:
            max_duration = LONG_GIF_SECONDS + (options.start_seconds or 0.0)
        cmd = builder.build_gif_source(
            section=section,
            max_height=download_cap,
            use_archive=False,
            max_duration=max_duration,
        )

        append_log(
            log_path,
            f"[{_iso_now()}] URL_GIF url={url} options={options.summary()} section={section}\n",
        )
        self._append_log(job.id, f"GIF options: {options.summary()}")

        keep_work_dir = False
        try:
            rc = run_cmd_tee(cmd, log_path, stop_on_ban=True, sink=sink, cancel=job.cancel)
            if rc == 130 or job.cancel.is_set():
                self._finish_job(
                    job.id,
                    status="cancelled",
                    stage="Cancelled",
                    summary=[{"kind": "warn", "text": "Download cancelled."}],
                )
                return
            if rc == BAN_RETURN_CODE:
                self._finish_job(
                    job.id,
                    status="banned",
                    stage="Rate limited",
                    error="YouTube temporarily blocked requests. Try again later.",
                    notifications=settings.notifications,
                )
                return

            manifest = read_manifest(builder.manifest_path)
            downloaded = [p for p in manifest.values() if p.is_file()]
            if not downloaded:
                downloaded = sorted(
                    p
                    for p in work_dir.rglob("*")
                    if p.is_file() and p.suffix.lower() in _TEMP_VIDEO_EXTS
                )
            if not downloaded:
                # A clean exit with nothing downloaded: the length filter skipped it.
                skipped = rc == 0 and max_duration is not None
                failure = "No video file was downloaded to convert into a GIF."
                if rc != 0:
                    failure += " " + t("error_reason", reason=failure_reason(log_path))
                self._finish_job(
                    job.id,
                    status="failed",
                    stage="Failed",
                    error=t("gif_long_not_downloaded", seconds=LONG_GIF_SECONDS)
                    if skipped
                    else failure,
                    notifications=settings.notifications,
                )
                return

            source_video = downloaded[0]
            conv_opts = options.without_trim() if section else options
            output_path = resolve_gif_output_path(source_video, gifs_dir, trim_tag=options.trim_tag)
            info = probe_video(source_video)
            if not allow_long:
                _refuse_long_gif(info, conv_opts)
            expected_dur = options.clip_duration or (info.duration if info else None)
            sink.set_window(
                offset=55.0,
                span=44.0,
                stage="Pass 1/2: Generating color palette...",
                expected_duration=expected_dur,
            )

            result = convert_video_to_gif(
                source_video,
                gifs_dir,
                conv_opts,
                log_path=log_path,
                sink=sink,
                cancel=job.cancel,
                output_path=output_path,
            )

            summary = [{"kind": "ok", "text": f"GIF created: {result.output.name}"}]
            if options.keep_source:
                # The GIF exists: a failed move is a warning, and the source stays in
                # the work folder rather than being deleted with it.
                try:
                    kept = keep_gif_source(
                        source_video,
                        config.videos_dir / "Downloaded Videos",
                        trim_tag=options.trim_tag,
                    )
                    summary.append({"kind": "info", "text": f"Source video kept: {kept}"})
                except OSError as ex:
                    keep_work_dir = True
                    summary.append(
                        {
                            "kind": "warn",
                            "text": (
                                f"The source video could not be moved ({ex}); "
                                f"it is still here: {source_video}"
                            ),
                        }
                    )

            self._finish_job(
                job.id,
                status="completed",
                stage="Completed",
                summary=summary,
                output_files=[_gif_output_payload(result)],
                notifications=settings.notifications,
            )
        except GifCancelledError:
            self._finish_job(
                job.id,
                status="cancelled",
                stage="Cancelled",
                summary=[{"kind": "warn", "text": "GIF conversion cancelled."}],
            )
        except (GifError, ValidationError, OSError) as ex:
            self._finish_job(
                job.id,
                status="failed",
                stage="Failed",
                error=str(ex),
                notifications=settings.notifications,
            )
        finally:
            if not keep_work_dir:
                shutil.rmtree(work_dir, ignore_errors=True)

    def _run_standard_download_job(
        self,
        job: JobRecord,
        *,
        url: str,
        mode: DownloadMode,
        config: UserConfig,
        paths: AppPaths,
        settings: AppSettings,
        playlist_all: bool,
        mp4_profile: ProfileChoice,
        remux_container: ContainerChoice,
        only: tuple[str, ...] = (),
    ) -> None:
        archive_mode = mode == DownloadMode.ARCHIVE
        entered_url = url
        if archive_mode:
            url = channel_root_url(url) or url
            if url != entered_url:
                self._append_log(
                    job.id,
                    f"Archive mode widened channel URL: {entered_url} -> {url}",
                )

        playlist_like = is_playlist_url(url)
        channel_archive = archive_mode and is_channel_url(url)
        is_playlist = playlist_like and (channel_archive or playlist_all)
        is_channel = is_playlist and is_channel_url(url)
        playlist_id = get_playlist_id(url) if is_playlist else None

        paths.archives_dir.mkdir(parents=True, exist_ok=True)
        paths.logs_dir.mkdir(parents=True, exist_ok=True)
        log_path = (
            paths.logs_dir
            / f"yt-dlp_{mode}_{'playlist' if is_playlist else 'single'}_{now_stamp()}.log"
        )
        self._update_job(job.id, stage="Preparing download...", log_path=log_path)

        deno_ok = deno_available()
        network = NetworkContext(settings, deno_ok)

        listing: PlaylistListing | None = None
        if is_playlist:
            self._update_job(job.id, stage="Reading playlist / channel entries...")
            guarded = guarded_listing(
                lambda: fetch_listing(
                    url,
                    network.listing_args(archive=archive_mode),
                    lambda cmd: run_capture(
                        cmd, timeout=LISTING_TIMEOUT_SECONDS, cancel=job.cancel
                    ),
                ),
                log_path,
            )
            if guarded.status is ListingStatus.INTERRUPTED:
                self._finish_job(
                    job.id,
                    status="cancelled",
                    stage="Cancelled",
                    summary=[{"kind": "warn", "text": "Operation cancelled."}],
                )
                return
            if guarded.status is ListingStatus.BAN:
                self._finish_job(
                    job.id,
                    status="banned",
                    stage="Rate limited",
                    error="YouTube temporarily blocked requests during listing.",
                    notifications=settings.notifications,
                )
                return
            if guarded.status is ListingStatus.FAILED:
                failure = redact_secrets(guarded.error)
                self._append_log(job.id, f"{t('playlist_fetch_failed')}: {failure}")
                channel_id_known = is_channel_url(url) and channel_id_from_url(url) is not None
                if archive_mode and not channel_id_known:
                    # Never key a channel archive by a handle guess when the listing
                    # could not tell us the real channel id.
                    self._finish_job(
                        job.id,
                        status="failed",
                        stage="Failed",
                        error=f"{t('playlist_fetch_failed')}: {failure}",
                        notifications=settings.notifications,
                    )
                    return
                append_log(log_path, f"\n[WARN {_iso_now()}] Listing failed: {failure}\n")
            listing = guarded.value
            if listing is not None:
                self._append_log(job.id, listing.describe())
                first = next((e.id for e in listing.entries if is_video_id(e.id)), None)
                self._update_job(job.id, name=listing.title, thumb_id=None if only else first)

        key = playlist_id
        if is_channel:
            key = (
                channel_id_from_url(url)
                or (listing.channel_id if listing else None)
                or get_playlist_id(url)
            )
        try:
            targets = plan_targets(
                mode=mode,
                is_playlist=is_playlist,
                is_channel=is_channel,
                key=key,
                config=config,
                settings=settings,
                archives_dir=paths.archives_dir,
                legacy_key=get_playlist_id(url) if is_channel else None,
            )
        except ValidationError as ex:
            self._finish_job(
                job.id,
                status="failed",
                stage="Failed",
                error=str(ex),
                notifications=settings.notifications,
            )
            return

        targets.base_dir.mkdir(parents=True, exist_ok=True)
        self._warn_low_disk_space(job.id, targets.base_dir, log_path)
        cmd_builder = CommandBuilder(
            url=url,
            output_template=targets.output_template,
            archive_path=targets.archive_path,
            is_playlist=is_playlist,
            use_deno=deno_ok,
            settings=settings,
            app_dir=paths.app_dir,
        )
        if only:
            cmd_builder.picked_file = paths.app_dir / "cache" / f"picked-{job.id}.txt"
            atomic_write_text(cmd_builder.picked_file, "\n".join(only) + "\n")
            self._append_log(job.id, t("picked_count", count=len(only)))
        if mode == DownloadMode.VIDEO and mp4_profile == ProfileChoice.COMPATIBILITY:
            saved = settings.video.max_height
            cmd_builder.set_max_height(min(saved or 1080, 1080))

        if mode == DownloadMode.ARCHIVE:
            cmd = cmd_builder.build_archive()
        elif mode == DownloadMode.VIDEO:
            if mp4_profile == ProfileChoice.COMPATIBILITY:
                cmd = cmd_builder.build_mp4_compatibility()
            elif remux_container == ContainerChoice.MKV:
                cmd = cmd_builder.build_mp4_quality_mkv()
            else:
                cmd = cmd_builder.build_mp4_quality_remux()
        else:
            cmd = cmd_builder.build_mp3()

        archive_before = read_archive_ids(targets.archive_path)
        sink = WebJobSink(
            self,
            job.id,
            channel_total=len(listing.entries) if is_channel and listing is not None else None,
        )
        self._update_job(job.id, stage=f"Downloading ({mode})...")

        try:
            rc = run_cmd_tee(
                cmd,
                log_path,
                stop_on_ban=True,
                ban_side_files=mode == DownloadMode.ARCHIVE,
                sink=sink,
                cancel=job.cancel,
            )
        finally:
            if cmd_builder.picked_file is not None:
                with contextlib.suppress(OSError):
                    cmd_builder.picked_file.unlink()
        report = StageReport(
            (rc,),
            banned=rc == BAN_RETURN_CODE,
            cancelled=rc == 130 or job.cancel.is_set(),
        )

        entries = listing.entries if listing is not None else []
        expected_ids: list[str] | None
        if is_playlist:
            expected_ids = [e.id for e in entries if e.id] if listing else None
            if only:
                expected_ids = list(only)
        else:
            single_id = video_id_from_url(url)
            expected_ids = [single_id] if single_id else None

        media = MediaIndex([targets.base_dir])
        present: dict[str, Path] = {}

        def look(ident: str, recorded: Path | None) -> EvidenceStatus:
            found: Evidence = locate(ident, recorded, mode=mode, index=media)
            if found.status is EvidenceStatus.PRESENT and found.path is not None:
                present[ident] = found.path
            return found.status

        archive_after = read_archive_ids(targets.archive_path)
        outcome = evaluate(
            stage_codes=report.codes,
            archive_before=archive_before,
            archive_after=archive_after,
            manifest=read_manifest(cmd_builder.manifest_path),
            expected_ids=expected_ids,
            banned=report.banned,
            cancelled=report.cancelled,
            locate=look,
            notes=read_run_notes(log_path, entries, single=not is_playlist),
        )
        summary = [{"kind": kind, "text": text} for kind, text in describe(outcome)]
        reason = None
        if outcome.failed and is_playlist:
            last = item_failure_reason(log_path, outcome.failed)
            if last is not None:
                reason = t("error_reason_item", ident=last[0], reason=last[1])
        elif outcome.failed or outcome.failed_unknown:
            reason = t("error_reason", reason=failure_reason(log_path))
        if reason is not None:
            # Right after the headline: a notification shows the first three lines only.
            summary.insert(1, {"kind": "warn", "text": reason})

        # What this run brought first, each part in the order of the list.
        known_before = set(archive_before)
        order = {ident: place for place, ident in enumerate(expected_ids or ())}
        files = [
            present[ident]
            for ident in sorted(
                present, key=lambda i: (i in known_before, order.get(i, len(order)))
            )
        ]
        status_map = {
            RunStatus.SUCCESS: ("completed", "Completed"),
            RunStatus.PARTIAL: ("partial", "Finished with problems"),
            RunStatus.FAILED: ("failed", "Failed"),
            RunStatus.BANNED: ("banned", "Rate limited"),
            RunStatus.CANCELLED: ("cancelled", "Cancelled"),
        }
        job_status, stage = status_map[outcome.status]
        self._finish_job(
            job.id,
            status=job_status,
            stage=stage,
            summary=summary,
            error=summary[0]["text"]
            if outcome.status in (RunStatus.FAILED, RunStatus.BANNED)
            else None,
            output_files=[
                _media_output_payload(job.id, number, path)
                for number, path in enumerate(files[:_MAX_OUTPUT_FILES])
            ],
            outputs_left_out=max(0, len(files) - _MAX_OUTPUT_FILES),
            notifications=settings.notifications,
        )

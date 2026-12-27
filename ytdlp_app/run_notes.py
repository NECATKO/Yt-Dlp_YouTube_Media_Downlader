"""Why a run left items out, read from its log.

The archive and the files say which items are done (see outcome.py), but not why the rest
are not: failure_reason() and item_failure_reason() put the cause in words for the user.

Two reasons are nobody's failure and would otherwise fail a playlist for ever: a
video that YouTube does not hand out (private, deleted, members-only...), and a stream
that is still live or only announced. Everything else stays a failure.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .exec import detect_ban_signal
from .i18n import t
from .redact import redact_secrets

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

    from .models import PlaylistEntry

# Anchored at the start of the line: a file name may quote an error message.
_ITEM_ERROR_RE = re.compile(r"^ERROR: \[youtube[^\]]*\] (?P<id>[\w-]{11}): (?P<message>.+)")
_ITEM_LINE_RE = re.compile(r"^\[youtube\] (?P<id>[\w-]{11}): ")
# yt-dlp names an item its --match-filters left out by title only (see NOT_READY_FILTER).
_NOT_READY_RE = re.compile(r"^\[download\] (?P<title>.*) does not pass filter \(live_status")
_ANNOUNCED_RE = re.compile(r"(?:live event|premiere) will begin|premieres in ", re.IGNORECASE)

#: What YouTube says about a video it does not hand out, and the message naming the reason.
#: The first match counts. "This video is not available" is missing on purpose: YouTube also
#: says so when it is yt-dlp that no longer works, which must not pass for a deleted video.
_UNAVAILABLE = (
    (re.compile(r"in your country|geo.?restrict", re.IGNORECASE), "unavailable_region"),
    (re.compile(r"join this channel|members.only", re.IGNORECASE), "unavailable_members"),
    (re.compile(r"private video|video is private", re.IGNORECASE), "unavailable_private"),
    (re.compile(r"confirm your age", re.IGNORECASE), "unavailable_age"),
    (
        re.compile(
            r"has been (?:removed|terminated)|no longer available|video is unavailable"
            r"|copyright|^video unavailable\.?$",
            re.IGNORECASE,
        ),
        "unavailable_removed",
    ),
)


@dataclass(frozen=True, slots=True)
class RunNotes:
    """Items a run left out for a reason that is not a failure.

    Attributes:
        postponed: Ids of streams that are live or announced; the title where no id is known.
        unavailable: The reason by id, for videos YouTube does not hand out.
    """

    postponed: tuple[str, ...] = ()
    unavailable: Mapping[str, str] = field(default_factory=dict)


def read_run_notes(
    log_path: Path, entries: Iterable[PlaylistEntry], *, single: bool = False
) -> RunNotes:
    """Read what a run's log says about the items it left out.

    Args:
        log_path: The log of this run.
        entries: The listing the run was started with; it turns titles into ids.
        single: The run was for one video. That it is not available is then the failure to
            report, not a note beside the others.
    """
    try:
        raw = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return RunNotes()
    by_title: dict[str, list[str]] = {}
    for entry in entries:
        if entry.id:
            by_title.setdefault(entry.title, []).append(entry.id)

    postponed: list[str] = []
    unavailable: dict[str, str] = {}
    current: str | None = None
    # Progress redraws end in a bare "\r".
    for line in re.split(r"[\r\n]+", raw):
        if opened := _ITEM_LINE_RE.match(line):
            current = opened["id"]
        elif skipped := _NOT_READY_RE.match(line):
            title = skipped["title"]
            postponed += by_title.get(title) or [current or title]
        elif failed := _ITEM_ERROR_RE.match(line):
            message = failed["message"].strip()
            if detect_ban_signal(line) is not None:
                continue
            if _ANNOUNCED_RE.search(message):
                postponed.append(failed["id"])
                continue
            key = next((key for pattern, key in _UNAVAILABLE if pattern.search(message)), None)
            if key is not None and not single:
                unavailable[failed["id"]] = t(key)
    return RunNotes(tuple(dict.fromkeys(postponed)), unavailable)


def _classify(diagnostics: str) -> str | None:
    """The message for a known cause named in ``diagnostics``, or None."""
    low = diagnostics.lower()
    if "is not a valid URL" in diagnostics:
        return t("error_invalid_url")
    # Checked before "Video unavailable": yt-dlp reports a copyright takedown as an
    # unavailable video with the reason appended, and the specific cause is the more
    # useful message.
    if "copyright" in low:
        return t("error_copyright")
    # Also before it, for the same reason: "Video unavailable. The uploader has not made
    # this video available in your country".
    if (
        "not available in your country" in diagnostics
        or "not made this video available in your country" in diagnostics
        or "geo restricted" in low
    ):
        return t("error_region_blocked")
    if "Video unavailable" in diagnostics:
        return t("error_unavailable")
    if "Private video" in diagnostics:
        return t("error_private")
    if "members-only" in diagnostics or "members only" in diagnostics:
        return t("error_members_only")
    if "HTTP Error 403" in diagnostics:
        return t("error_forbidden")
    if "Sign in to confirm your age" in diagnostics:
        return t("error_age_restricted")
    if "Unsupported URL" in diagnostics:
        return t("error_unsupported_url")
    if (
        "Name or service not known" in diagnostics
        or "Temporary failure in name resolution" in diagnostics
    ):
        return t("error_network")
    return None


def _quote(error_line: str) -> str:
    detail = error_line.split("ERROR:", 1)[1].strip()
    return t("error_details", detail=redact_secrets(detail))


def _read_lines(log_path: Path) -> list[str]:
    # yt-dlp redraws its progress bar with bare carriage returns and run_cmd_tee writes
    # them through verbatim, so splitting on "\n" alone (or letting universal newlines
    # treat "\r" as a terminator) buries the real error under hundreds of progress
    # fragments.
    return _split_lines(log_path.read_text(encoding="utf-8", errors="replace"))


def _split_lines(raw: str) -> list[str]:
    return [line.strip() for line in re.split(r"[\r\n]+", raw) if line.strip()]


def failure_reason(log_path: Path) -> str:
    """Why a run failed, in words for the user, read from its log."""
    if not log_path.exists():
        return t("error_log_missing")
    try:
        return _reason_in(_read_lines(log_path))
    except Exception:
        return t("error_log_unreadable")


def reason_in_text(text: str) -> str:
    """Why a yt-dlp call failed, in words for the user, read from what it printed."""
    return _reason_in(_split_lines(text))


def _reason_in(lines: list[str]) -> str:
    # Classify on the diagnostic lines rather than a positional window: a long
    # download can push the real error thousands of progress fragments back from the
    # end of the file.
    failures = [line for line in lines if "ERROR:" in line or "WARNING:" in line]
    known = _classify("\n".join(failures or lines[-200:]))
    if known is not None:
        return known
    # Nothing matched a known cause: quote the last raw ERROR verbatim.
    for line in reversed(failures):
        if "ERROR:" in line:
            return _quote(line)
    return t("error_download_generic")


def item_failure_reason(log_path: Path, ids: Iterable[str]) -> tuple[str, str] | None:
    """The last of the items ``ids`` that the log gives an error for, and that error.

    A playlist's log also names what is nobody's failure (a private video, say), so the
    reason for the items that did fail is taken from their own lines only.
    """
    wanted = {f"] {ident}: ": ident for ident in ids}
    try:
        lines = _read_lines(log_path)
    except OSError:
        return None
    for line in reversed(lines):
        if line.startswith("ERROR: ["):
            for mark, ident in wanted.items():
                if mark in line:
                    return ident, _classify(line) or _quote(line)
    return None

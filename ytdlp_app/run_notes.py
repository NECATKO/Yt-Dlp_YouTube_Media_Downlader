"""Why a run left items out, read from its log.

The archive and the files say which items are done (see outcome.py), but not why the rest
are not. Two reasons are nobody's failure and would otherwise fail a playlist for ever: a
video that YouTube does not hand out (private, deleted, members-only...), and a stream
that is still live or only announced. Everything else stays a failure.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .exec import detect_ban_signal
from .i18n import t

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

"""The Web GUI's finished jobs, kept in a file so that they outlive the program."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from ..atomic import atomic_write_text

if TYPE_CHECKING:
    from pathlib import Path

#: Finished jobs kept; the oldest go first.
MAX_JOBS = 100

#: Last log lines kept per job. The whole log is in the logs folder.
MAX_LOG_LINES = 60


def read_history(path: Path) -> list[dict[str, Any]]:
    """The saved jobs, oldest first. A missing or damaged file is an empty history."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    jobs = data.get("jobs") if isinstance(data, dict) else None
    return [job for job in jobs if isinstance(job, dict)] if isinstance(jobs, list) else []


def write_history(path: Path, jobs: list[dict[str, Any]]) -> None:
    """Replace the saved jobs.

    Raises:
        OSError: The file could not be written.
    """
    text = json.dumps({"version": 1, "jobs": jobs[-MAX_JOBS:]}, ensure_ascii=False)
    atomic_write_text(path, text)

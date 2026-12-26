"""yt-dlp plugin that downloads only the videos the user picked from a list.

yt-dlp can choose playlist items by number, but numbers start again in every tab of a
channel; and a ``--match-filters`` with hundreds of ids would be repeated in the log for
every video it leaves out. This plugin reads the ids from a file and leaves out the rest
before anything is asked about them, so the folder and number of a picked video stay what
they are in a download of the whole list.

Use: ``--use-postprocessor "PickedOnly:when=pre_process;path=<file>"``, one id per line.
The path is percent-encoded for ``%`` and ``;`` because yt-dlp splits the argument on ``;``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import unquote

from yt_dlp.postprocessor.common import PostProcessor


class PickedOnlyPP(PostProcessor):
    """Put a filter on the ids in front of yt-dlp's own match filter."""

    def __init__(self, downloader: Any = None, path: str = "") -> None:
        # Not being able to read the file must stop the run, not download everything.
        lines = Path(unquote(path)).read_text(encoding="utf-8").splitlines()
        self._picked = frozenset(line.strip() for line in lines if line.strip())
        super().__init__(downloader)

    def set_downloader(self, downloader: Any) -> None:
        super().set_downloader(downloader)
        if downloader is None:
            return
        others = downloader.params.get("match_filter")

        def match(info: dict[str, Any], incomplete: bool = False) -> Any:
            # yt-dlp asks about the list itself too, which has no id here.
            ident = info.get("id")
            if ident is not None and ident not in self._picked:
                return f"{ident} was not picked, skipping"
            return others(info, incomplete=incomplete) if others is not None else None

        downloader.params["match_filter"] = match

    def run(self, info: dict[str, Any]) -> tuple[list[str], dict[str, Any]]:
        return [], info

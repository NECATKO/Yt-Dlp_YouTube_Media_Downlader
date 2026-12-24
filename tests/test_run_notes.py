"""Why items were left out: read from the run's log, so that a video that is live, private or
deleted does not turn a finished playlist into a failure."""

from pathlib import Path
from typing import Any

import pytest

import ytdlp_app.session as session_module
from tests.test_session_archive import ScriptedUI, _session
from ytdlp_app.exec import BAN_RETURN_CODE
from ytdlp_app.i18n import t
from ytdlp_app.models import AppPaths, DownloadMode, ModeChoice, PlaylistEntry, UserConfig
from ytdlp_app.outcome import RunOutcome, RunStatus, describe, evaluate
from ytdlp_app.playlist import PlaylistListing
from ytdlp_app.run_notes import RunNotes, read_run_notes
from ytdlp_app.session import CycleOutcome
from ytdlp_app.settings import AppSettings
from ytdlp_app.web import jobs as jobs_module
from ytdlp_app.web.jobs import JobManager

A, B, C = "AAAAAAAAAAA", "BBBBBBBBBBB", "CCCCCCCCCCC"
SKIPPED = "does not pass filter (live_status!=?is_live & live_status!=?is_upcoming), skipping .."


def entry(ident: str, title: str) -> PlaylistEntry:
    return PlaylistEntry(1, ident, title, f"https://www.youtube.com/watch?v={ident}")


def notes(tmp_path: Path, *lines: str, entries: list[PlaylistEntry] | None = None) -> RunNotes:
    log = tmp_path / "run.log"
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return read_run_notes(log, entries or [])


class TestReadingTheLog:
    @pytest.mark.parametrize(
        ("message", "reason"),
        [
            ("Private video. Sign in if you've been granted access to this video", "private"),
            ("Video unavailable. This video is private", "private"),
            ("Video unavailable. This video has been removed by the uploader", "removed"),
            ("Video unavailable", "removed"),
            ("This video is unavailable", "removed"),
            (
                "Video unavailable. This video is no longer available because the YouTube account "
                "associated with this video has been terminated.",
                "removed",
            ),
            ("Join this channel to get access to members-only content like this video", "members"),
            (
                "Video unavailable. The uploader has not made this video available in your country",
                "region",
            ),
            ("Sign in to confirm your age. This video may be inappropriate for some users", "age"),
        ],
    )
    def test_a_video_nobody_can_fetch(self, tmp_path: Path, message: str, reason: str) -> None:
        found = notes(tmp_path, f"ERROR: [youtube] {A}: {message}")
        assert found.unavailable == {A: t(f"unavailable_{reason}")}
        assert found.postponed == ()

    @pytest.mark.parametrize(
        "message",
        [
            "HTTP Error 403: Forbidden",
            "Requested format is not available",
            "Unable to extract initial player response",
            # What YouTube also says when it is yt-dlp that is broken.
            "Video unavailable. This video is not available",
            # A block, not a deleted video.
            "Video unavailable. This content isn't available, try again later. The current "
            "session has been rate-limited by YouTube for up to an hour.",
        ],
    )
    def test_anything_else_stays_a_failure(self, tmp_path: Path, message: str) -> None:
        assert notes(tmp_path, f"ERROR: [youtube] {A}: {message}") == RunNotes()

    def test_a_title_cannot_pose_as_an_error(self, tmp_path: Path) -> None:
        line = f"[download] Destination: ERROR: [youtube] {A}: Private video.mkv"
        assert notes(tmp_path, line) == RunNotes()

    @pytest.mark.parametrize(
        "message", ["This live event will begin in 3 hours.", "Premieres in 20 minutes"]
    )
    def test_an_announced_stream_is_not_ready_yet(self, tmp_path: Path, message: str) -> None:
        assert notes(tmp_path, f"ERROR: [youtube] {A}: {message}").postponed == (A,)

    def test_a_stream_skipped_from_the_listing_is_found_by_its_title(self, tmp_path: Path) -> None:
        found = notes(
            tmp_path,
            f"[download] News (live) {SKIPPED}",
            entries=[entry(A, "Old"), entry(B, "News (live)")],
        )
        assert found.postponed == (B,)

    def test_a_stream_skipped_after_it_was_opened_is_found_by_its_id(self, tmp_path: Path) -> None:
        found = notes(
            tmp_path,
            f"[youtube] {C}: Downloading webpage",
            f"[download] A title the listing had cut short {SKIPPED}",
        )
        assert found.postponed == (C,)

    def test_without_an_id_the_title_names_it(self, tmp_path: Path) -> None:
        assert notes(tmp_path, f"[download] Now {SKIPPED}").postponed == ("Now",)

    def test_no_log(self, tmp_path: Path) -> None:
        assert read_run_notes(tmp_path / "none.log", []) == RunNotes()


def judge(**more: Any) -> RunOutcome:
    given: dict[str, Any] = {
        "stage_codes": (1,),
        "archive_before": [A],
        "archive_after": [A],
        "manifest": {},
        "expected_ids": [A, B],
    }
    return evaluate(**{**given, **more})


class TestTheVerdict:
    def test_a_dead_video_does_not_fail_a_finished_playlist(self) -> None:
        outcome = judge(notes=RunNotes(unavailable={B: "private"}))
        assert outcome.status is RunStatus.SUCCESS
        assert outcome.failures == 0
        assert outcome.unavailable == ((B, "private"),)
        assert any(B in text and "private" in text for _kind, text in describe(outcome))

    def test_a_live_stream_does_not_either(self) -> None:
        outcome = judge(stage_codes=(0,), notes=RunNotes(postponed=(B,)))
        assert outcome.status is RunStatus.SUCCESS
        assert outcome.postponed == (B,)
        assert any(B in text for _kind, text in describe(outcome))

    def test_a_real_failure_beside_it_still_counts(self) -> None:
        outcome = judge(expected_ids=[A, B, C], notes=RunNotes(unavailable={B: "private"}))
        assert outcome.failed == (C,)
        assert outcome.status is RunStatus.FAILED

    def test_nothing_but_unavailable_items_is_not_a_success(self) -> None:
        outcome = judge(expected_ids=[B], notes=RunNotes(unavailable={B: "private"}))
        assert outcome.status is RunStatus.FAILED
        assert describe(outcome)[0] == ("error", t("outcome_nothing"))

    def test_an_item_that_was_archived_after_all_is_done(self) -> None:
        outcome = judge(archive_after=[A, B], notes=RunNotes(unavailable={B: "private"}))
        assert outcome.completed == 1
        assert outcome.unavailable == ()

    def test_a_skipped_stream_of_unknown_id_is_not_called_already_archived(self) -> None:
        outcome = judge(stage_codes=(0,), expected_ids=None, notes=RunNotes(postponed=("Now",)))
        assert outcome.unverified == 0
        assert outcome.postponed == ("Now",)
        assert outcome.status is RunStatus.FAILED

    def test_without_a_listing_a_note_does_not_hide_an_error(self) -> None:
        outcome = judge(archive_after=[A, C], expected_ids=None, notes=RunNotes(postponed=("Now",)))
        assert outcome.failed_unknown == 1
        assert outcome.status is RunStatus.PARTIAL


class Logging:
    """A run_cmd_tee stand-in that writes yt-dlp's lines to the log and ids to the archive."""

    def __init__(self, rc: int, lines: list[str], done: list[str]) -> None:
        self.rc, self.lines, self.done = rc, lines, done
        self.calls: list[dict[str, Any]] = []

    def __call__(self, cmd: list[str], log_path: Path, **more: Any) -> int:
        self.calls.append(more)
        with log_path.open("a", encoding="utf-8") as log:
            log.write("\n".join(self.lines) + "\n")
        archive = Path(cmd[cmd.index("--download-archive") + 1])
        with archive.open("a", encoding="utf-8") as handle:
            handle.writelines(f"youtube {ident}\n" for ident in self.done)
        return self.rc


@pytest.fixture
def paths(tmp_path: Path) -> AppPaths:
    return AppPaths(tmp_path, tmp_path / "config.json", tmp_path / "logs", tmp_path / "archives")


def test_a_console_playlist_with_a_private_video_ends_well(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, paths: AppPaths
) -> None:
    ui = ScriptedUI([int(ModeChoice.AUDIO), 1, 2])
    run = Logging(1, [f"ERROR: [youtube] {B}: Private video. Sign in if"], [A])
    url = "https://www.youtube.com/playlist?list=PLabc"
    session = _session(monkeypatch, tmp_path, paths, ui, url, run)  # type: ignore[arg-type]
    listing = PlaylistListing([entry(A, "One"), entry(B, "[Private video]")], None)
    monkeypatch.setattr(session_module, "fetch_listing", lambda *_a: listing)

    assert session._process_one_cycle() == CycleOutcome.EXIT_SUCCESS
    assert session.had_failure is False
    assert f"{B} (private)" in ui.text()


def test_a_single_private_video_is_still_a_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, paths: AppPaths
) -> None:
    ui = ScriptedUI([int(ModeChoice.AUDIO)])
    run = Logging(1, [f"ERROR: [youtube] {B}: Private video. Sign in if"], [])
    url = f"https://www.youtube.com/watch?v={B}"
    session = _session(monkeypatch, tmp_path, paths, ui, url, run)  # type: ignore[arg-type]

    assert session._process_one_cycle() == CycleOutcome.EXIT_FAILURE
    assert t("error_private") in ui.text()


class TestWebGui:
    def run(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, run: Logging, mode: DownloadMode
    ) -> dict[str, Any]:
        for name in ("yt_dlp", "deno", "ffmpeg", "impersonation"):
            monkeypatch.setattr(jobs_module, f"{name}_available", lambda: True)
        monkeypatch.setattr(jobs_module, "ytdlp_version", lambda: "2026.01.01")
        monkeypatch.setattr(jobs_module, "run_cmd_tee", run)
        listing = PlaylistListing([entry(A, "One"), entry(B, "[Private video]")], None)
        monkeypatch.setattr(jobs_module, "fetch_listing", lambda *_a: listing)
        manager = JobManager()
        job = manager.start_download(
            raw_url="https://www.youtube.com/playlist?list=PLabc",
            mode=mode,
            config=UserConfig("x", tmp_path / "v", tmp_path / "m"),
            paths=AppPaths(tmp_path, tmp_path / "c.json", tmp_path / "logs", tmp_path / "archives"),
            settings=AppSettings(),
            playlist_all=True,
        )
        assert manager.wait_for_jobs(5.0)
        record = manager.get_job(job.id)
        assert record is not None
        return record

    def test_a_playlist_with_a_private_video_ends_well(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        run = Logging(1, [f"ERROR: [youtube] {B}: Private video. Sign in if"], [A])
        record = self.run(monkeypatch, tmp_path, run, DownloadMode.AUDIO)
        assert record["status"] == "completed"
        assert any(f"{B} (private)" in line["text"] for line in record["summary"])

    @pytest.mark.parametrize("mode", [DownloadMode.VIDEO, DownloadMode.AUDIO, DownloadMode.ARCHIVE])
    def test_a_block_stops_every_mode(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode: DownloadMode
    ) -> None:
        run = Logging(BAN_RETURN_CODE, [], [])
        assert self.run(monkeypatch, tmp_path, run, mode)["status"] == "banned"
        (call,) = run.calls
        assert call["stop_on_ban"] is True
        assert call["ban_side_files"] is (mode is DownloadMode.ARCHIVE)

"""Finished Web GUI jobs outlive the program, and only some videos of a list can be asked for."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.test_web_results import FakeYtDlp, Runner, list_of, run, ytdlp  # noqa: F401
from ytdlp_app.exceptions import ValidationError
from ytdlp_app.models import DownloadMode
from ytdlp_app.web.history import MAX_JOBS, read_history
from ytdlp_app.web.jobs import JobManager

A, B, C = "aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc"
LIST_URL = "https://www.youtube.com/playlist?list=PLabc"


@pytest.fixture
def saved(tmp_path: Path, run: Runner) -> Path:  # noqa: F811
    path = tmp_path / "logs" / "web_history.json"
    run.manager.use_history(path)
    return path


def reopened(path: Path) -> JobManager:
    manager = JobManager()
    manager.use_history(path)
    return manager


def test_a_finished_job_is_there_after_a_restart(
    ytdlp: FakeYtDlp,  # noqa: F811
    run: Runner,  # noqa: F811
    saved: Path,
) -> None:
    ytdlp.done = [A]
    job = run(f"https://www.youtube.com/watch?v={A}")
    again = reopened(saved)
    assert again.get_job(job["id"]) == job
    assert (job["name"], job["thumb_id"]) == ("Clip a", A)
    path = again.output_path(job["id"], 0)
    assert path is not None
    assert path.is_file()


def test_a_failed_job_can_still_be_retried_after_a_restart(
    ytdlp: FakeYtDlp,  # noqa: F811
    run: Runner,  # noqa: F811
    saved: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    list_of(monkeypatch, A, B)
    ytdlp.rc = 1
    job = run(LIST_URL, playlist_all=True, only=(B,))
    manager = reopened(saved)
    request = manager.retry_request(job["id"])
    assert request is not None
    assert (request.raw_url, request.mode, request.only) == (LIST_URL, DownloadMode.VIDEO, (B,))


@pytest.mark.parametrize("text", ["", "{", "[]", '{"jobs": 3}', '{"jobs": [1, {"id": "x"}]}'])
def test_a_damaged_history_is_an_empty_one(tmp_path: Path, text: str) -> None:
    path = tmp_path / "h.json"
    path.write_text(text, encoding="utf-8")
    assert reopened(path).list_jobs() == []


def test_only_the_newest_jobs_are_kept(tmp_path: Path) -> None:
    manager = reopened(tmp_path / "h.json")
    for number in range(MAX_JOBS + 2):
        job = manager._create_job("download", "mp4", str(number))
        job.finished_at = "x"
    manager._save_history()
    titles = [job["title"] for job in read_history(tmp_path / "h.json")]
    assert (len(titles), titles[0]) == (MAX_JOBS, "2")


def test_clearing_forgets_ended_jobs_only_and_keeps_the_files(
    ytdlp: FakeYtDlp,  # noqa: F811
    run: Runner,  # noqa: F811
    saved: Path,
) -> None:
    ytdlp.done = [A]
    job = run(f"https://www.youtube.com/watch?v={A}")
    waiting = run.manager._create_job("download", "mp4", "x")
    run.manager.clear_history()
    assert [j["id"] for j in run.manager.list_jobs()] == [waiting.id]
    assert read_history(saved) == []
    assert Path(job["output_files"][0]["output"]).is_file()


def test_only_the_picked_videos_are_asked_for_and_judged(
    ytdlp: FakeYtDlp,  # noqa: F811
    run: Runner,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    list_of(monkeypatch, A, B, C)
    ytdlp.done = [B]
    asked: list[str] = []

    def spy(cmd: list[str], log_path: Path, **more: Any) -> int:
        option = next(part for part in cmd if part.startswith("PickedOnly:"))
        asked.extend(Path(option.split("path=")[1]).read_text(encoding="utf-8").split())
        return ytdlp(cmd, log_path, **more)

    monkeypatch.setattr("ytdlp_app.web.jobs.run_cmd_tee", spy)
    job = run(LIST_URL, playlist_all=True, only=(B,))
    assert asked == [B]
    assert (job["status"], job["thumb_id"]) == ("completed", B)
    assert list((tmp_path / "cache").iterdir()) == []


@pytest.mark.parametrize(
    "asked",
    [
        {"raw_url": f"https://www.youtube.com/watch?v={A}", "playlist_all": True},
        {"raw_url": LIST_URL, "playlist_all": True, "only": ("no id",)},
        {"raw_url": LIST_URL, "playlist_all": True, "mode": DownloadMode.GIF},
    ],
)
def test_a_pick_that_makes_no_sense_is_refused(run: Runner, asked: dict[str, Any]) -> None:  # noqa: F811
    with pytest.raises(ValidationError):
        run.manager.start_download(
            **{"mode": DownloadMode.VIDEO, "only": (B,), **run.where, **asked}
        )


def test_the_history_holds_no_more_than_it_needs(
    ytdlp: FakeYtDlp,  # noqa: F811
    run: Runner,  # noqa: F811
    saved: Path,
) -> None:
    ytdlp.done = [A]
    run(f"https://www.youtube.com/watch?v={A}")
    (job,) = json.loads(saved.read_text(encoding="utf-8"))["jobs"]
    assert "cancel" not in job
    assert len(job["logs"]) <= 60

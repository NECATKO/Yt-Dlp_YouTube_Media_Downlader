"""The Web GUI runs one download at a time, in order, and stops the line when YouTube blocks."""

from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING, Any

import pytest

from ytdlp_app.exec import BAN_RETURN_CODE
from ytdlp_app.models import AppPaths, DownloadMode, UserConfig
from ytdlp_app.settings import AppSettings
from ytdlp_app.web import jobs as jobs_module
from ytdlp_app.web.jobs import JobManager

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path


def wait_until(condition: Callable[[], bool], timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


class FakeYtDlp:
    """Stands in for running yt-dlp: each run lasts until it is released or cancelled."""

    def __init__(self) -> None:
        self.started: list[str] = []
        self.running = 0
        self.most_at_once = 0
        self.codes: dict[str, int] = {}
        self._go = threading.Semaphore(0)
        self._lock = threading.Lock()

    def release(self, count: int = 1) -> None:
        self._go.release(count)

    def __call__(self, cmd: list[str], _log: Path, *, cancel: threading.Event, **_kw: Any) -> int:
        url = cmd[-1]
        with self._lock:
            self.started.append(url[-11:])
            self.running += 1
            self.most_at_once = max(self.most_at_once, self.running)
        try:
            while not self._go.acquire(timeout=0.01):
                if cancel.is_set():
                    return 130
            return self.codes.get(url[-11:], 0)
        finally:
            with self._lock:
                self.running -= 1


@pytest.fixture
def ytdlp(monkeypatch: pytest.MonkeyPatch) -> FakeYtDlp:
    fake = FakeYtDlp()
    monkeypatch.setattr(jobs_module, "run_cmd_tee", fake)
    monkeypatch.setattr(jobs_module, "yt_dlp_available", lambda: True)
    monkeypatch.setattr(jobs_module, "ytdlp_version", lambda: "2026.01.01")
    monkeypatch.setattr(jobs_module, "deno_available", lambda: True)
    monkeypatch.setattr(jobs_module, "ffmpeg_available", lambda: True)
    monkeypatch.setattr(jobs_module, "impersonation_available", lambda: True)
    return fake


@pytest.fixture
def manager() -> Iterator[JobManager]:
    made = JobManager()
    yield made
    made.cancel_all()
    assert made.wait_for_jobs(5.0)


@pytest.fixture
def start(manager: JobManager, tmp_path: Path) -> Callable[[str], str]:
    def begin(video: str) -> str:
        return manager.start_download(
            raw_url=f"https://www.youtube.com/watch?v={video}",
            mode=DownloadMode.ARCHIVE,
            config=UserConfig("x", tmp_path / "videos", tmp_path / "music"),
            paths=AppPaths(
                tmp_path, tmp_path / "config.json", tmp_path / "logs", tmp_path / "archives"
            ),
            settings=AppSettings(),
        ).id

    return begin


def status(manager: JobManager, job_id: str) -> str:
    job = manager.get_job(job_id)
    assert job is not None
    return str(job["status"])


A, B, C = "AAAAAAAAAAA", "BBBBBBBBBBB", "CCCCCCCCCCC"


class TestOneAtATime:
    def test_downloads_run_one_after_another_in_the_order_they_were_asked_for(
        self, manager: JobManager, ytdlp: FakeYtDlp, start: Callable[[str], str]
    ) -> None:
        ids = [start(v) for v in (A, B, C)]
        wait_until(lambda: ytdlp.started == [A])

        assert [status(manager, i) for i in ids] == ["running", "queued", "queued"]

        ytdlp.release(3)
        assert manager.wait_for_jobs(5.0)
        assert ytdlp.started == [A, B, C]
        assert ytdlp.most_at_once == 1

    def test_a_waiting_job_says_so_and_then_starts(
        self, manager: JobManager, ytdlp: FakeYtDlp, start: Callable[[str], str]
    ) -> None:
        start(A)
        second = start(B)
        snapshot, events = manager.subscribe(second)
        assert snapshot is not None
        assert "Waiting" in snapshot["stage"]

        ytdlp.release()
        wait_until(lambda: ytdlp.started == [A, B])

        assert status(manager, second) == "running"
        assert any(
            e is not None and e["type"] == "status" and e["status"] == "running"
            for e in list(events.queue)
        )

    def test_a_failed_job_lets_the_next_one_run(
        self, manager: JobManager, ytdlp: FakeYtDlp, start: Callable[[str], str]
    ) -> None:
        ytdlp.codes[A] = 1
        first = start(A)
        start(B)

        ytdlp.release(2)
        assert manager.wait_for_jobs(5.0)

        assert status(manager, first) == "failed"
        assert ytdlp.started == [A, B]

    def test_converting_a_local_file_does_not_wait_for_a_download(
        self, manager: JobManager, ytdlp: FakeYtDlp, start: Callable[[str], str]
    ) -> None:
        start(A)
        wait_until(lambda: ytdlp.started == [A])
        converted = threading.Event()
        gif = manager._create_job("local_gif", "gif", "clip")

        manager._spawn(gif.id, converted.set, None)

        assert converted.wait(5.0)


class TestCancelWhileWaiting:
    def test_a_cancelled_waiting_job_ends_at_once_and_never_runs(
        self, manager: JobManager, ytdlp: FakeYtDlp, start: Callable[[str], str]
    ) -> None:
        start(A)
        second, third = start(B), start(C)
        wait_until(lambda: ytdlp.started == [A])

        assert manager.cancel_job(second)

        wait_until(lambda: status(manager, second) == "cancelled")
        assert status(manager, third) == "queued"
        ytdlp.release(2)
        assert manager.wait_for_jobs(5.0)
        assert ytdlp.started == [A, C]

    def test_stopping_the_server_ends_the_waiting_jobs_too(
        self, manager: JobManager, ytdlp: FakeYtDlp, start: Callable[[str], str]
    ) -> None:
        ids = [start(v) for v in (A, B, C)]
        wait_until(lambda: ytdlp.started == [A])

        manager.cancel_all()

        assert manager.wait_for_jobs(5.0)
        assert [status(manager, i) for i in ids] == ["cancelled"] * 3
        assert ytdlp.started == [A]


class TestBan:
    def test_a_ban_stops_the_jobs_that_were_waiting(
        self, manager: JobManager, ytdlp: FakeYtDlp, start: Callable[[str], str]
    ) -> None:
        ytdlp.codes[A] = BAN_RETURN_CODE
        ids = [start(v) for v in (A, B, C)]
        wait_until(lambda: ytdlp.started == [A])

        ytdlp.release(3)
        assert manager.wait_for_jobs(5.0)

        assert ytdlp.started == [A]
        assert [status(manager, i) for i in ids] == ["banned"] * 3
        waiting = manager.get_job(ids[1])
        assert waiting is not None
        assert "Not started" in waiting["error"]

    def test_a_job_asked_for_after_the_ban_runs(
        self, manager: JobManager, ytdlp: FakeYtDlp, start: Callable[[str], str]
    ) -> None:
        """Trying again later is the user's call."""
        ytdlp.codes[A] = BAN_RETURN_CODE
        start(A)
        ytdlp.release()
        assert manager.wait_for_jobs(5.0)

        start(B)
        ytdlp.release()
        assert manager.wait_for_jobs(5.0)

        assert ytdlp.started == [A, B]

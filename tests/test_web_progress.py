"""The Web GUI's bar covers the whole job: every item of a list and every file of an item."""

from __future__ import annotations

import pytest

from tests.test_web_reconnect import play
from tests.test_web_reconnect import pytestmark as needs_node
from ytdlp_app.web.jobs import JobManager, WebJobSink


class Bar:
    def __init__(self, channel_total: int | None = None) -> None:
        self.manager = JobManager()
        self.job = self.manager._create_job("download", "mp4", "title")
        self.sink = WebJobSink(self.manager, self.job.id, channel_total=channel_total)

    def __call__(self, *lines: str) -> float:
        for line in lines:
            if line.startswith("[download] ") and "%" in line:
                self.sink.progress(line + "\r")
            else:
                self.sink.write(line)
        record = self.manager.get_job(self.job.id)
        assert record is not None
        return float(record["progress"] or 0.0)

    @property
    def detail(self) -> str:
        record = self.manager.get_job(self.job.id)
        assert record is not None
        return str(record["detail"])


@pytest.fixture
def bar() -> Bar:
    return Bar()


def test_audio_moves_the_bar_on_after_the_video_file(bar: Bar) -> None:
    bar("[info] abc: Downloading 1 format(s): 299+140", "[download] Destination: a.f299.mp4")
    video = bar("[download] 100% of 90MiB")
    start = bar("[download] Destination: a.f140.m4a", "[download]   0.0% of 9MiB")
    half = bar("[download]  50.0% of 9MiB")
    assert 50 < video < 95
    assert video == pytest.approx(start)
    assert start < half < 99


def test_every_item_of_a_list_has_its_share(bar: Bar) -> None:
    bar("[download] Downloading playlist: PL", "[download] Downloading item 1 of 4")
    bar("[info] a: Downloading 1 format(s): 18", "[download] Destination: a.mp4")
    assert bar("[download] 100% of 9MiB") == pytest.approx(25.0)
    # Already archived: no file, the bar just goes on to the next one.
    assert bar("[download] Downloading item 3 of 4") == pytest.approx(50.0)
    bar("[info] c: Downloading 1 format(s): 18", "[download] Destination: c.mp4")
    assert bar("[download]  50.0% of 9MiB") == pytest.approx(62.5)


def test_the_tabs_of_a_channel_share_the_bar(bar: Bar) -> None:
    bar("[download] Downloading playlist: Chan", "[download] Downloading item 1 of 2")
    bar("[download] Downloading playlist: Chan - Videos")
    assert bar("[download] Downloading item 2 of 2") == pytest.approx(25.0)
    bar("[download] Finished downloading playlist: Chan - Videos")
    assert bar("[download] Downloading item 2 of 2") == pytest.approx(50.0)


def test_a_channel_counts_its_videos_over_all_tabs() -> None:
    bar = Bar(channel_total=25)
    bar("[download] Downloading playlist: Chan", "[download] Downloading item 1 of 2")
    assert bar.detail == ""  # the tab's number, not a video's
    bar("[download] Downloading playlist: Chan - Videos", "[download] Downloading item 13 of 13")
    assert bar.detail == "Item 13 of 25"
    bar("[download] Finished downloading playlist: Chan - Videos")
    bar("[download] Downloading item 2 of 2")
    bar("[download] Downloading playlist: Chan - Shorts", "[download] Downloading item 1 of 12")
    assert bar.detail == "Item 14 of 25"


def test_a_channel_with_one_tab_counts_as_before() -> None:
    bar = Bar(channel_total=13)
    bar("[download] Downloading playlist: Chan - Videos", "[download] Downloading item 2 of 13")
    assert bar.detail == "Item 2 of 13"


def test_a_subtitle_file_does_not_count_as_the_video(bar: Bar) -> None:
    bar("[info] abc: Downloading 1 format(s): 18", "[download] Destination: a.en.vtt")
    assert bar("[download] 100% of 9KiB") == 0.0


def test_speed_time_left_and_item_are_shown(bar: Bar) -> None:
    bar("[download] Downloading playlist: PL", "[download] Downloading item 7 of 20")
    bar("[download] Destination: a.mp4")
    bar("[download]  42.5% of  100.00MiB at    3.20MiB/s ETA 01:10")
    assert bar.detail == "Item 7 of 20 · 3.20MiB/s · ETA 01:10"
    bar("[Merger] Merging formats into a.mp4")
    assert bar.detail == "Item 7 of 20"


def test_an_unknown_speed_is_left_out(bar: Bar) -> None:
    bar("[download] Destination: a.mp4", "[download]   0.0% of 100MiB at  Unknown B/s ETA Unknown")
    assert bar.detail == ""


def test_the_detail_is_gone_when_the_job_ends(bar: Bar) -> None:
    bar("[download] Destination: a.mp4", "[download]  42.5% of  100MiB at 3.20MiB/s ETA 01:10")
    bar.manager._finish_job(bar.job.id, status="completed", stage="Completed")
    assert bar.detail == ""


@needs_node
def test_the_page_shows_the_detail_beside_the_stage() -> None:
    assert play("detail") == {
        "live": "Downloading (mp4)... · Item 7 of 20 · ETA 01:10",
        "after": "Downloading (mp4)...",
        "percent": "35%",
    }

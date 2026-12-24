"""A URL that is nothing but a playlist or channel is never downloaded as "one video"."""

from pathlib import Path
from typing import Any

import pytest

import ytdlp_app.session as session_module
from tests.test_session_archive import Recorder, ScriptedUI, _session
from ytdlp_app.exceptions import ValidationError
from ytdlp_app.i18n import t
from ytdlp_app.models import AppPaths, DownloadMode, ModeChoice, UserConfig
from ytdlp_app.playlist import is_whole_list_url, video_id_from_url
from ytdlp_app.session import CycleOutcome
from ytdlp_app.settings import AppSettings
from ytdlp_app.web import jobs as jobs_module
from ytdlp_app.web.jobs import JobManager

LIST = "https://www.youtube.com/playlist?list=PLabc"
CHANNEL = "https://www.youtube.com/@name"
MIXED = "https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PLabc"
SINGLE = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


@pytest.mark.parametrize(
    ("url", "whole"),
    [
        (LIST, True),
        (CHANNEL, True),
        (f"{CHANNEL}/videos", True),
        ("https://www.youtube.com/embed/videoseries?list=PLabc", True),
        (MIXED, False),
        ("https://youtu.be/dQw4w9WgXcQ?list=PLabc", False),
        (SINGLE, False),
        (f"{CHANNEL}/live", False),
        ("https://vimeo.com/channels/staffpicks", False),
    ],
)
def test_which_urls_name_no_video(url: str, whole: bool) -> None:
    assert is_whole_list_url(url) is whole


@pytest.mark.parametrize("word", ["videoseries", "live_stream"])
def test_an_embed_keyword_is_not_a_video_id(word: str) -> None:
    assert video_id_from_url(f"https://www.youtube.com/embed/{word}?list=PLabc") is None


@pytest.fixture
def paths(tmp_path: Path) -> AppPaths:
    return AppPaths(tmp_path, tmp_path / "config.json", tmp_path / "logs", tmp_path / "archives")


def test_the_console_offers_all_of_it_or_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, paths: AppPaths
) -> None:
    ui = ScriptedUI([int(ModeChoice.AUDIO), 2])
    runner = Recorder()
    session = _session(monkeypatch, tmp_path, paths, ui, LIST, runner)
    monkeypatch.setattr(session_module, "fetch_listing", lambda *_a: pytest.fail("listed"))

    assert session._process_one_cycle() == CycleOutcome.CONTINUE
    assert ui.prompts[-1] == t("prompt_playlist_only")
    assert runner.calls == []


def test_the_console_still_asks_which_when_the_url_names_a_video(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, paths: AppPaths
) -> None:
    ui = ScriptedUI([int(ModeChoice.AUDIO), 2, 2])
    runner = Recorder(archive_writes=["dQw4w9WgXcQ"])
    session = _session(monkeypatch, tmp_path, paths, ui, MIXED, runner)

    assert session._process_one_cycle() == CycleOutcome.EXIT_SUCCESS
    assert t("prompt_playlist") in ui.prompts
    assert "--no-playlist" in runner.calls[0]["cmd"]


class TestWebGui:
    def start(self, tmp_path: Path, paths: AppPaths, url: str, **more: Any) -> JobManager:
        manager = JobManager()
        manager.start_download(
            raw_url=url,
            mode=more.pop("mode", DownloadMode.VIDEO),
            config=UserConfig("x", tmp_path / "v", tmp_path / "m"),
            paths=paths,
            settings=AppSettings(),
            **more,
        )
        assert manager.wait_for_jobs(5.0)
        return manager

    @pytest.mark.parametrize("url", [LIST, CHANNEL])
    def test_the_unticked_box_refuses_a_whole_list(
        self, tmp_path: Path, paths: AppPaths, url: str
    ) -> None:
        with pytest.raises(ValidationError, match="download the entire list"):
            self.start(tmp_path, paths, url)

    def test_a_video_inside_a_list_and_a_channel_archive_go_on(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, paths: AppPaths
    ) -> None:
        monkeypatch.setattr(jobs_module, "yt_dlp_available", lambda: False)
        self.start(tmp_path, paths, MIXED)
        self.start(tmp_path, paths, CHANNEL, mode=DownloadMode.ARCHIVE)

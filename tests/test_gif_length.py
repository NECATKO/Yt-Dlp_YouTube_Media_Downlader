"""A forgotten end time must not turn a whole episode into a GIF of several gigabytes.

It did on 2026-11-24: 34:52 at 20 FPS and 720 px made 41,854 frames and 3.4 GiB.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.engine import (
    builder,
    item,
    make_media,
    requires_media_tools,
    run_engine,
    write_info,
)
from tests.test_gif_source_safety import (
    GIF,
    KEEP_SOURCE,
    SMALL,
    _DownloadsOneVideo,
    _fake_conversion,
)
from tests.test_session_archive import VIDEO_URL, ScriptedUI, _session
from ytdlp_app import session as session_module
from ytdlp_app.exceptions import ValidationError
from ytdlp_app.gif import GifOptions, GifPreset, VideoInfo, estimate_gif, long_gif
from ytdlp_app.models import AppPaths, DownloadMode, UserConfig
from ytdlp_app.session import CycleOutcome, InteractiveSession
from ytdlp_app.settings import AppSettings
from ytdlp_app.web import jobs as jobs_module
from ytdlp_app.web.jobs import JobManager

CONTINUE, CANCEL = 1, 2
EXIT = 2


def video(
    path: Path = Path("v.mp4"), *, seconds: float | None, size: tuple[int, int] = (1280, 720)
) -> VideoInfo:
    return VideoInfo(
        path=path,
        duration=seconds,
        width=size[0],
        height=size[1],
        fps=30.0,
        codec="h264",
        size_bytes=1,
    )


EPISODE = 34 * 60 + 52


@pytest.fixture
def paths(tmp_path: Path) -> AppPaths:
    return AppPaths(tmp_path, tmp_path / "config.json", tmp_path / "logs", tmp_path / "archives")


class TestEstimate:
    def test_it_matches_the_gif_that_was_really_made(self) -> None:
        estimate = estimate_gif(video(seconds=EPISODE), GifOptions.from_preset(GifPreset.HIGH))

        assert estimate is not None
        assert estimate.duration == EPISODE
        assert estimate.size_bytes == pytest.approx(3_591_923 * 1024, rel=0.1)
        assert "34:52" in estimate.describe()
        assert "GB" in estimate.describe()

    def test_the_trim_counts_not_the_video(self) -> None:
        options = GifOptions(start="10:00", end="10:08")

        estimate = estimate_gif(video(seconds=EPISODE), options)

        assert estimate is not None
        assert estimate.duration == 8

    def test_an_end_beyond_the_video_stops_at_its_end(self) -> None:
        estimate = estimate_gif(video(seconds=30), GifOptions(start="10", end="99:00"))

        assert estimate is not None
        assert estimate.duration == 20

    def test_a_small_video_is_not_enlarged_in_the_estimate(self) -> None:
        options = GifOptions(width=1920)

        small = estimate_gif(video(seconds=10, size=(320, 180)), options)
        large = estimate_gif(video(seconds=10, size=(1920, 1080)), options)

        assert small is not None and large is not None
        assert small.size_bytes is not None and large.size_bytes is not None
        assert small.size_bytes * 36 == pytest.approx(large.size_bytes, rel=0.01)

    def test_an_end_time_is_enough_when_the_video_is_not_known_yet(self) -> None:
        estimate = estimate_gif(None, GifOptions(end="5:00"))

        assert estimate is not None
        assert (estimate.duration, estimate.size_bytes) == (300, None)

    def test_nothing_is_claimed_about_an_unknown_length(self) -> None:
        assert estimate_gif(None, GifOptions()) is None
        assert estimate_gif(video(seconds=None), GifOptions(start="5")) is None


class TestLimit:
    @pytest.mark.parametrize(
        ("seconds", "options", "too_long"),
        [
            (8, GifOptions.from_preset(GifPreset.HIGH), False),
            (60, GifOptions.from_preset(GifPreset.HIGH), False),
            (61, GifOptions.from_preset(GifPreset.SMALL), True),
            (EPISODE, GifOptions(start="1:00", end="1:10"), False),
            # Short, but every pixel of every frame: some 560 MB.
            (15, GifOptions(fps=60, width=None), True),
        ],
    )
    def test_what_needs_a_yes(self, seconds: float, options: GifOptions, too_long: bool) -> None:
        info = video(seconds=seconds, size=(1920, 1080))
        if options.fps == 60:
            info = VideoInfo(Path("v.mp4"), seconds, 1920, 1080, 60.0, "h264", 1)

        assert (long_gif(info, options) is not None) is too_long


class _NoTrimUI(ScriptedUI):
    def ask_text(self, prompt: str) -> str:
        return ""


class TestConsole:
    def _local(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, paths: AppPaths, picks: list[int]
    ) -> tuple[ScriptedUI, list[Path]]:
        clip = tmp_path / "episode.mp4"
        clip.write_bytes(b"x")
        converted: list[Path] = []

        def convert(source: Path, *_a: Any, **_k: Any) -> Any:
            converted.append(source)
            raise session_module.GifError("stop here")

        monkeypatch.setattr(session_module, "ffmpeg_available", lambda: True)
        monkeypatch.setattr(session_module, "probe_video", lambda p: video(p, seconds=EPISODE))
        monkeypatch.setattr(session_module, "convert_video_to_gif", convert)
        ui = _NoTrimUI(picks)
        session = InteractiveSession(
            ui,  # type: ignore[arg-type]
            UserConfig("x", tmp_path / "videos", tmp_path / "music"),
            paths,
        )
        session._run_local_gif_flow(initial_path=clip)
        return ui, converted

    def test_a_long_local_gif_is_asked_about_and_can_be_declined(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, paths: AppPaths
    ) -> None:
        ui, converted = self._local(monkeypatch, tmp_path, paths, [SMALL, CANCEL])

        assert converted == []
        assert "34:52" in ui.text()

    def test_a_long_local_gif_is_made_when_confirmed(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, paths: AppPaths
    ) -> None:
        _ui, converted = self._local(monkeypatch, tmp_path, paths, [SMALL, CONTINUE])

        assert [p.name for p in converted] == ["episode.mp4"]

    def test_a_long_url_gif_is_asked_about_before_it_is_converted(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, paths: AppPaths
    ) -> None:
        ui = _NoTrimUI([GIF, SMALL, 1, CANCEL])
        session = _session(monkeypatch, tmp_path, paths, ui, VIDEO_URL, _DownloadsOneVideo())
        _fake_conversion(monkeypatch)
        monkeypatch.setattr(session_module, "probe_video", lambda p: video(p, seconds=EPISODE))

        assert session._process_one_cycle() == CycleOutcome.CONTINUE

        gifs = tmp_path / "videos" / "GIFs"
        assert list(gifs.iterdir()) == []  # no GIF, and no work folder left
        assert "34:52" in ui.text()

    def test_a_declined_long_gif_still_keeps_the_source_that_was_asked_for(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, paths: AppPaths
    ) -> None:
        ui = _NoTrimUI([GIF, SMALL, KEEP_SOURCE, CANCEL])
        session = _session(monkeypatch, tmp_path, paths, ui, VIDEO_URL, _DownloadsOneVideo())
        _fake_conversion(monkeypatch)
        monkeypatch.setattr(session_module, "probe_video", lambda p: video(p, seconds=EPISODE))

        session._process_one_cycle()

        assert len(list((tmp_path / "videos" / "Downloaded Videos").glob("*.mp4"))) == 1

    def test_a_long_trim_is_asked_about_once_and_before_the_download(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, paths: AppPaths
    ) -> None:
        answers = iter(["", "10:00"])  # start, end

        class UI(ScriptedUI):
            def ask_text(self, prompt: str) -> str:
                return next(answers)

        ui = UI([GIF, SMALL, 1, CONTINUE, EXIT])
        runner = _DownloadsOneVideo()
        session = _session(monkeypatch, tmp_path, paths, ui, VIDEO_URL, runner)
        _fake_conversion(monkeypatch)
        monkeypatch.setattr(session_module, "probe_video", lambda p: video(p, seconds=600))

        assert session._process_one_cycle() == CycleOutcome.EXIT_SUCCESS
        assert len(runner.calls) == 1


class TestWeb:
    @pytest.fixture(autouse=True)
    def tools(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for name in ("yt_dlp_available", "deno_available", "ffmpeg_available"):
            monkeypatch.setattr(jobs_module, name, lambda: True)
        monkeypatch.setattr(jobs_module, "ytdlp_version", lambda: "2026.01.01")

    def _start_url(
        self, manager: JobManager, tmp_path: Path, paths: AppPaths, options: GifOptions, **kw: Any
    ) -> dict[str, Any]:
        job = manager.start_download(
            raw_url=VIDEO_URL,
            mode=DownloadMode.GIF,
            config=UserConfig("x", tmp_path / "videos", tmp_path / "music"),
            paths=paths,
            settings=AppSettings(),
            gif_options=options,
            **kw,
        )
        assert manager.wait_for_jobs(5.0)
        record = manager.get_job(job.id)
        assert record is not None
        return record

    def test_a_long_local_video_is_refused_with_the_reason(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, paths: AppPaths
    ) -> None:
        monkeypatch.setattr(jobs_module, "probe_video", lambda p: video(p, seconds=EPISODE))
        source = tmp_path / "episode.mp4"
        source.write_bytes(b"x")
        manager = JobManager()

        with pytest.raises(ValidationError, match="34:52"):
            manager.start_local_gif(
                source=source,
                options=GifOptions(),
                config=UserConfig("x", tmp_path / "videos", tmp_path / "music"),
                paths=paths,
            )
        assert manager.list_jobs() == []

    def test_a_long_trim_of_a_url_is_refused_before_downloading(
        self, tmp_path: Path, paths: AppPaths
    ) -> None:
        with pytest.raises(ValidationError, match="Allow a long GIF"):
            self._start_url(JobManager(), tmp_path, paths, GifOptions(end="10:00"))

    def test_without_an_end_yt_dlp_is_told_to_skip_a_long_video(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, paths: AppPaths
    ) -> None:
        seen: list[list[str]] = []

        def skips(cmd: list[str], _log: Path, **_kw: Any) -> int:
            seen.append(cmd)
            return 0  # a filtered video is not an error to yt-dlp

        monkeypatch.setattr(jobs_module, "run_cmd_tee", skips)

        record = self._start_url(JobManager(), tmp_path, paths, GifOptions(start="0:30"))

        # 30 s skipped at the start + the 60 s a GIF may last
        assert seen[0][seen[0].index("--match-filters") + 1] == "duration <=? 90"
        assert record["status"] == "failed"
        assert "Allow a long GIF" in record["error"]

    def test_a_download_whose_length_was_not_known_is_checked_before_converting(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, paths: AppPaths
    ) -> None:
        monkeypatch.setattr(jobs_module, "run_cmd_tee", _DownloadsOneVideo())
        monkeypatch.setattr(jobs_module, "probe_video", lambda p: video(p, seconds=EPISODE))

        record = self._start_url(JobManager(), tmp_path, paths, GifOptions())

        assert record["status"] == "failed"
        assert "34:52" in record["error"]

    def test_allowing_it_converts_the_whole_video(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, paths: AppPaths
    ) -> None:
        runner = _DownloadsOneVideo()
        monkeypatch.setattr(jobs_module, "run_cmd_tee", runner)
        _fake_conversion(monkeypatch)
        monkeypatch.setattr(
            jobs_module, "convert_video_to_gif", session_module.convert_video_to_gif
        )
        monkeypatch.setattr(jobs_module, "probe_video", lambda p: video(p, seconds=EPISODE))

        record = self._start_url(JobManager(), tmp_path, paths, GifOptions(), allow_long_gif=True)

        assert record["status"] == "completed", record
        assert "--match-filters" not in runner.calls[0]["cmd"]


@requires_media_tools
@pytest.mark.integration
class TestRealYtDlp:
    @pytest.mark.parametrize(
        ("duration", "downloaded"), [(EPISODE, False), (60, True), (None, True)]
    )
    def test_the_filter_skips_only_a_video_known_to_be_long(
        self, tmp_path: Path, duration: float | None, downloaded: bool
    ) -> None:
        src, out = tmp_path / "src", tmp_path / "out"
        src.mkdir()
        out.mkdir()
        media = make_media(src / "clip.mp4")
        info = write_info(src, item("idAAAAAAAA1", "T", media, extra={"duration": duration}))

        result = run_engine(builder(out).build_gif_source(max_duration=60), info)

        assert result.returncode == 0, result.stderr
        assert bool(list(out.glob("*.mp4"))) is downloaded

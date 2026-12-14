"""Regressions from the 2026-12-08 review of the Web GUI, GIF, notification and shortcut code."""

from __future__ import annotations

import http.client
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from tests.test_session_archive import ScriptedUI
from ytdlp_app import gif as gif_module
from ytdlp_app import shortcut as shortcut_module
from ytdlp_app.exceptions import ValidationError
from ytdlp_app.gif import GifOptions, GifPreset, convert_video_to_gif
from ytdlp_app.models import AppPaths, DownloadMode, UserConfig
from ytdlp_app.notify import NotificationEvent, send_ntfy, send_telegram
from ytdlp_app.preflight import GuardedListing, ListingStatus
from ytdlp_app.session import InteractiveSession
from ytdlp_app.settings import AppSettings, GifSettings, NotificationSettings
from ytdlp_app.shortcut import create_desktop_shortcut
from ytdlp_app.web import jobs as jobs_module
from ytdlp_app.web.jobs import JobManager, WebJobSink
from ytdlp_app.web.server import WebAppState, _RequestHandler


def _paths(tmp_path: Path) -> AppPaths:
    return AppPaths(tmp_path, tmp_path / "config.json", tmp_path / "logs", tmp_path / "archives")


class TestJobsAlwaysEnd:
    def test_an_unexpected_error_fails_the_job_instead_of_leaving_it_running(
        self, tmp_path: Path
    ) -> None:
        # The videos "folder" is a file, so creating GIFs/ inside it raises.
        videos = tmp_path / "videos"
        videos.write_text("not a folder")
        source = tmp_path / "clip.mp4"
        source.write_bytes(b"x")
        manager = JobManager()

        job = manager.start_local_gif(
            source=source,
            options=GifOptions.from_preset(GifPreset.SMALL),
            config=UserConfig("x", videos, tmp_path / "music"),
            paths=_paths(tmp_path),
        )
        assert manager.wait_for_jobs(5.0)

        record = manager.get_job(job.id)
        assert record is not None
        assert record["status"] == "failed"
        assert "Unexpected error" in record["error"]

    def test_a_slow_subscriber_still_gets_the_end_of_the_job(self) -> None:
        manager = JobManager()
        job = manager._create_job("download", "mp4", "title")
        _snapshot, q = manager.subscribe(job.id)
        for i in range(400):  # far more than the queue holds
            manager._append_log(job.id, f"line {i}")

        manager._finish_job(job.id, status="completed", stage="Completed")

        events = []
        while not q.empty():
            events.append(q.get_nowait())
        assert events[-1] is None
        assert events[-2] is not None
        assert events[-2]["type"] == "done"

    def test_stopping_the_server_waits_for_cancelled_jobs(self, tmp_path: Path) -> None:
        state = WebAppState(
            paths=_paths(tmp_path),
            cfg={},
            user_config=UserConfig("x", tmp_path / "videos", tmp_path / "music"),
            settings=AppSettings(),
        )
        job = state.jobs._create_job("download", "mp4", "title")
        cleaned_up = threading.Event()

        def body() -> None:
            job.cancel.wait(5.0)
            time.sleep(0.2)  # stopping yt-dlp and removing the work folder
            cleaned_up.set()

        state.jobs._spawn(job.id, body, None)
        state.cleanup()

        assert cleaned_up.is_set()


class TestWebDownloadPreflight:
    def _patch_tools(self, monkeypatch) -> None:
        monkeypatch.setattr(jobs_module, "yt_dlp_available", lambda: True)
        monkeypatch.setattr(jobs_module, "ytdlp_version", lambda: "2026.01.01")
        monkeypatch.setattr(jobs_module, "deno_available", lambda: True)
        monkeypatch.setattr(jobs_module, "ffmpeg_available", lambda: True)
        monkeypatch.setattr(jobs_module, "impersonation_available", lambda: True)

    def test_a_channel_archive_listing_failure_fails_the_job_without_downloading(
        self, monkeypatch, tmp_path: Path
    ) -> None:
        self._patch_tools(monkeypatch)
        videos = tmp_path / "videos"
        music = tmp_path / "music"
        videos.mkdir()
        music.mkdir()
        manager = JobManager()
        monkeypatch.setattr(
            jobs_module,
            "guarded_listing",
            lambda *_a, **_k: GuardedListing(ListingStatus.FAILED, error="network down"),
        )
        called: list[object] = []
        monkeypatch.setattr(
            jobs_module, "run_cmd_tee", lambda *args, **kwargs: called.append(args) or 0
        )

        job = manager.start_download(
            raw_url="https://www.youtube.com/@ChannelHandle",
            mode=DownloadMode.ARCHIVE,
            config=UserConfig("x", videos, music),
            paths=_paths(tmp_path),
            settings=AppSettings(),
            playlist_all=True,
        )

        assert manager.wait_for_jobs(5.0)
        record = manager.get_job(job.id)
        assert record is not None
        assert record["status"] == "failed"
        assert "network down" in (record["error"] or "")
        assert called == []

    def test_a_playlist_listing_failure_is_logged_and_the_download_still_runs(
        self, monkeypatch, tmp_path: Path
    ) -> None:
        self._patch_tools(monkeypatch)
        videos = tmp_path / "videos"
        music = tmp_path / "music"
        videos.mkdir()
        music.mkdir()
        manager = JobManager()
        monkeypatch.setattr(
            jobs_module,
            "guarded_listing",
            lambda *_a, **_k: GuardedListing(ListingStatus.FAILED, error="network down"),
        )
        called: list[object] = []
        monkeypatch.setattr(
            jobs_module, "run_cmd_tee", lambda *args, **kwargs: called.append(args) or 0
        )

        job = manager.start_download(
            raw_url="https://www.youtube.com/playlist?list=PL123456789",
            mode=DownloadMode.VIDEO,
            config=UserConfig("x", videos, music),
            paths=_paths(tmp_path),
            settings=AppSettings(),
            playlist_all=True,
        )

        assert manager.wait_for_jobs(5.0)
        record = manager.get_job(job.id)
        assert record is not None
        assert len(called) == 1
        assert any("Could not fetch the playlist entries" in line for line in record["logs"])

    def test_low_disk_space_is_warned_in_the_job_log(self, monkeypatch, tmp_path: Path) -> None:
        manager = JobManager()
        job = manager._create_job("download", "mp4", "title")
        monkeypatch.setattr(jobs_module, "free_bytes", lambda _p: 1024)
        log_path = tmp_path / "job.log"

        manager._warn_low_disk_space(job.id, tmp_path, log_path)

        record = manager.get_job(job.id)
        assert record is not None
        assert any("Not enough free space" in line for line in record["logs"])
        assert "Low disk space" in log_path.read_text(encoding="utf-8")

    def test_upload_and_preview_handles_are_bounded(self, tmp_path: Path) -> None:
        from ytdlp_app.web.server import _MAX_PREVIEWS, _MAX_UPLOADS  # noqa: PLC0415

        state = WebAppState(
            paths=_paths(tmp_path),
            cfg={},
            user_config=UserConfig("x", tmp_path / "v", tmp_path / "m"),
            settings=AppSettings(),
        )
        first = tmp_path / "first.mp4"
        first.write_bytes(b"x")
        state.register_upload("u0", first, first.name)
        first_preview = state.register_preview(first)

        for index in range(1, _MAX_UPLOADS + 1):
            path = tmp_path / f"u{index}.mp4"
            path.write_bytes(b"x")
            evicted = state.register_upload(f"u{index}", path, path.name)

        assert evicted == [first]
        assert "u0" not in state.uploads
        assert first_preview not in state.previews

        for index in range(_MAX_PREVIEWS + 10):
            state.register_preview(tmp_path / f"p{index}.mp4")
        assert len(state.previews) == _MAX_PREVIEWS

    def test_gallery_skips_empty_placeholder_gifs(self, tmp_path: Path) -> None:
        videos = tmp_path / "videos"
        gifs = videos / "GIFs"
        gifs.mkdir(parents=True)
        (gifs / "broken.gif").write_bytes(b"")
        (gifs / "good.gif").write_bytes(b"GIF89a data")
        state = WebAppState(
            paths=_paths(tmp_path),
            cfg={},
            user_config=UserConfig("x", videos, tmp_path / "music"),
            settings=AppSettings(),
        )

        assert [item["name"] for item in state.list_gifs()] == ["good.gif"]


class TestGifProgress:
    def test_each_pass_moves_the_bar_through_its_own_slice(self) -> None:
        manager = JobManager()
        job = manager._create_job("local_gif", "gif", "clip")
        sink = WebJobSink(manager, job.id, progress_span=100.0, expected_duration=10.0)

        sink._parse_progress("[gif] Pass 1/2: Generating optimal color palette...")
        end_of_palette = sink._parse_progress("frame=1 time=00:00:10.00 speed=1x")
        start_of_encode = sink._parse_progress("[gif] Pass 2/2: Encoding animated GIF...")
        half_of_encode = sink._parse_progress("frame=1 time=00:00:05.00 speed=1x")

        assert end_of_palette == pytest.approx(25.0)
        assert start_of_encode == pytest.approx(25.0)
        assert half_of_encode == pytest.approx(62.5)


class TestGifOutputNames:
    def _fake_ffmpeg(self, seen_work: list[Path]) -> Any:
        def runner(cmd: list[str], log_path: Path | None, **_kwargs: Any) -> int:
            out = Path(cmd[-1])
            if out.suffix == ".png":
                out.write_bytes(b"palette")
            else:
                seen_work.append(out)
                out.write_bytes(b"GIF89a new")
            return 0

        return runner

    def test_a_name_taken_during_the_conversion_is_not_overwritten(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        monkeypatch.setattr(gif_module, "ffmpeg_available", lambda: True)
        monkeypatch.setattr(gif_module, "probe_video", lambda _p: None)
        source = tmp_path / "clip.mp4"
        source.write_bytes(b"x")
        target = tmp_path / "clip.gif"
        seen_work: list[Path] = []

        # Another job finished first and took the name picked for this one.
        target.write_bytes(b"GIF89a other job")
        result = convert_video_to_gif(
            source,
            tmp_path,
            GifOptions.from_preset(GifPreset.SMALL),
            runner=self._fake_ffmpeg(seen_work),
            output_path=target,
        )

        assert target.read_bytes() == b"GIF89a other job"
        assert result.output == tmp_path / "clip_1.gif"
        assert result.output.read_bytes() == b"GIF89a new"
        # The work file was this conversion's own, and it is gone.
        assert seen_work[0].name != ".clip.tmp.gif"
        assert seen_work[0].name.endswith(".tmp.gif")
        assert not list(tmp_path.glob("*.tmp.gif"))

    def test_the_saved_preset_is_the_default_gif(self) -> None:
        options = GifOptions.from_settings(GifSettings(preset="high"))
        high = GifOptions.from_preset(GifPreset.HIGH)
        assert (options.fps, options.width) == (high.fps, high.width)

    def test_the_terminal_menu_offers_the_saved_preset_first(self, tmp_path: Path) -> None:
        class TextUI(ScriptedUI):
            def ask_text(self, prompt: str) -> str:
                return ""  # no trim

        settings = AppSettings()
        settings.gif.preset = "high"
        session = InteractiveSession(
            TextUI([1]),  # type: ignore[arg-type]
            UserConfig("x", tmp_path / "videos", tmp_path / "music"),
            _paths(tmp_path),
            settings=settings,
        )

        options = session._ask_gif_options()

        assert options.fps == GifOptions.from_preset(GifPreset.HIGH).fps


class TestWebInput:
    @pytest.mark.parametrize("bad", [None, [], {}, "many"])
    def test_a_bad_max_colors_is_a_validation_error(self, bad: object) -> None:
        with pytest.raises(ValidationError):
            _RequestHandler._parse_gif_options(
                None,  # type: ignore[arg-type]
                {"preset": "custom", "fps": 10, "width": 320, "max_colors": bad},
            )


class TestNotificationsNeverRaise:
    @pytest.mark.parametrize(
        "error",
        [
            UnicodeEncodeError("ascii", "ğ", 0, 1, "ordinal not in range(128)"),
            http.client.InvalidURL("nonnumeric port"),
        ],
    )
    def test_a_url_or_token_urllib_rejects_is_a_failed_send(self, error: Exception) -> None:
        def opener(*_a: Any, **_k: Any) -> Any:
            raise error

        settings = NotificationSettings(
            enabled=True,
            ntfy_topic="https://ntfy.sh/indirmeler-ğ",
            telegram_bot_token="123:abc",
            telegram_chat_id="42",
        )
        event = NotificationEvent(title="t", message="m", status="completed", mode="mp4")

        ok_ntfy, _ = send_ntfy(settings, event, opener=opener)
        ok_tg, _ = send_telegram(settings, event, opener=opener)

        assert ok_ntfy is False
        assert ok_tg is False


class TestWebGuiFromThePrompt:
    def test_settings_saved_in_the_gui_reach_the_next_download(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        new_config = UserConfig("x", tmp_path / "elsewhere", tmp_path / "music")
        new_settings = AppSettings()

        def fake_serve(state: WebAppState, **_kwargs: Any) -> int:
            state.user_config = new_config
            state.settings = new_settings
            return 0

        monkeypatch.setattr("ytdlp_app.web.server.serve_web_gui", fake_serve)
        session = InteractiveSession(
            ScriptedUI([]),  # type: ignore[arg-type]
            UserConfig("x", tmp_path / "videos", tmp_path / "music"),
            _paths(tmp_path),
        )

        session._launch_web_gui()

        assert session.config is new_config
        assert session.settings is new_settings


class TestShortcut:
    def test_a_folder_without_launchers_is_refused(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        # Should the check ever break, nothing may reach the real Desktop: no Windows
        # shortcut through PowerShell, and a .desktop file only under tmp_path.
        def no_windows_shortcut(**_kwargs: Any) -> Path:
            raise AssertionError("tried to create a real Windows shortcut")

        monkeypatch.setattr(shortcut_module, "_create_windows_shortcut", no_windows_shortcut)
        monkeypatch.setattr(shortcut_module, "_install_windows_icon_from_wsl", lambda: None)
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))

        with pytest.raises(FileNotFoundError):
            create_desktop_shortcut(tmp_path / "no-launchers")

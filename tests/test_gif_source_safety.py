"""Regressions from the 2026-12-08 core review: the URL -> GIF download and its kept source."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from tests.test_session_archive import CHANNEL_URL, VIDEO_URL, Recorder, ScriptedUI, _session
from ytdlp_app import session as session_module
from ytdlp_app.evidence import MediaIndex
from ytdlp_app.exceptions import ValidationError
from ytdlp_app.exec import BAN_RETURN_CODE
from ytdlp_app.gif import GifResult, is_single_video_url_for_gif, keep_gif_source
from ytdlp_app.models import AppPaths, DownloadMode, ModeChoice, UserConfig
from ytdlp_app.session import CycleOutcome
from ytdlp_app.settings import AppSettings
from ytdlp_app.web.jobs import JobManager
from ytdlp_app.yt_dlp import CommandBuilder

GIF = int(ModeChoice.GIF)
SMALL = 2
KEEP_SOURCE = 2  # "Yes, keep both"
EXIT = 2


@pytest.fixture
def paths(tmp_path: Path) -> AppPaths:
    return AppPaths(tmp_path, tmp_path / "config.json", tmp_path / "logs", tmp_path / "archives")


class _NoTrimUI(ScriptedUI):
    def ask_text(self, prompt: str) -> str:
        return ""


class _DownloadsOneVideo(Recorder):
    """yt-dlp that leaves one video in the GIF work folder."""

    def __call__(self, cmd: list[str], log_path: Path, **kwargs: Any) -> int:
        rc = super().__call__(cmd, log_path, **kwargs)
        work_dir = Path(cmd[cmd.index("-o") + 1]).parent
        work_dir.mkdir(parents=True, exist_ok=True)
        (work_dir / "Title [dQw4w9WgXcQ].mp4").write_bytes(b"video")
        return rc


def _fake_conversion(monkeypatch: pytest.MonkeyPatch) -> None:
    def convert(source: Path, gifs_dir: Path, options: Any, **kwargs: Any) -> GifResult:
        out = kwargs["output_path"]
        out.write_bytes(b"GIF89a")
        return GifResult(
            source=source,
            output=out,
            size_bytes=6,
            width=None,
            height=None,
            duration=None,
            fps=options.fps,
        )

    monkeypatch.setattr(session_module, "convert_video_to_gif", convert)
    monkeypatch.setattr(session_module, "probe_video", lambda _p: None)


class TestOneVideoOnly:
    @pytest.mark.parametrize(
        ("url", "single"),
        [
            (VIDEO_URL, True),
            ("https://youtu.be/dQw4w9WgXcQ", True),
            ("https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PL0123456789abcdef", True),
            ("https://www.youtube.com/playlist?list=PL0123456789abcdef", False),
            (CHANNEL_URL, False),
            ("https://www.youtube.com/@ChannelHandle/videos", False),
            ("https://vimeo.com/123456", True),
        ],
    )
    def test_which_urls_name_one_video(self, url: str, single: bool) -> None:
        assert is_single_video_url_for_gif(url) is single

    def test_the_source_download_takes_one_item_at_most(self, tmp_path: Path) -> None:
        builder = CommandBuilder(
            url="https://example.com/some-playlist",
            output_template=str(tmp_path / "%(title)s.%(ext)s"),
            archive_path=tmp_path / "a.txt",
            is_playlist=False,
            use_deno=False,
            settings=AppSettings(),
            app_dir=tmp_path,
        )
        cmd = builder.build_gif_source()
        assert cmd[cmd.index("--playlist-items") + 1] == "1"

    def test_the_terminal_refuses_a_channel_before_downloading(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, paths: AppPaths
    ) -> None:
        runner = Recorder()
        ui = ScriptedUI([GIF])
        session = _session(monkeypatch, tmp_path, paths, ui, CHANNEL_URL, runner)

        assert session._process_one_cycle() == CycleOutcome.CONTINUE
        assert runner.calls == []
        assert "single video" in ui.text()

    def test_the_web_gui_refuses_a_channel(self, tmp_path: Path, paths: AppPaths) -> None:
        with pytest.raises(ValidationError):
            JobManager().start_download(
                raw_url=CHANNEL_URL,
                mode=DownloadMode.GIF,
                config=UserConfig("x", tmp_path / "videos", tmp_path / "music"),
                paths=paths,
                settings=AppSettings(),
            )


class TestBan:
    def test_the_source_download_stops_on_a_ban(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, paths: AppPaths
    ) -> None:
        runner = Recorder(rc=BAN_RETURN_CODE)
        ui = _NoTrimUI([GIF, SMALL, 1])
        session = _session(monkeypatch, tmp_path, paths, ui, VIDEO_URL, runner)

        session._process_one_cycle()

        assert runner.calls[0]["stop_on_ban"] is True


class TestKeptSource:
    def test_the_kept_source_does_not_pass_for_a_video_mode_download(self, tmp_path: Path) -> None:
        source = tmp_path / "work" / "Title [dQw4w9WgXcQ].mp4"
        source.parent.mkdir()
        source.write_bytes(b"clip")
        keep_dir = tmp_path / "videos" / "Downloaded Videos"

        kept = keep_gif_source(source, keep_dir, trim_tag="10s-20s")

        assert kept.name == "Title [dQw4w9WgXcQ] (GIF source 10s-20s).mp4"
        assert MediaIndex([tmp_path / "videos"]).files_for("dQw4w9WgXcQ", DownloadMode.VIDEO) == ()

    def test_a_failed_move_keeps_the_gif_and_the_source(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, paths: AppPaths
    ) -> None:
        def no_room(*_a: Any, **_k: Any) -> Path:
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(session_module, "keep_gif_source", no_room)
        _fake_conversion(monkeypatch)
        ui = _NoTrimUI([GIF, SMALL, KEEP_SOURCE, EXIT])
        session = _session(monkeypatch, tmp_path, paths, ui, VIDEO_URL, _DownloadsOneVideo())

        assert session._process_one_cycle() == CycleOutcome.EXIT_SUCCESS

        gifs = tmp_path / "videos" / "GIFs"
        assert len(list(gifs.glob("*.gif"))) == 1
        assert not session.had_failure
        # The source the user asked to keep was not deleted with the work folder.
        # (glob would read "[dQw4w9WgXcQ]" as a character class)
        assert [p.name for p in gifs.glob(".work_*/*.mp4")] == ["Title [dQw4w9WgXcQ].mp4"]
        assert "could not be moved" in ui.text()
        shutil.rmtree(gifs)


class TestArchiveCopyIsNotVideoEvidence:
    def test_an_archive_item_does_not_keep_a_deleted_video_mode_file_present(
        self, tmp_path: Path
    ) -> None:
        archived = tmp_path / "yt-dlp" / "Chan" / "20240101 - T [abc]" / "T.mkv"
        archived.parent.mkdir(parents=True)
        archived.write_bytes(b"x")
        index = MediaIndex([tmp_path])

        assert index.files_for("abc", DownloadMode.VIDEO) == ()
        assert index.files_for("abc", DownloadMode.ARCHIVE) == (archived,)
        assert index.files_for("abc", None) == (archived,)

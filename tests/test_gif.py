"""Tests for video-to-GIF conversion (ytdlp_app.gif), CommandBuilder GIF source, and CLI flows."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.test_session_archive import ScriptedUI, _session
from ytdlp_app.exceptions import ValidationError
from ytdlp_app.gif import (
    GifError,
    GifOptions,
    GifPreset,
    build_gif_cmd,
    build_palette_cmd,
    clean_local_path,
    convert_video_to_gif,
    format_timestamp,
    looks_like_local_video,
    parse_timestamp,
    probe_video,
    resolve_gif_output_path,
    validate_local_video,
)
from ytdlp_app.i18n import t
from ytdlp_app.models import AppPaths, DownloadMode, ModeChoice, UserConfig
from ytdlp_app.planning import plan_targets
from ytdlp_app.session import CycleOutcome, InteractiveSession
from ytdlp_app.settings import AppSettings, GifSettings
from ytdlp_app.yt_dlp import CommandBuilder

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _make_sample_video(dest: Path, *, duration: float = 1.5, size: str = "640x360") -> Path:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"testsrc=duration={duration}:size={size}:rate=24",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(dest),
        ],
        check=True,
    )
    return dest


class TestTimestampParsing:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("0", 0.0),
            ("5", 5.0),
            ("12.5", 12.5),
            ("01:30", 90.0),
            ("1:05.25", 65.25),
            ("01:02:03", 3723.0),
            ("00:00:04.5", 4.5),
        ],
    )
    def test_valid_timestamps(self, raw: str, expected: float) -> None:
        assert parse_timestamp(raw) == pytest.approx(expected)

    @pytest.mark.parametrize(
        "bad", ["", "   ", "-5", "1:75", "1:60:00", "1:2:3:4", "abc", "12:xx", "nan"]
    )
    def test_invalid_timestamps_raise(self, bad: str) -> None:
        with pytest.raises(ValidationError):
            parse_timestamp(bad)

    def test_format_timestamp_roundtrips_cleanly(self) -> None:
        assert format_timestamp(0) == "00:00"
        assert format_timestamp(65) == "01:05"
        assert format_timestamp(3661.5) == "01:01:01.5"


class TestGifOptions:
    def test_presets_have_expected_values(self) -> None:
        small = GifOptions.from_preset(GifPreset.SMALL)
        balanced = GifOptions.from_preset("balanced")
        high = GifOptions.from_preset("high")

        assert (small.fps, small.width, small.max_colors) == (10, 360, 128)
        assert (balanced.fps, balanced.width, balanced.max_colors) == (15, 480, 256)
        assert (high.fps, high.width, high.max_colors) == (20, 720, 256)

    def test_trim_validation_and_derived_flags(self) -> None:
        opts = GifOptions(fps=12, width=480, start="00:05", end="00:12.5")

        assert opts.clip_duration == pytest.approx(7.5)
        assert opts.trim_tag == "5s-12.5s"
        assert opts.download_section_spec == "*5-12.5"
        assert opts.ffmpeg_seek_args() == ["-ss", "5", "-t", "7.5"]
        assert opts.without_trim().start is None
        assert opts.without_trim().end is None

    def test_end_before_start_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            GifOptions(start="10", end="10")
        with pytest.raises(ValidationError):
            GifOptions(start="01:00", end="00:30")

    @pytest.mark.parametrize("fps", [0, -1, 61, True])
    def test_invalid_fps_rejected(self, fps: Any) -> None:
        with pytest.raises(ValidationError):
            GifOptions(fps=fps)

    @pytest.mark.parametrize("width", [32, 2000, -100, True])
    def test_invalid_width_rejected(self, width: Any) -> None:
        with pytest.raises(ValidationError):
            GifOptions(width=width)

    def test_original_width_omits_scale_filter(self) -> None:
        opts = GifOptions(fps=15, width=None)
        assert opts.video_filter() == "fps=15"

    def test_non_upscaling_scale_filter(self) -> None:
        opts = GifOptions(fps=15, width=480)
        assert opts.video_filter() == "fps=15,scale=min(480\\,iw):-1:flags=lanczos"

    def test_command_builders_structure(self, tmp_path: Path) -> None:
        src = tmp_path / "in.mp4"
        pal = tmp_path / "palette.png"
        out = tmp_path / "out.gif"
        opts = GifOptions(fps=15, width=480, start="2", end="5")

        p1 = build_palette_cmd(src, pal, opts)
        p2 = build_gif_cmd(src, pal, out, opts)

        assert p1[0] == "ffmpeg"
        assert "-ss" in p1 and p1[p1.index("-ss") + 1] == "2"
        assert "-t" in p1 and p1[p1.index("-t") + 1] == "3"
        assert any("palettegen=" in arg for arg in p1)
        assert p2[0] == "ffmpeg"
        assert str(pal) in p2
        assert any("paletteuse=" in arg for arg in p2)
        assert p2[p2.index("-loop") + 1] == "0"


class TestLocalPathHelpers:
    def test_clean_local_path_unquotes_dragged_paths(self) -> None:
        assert clean_local_path('  "/tmp/my clip.mp4"  ') == "/tmp/my clip.mp4"
        assert clean_local_path("'/tmp/clip.mkv'") == "/tmp/clip.mkv"

    def test_validate_and_detect_local_video(self, tmp_path: Path) -> None:
        clip = tmp_path / "demo.mp4"
        clip.write_bytes(b"fake")

        assert looks_like_local_video(f'"{clip}"') == clip
        assert validate_local_video(f'"{clip}"') == clip.resolve()
        assert looks_like_local_video("https://youtu.be/abc") is None
        assert looks_like_local_video(str(tmp_path / "missing.mp4")) is None

    def test_validate_rejects_unsupported_extension(self, tmp_path: Path) -> None:
        txt = tmp_path / "notes.txt"
        txt.write_text("hi", encoding="utf-8")
        with pytest.raises(ValidationError):
            validate_local_video(str(txt))

    def test_resolve_gif_output_path_never_overwrites(self, tmp_path: Path) -> None:
        src = tmp_path / "clip.mp4"
        out_dir = tmp_path / "GIFs"
        out_dir.mkdir()

        first = resolve_gif_output_path(src, out_dir, trim_tag="1s-4s")
        assert first == out_dir / "clip_1s-4s.gif"
        first.write_bytes(b"GIF89a")

        second = resolve_gif_output_path(src, out_dir, trim_tag="1s-4s")
        assert second == out_dir / "clip_1s-4s_1.gif"


class TestGifCommandBuilderAndPlanning:
    def test_build_gif_source_includes_sections_and_ledger(self, tmp_path: Path) -> None:
        builder = CommandBuilder(
            url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            output_template=str(tmp_path / "%(title)s [%(id)s].%(ext)s"),
            archive_path=tmp_path / "gif_work.txt",
            is_playlist=False,
        )
        cmd = builder.build_gif_source(section="*10-18", max_height=720, use_archive=False)

        assert cmd[0] == "yt-dlp"
        assert cmd[cmd.index("-f") + 1] == "bv*[height<=?720]/b[height<=?720]"
        assert cmd[cmd.index("--download-sections") + 1] == "*10-18"
        assert "--force-keyframes-at-cuts" in cmd
        assert "--download-archive" not in cmd
        assert any(arg.startswith("DownloadLedger:when=after_move;") for arg in cmd)
        assert cmd[-1] == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"

    def test_plan_targets_for_gif_mode(self, tmp_path: Path) -> None:
        config = UserConfig("app", tmp_path / "Videos", tmp_path / "Music")
        targets = plan_targets(
            mode=DownloadMode.GIF,
            is_playlist=False,
            is_channel=False,
            key=None,
            config=config,
            settings=AppSettings(),
            archives_dir=tmp_path / "archives",
        )
        assert targets.base_dir == config.videos_dir / "GIFs"
        assert targets.archive_path.name == "single_videos_gif.txt"

    def test_gif_settings_validation(self) -> None:
        issues: list = []
        s = GifSettings.from_dict(
            {"preset": "ultra", "fps": 200, "width": 10, "dither": "bad", "loop": -9},
            issues,
        )
        assert s == GifSettings()
        assert {i.field for i in issues} == {
            "gif.preset",
            "gif.fps",
            "gif.width",
            "gif.dither",
            "gif.loop",
        }


@pytest.mark.skipif(not HAS_FFMPEG, reason="requires ffmpeg and ffprobe")
class TestRealFFmpegConversion:
    def test_end_to_end_2pass_gif_with_trim_and_scale(self, tmp_path: Path) -> None:
        src = _make_sample_video(tmp_path / "sample.mp4", duration=1.5, size="640x360")
        out_dir = tmp_path / "GIFs"
        log_path = tmp_path / "gif.log"

        info = probe_video(src)
        assert info is not None
        assert info.width == 640 and info.height == 360
        assert info.duration is not None and info.duration >= 1.2

        opts = GifOptions(fps=10, width=320, start="0.2", end="1.0")
        result = convert_video_to_gif(src, out_dir, opts, log_path=log_path)

        assert result.output.is_file()
        assert result.output.parent == out_dir
        assert result.output.suffix == ".gif"
        assert result.size_bytes > 0
        assert result.width == 320
        assert result.height == 180
        # No leftover temporary work files
        assert not list(out_dir.glob("*.tmp.gif"))

    def test_does_not_upscale_small_source_video(self, tmp_path: Path) -> None:
        src = _make_sample_video(tmp_path / "tiny.mp4", duration=0.8, size="240x180")
        opts = GifOptions.from_preset(GifPreset.HIGH)  # 720px target

        result = convert_video_to_gif(src, tmp_path / "out", opts)

        assert result.width == 240
        assert result.height == 180

    def test_missing_source_raises_gif_error(self, tmp_path: Path) -> None:
        with pytest.raises(GifError):
            convert_video_to_gif(tmp_path / "nope.mp4", tmp_path, GifOptions())


@pytest.mark.skipif(not HAS_FFMPEG, reason="requires ffmpeg and ffprobe")
class TestSessionGifFlows:
    def test_cli_local_gif_shortcut_converts_video(self, monkeypatch, tmp_path: Path) -> None:
        clip = _make_sample_video(tmp_path / "local_clip.mp4", duration=0.8, size="320x240")
        paths = AppPaths(
            tmp_path, tmp_path / "config.json", tmp_path / "logs", tmp_path / "archives"
        )
        config = UserConfig("x", tmp_path / "videos", tmp_path / "music")

        # "g" -> local video path -> "" (start) -> "" (end) -> "" (exit URL prompt)
        text_answers = iter(["g", str(clip), "", "", ""])
        # Preset 2 (Small)
        pick_answers = [2]

        class LocalUI(ScriptedUI):
            def ask_text(self, prompt: str) -> str:
                return next(text_answers)

        ui = LocalUI(pick_answers)
        session = InteractiveSession(ui, config, paths)  # type: ignore[arg-type]
        assert session._ask_url() is None

        gifs = list((config.videos_dir / "GIFs").glob("*.gif"))
        assert len(gifs) == 1
        assert t("gif_saved", path=gifs[0], size="").split(" (")[0] in ui.text()

    def test_cli_url_gif_mode_downloads_and_converts(self, monkeypatch, tmp_path: Path) -> None:
        sample = _make_sample_video(tmp_path / "downloaded.mp4", duration=0.8, size="320x240")
        paths = AppPaths(
            tmp_path, tmp_path / "config.json", tmp_path / "logs", tmp_path / "archives"
        )

        # Mode=GIF (4), Preset=Small (2), KeepSource=No (1), Next=Exit (2)
        text_answers = iter(["", ""])  # blank start, blank end

        class UrlGifUI(ScriptedUI):
            def ask_text(self, prompt: str) -> str:
                return next(text_answers)

        ui = UrlGifUI([int(ModeChoice.GIF), 2, 1, 2])

        def fake_runner(cmd: list[str], log_path: Path, **kwargs: Any) -> int:
            out_template = cmd[cmd.index("-o") + 1]
            work_dir = Path(out_template).parent
            work_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(sample, work_dir / "Sample [dQw4w9WgXcQ].mp4")
            return 0

        session = _session(
            monkeypatch,
            tmp_path,
            paths,
            ui,
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            fake_runner,  # type: ignore[arg-type]
        )
        assert session._process_one_cycle() == CycleOutcome.EXIT_SUCCESS

        gifs = list((tmp_path / "videos" / "GIFs").glob("*.gif"))
        assert len(gifs) == 1
        # Temp work directory cleaned up
        assert not list((tmp_path / "videos" / "GIFs").glob(".work_*"))

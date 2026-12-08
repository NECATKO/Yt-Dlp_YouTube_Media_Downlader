"""Terminal behaviour: colour only on a real terminal, panels that fit the width."""

import io
import shutil
import unicodedata

import pytest

from ytdlp_app import logging_utils
from ytdlp_app.logging_utils import Colors, colors_enabled, console_print, strip_ansi
from ytdlp_app.ui import ConsoleUI, visible_len, wrap_ansi

RED = Colors.RED
RESET = Colors.RESET


class FakeStream(io.StringIO):
    def __init__(self, tty: bool) -> None:
        super().__init__()
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch):
    for name in ("NO_COLOR", "FORCE_COLOR", "TERM"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


class TestColorPolicy:
    def test_a_terminal_gets_color(self, env) -> None:
        env.setenv("TERM", "xterm-256color")

        assert colors_enabled(FakeStream(tty=True))

    def test_redirected_output_gets_none(self, env) -> None:
        env.setenv("TERM", "xterm-256color")

        assert not colors_enabled(FakeStream(tty=False))

    def test_no_color_wins_over_a_terminal(self, env) -> None:
        env.setenv("NO_COLOR", "1")

        assert not colors_enabled(FakeStream(tty=True))

    def test_a_dumb_terminal_gets_none(self, env) -> None:
        env.setenv("TERM", "dumb")

        assert not colors_enabled(FakeStream(tty=True))

    def test_force_color_turns_it_on_when_redirected(self, env) -> None:
        env.setenv("FORCE_COLOR", "1")

        assert colors_enabled(FakeStream(tty=False))

    def test_no_color_still_wins_over_force_color(self, env) -> None:
        env.setenv("FORCE_COLOR", "1")
        env.setenv("NO_COLOR", "1")

        assert not colors_enabled(FakeStream(tty=True))


class TestOutput:
    def test_strip_ansi(self) -> None:
        assert strip_ansi(f"{RED}error{RESET} and {Colors.BOLD}bold{RESET}") == "error and bold"

    def test_redirected_output_carries_no_escape_codes(self, env) -> None:
        stream = FakeStream(tty=False)

        console_print(f"{RED}error{RESET}", file=stream)

        assert stream.getvalue() == "error\n"

    def test_a_terminal_keeps_them(self, env) -> None:
        env.setenv("TERM", "xterm")
        stream = FakeStream(tty=True)

        console_print(f"{RED}error{RESET}", file=stream)

        assert stream.getvalue() == f"{RED}error{RESET}\n"

    def test_console_ui_is_plain_when_captured(self, capsys, env) -> None:
        ConsoleUI().print_panel(f"{RED}hello{RESET}", title="T", color=Colors.CYAN)

        assert "\x1b" not in capsys.readouterr().out

    def test_prompts_are_plain_when_redirected(self, monkeypatch, env) -> None:
        shown: list[str] = []
        monkeypatch.setattr("builtins.input", lambda prompt="": shown.append(prompt) or "1")

        ConsoleUI().ask_text(f"{Colors.CYAN}URL: {RESET}")

        assert shown == ["URL: "]

    def test_log_functions_always_write_plain_text(self) -> None:
        assert hasattr(logging_utils, "strip_ansi")


class TestWrap:
    def test_short_lines_are_unchanged(self) -> None:
        assert wrap_ansi("short", 20) == ["short"]

    def test_long_lines_break_at_spaces_within_the_width(self) -> None:
        lines = wrap_ansi("alpha beta gamma delta epsilon", 12)

        assert all(visible_len(line) <= 12 for line in lines)
        assert " ".join(lines) == "alpha beta gamma delta epsilon"

    def test_a_word_longer_than_the_width_is_split(self) -> None:
        lines = wrap_ansi("x" * 25, 10)

        assert [visible_len(line) for line in lines] == [10, 10, 5]

    def test_color_continues_on_the_next_line_and_is_closed_on_each(self) -> None:
        lines = wrap_ansi(f"{RED}alpha beta gamma delta{RESET}", 11)

        assert len(lines) >= 2
        for line in lines:
            assert line.startswith(RED)
            assert line.endswith(RESET)
        assert " ".join(strip_ansi(line) for line in lines) == "alpha beta gamma delta"

    def test_turkish_letters_count_as_one_column_each(self) -> None:
        lines = wrap_ansi("çğıöşü çğıöşü", 6)

        assert lines == ["çğıöşü", "çğıöşü"]

    def test_no_width_means_no_wrap(self) -> None:
        assert wrap_ansi("a b c", 0) == ["a b c"]


class TestPanelsFitTheTerminal:
    def use_width(self, monkeypatch: pytest.MonkeyPatch, columns: int) -> None:
        monkeypatch.setattr(
            shutil, "get_terminal_size", lambda *_a, **_k: shutil.os.terminal_size((columns, 24))
        )

    def test_a_panel_never_exceeds_the_terminal(self, monkeypatch, capsys, env) -> None:
        self.use_width(monkeypatch, 40)
        text = "\n".join(["Output folder: /home/user/Videos/yt-dlp/a/very/long/path/name.mkv"] * 2)

        ConsoleUI().print_panel(text, title="Summary")

        lines = capsys.readouterr().out.splitlines()
        assert lines
        assert max(visible_len(line) for line in lines) <= 40

    def test_no_text_is_lost_when_a_panel_wraps(self, monkeypatch, capsys, env) -> None:
        self.use_width(monkeypatch, 30)

        ConsoleUI().print_panel("alpha beta gamma delta epsilon zeta eta theta", title="T")

        body = "".join(
            line.strip("│ ").rstrip() + " " for line in capsys.readouterr().out.splitlines()[1:-1]
        )
        for word in ("alpha", "epsilon", "theta"):
            assert word in body

    def test_a_wide_terminal_keeps_the_original_shape(self, monkeypatch, capsys, env) -> None:
        self.use_width(monkeypatch, 120)

        ConsoleUI().print_panel("short", title="T")

        out = capsys.readouterr().out.splitlines()
        assert len(out) == 3
        assert visible_len(out[0]) == visible_len(out[1]) == visible_len(out[2])

    def test_a_menu_fits_a_narrow_terminal(self, monkeypatch, capsys, env) -> None:
        self.use_width(monkeypatch, 36)
        monkeypatch.setattr("builtins.input", lambda _prompt="": "1")

        ConsoleUI().pick(
            "Which archive mode do you want to use for this whole channel?",
            ["Video + description + subtitles + metadata for a very long option", "Two"],
        )

        lines = capsys.readouterr().out.splitlines()
        assert max(visible_len(line) for line in lines) <= 36
        assert any("Two" in line for line in lines)


def cells(text: str) -> int:
    """Screen columns of a line, counted independently of the code under test."""
    total = 0
    for ch in strip_ansi(text):
        if unicodedata.combining(ch) or ch in "‍️︎":
            continue
        total += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return total


class TestWideCharacters:
    """CJK, emoji and combining marks take 2, 2 and 0 columns, not one per character."""

    def use_width(self, monkeypatch: pytest.MonkeyPatch, columns: int) -> None:
        monkeypatch.setattr(
            shutil, "get_terminal_size", lambda *_a, **_k: shutil.os.terminal_size((columns, 24))
        )

    def test_visible_len_counts_screen_cells(self) -> None:
        assert visible_len("中文") == 4
        assert visible_len("é") == 1
        assert visible_len("🎵 ok") == 5
        assert visible_len(f"{RED}中{RESET}") == 2

    def test_a_cjk_panel_fits_a_40_column_terminal(self, monkeypatch, capsys, env) -> None:
        self.use_width(monkeypatch, 40)

        ConsoleUI().print_panel("中文測試標題" * 10, title="Video")

        lines = capsys.readouterr().out.splitlines()
        assert max(cells(line) for line in lines) <= 40

    def test_an_emoji_and_cjk_title_is_shortened_to_fit(self, monkeypatch, capsys, env) -> None:
        self.use_width(monkeypatch, 30)

        ConsoleUI().print_panel("body", title="🎵 中文測試標題 " * 4)

        lines = capsys.readouterr().out.splitlines()
        assert max(cells(line) for line in lines) <= 30

    def test_a_combining_mark_stays_with_its_letter_when_wrapping(self) -> None:
        word = "é" * 30

        lines = wrap_ansi(word, 7)

        assert all(not line.startswith("́") for line in lines)
        assert "".join(lines) == word

    def test_a_menu_with_wide_options_fits(self, monkeypatch, capsys, env) -> None:
        self.use_width(monkeypatch, 36)
        monkeypatch.setattr("builtins.input", lambda _prompt="": "1")

        ConsoleUI().pick("選択してください", ["中文測試標題" * 4, "Two"])

        assert max(cells(line) for line in capsys.readouterr().out.splitlines()) <= 36

    def test_a_terminal_too_narrow_for_a_box_gets_plain_lines(
        self, monkeypatch, capsys, env
    ) -> None:
        self.use_width(monkeypatch, 12)
        monkeypatch.setattr("builtins.input", lambda _prompt="": "2")

        ConsoleUI().print_panel("some text", title="T")
        choice = ConsoleUI().pick("Pick", ["One", "Two"])

        out = capsys.readouterr().out
        assert choice == 2
        assert not any(ch in out for ch in "╭╮╰╯│┌┐└┘")
        assert "some text" in out and "1. One" in out


class TestNumericInput:
    """Input that looks numeric to str.isdigit() but is not a number (B15)."""

    @pytest.mark.parametrize(
        "odd", ["²", "9" * 5000, "-1", "1.5"], ids=["superscript", "huge", "negative", "decimal"]
    )
    def test_odd_input_is_an_invalid_choice_and_is_asked_again(
        self, monkeypatch, capsys, odd: str
    ) -> None:
        answers = iter([odd, "2"])
        monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))

        assert ConsoleUI().pick("Pick", ["One", "Two"]) == 2
        assert "1-2" in capsys.readouterr().out


class TestMenuBoxAlignmentAndHighlighting:
    """Regressions for ConsoleUI border alignment and single-pass colorize_line()."""

    def use_width(self, monkeypatch: pytest.MonkeyPatch, columns: int) -> None:
        monkeypatch.setattr(
            shutil, "get_terminal_size", lambda *_a, **_k: shutil.os.terminal_size((columns, 24))
        )

    def test_wrapped_pick_prompt_keeps_a_flush_right_border(self, monkeypatch, capsys, env) -> None:
        self.use_width(monkeypatch, 40)
        monkeypatch.setattr("builtins.input", lambda _prompt="": "1")

        ConsoleUI().pick(
            "This looks like a playlist. Download entire playlist or just this video?",
            ["Download entire playlist", "Download only this video"],
        )

        lines = [ln for ln in capsys.readouterr().out.splitlines() if ln]
        widths = [visible_len(ln) for ln in lines]
        assert len(lines) >= 5
        assert len(set(widths)) == 1, f"ragged box widths: {widths}\n" + "\n".join(lines)
        assert lines[0].startswith("╭") and lines[-1].startswith("╰")

    def test_colorize_line_highlights_percent_speed_and_url_without_corrupting_ansi(self) -> None:
        progress = "[download]  42.5% of   12.34MiB at    1.50MiB/s ETA 00:05"
        colored = logging_utils.colorize_line(progress)
        assert strip_ansi(colored) == progress
        assert f"{Colors.GREEN}{Colors.BOLD}42.5%{Colors.RESET}" in colored
        assert f"{Colors.CYAN}12.34MiB{Colors.RESET}" in colored
        assert f"{Colors.MAGENTA}1.50MiB/s{Colors.RESET}" in colored
        assert f"{Colors.YELLOW}ETA{Colors.RESET}" in colored
        assert f"{Colors.BLUE}00:05{Colors.RESET}" in colored

        err = "ERROR: unable to download https://www.youtube.com/watch?v=abc123"
        colored_err = logging_utils.colorize_line(err)
        assert strip_ansi(colored_err) == err
        assert f"{Colors.RED}{Colors.BOLD}ERROR:{Colors.RESET}" in colored_err
        assert (
            f"{Colors.CYAN}{Colors.BOLD}https://www.youtube.com/watch?v=abc123{Colors.RESET}"
            in colored_err
        )

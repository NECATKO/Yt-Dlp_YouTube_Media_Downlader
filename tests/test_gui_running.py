"""``gui`` while a Web GUI already runs: it is opened, but options cannot change it."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

import ytdlp_app.web.server as server_module
from tests.test_phone_access import lan_server  # noqa: F401 (fixture)
from tests.test_web_gui import web_server  # noqa: F401 (fixture)
from ytdlp_app import app
from ytdlp_app.models import AppPaths

if TYPE_CHECKING:
    from pathlib import Path


class Screen:
    def __init__(self) -> None:
        self.text = ""

    def print(self, line: str = "", **_more: Any) -> None:
        self.text += line + "\n"


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    urls: list[str] = []
    monkeypatch.setattr(server_module, "open_url_in_browser", lambda url: urls.append(url) or True)
    # Should a second server start after all, it must not block the test.
    monkeypatch.setattr(server_module, "create_server", lambda *_a, **_k: pytest.fail("started"))
    return urls


def gui(tmp_path: Path, base_url: str, *args: str) -> tuple[int, str]:
    home = tmp_path / "second"
    ui = Screen()
    code = app._gui_command(
        ["--port", base_url.rsplit(":", 1)[1], *args],
        cfg={"videos_dir": str(home / "v"), "music_dir": str(home / "m")},
        paths=AppPaths(home, home / "config.json", home / "logs", home / "archives"),
        app_name="x",
        portable_dir=None,
        ui=ui,  # type: ignore[arg-type]
    )
    return code, ui.text


def test_a_running_gui_is_opened(web_server: Any, tmp_path: Path, opened: list[str]) -> None:  # noqa: F811
    base, _state = web_server
    code, said = gui(tmp_path, base)
    assert code == 0
    assert opened == [base + "/"]
    assert "already running" in said
    assert "stopped" not in said


def test_phone_access_cannot_be_added_to_it(
    web_server: Any,  # noqa: F811
    tmp_path: Path,
    opened: list[str],
) -> None:
    code, said = gui(tmp_path, web_server[0], "--lan")
    assert code == 1
    assert opened == []
    assert "without phone access" in said
    assert "PIN" not in said


def test_a_pin_that_does_not_apply_is_not_shown(
    lan_server: Any,  # noqa: F811
    tmp_path: Path,
    opened: list[str],
) -> None:
    code, said = gui(tmp_path, lan_server[0], "--lan", "--pin", "111222")
    assert code == 0
    assert len(opened) == 1
    assert "111222" not in said
    assert "--pin" in said


def test_no_browser_is_respected(web_server: Any, tmp_path: Path, opened: list[str]) -> None:  # noqa: F811
    assert gui(tmp_path, web_server[0], "--no-browser")[0] == 0
    assert opened == []

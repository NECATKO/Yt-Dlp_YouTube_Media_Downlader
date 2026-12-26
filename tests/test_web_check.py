"""The Web GUI's "Check URL": what a link holds, without a download."""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.test_web_gui import _request, web_server  # noqa: F401
from ytdlp_app.web import check as check_module

CHANNEL_ID = "UCuAXFkgsw1L7xaCfnd5JJOw"
CHANNEL = "https://www.youtube.com/@Handle"
SHORT = {"id": "ccccccccccc", "url": "https://www.youtube.com/shorts/ccccccccccc"}
WHOLE = {
    "title": "Handle",
    "channel": "Handle",
    "channel_id": CHANNEL_ID,
    "entries": [
        {"title": "Videos", "entries": [{"id": "aaaaaaaaaaa"}, {"id": "bbbbbbbbbbb"}]},
        {"title": "Shorts", "entries": [SHORT]},
    ],
}
VIDEO = {"title": "Clip", "channel": "Handle", "duration_string": "3:07"}


class Site:
    """Stands in for yt-dlp behind run_capture."""

    def __init__(self) -> None:
        self.info: dict[str, Any] = WHOLE
        self.error = ""
        self.cmds: list[list[str]] = []

    def __call__(self, cmd: list[str], **_more: Any) -> tuple[int, str, str]:
        self.cmds.append(cmd)
        return (1, "", self.error) if self.error else (0, json.dumps(self.info), "")


@pytest.fixture
def site(monkeypatch: pytest.MonkeyPatch) -> Site:
    fake = Site()
    monkeypatch.setattr(check_module, "run_capture", fake)
    monkeypatch.setattr(check_module, "yt_dlp_available", lambda: True)
    return fake


@pytest.fixture
def ask(web_server: Any, site: Site) -> Any:  # noqa: F811
    base, state = web_server

    def send(url: str, **more: Any) -> tuple[int, dict[str, Any]]:
        code, _, body = _request(
            base,
            "/api/check-url",
            method="POST",
            token=state.session_token,
            json_body={"url": url, **more},
        )
        assert state.jobs.list_jobs() == []
        return code, json.loads(body)

    send.state = state  # type: ignore[attr-defined]
    return send


def test_a_channel_counts_all_tabs_and_names_the_shorts(ask: Any) -> None:
    code, found = ask(CHANNEL, mode="mp4", playlist_all=True)
    assert code == 200
    assert found == {
        "title": "Handle",
        "channel": "",
        "detail": "Videos found: 3 (Shorts among them: 1)",
        "note": "",
        "items": [
            {"id": ident, "title": "", "duration": None, "short": short, "done": []}
            for ident, short in (("a" * 11, False), ("b" * 11, False), ("c" * 11, True))
        ],
        "tab": False,
    }


def test_a_list_offers_its_videos_without_the_entire_list_box(ask: Any) -> None:
    code, found = ask(CHANNEL, mode="mp4")
    assert (code, len(found["items"]), found["note"]) == (200, 3, "")


def test_gif_mode_offers_nothing_to_pick_and_says_why(ask: Any) -> None:
    code, found = ask(CHANNEL, mode="gif")
    assert (code, found["items"]) == (200, [])
    assert "one video" in found["note"]


def test_what_each_mode_already_downloaded_is_marked(ask: Any) -> None:
    archives = ask.state.paths.archives_dir
    archives.mkdir(exist_ok=True)
    (archives / f"channel_{CHANNEL_ID}_mp3.txt").write_text("youtube bbbbbbbbbbb\n")
    items = ask(CHANNEL, mode="mp4")[1]["items"]
    assert [(i["id"][0], i["done"]) for i in items] == [("a", []), ("b", ["mp3"]), ("c", [])]


def test_archive_mode_checks_the_whole_channel_of_a_tab(ask: Any, site: Site) -> None:
    _code, found = ask(CHANNEL + "/videos", mode="archive", playlist_all=True)
    assert CHANNEL in site.cmds[0]
    assert CHANNEL in found["note"]
    assert found["tab"] is True


def test_a_video_in_a_playlist_is_one_video_unless_the_list_is_wanted(ask: Any, site: Site) -> None:
    site.info = VIDEO
    url = "https://www.youtube.com/watch?v=aaaaaaaaaaa&list=PLabc"
    _code, found = ask(url, mode="mp4")
    assert "--no-playlist" in site.cmds[0]
    assert (found["channel"], found["detail"]) == ("Handle", "One video · 3:07")
    site.info = WHOLE
    _code, found = ask(url, mode="mp4", playlist_all=True)
    assert "--yes-playlist" in site.cmds[1]
    assert "3" in found["detail"]


@pytest.mark.parametrize(
    ("error", "said"),
    [
        ("ERROR: [youtube] aaaaaaaaaaa: Private video. Sign in", "private"),
        ("ERROR: unable to download: HTTP Error 429: Too Many Requests", "blocking"),
    ],
)
def test_a_link_that_cannot_be_read_says_why(ask: Any, site: Site, error: str, said: str) -> None:
    site.error = error
    code, answer = ask(CHANNEL, mode="mp4")
    assert code == 400
    assert said in answer["error"].lower()


def test_an_invalid_link_or_mode_asks_nothing(ask: Any, site: Site) -> None:
    assert ask("not a link")[0] == 400
    assert ask(CHANNEL, mode="exe")[0] == 400
    assert site.cmds == []


def test_only_one_check_runs_at_a_time(ask: Any, site: Site) -> None:
    with ask.state.check_lock:
        assert ask(CHANNEL)[0] == 409
    assert site.cmds == []
    assert ask(CHANNEL)[0] == 200


def test_remote_clients_may_not_check_private_addresses(
    ask: Any, site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ytdlp_app.web import server as server_module  # noqa: PLC0415

    monkeypatch.setattr(server_module._RequestHandler, "_is_local_client", lambda _s: False)
    monkeypatch.setattr(server_module._RequestHandler, "_require_auth", lambda _s: True)
    assert ask("http://127.0.0.1:9/x")[0] == 403
    assert site.cmds == []

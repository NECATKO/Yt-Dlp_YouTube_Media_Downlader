"""The page's download form and result cards, run under Node (see webapp.js)."""

from __future__ import annotations

import re

from tests.test_web_reconnect import APP_JS, play
from tests.test_web_reconnect import pytestmark as needs_node
from ytdlp_app.settings import ALLOWED_MAX_HEIGHTS

pytestmark = needs_node


def test_every_pasted_link_becomes_a_download() -> None:
    seen = play("severalLinks")
    assert [post["url"] for post in seen["posts"]] == ["https://a/1", "https://a/2", "https://a/3"]
    assert {post["mode"] for post in seen["posts"]} == {"mp4"}
    assert seen["box"] == ""
    # The first one runs; the others wait behind it.
    assert seen["open"] == ["job1"]


def test_a_refused_link_stays_with_its_reason() -> None:
    seen = play("refusedLink")
    assert seen["box"] == "https://bad/<2>"
    assert "https://bad/&lt;2&gt;" in seen["refused"]
    assert "It is a whole list" in seen["refused"]
    assert seen["hidden"] is False
    assert seen["open"] == ["job1"]
    assert seen["hiddenAfterNextTry"] is True


def test_check_url_says_what_the_links_hold_and_downloads_nothing() -> None:
    seen = play("checkUrl")
    assert seen["posts"] == [
        {"path": "/api/check-url", "url": url, "mode": "mp4", "playlist_all": False}
        for url in ("https://a/1", "https://bad/2")
    ]
    assert "&lt;Chan&gt;" in seen["html"]
    assert "Videos found: 25" in seen["html"]
    assert "Private video" in seen["html"]
    assert seen["hidden"] is False
    assert seen["box"] == "https://a/1\nhttps://bad/2"
    assert (seen["disabled"], seen["label"], seen["open"]) == (False, "Check URL", [])


def test_videos_can_be_picked_from_a_checked_list() -> None:
    assert play("pick") == {
        "label": "Download 3 videos",  # the one already downloaded is left out
        "one": "Download 1 video",
        "otherMode": "Download 2 videos",
        "closed": True,
        "doneDisabled": True,
        "shortsShown": 1,
        "asked": [
            {"playlist_all": True, "only": ["v1"]},
            {"playlist_all": True, "only": None},  # everything: the plain whole list
        ],
        "emptyDisabled": True,
        "usableAgain": True,
    }


def test_a_second_press_while_sending_asks_for_nothing_twice() -> None:
    assert play("doubleSubmit") == {"posts": 1, "disabledAfter": False}


def test_enter_starts_the_download_and_shift_enter_does_not() -> None:
    assert play("enterKey") == {"submitted": 1, "prevented": [True, False]}


def test_the_last_choices_are_remembered() -> None:
    seen = play("remember")
    assert seen["saved"] == {"mode": "mp4", "profile": "quality", "container": "mp4"}
    assert seen["post"]["mp4_profile"] == "quality"
    assert seen["post"]["container"] == "mp4"
    assert seen["containerHidden"] is False


def test_a_remembered_mode_is_shown_and_used() -> None:
    assert play("rememberMode") == {"mode": "mp3", "audioHidden": False, "videoHidden": True}


def test_the_whole_list_box_is_never_remembered() -> None:
    assert play("wholeListNotRemembered") == {"playlist_all": False}


def test_a_damaged_memory_is_ignored() -> None:
    assert play("damagedMemory") == {"mode": "mp4", "profile": "compatibility"}


def test_a_finished_file_gets_a_card() -> None:
    seen = play("resultCard")
    assert "&lt;b&gt;.mp4" in seen["html"]
    assert "<b>" not in seen["html"]
    assert "/api/jobs/a/files/0?download=1" in seen["html"]
    assert "2.0 MB" in seen["html"]
    assert "<img" not in seen["html"]
    assert "3 more" in seen["html"]
    assert seen["posts"] == ["/api/jobs/a/files/0/reveal"]


def test_a_gif_is_still_shown_as_a_picture() -> None:
    assert '<img src="/api/gifs/x.gif"' in play("gifCard")["html"]


def test_open_folder_is_only_for_this_computer() -> None:
    assert play("localOnly") == {"here": True, "phone": False}
    css = (APP_JS.parent / "style.css").read_text(encoding="utf-8")
    assert "body:not(.local-client) .local-only" in css


def test_retry_starts_the_job_again_and_follows_it() -> None:
    assert play("retry") == {
        "offered": [False, True, False],
        "posts": ["/api/jobs/a/retry"],
        "open": ["job1"],
    }


def test_the_oldest_waiting_job_is_followed_when_none_runs() -> None:
    # Between two jobs of a line, the next one is still "queued".
    assert play("between") == {"open": ["b"]}


def test_a_result_picked_from_the_history_stays_while_another_job_runs() -> None:
    assert play("pinned") == {"looking": [], "after": ["b"]}


def test_hidden_parts_are_hidden_whatever_their_layout() -> None:
    # A class that sets "display" (.btn, .field, .job-summary) beats the browser's own rule.
    css = (APP_JS.parent / "style.css").read_text(encoding="utf-8")
    assert re.search(r"^\[hidden\] \{ display: none !important; \}$", css, re.MULTILINE)


def test_the_page_offers_every_resolution() -> None:
    html = (APP_JS.parent / "index.html").read_text(encoding="utf-8")
    select = html.split('id="set-video-max-height"', 1)[1].split("</select>", 1)[0]
    offered = re.findall(r'<option value="(\d*)"', select)
    assert offered == ["", *map(str, ALLOWED_MAX_HEIGHTS)]
    assert 720 in ALLOWED_MAX_HEIGHTS

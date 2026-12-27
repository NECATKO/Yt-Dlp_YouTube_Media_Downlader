"""The live job panel finds its way back after the connection drops (a phone that slept).

Runs the page's own app.js under Node, with the browser parts replaced (tests/webapp.js).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

NODE = shutil.which("node")
HERE = Path(__file__).resolve().parent
APP_JS = HERE.parent / "ytdlp_app" / "web" / "static" / "app.js"

pytestmark = pytest.mark.skipif(
    NODE is None and os.environ.get("YTDLP_REQUIRE_ENGINE") != "1",
    reason="Node.js is needed to run the page's script",
)


def play(scenario: str) -> dict[str, Any]:
    assert NODE is not None, "Node.js is needed to run the page's script"
    done = subprocess.run(
        [NODE, str(HERE / "webapp.js"), str(APP_JS), scenario],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    result: dict[str, Any] = json.loads(done.stdout)
    return result


def test_a_dropped_connection_is_reopened_for_the_same_job() -> None:
    seen = play("drop")
    assert seen["open"] == ["a"]
    assert seen["percent"] == "80%"
    assert "reconnecting" in seen["said"].lower()


def test_it_keeps_trying_until_the_network_is_back() -> None:
    assert play("outage") == {"during": [], "open": ["a"]}


def test_a_job_that_ended_meanwhile_shows_its_end_and_is_left_alone() -> None:
    assert play("finishedMeanwhile") == {"badge": "completed", "open": [], "reopened": 0}


def test_waking_up_replaces_a_connection_that_may_be_dead() -> None:
    assert play("wake") == {"opened": 1, "open": ["a"]}


def test_a_job_a_restarted_server_does_not_know_is_not_retried_for_ever() -> None:
    seen = play("restarted")
    assert seen["reopened"] == 0
    assert "no longer" in seen["stage"]


def test_the_running_job_is_followed_not_the_newest_in_line() -> None:
    assert play("queue") == {"open": ["a"]}


def test_a_waiting_job_that_starts_changes_its_badge() -> None:
    assert play("turn") == {"badge": "running"}


def test_a_marked_time_rounds_over_to_the_next_second() -> None:
    assert play("markTrim")["marked"] == [
        "00:13.0",
        "01:00.0",
        "01:00:00.0",
        "00:12.9",
        "00:12",
        "00:12",
    ]


def test_the_saved_custom_gif_values_start_both_forms() -> None:
    seen = play("savedCustomGif")
    assert seen["start"] == {"url": [24, ""], "local": [24, ""]}
    assert seen["url"] == ["30", ""]
    assert seen["local"] == [10, 320]


def test_saving_one_settings_form_keeps_unsaved_changes_in_the_other() -> None:
    assert play("twoSettingsForms") == {
        "folder": "/unsaved",
        "topic": "unsaved-topic",
        "saved": "/saved",
    }

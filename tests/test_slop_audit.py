"""Regressions from the 2026-12 audit (YTDLP-123 to YTDLP-143).

The ones in the page's script are in test_web_reconnect.py.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path
from typing import Any

import pytest

import ytdlp_app.web.server as server_module
from tests.test_phone_access import _http, lan_server  # noqa: F401 (fixture)
from tests.test_session_archive import ScriptedUI
from tests.test_web_gui import _request, web_server  # noqa: F401 (fixture)
from ytdlp_app import app
from ytdlp_app import gif as gif_module
from ytdlp_app import shortcut as shortcut_module
from ytdlp_app.config import ensure_dirs_interactive, normalize_user_path
from ytdlp_app.exceptions import ValidationError
from ytdlp_app.exec import run_cmd_tee
from ytdlp_app.gif import GifOptions, convert_video_to_gif, looks_like_local_video
from ytdlp_app.i18n import t
from ytdlp_app.models import AppPaths, UserConfig
from ytdlp_app.playlist import is_video_id
from ytdlp_app.run_notes import reason_in_text
from ytdlp_app.session import InteractiveSession
from ytdlp_app.settings import AppSettings, SettingsIssue
from ytdlp_app.web.jobs import JobManager
from ytdlp_app.web.server import WebAppState, create_server, gui_url, serve_web_gui

ROOT = Path(__file__).resolve().parent.parent
HUGE = 10**400


def _state(tmp_path: Path, **more: Any) -> WebAppState:
    return WebAppState(
        paths=AppPaths(
            tmp_path, tmp_path / "config.json", tmp_path / "logs", tmp_path / "archives"
        ),
        cfg={},
        user_config=UserConfig("x", tmp_path / "v", tmp_path / "m"),
        settings=AppSettings(),
        **more,
    )


# -- YTDLP-123: shared address space ----------


@pytest.mark.parametrize(
    ("address", "blocked"),
    [
        ("100.64.0.1", True),
        ("100.127.255.254", True),
        ("::ffff:100.64.0.1", True),
        ("::ffff:100.127.255.254", True),
        ("100.63.255.255", False),
        ("100.128.0.1", False),
        ("::ffff:100.128.0.1", False),
    ],
)
def test_shared_address_space_is_a_blocked_target(
    monkeypatch: pytest.MonkeyPatch, address: str, blocked: bool
) -> None:
    monkeypatch.setattr(
        server_module.socket, "getaddrinfo", lambda *_a, **_k: [(2, 1, 6, "", (address, 0))]
    )
    assert server_module._blocked_remote_target("https://example.com/x") is blocked


# -- YTDLP-124, YTDLP-134: the PIN ----------


@pytest.mark.parametrize("pin", ["şifre", "\ud800"], ids=["letters", "lone surrogate"])
def test_a_non_ascii_pin_is_a_counted_failure(
    monkeypatch: pytest.MonkeyPatch,
    lan_server: Any,  # noqa: F811
    pin: str,
) -> None:
    base, state = lan_server
    monkeypatch.setattr(server_module._RequestHandler, "_client_ip", lambda _s: "192.168.1.77")
    for _ in range(10):
        assert _http(f"{base}/api/auth/pin", method="POST", json_body={"pin": pin})[0] == 401
    assert len(state.failed_pins["192.168.1.77"]) == 10
    assert _http(f"{base}/api/auth/pin", method="POST", json_body={"pin": pin})[0] == 429


def test_a_non_ascii_token_or_cookie_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    lan_server: Any,  # noqa: F811
) -> None:
    base, _state = lan_server
    assert _request(base, "/api/settings", method="POST", token="é", json_body={})[0] == 403
    monkeypatch.setattr(server_module._RequestHandler, "_client_ip", lambda _s: "192.168.1.77")
    # Quoted: the cookie parser takes "\351" for the character é.
    cookie = {"Cookie": 'ytdlp_auth="\\351"'}
    assert _http(f"{base}/api/status", headers=cookie)[0] == 401


def test_pins_tried_at_once_do_not_slip_past_the_limit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state = _state(tmp_path, access_pin="654321")
    compared: list[str] = []
    real = server_module._same_secret

    def slow(supplied: str, expected: str) -> bool:
        compared.append(supplied)
        threading.Event().wait(0.002)  # invites the other threads in
        return real(supplied, expected)

    monkeypatch.setattr(server_module, "_same_secret", slow)
    gate = threading.Barrier(30)

    def attempt() -> None:
        gate.wait()
        state.try_pin("192.168.1.77", "000000")

    threads = [threading.Thread(target=attempt) for _ in range(30)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(compared) == 10


# -- YTDLP-125: huge whole numbers ----------


@pytest.mark.parametrize(
    ("section", "key"),
    [
        ("download", "concurrent_fragments"),
        ("download", "retries"),
        ("download", "fragment_retries"),
        ("download", "rate_limit"),
        ("archive", "sleep_interval"),
        ("gif", "fps"),
    ],
)
@pytest.mark.parametrize("value", [HUGE, -HUGE], ids=["huge", "-huge"])
def test_a_huge_number_falls_back_to_the_default(section: str, key: str, value: int) -> None:
    issues: list[SettingsIssue] = []
    settings = AppSettings.from_dict(json.loads(json.dumps({section: {key: value}})), issues)
    assert [issue.field for issue in issues] == [f"{section}.{key}"]
    assert settings == AppSettings()


# -- YTDLP-126: musl ----------


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or not shutil.which("bash"), reason="the Linux installer"
)
@pytest.mark.parametrize(
    ("ldd", "refused"),
    [
        ("echo 'musl libc (x86_64)' >&2; exit 1", True),
        ("echo 'ldd (GNU libc) 2.39'", False),
        ("exit 1", False),
    ],
)
def test_the_installer_recognises_musl(tmp_path: Path, ldd: str, refused: bool) -> None:
    fake = tmp_path / "ldd"
    fake.write_text(f"#!/bin/bash\n{ldd}\n", encoding="utf-8")
    fake.chmod(0o755)
    source = (ROOT / "install.sh").read_text(encoding="utf-8")
    start = source.index("linux_platform_key() {")
    function = source[start : source.index("\n}\n", start) + 3]
    done = subprocess.run(
        [
            "bash",
            "-c",
            'set -euo pipefail\ndie() { echo "$*" >&2; exit 1; }\nuname() { echo x86_64; }\n'
            f"{function}linux_platform_key",
        ],
        env={**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert ("musl-based" in done.stderr) is refused
    assert done.returncode == (1 if refused else 0)
    assert done.stdout.strip() == ("" if refused else "linux-x86_64")


# -- YTDLP-127: IPv6 ----------


def _has_ipv6() -> bool:
    try:
        with socket.socket(socket.AF_INET6) as probe:
            probe.bind(("::1", 0))
    except OSError:
        return False
    return True


@pytest.mark.skipif(not _has_ipv6(), reason="no IPv6 on this machine")
@pytest.mark.parametrize(("host", "clients"), [("::1", ["::1"]), ("::", ["::1", "127.0.0.1"])])
def test_an_ipv6_host_is_served(tmp_path: Path, host: str, clients: list[str]) -> None:
    server = create_server(_state(tmp_path), host=host, port=0)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    try:
        assert server.address_family == socket.AF_INET6
        port = int(server.server_address[1])
        for client in clients:
            # Local clients need no PIN, also when IPv4 arrives as ::ffff:127.0.0.1.
            with urllib.request.urlopen(f"{gui_url(client, port)}api/status", timeout=5) as resp:
                assert resp.status == 200
            assert server_module.is_gui_running(client, port, timeout=5)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_ipv4_hosts_are_bound_as_before(tmp_path: Path) -> None:
    server = create_server(_state(tmp_path), host="127.0.0.1", port=0)
    server.server_close()
    assert server.address_family == socket.AF_INET
    assert gui_url("127.0.0.1", 1) == "http://127.0.0.1:1/"
    assert gui_url("localhost", 1) == "http://localhost:1/"
    assert gui_url("::1", 1) == "http://[::1]:1/"


# -- YTDLP-128, YTDLP-133: saving the settings ----------


def _save(base: str, state: WebAppState, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    code, _, raw = _request(
        base, "/api/settings", method="POST", token=state.session_token, json_body=body
    )
    return code, json.loads(raw)


def test_an_invalid_value_keeps_the_saved_one(web_server: Any) -> None:  # noqa: F811
    base, state = web_server
    first = {
        "audio": {"audio_format": "opus"},
        "download": {"proxy": "http://user:hunter2@proxy.example:1", "retries": 7},
        "gif": {"fps": 20},
    }
    assert _save(base, state, {"settings": first})[1]["issues"] == []

    code, answer = _save(
        base,
        state,
        {
            "settings": {
                "audio": {"audio_format": "exe", "audio_quality": 5},
                "download": {"proxy": "not a proxy", "retries": -1},
                "gif": {"fps": HUGE},
            }
        },
    )

    assert code == 200
    assert {issue["field"] for issue in answer["issues"]} == {
        "audio.audio_format",
        "download.proxy",
        "download.retries",
        "gif.fps",
    }
    assert "hunter2" not in json.dumps(answer["issues"])
    on_disk = json.loads(state.paths.config_file.read_text(encoding="utf-8"))["settings"]
    for settings in (state.settings.to_dict(), on_disk):
        assert settings["audio"]["audio_format"] == "opus"
        assert settings["audio"]["audio_quality"] == 5  # the valid value beside it is saved
        assert settings["download"]["proxy"] == "http://user:hunter2@proxy.example:1"
        assert settings["download"]["retries"] == "7"
        assert settings["gif"]["fps"] == 20


def test_a_failed_save_changes_nothing_in_memory(
    monkeypatch: pytest.MonkeyPatch,
    web_server: Any,  # noqa: F811
    tmp_path: Path,
) -> None:
    base, state = web_server
    cfg, config, settings = dict(state.cfg), state.user_config, state.settings

    def full_disk(*_a: Any, **_k: Any) -> None:
        raise OSError("No space left on device")

    monkeypatch.setattr("ytdlp_app.config.atomic_write_text", full_disk)
    body = {
        "folders": {"videos_dir": str(tmp_path / "Other")},
        "settings": {"audio": {"audio_format": "opus"}},
    }
    assert _save(base, state, body)[0] == 500
    assert state.cfg == cfg
    assert state.user_config is config
    assert state.settings is settings


# -- YTDLP-129: "~name" of an unknown account ----------


@pytest.fixture
def unknown_home(monkeypatch: pytest.MonkeyPatch) -> str:
    """Windows guesses a folder for some unknown names, so the refusal is played."""
    real = Path.expanduser

    def expanduser(path: Path) -> Path:
        if str(path).startswith("~nosuchuser"):
            raise RuntimeError("Could not determine home directory.")
        return real(path)

    monkeypatch.setattr(Path, "expanduser", expanduser)
    return "~nosuchuser/clip.mp4"


def test_an_unknown_home_folder_is_a_validation_error(unknown_home: str) -> None:
    assert looks_like_local_video(unknown_home) is None
    with pytest.raises(ValidationError, match="home folder"):
        gif_module.validate_local_video(unknown_home)
    with pytest.raises(ValidationError, match="home folder"):
        normalize_user_path(unknown_home)


def test_an_unknown_home_folder_in_the_config_is_asked_again(
    monkeypatch: pytest.MonkeyPatch, unknown_home: str, tmp_path: Path
) -> None:
    answers = iter([unknown_home, str(tmp_path / "V"), ""])
    ui = ScriptedUI([])
    monkeypatch.setattr(ui, "ask_text", lambda *_a, **_k: next(answers), raising=False)
    videos, music, _cfg = ensure_dirs_interactive(
        ui,  # type: ignore[arg-type]
        {"videos_dir": unknown_home, "music_dir": str(tmp_path / "M")},
        config_file=tmp_path / "config.json",
        app_name="x",
    )
    # The blank answer is for the music folder: it keeps the configured one.
    assert (videos, music) == (tmp_path / "V", tmp_path / "M")


def test_an_unknown_home_folder_is_refused_by_the_web_gui(
    unknown_home: str,
    web_server: Any,  # noqa: F811
) -> None:
    base, state = web_server
    before = state.user_config
    assert _save(base, state, {"folders": {"videos_dir": unknown_home}})[0] == 400
    assert state.user_config is before


# -- YTDLP-130: NUL in a path ----------


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", "/static/a%00.js"), ("GET", "/api/gifs/a%00.gif"), ("DELETE", "/api/gifs/a%00.gif")],
)
def test_a_nul_byte_in_a_path_is_a_bad_request(
    web_server: Any,  # noqa: F811
    method: str,
    path: str,
) -> None:
    base, state = web_server
    assert _request(base, path, method=method, token=state.session_token)[0] == 400


# -- YTDLP-135: finished worker threads ----------


def test_finished_worker_threads_are_let_go(tmp_path: Path) -> None:
    manager = JobManager()
    for number in range(5):
        job = manager._create_job("download", "mp4", f"https://a/{number}", None)
        manager._spawn(job.id, lambda: None, None)
        manager._threads[job.id].join(5)
    assert list(manager._threads) == [job.id]
    assert manager.wait_for_jobs(5)


# -- YTDLP-136: "stopped" ----------


@pytest.mark.parametrize("reused", [True, False])
def test_the_prompt_says_stopped_only_of_its_own_server(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reused: bool
) -> None:
    monkeypatch.setattr(server_module, "is_gui_running", lambda *_a, **_k: reused)
    monkeypatch.setattr(server_module, "open_url_in_browser", lambda _url: True)

    class Server:
        server_address = ("127.0.0.1", 8765)

        def serve_forever(self, **_k: Any) -> None: ...
        def shutdown(self) -> None: ...
        def server_close(self) -> None: ...

    monkeypatch.setattr(server_module, "create_server", lambda *_a, **_k: Server())
    said: list[str] = []
    ui = ScriptedUI([])
    monkeypatch.setattr(ui, "print", lambda line="", **_k: said.append(line), raising=False)
    session = InteractiveSession(
        ui,  # type: ignore[arg-type]
        UserConfig("x", tmp_path / "v", tmp_path / "m"),
        AppPaths(tmp_path, tmp_path / "config.json", tmp_path / "logs", tmp_path / "archives"),
    )

    session._launch_web_gui()

    assert any("8765" in line for line in said)
    assert any(t("web_stopped") in line for line in said) is not reused


def test_a_reused_server_is_marked(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(server_module, "is_gui_running", lambda *_a, **_k: True)
    state = _state(tmp_path)
    assert serve_web_gui(state, host="::1", open_browser=False) == 0
    assert state.reused_running


# -- YTDLP-137, YTDLP-138: how the program ends ----------


@pytest.fixture
def data_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(app, "_portable_app_dir", lambda: None)
    monkeypatch.setattr(app, "_resolve_app_dir", lambda: tmp_path / "data")
    return tmp_path / "data"


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("PowerShell shortcut creation failed"),
        subprocess.TimeoutExpired("powershell.exe", 30),
        PermissionError("denied"),
    ],
)
def test_a_shortcut_that_cannot_be_made_is_explained(
    monkeypatch: pytest.MonkeyPatch,
    data_home: Path,
    capsys: pytest.CaptureFixture[str],
    error: Exception,
) -> None:
    def fail(_folder: Path) -> Path:
        raise error

    monkeypatch.setattr(shortcut_module, "create_desktop_shortcut", fail)
    assert app.run(["shortcut"]) == 1
    assert str(error) in capsys.readouterr().out
    assert not list(data_home.rglob("crash_*.log"))


def test_ctrl_c_before_the_prompt_ends_with_130(
    monkeypatch: pytest.MonkeyPatch, data_home: Path
) -> None:
    def interrupt(*_a: Any, **_k: Any) -> Any:
        raise KeyboardInterrupt

    monkeypatch.setattr(app, "ensure_dirs_interactive", interrupt)
    assert app.run([]) == 130


# -- YTDLP-139, YTDLP-140: reading ids and messages ----------


def test_an_id_with_a_newline_is_no_id() -> None:
    from ytdlp_app.playlist import _CHANNEL_ID_PATTERN  # noqa: PLC0415

    assert is_video_id("dQw4w9WgXcQ")
    assert not is_video_id("dQw4w9WgXcQ\n")
    assert _CHANNEL_ID_PATTERN.match("UC" + "a" * 22)
    assert not _CHANNEL_ID_PATTERN.match("UC" + "a" * 22 + "\n")


@pytest.mark.parametrize("lead", ["", "Video unavailable. "])
def test_a_region_block_is_named_for_a_single_video(lead: str) -> None:
    line = (
        f"ERROR: [youtube] dQw4w9WgXcQ: {lead}The uploader has not made this video "
        "available in your country"
    )
    assert t("error_region_blocked") in reason_in_text(line)


# -- YTDLP-142: who may read a GIF ----------


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
@pytest.mark.parametrize(("umask", "mode"), [(0o022, 0o644), (0o077, 0o600)])
def test_a_gif_has_the_permissions_of_any_new_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, umask: int, mode: int
) -> None:
    source = tmp_path / "clip.mp4"
    source.write_bytes(b"video")
    monkeypatch.setattr(gif_module, "ffmpeg_available", lambda: True)
    monkeypatch.setattr(gif_module, "probe_video", lambda _path: None)

    def ffmpeg(cmd: list[str], _log: Path | None, **_k: Any) -> int:
        Path(cmd[-1]).write_bytes(b"GIF89a")
        return 0

    before = os.umask(umask)
    try:
        result = convert_video_to_gif(
            source,
            tmp_path,
            GifOptions(),
            runner=ffmpeg,  # type: ignore[arg-type]
        )
    finally:
        os.umask(before)
    assert result.output.read_bytes() == b"GIF89a"
    assert result.output.stat().st_mode & 0o777 == mode


# -- YTDLP-143: line endings in the log ----------


def test_a_line_ending_is_not_doubled_in_the_log(tmp_path: Path) -> None:
    log = tmp_path / "run.log"
    code = "import sys; sys.stdout.buffer.write(b'one\\r\\n50%\\r100%\\r\\ntwo\\n')"
    assert run_cmd_tee([sys.executable, "-c", code], log) == 0
    data = log.read_bytes()
    end = os.linesep.encode()
    assert b"one" + end + b"50%\r100%" + end + b"two" + end in data
    assert b"\r\r\n" not in data

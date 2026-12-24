"""Ending the Web GUI process from outside must not leave ffmpeg or uploads behind."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX signals")

ROOT = Path(__file__).resolve().parent.parent

#: A server with one job running a child process and one uploaded file.
SERVER = """
import sys
from pathlib import Path
from ytdlp_app.exec import run_cmd_tee
from ytdlp_app.models import AppPaths, UserConfig
from ytdlp_app.settings import AppSettings
from ytdlp_app.web.server import WebAppState, serve_web_gui

root = Path(sys.argv[1])
state = WebAppState(
    paths=AppPaths(root, root / "config.json", root / "logs", root / "archives"),
    cfg={},
    user_config=UserConfig("x", root / "videos", root / "music"),
    settings=AppSettings(),
)

def ready(_url):
    state.uploads_dir.mkdir(parents=True)
    (state.uploads_dir / "clip.mp4").write_bytes(b"x")
    job = state.jobs._create_job("local_gif", "gif", "clip")
    child = [sys.executable, "-c",
             "import os, sys, time; from pathlib import Path;"
             "Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(60)",
             str(root / "child.pid")]
    state.jobs._spawn(
        job.id, lambda: run_cmd_tee(child, root / "job.log", cancel=job.cancel), None
    )

serve_web_gui(state, port=0, open_browser=False, on_ready=ready)
"""


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def wait_for_pid(path: Path) -> int:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if path.is_file() and path.read_text():
            return int(path.read_text())
        time.sleep(0.05)
    raise AssertionError("the child never started")


@pytest.mark.parametrize("sig", ["SIGTERM", "SIGHUP"])
def test_a_termination_signal_stops_the_jobs_and_removes_the_uploads(
    tmp_path: Path, sig: str
) -> None:
    number = signal.Signals[sig]
    server = subprocess.Popen(
        [sys.executable, "-c", SERVER, str(tmp_path)],
        cwd=ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        # A test run started under nohup would pass on an ignored SIGHUP.
        preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_DFL),  # noqa: PLW1509
    )
    child = None
    try:
        child = wait_for_pid(tmp_path / "child.pid")

        server.send_signal(number)
        code = server.wait(timeout=20)

        assert code == -number  # still reported as ended by the signal
        assert not alive(child)
        assert not (tmp_path / "cache" / "web_uploads").exists()
    finally:
        if server.poll() is None:
            server.kill()
            server.wait()
        if child is not None and alive(child):
            os.kill(child, signal.SIGKILL)


def test_the_signal_handlers_are_put_back_when_the_server_stops(tmp_path: Path) -> None:
    """Opened from the prompt, the GUI ends and the console program goes on."""
    code = SERVER.replace(
        "serve_web_gui(state, port=0, open_browser=False, on_ready=ready)",
        "import signal, threading\n"
        "import ytdlp_app.web.server as s\n"
        "before = signal.getsignal(signal.SIGTERM)\n"
        "real = s.create_server\n"
        "def create(*a, **k):\n"
        "    server = real(*a, **k)\n"
        "    threading.Timer(0.3, server.shutdown).start()\n"
        "    return server\n"
        "s.create_server = create\n"
        "assert serve_web_gui(state, port=0, open_browser=False) == 0\n"
        "assert signal.getsignal(signal.SIGTERM) is before\n",
    )
    done = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert done.returncode == 0, done.stderr

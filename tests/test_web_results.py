"""What the Web GUI offers once a job ended: its files, the reason it failed, and a retry."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import ytdlp_app.run_notes as run_notes_module
import ytdlp_app.web.jobs as jobs_module
import ytdlp_app.web.server as server_module
from tests.test_phone_access import lan_server  # noqa: F401 (fixture)
from tests.test_web_gui import _request, web_server  # noqa: F401 (fixture)
from ytdlp_app.exec import BAN_RETURN_CODE
from ytdlp_app.models import AppPaths, DownloadMode, ProfileChoice, UserConfig
from ytdlp_app.playlist import PlaylistEntry, PlaylistListing
from ytdlp_app.settings import AppSettings
from ytdlp_app.web.jobs import JobManager

A, B, C = "aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc"
VIDEO_URL = f"https://www.youtube.com/watch?v={A}"
LIST_URL = "https://www.youtube.com/playlist?list=PLabc"


class FakeYtDlp:
    """A run_cmd_tee stand-in: writes files, their archive records and yt-dlp's log lines."""

    def __init__(self) -> None:
        self.rc = 0
        self.lines: list[str] = []
        #: The ids a run downloads.
        self.done: list[str] = []
        self.cmds: list[list[str]] = []

    def __call__(self, cmd: list[str], log_path: Path, **_more: Any) -> int:
        self.cmds.append(cmd)
        with log_path.open("a", encoding="utf-8") as log:
            log.write("\n".join(self.lines) + "\n")
        archive = Path(cmd[cmd.index("--download-archive") + 1])
        folder = Path(cmd[cmd.index("-o") + 1]).parent
        recorded = archive.read_text(encoding="utf-8") if archive.exists() else ""
        for ident in self.done:
            if ident in recorded:
                continue
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"Clip {ident[0]} [{ident}].mp4").write_bytes(ident.encode())
            with archive.open("a", encoding="utf-8") as handle:
                handle.write(f"youtube {ident}\n")
        return self.rc


@pytest.fixture
def ytdlp(monkeypatch: pytest.MonkeyPatch) -> FakeYtDlp:
    for name in ("yt_dlp", "deno", "ffmpeg", "impersonation"):
        monkeypatch.setattr(jobs_module, f"{name}_available", lambda: True)
    monkeypatch.setattr(jobs_module, "ytdlp_version", lambda: "2026.01.01")
    fake = FakeYtDlp()
    monkeypatch.setattr(jobs_module, "run_cmd_tee", fake)
    return fake


def list_of(monkeypatch: pytest.MonkeyPatch, *ids: str) -> None:
    listing = PlaylistListing(
        [PlaylistEntry(n, i, f"Clip {i[0]}", i) for n, i in enumerate(ids, 1)], None
    )
    monkeypatch.setattr(jobs_module, "fetch_listing", lambda *_a: listing)


class Runner:
    """Starts jobs the way the server does and waits for their end."""

    def __init__(self, folder: Path) -> None:
        self.manager = JobManager()
        self.where: dict[str, Any] = {
            "config": UserConfig("x", folder / "v", folder / "m"),
            "paths": AppPaths(folder, folder / "c.json", folder / "logs", folder / "archives"),
            "settings": AppSettings(),
        }

    def ended(self, job_id: str) -> dict[str, Any]:
        assert self.manager.wait_for_jobs(5.0)
        record = self.manager.get_job(job_id)
        assert record is not None
        return record

    def __call__(self, url: str = VIDEO_URL, **more: Any) -> dict[str, Any]:
        asked = {"raw_url": url, "mode": DownloadMode.VIDEO, **self.where, **more}
        return self.ended(self.manager.start_download(**asked).id)


@pytest.fixture
def run(tmp_path: Path) -> Runner:
    return Runner(tmp_path)


def test_a_channel_says_how_many_videos_and_shorts_it_found(
    monkeypatch: pytest.MonkeyPatch, ytdlp: FakeYtDlp, run: Runner
) -> None:
    ids = ["aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc"]
    ytdlp.done = ids
    listing = PlaylistListing(
        [PlaylistEntry(n, i, i, i, is_short=n > 1) for n, i in enumerate(ids, 1)],
        "UCuAXFkgsw1L7xaCfnd5JJOw",
    )
    monkeypatch.setattr(jobs_module, "fetch_listing", lambda *_a: listing)
    job = run("https://www.youtube.com/@Handle", playlist_all=True)
    assert "Videos found: 3 (Shorts among them: 2)" in "\n".join(job["logs"])


def names(job: dict[str, Any]) -> list[str]:
    return [out["filename"] for out in job["output_files"]]


def texts(job: dict[str, Any]) -> list[str]:
    return [line["text"] for line in job["summary"]]


class TestTheFiles:
    def test_a_finished_download_names_its_file(self, ytdlp: FakeYtDlp, run: Runner) -> None:
        ytdlp.done = [A]
        job = run()
        (out,) = job["output_files"]
        assert out["filename"] == f"Clip a [{A}].mp4"
        assert out["kind"] == "media"
        assert out["size_bytes"] == len(A)
        assert Path(out["output"]).is_file()
        assert out["url"] == f"/api/jobs/{job['id']}/files/0"
        assert out["download_url"] == f"/api/jobs/{job['id']}/files/0?download=1"

    def test_a_video_that_was_already_there_is_offered_too(
        self, ytdlp: FakeYtDlp, run: Runner
    ) -> None:
        ytdlp.done = [A]
        run()
        assert names(run()) == [f"Clip a [{A}].mp4"]

    def test_new_files_stand_before_old_ones_in_the_order_of_the_list(
        self, monkeypatch: pytest.MonkeyPatch, ytdlp: FakeYtDlp, run: Runner
    ) -> None:
        list_of(monkeypatch, A, C, B)
        ytdlp.done = [A]
        run(LIST_URL, playlist_all=True)
        ytdlp.done = [A, B, C]
        found = names(run(LIST_URL, playlist_all=True))
        assert [name[5] for name in found] == ["c", "b", "a"]

    def test_files_of_an_interrupted_run_are_offered(
        self, monkeypatch: pytest.MonkeyPatch, ytdlp: FakeYtDlp, run: Runner
    ) -> None:
        list_of(monkeypatch, A, B)
        ytdlp.done, ytdlp.rc = [A], BAN_RETURN_CODE
        job = run(LIST_URL, playlist_all=True)
        assert job["status"] == "banned"
        assert names(job) == [f"Clip a [{A}].mp4"]

    def test_a_long_list_is_cut_short_and_says_so(
        self, monkeypatch: pytest.MonkeyPatch, ytdlp: FakeYtDlp, run: Runner
    ) -> None:
        monkeypatch.setattr(jobs_module, "_MAX_OUTPUT_FILES", 2)
        list_of(monkeypatch, A, B, C)
        ytdlp.done = [A, B, C]
        job = run(LIST_URL, playlist_all=True)
        assert len(job["output_files"]) == 2
        assert job["outputs_left_out"] == 1

    def test_a_failed_download_has_none(self, ytdlp: FakeYtDlp, run: Runner) -> None:
        ytdlp.rc = 1
        assert run()["output_files"] == []


class TestTheReason:
    def test_a_failed_video_says_why(self, ytdlp: FakeYtDlp, run: Runner) -> None:
        ytdlp.rc, ytdlp.lines = 1, [f"ERROR: [youtube] {A}: Private video. Sign in if"]
        job = run()
        assert job["status"] == "failed"
        # Second line: a notification shows no more than the first three.
        assert texts(job)[1] == "Reason: This video is private."

    def test_a_playlist_gives_the_reason_of_an_item_that_failed(
        self, monkeypatch: pytest.MonkeyPatch, ytdlp: FakeYtDlp, run: Runner
    ) -> None:
        list_of(monkeypatch, A, B, C)
        ytdlp.rc, ytdlp.done = 1, [A]
        ytdlp.lines = [
            f"ERROR: [youtube] {B}: unable to download video data: HTTP Error 403: Forbidden",
            # Not a failure, and named with its own reason already.
            f"ERROR: [youtube] {C}: Private video. Sign in if",
        ]
        job = run(LIST_URL, playlist_all=True)
        assert job["status"] == "partial"
        (reason,) = [text for text in texts(job) if "Reason" in text]
        assert B in reason
        assert "403" in reason

    def test_a_successful_run_gives_none(self, ytdlp: FakeYtDlp, run: Runner) -> None:
        ytdlp.done, ytdlp.lines = [A], ["WARNING: HTTP Error 403 for a thumbnail"]
        assert not any("Reason" in text for text in texts(run()))

    @pytest.mark.usefixtures("ytdlp")
    def test_a_gif_whose_video_did_not_come_says_why(
        self, monkeypatch: pytest.MonkeyPatch, run: Runner
    ) -> None:
        def nothing(_cmd: list[str], log_path: Path, **_more: Any) -> int:
            log_path.write_text(f"ERROR: [youtube] {A}: Private video. Sign in if\n")
            return 1

        monkeypatch.setattr(jobs_module, "run_cmd_tee", nothing)
        job = run(mode=DownloadMode.GIF, allow_long_gif=True)
        assert job["status"] == "failed"
        assert "This video is private." in job["error"]

    def test_the_proxy_password_is_not_quoted(self, tmp_path: Path) -> None:
        log = tmp_path / "x.log"
        log.write_text("ERROR: cannot reach http://me:hunter2@proxy.example:3128\n")
        assert "hunter2" not in run_notes_module.failure_reason(log)


class TestRetry:
    def test_it_asks_for_the_same_again(
        self, monkeypatch: pytest.MonkeyPatch, ytdlp: FakeYtDlp, run: Runner
    ) -> None:
        list_of(monkeypatch, A, B)
        ytdlp.rc, ytdlp.done = 1, [A]
        first = run(LIST_URL, playlist_all=True, mp4_profile=ProfileChoice.QUALITY)
        assert first["can_retry"] is True
        ytdlp.rc, ytdlp.done = 0, [B]
        again = run.manager.retry(first["id"], **run.where)
        job = run.ended(again.id)
        assert job["id"] != first["id"]
        assert job["status"] == "completed"
        assert ytdlp.cmds[1] == ytdlp.cmds[0]

    def test_it_uses_the_settings_of_now(self, ytdlp: FakeYtDlp, run: Runner) -> None:
        ytdlp.rc = 1
        first = run()
        settings = AppSettings()
        settings.video.max_height = 720
        run.ended(run.manager.retry(first["id"], **{**run.where, "settings": settings}).id)
        assert not any("height<=?720" in part for part in ytdlp.cmds[0])
        assert any("height<=?720" in part for part in ytdlp.cmds[1])

    def test_a_finished_job_offers_none(self, ytdlp: FakeYtDlp, run: Runner) -> None:
        ytdlp.done = [A]
        assert run()["can_retry"] is False

    def test_a_running_job_offers_none(self) -> None:
        manager = JobManager()
        job = manager._create_job("download", "mp4", VIDEO_URL)
        assert job.to_dict()["can_retry"] is False


def post(base: str, path: str, token: str, **headers: str) -> tuple[int, dict[str, Any]]:
    code, _, body = _request(
        base, path, method="POST", token=token, json_body={}, headers=headers or None
    )
    return code, json.loads(body)


@pytest.fixture
def served(web_server: Any, ytdlp: FakeYtDlp) -> tuple[str, Any, dict[str, Any]]:  # noqa: F811
    """A server whose first job downloaded one file."""
    base, state = web_server
    ytdlp.done = [A]
    job = state.jobs.start_download(
        raw_url=VIDEO_URL,
        mode=DownloadMode.VIDEO,
        config=state.user_config,
        paths=state.paths,
        settings=state.settings,
    )
    assert state.jobs.wait_for_jobs(5.0)
    record = state.jobs.get_job(job.id)
    assert record is not None
    return base, state, record


class TestOverHttp:
    def test_the_file_can_be_saved_and_played(self, served: Any) -> None:
        base, _state, job = served
        (out,) = job["output_files"]
        code, headers, body = _request(base, out["download_url"])
        assert (code, body) == (200, A.encode())
        assert headers["Content-Disposition"].startswith("attachment;")
        assert "Clip%20a" in headers["Content-Disposition"]

        code, headers, body = _request(base, out["url"], headers={"Range": "bytes=0-2"})
        assert (code, body) == (206, b"aaa")
        assert "Content-Disposition" not in headers

    @pytest.mark.parametrize("tail", ["1", "-1", "x", "0/../../c.json", "99999999999"])
    def test_only_files_of_the_job_are_served(self, served: Any, tail: str) -> None:
        base, _state, job = served
        assert _request(base, f"/api/jobs/{job['id']}/files/{tail}")[0] == 404

    def test_an_unknown_job_has_no_files(self, served: Any) -> None:
        assert _request(served[0], "/api/jobs/0123456789ab/files/0")[0] == 404

    def test_a_file_deleted_since_is_gone(self, served: Any) -> None:
        base, _state, job = served
        Path(job["output_files"][0]["output"]).unlink()
        assert _request(base, job["output_files"][0]["url"])[0] == 404

    def test_the_folder_opens(self, monkeypatch: pytest.MonkeyPatch, served: Any) -> None:
        base, state, job = served
        opened: list[Path] = []
        monkeypatch.setattr(server_module, "open_folder", lambda p: opened.append(p) or True)
        code, _ = post(base, f"/api/jobs/{job['id']}/files/0/reveal", state.session_token)
        assert code == 200
        assert opened == [Path(job["output_files"][0]["output"]).parent]

    def test_a_folder_that_cannot_be_opened_is_reported(
        self, monkeypatch: pytest.MonkeyPatch, served: Any
    ) -> None:
        base, state, job = served
        monkeypatch.setattr(server_module, "open_folder", lambda _p: False)
        code, body = post(base, f"/api/jobs/{job['id']}/files/0/reveal", state.session_token)
        assert code == 500
        assert str(Path(job["output_files"][0]["output"]).parent) in body["error"]

    def test_a_phone_opens_no_folder_here(
        self, monkeypatch: pytest.MonkeyPatch, served: Any
    ) -> None:
        base, state, job = served
        monkeypatch.setattr(server_module, "open_folder", lambda _p: pytest.fail("opened"))
        monkeypatch.setattr(server_module._RequestHandler, "_is_local_client", lambda _s: False)
        monkeypatch.setattr(server_module._RequestHandler, "_is_authenticated", lambda _s: True)
        code, _ = post(base, f"/api/jobs/{job['id']}/files/0/reveal", state.session_token)
        assert code == 403

    def test_the_page_is_told_whether_it_runs_on_this_computer(
        self, monkeypatch: pytest.MonkeyPatch, served: Any
    ) -> None:
        base, state, _job = served
        assert json.loads(_request(base, "/api/status")[2])["local_client"] is True
        saved = _request(
            base, "/api/settings", method="POST", token=state.session_token, json_body={}
        )
        assert json.loads(saved[2])["status"]["local_client"] is True
        monkeypatch.setattr(server_module._RequestHandler, "_is_local_client", lambda _s: False)
        monkeypatch.setattr(server_module._RequestHandler, "_is_authenticated", lambda _s: True)
        assert json.loads(_request(base, "/api/status")[2])["local_client"] is False

    def test_a_failed_job_is_retried(self, served: Any, ytdlp: FakeYtDlp) -> None:
        base, state, _job = served
        ytdlp.rc, ytdlp.done = 1, []
        url = f"https://www.youtube.com/watch?v={B}"
        started = _request(
            base,
            "/api/jobs/download",
            method="POST",
            token=state.session_token,
            json_body={"url": url, "mode": "mp3"},
        )
        first = json.loads(started[2])["job"]["id"]
        assert state.jobs.wait_for_jobs(5.0)
        code, body = post(base, f"/api/jobs/{first}/retry", state.session_token)
        assert code == 202
        assert body["job"]["title"] == url
        assert body["job"]["mode"] == "mp3"
        assert state.jobs.wait_for_jobs(5.0)

    def test_a_finished_job_is_not(self, served: Any) -> None:
        base, state, job = served
        assert post(base, f"/api/jobs/{job['id']}/retry", state.session_token)[0] == 409
        assert post(base, "/api/jobs/0123456789ab/retry", state.session_token)[0] == 404

    def test_a_phone_cannot_retry_an_address_it_may_not_ask_for(
        self, monkeypatch: pytest.MonkeyPatch, served: Any, ytdlp: FakeYtDlp
    ) -> None:
        base, state, _job = served
        ytdlp.rc, ytdlp.done = 1, []
        first = state.jobs.start_download(
            raw_url="http://127.0.0.1:9/clip.mp4",
            mode=DownloadMode.VIDEO,
            config=state.user_config,
            paths=state.paths,
            settings=state.settings,
        )
        assert state.jobs.wait_for_jobs(5.0)
        monkeypatch.setattr(server_module._RequestHandler, "_is_local_client", lambda _s: False)
        monkeypatch.setattr(server_module._RequestHandler, "_is_authenticated", lambda _s: True)
        assert post(base, f"/api/jobs/{first.id}/retry", state.session_token)[0] == 403

    def test_the_session_token_is_needed(self, served: Any) -> None:
        base, _state, job = served
        for path in ("retry", "files/0/reveal"):
            assert post(base, f"/api/jobs/{job['id']}/{path}", "")[0] == 403


def test_files_need_the_pin(monkeypatch: pytest.MonkeyPatch, lan_server: Any) -> None:  # noqa: F811
    base, _state = lan_server
    monkeypatch.setattr(server_module._RequestHandler, "_client_ip", lambda _s: "100.127.50.99")
    assert _request(base, "/api/jobs/0123456789ab/files/0")[0] == 401


class TestOpenFolder:
    @pytest.fixture
    def started(self, monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
        calls: list[list[str]] = []
        monkeypatch.setattr(
            server_module.subprocess, "Popen", lambda cmd, **_more: calls.append(cmd)
        )
        monkeypatch.setattr(server_module.shutil, "which", lambda name: f"/bin/{name}")
        monkeypatch.setattr(server_module.sys, "platform", "linux")
        return calls

    def test_linux(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, started: list[list[str]]
    ) -> None:
        monkeypatch.setattr(server_module, "_is_wsl", lambda: False)
        assert server_module.open_folder(tmp_path) is True
        assert started == [["/bin/xdg-open", str(tmp_path)]]

    def test_wsl_uses_the_windows_explorer(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, started: list[list[str]]
    ) -> None:
        monkeypatch.setattr(server_module, "_is_wsl", lambda: True)
        monkeypatch.setattr(
            server_module.subprocess, "check_output", lambda *_a, **_k: "C:\\My Videos\n"
        )
        assert server_module.open_folder(tmp_path) is True
        assert started == [["/bin/explorer.exe", "C:\\My Videos"]]

    def test_nothing_to_open_it_with(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, started: list[list[str]]
    ) -> None:
        monkeypatch.setattr(server_module, "_is_wsl", lambda: False)
        monkeypatch.setattr(server_module.shutil, "which", lambda _name: None)
        assert server_module.open_folder(tmp_path) is False
        assert started == []

    def test_only_a_folder_is_opened(self, tmp_path: Path, started: list[list[str]]) -> None:
        program = tmp_path / "run.bat"
        program.write_text("x")
        assert server_module.open_folder(program) is False
        assert started == []

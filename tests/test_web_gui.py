"""Integration tests for the zero-dependency local Web GUI server and API."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import TYPE_CHECKING, Any

import pytest

from ytdlp_app.models import AppPaths, UserConfig
from ytdlp_app.settings import AppSettings
from ytdlp_app.web.server import WebAppState, create_server

if TYPE_CHECKING:
    from pathlib import Path

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _make_sample_video(dest: Path) -> Path:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=duration=1.0:size=320x240:rate=20",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(dest),
        ],
        check=True,
    )
    return dest


@pytest.fixture
def web_server(tmp_path: Path):
    paths = AppPaths(
        app_dir=tmp_path,
        config_file=tmp_path / "config.json",
        logs_dir=tmp_path / "logs",
        archives_dir=tmp_path / "archives",
    )
    videos = tmp_path / "Videos"
    music = tmp_path / "Music"
    videos.mkdir()
    music.mkdir()
    cfg: dict[str, Any] = {
        "app": "yt-dlp-downloader",
        "videos_dir": str(videos),
        "music_dir": str(music),
    }
    state = WebAppState(
        paths=paths,
        cfg=cfg,
        user_config=UserConfig("yt-dlp-downloader", videos, music),
        settings=AppSettings(),
    )
    server = create_server(state, host="127.0.0.1", port=0)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    host, port = server.server_address[:2]
    base_url = f"http://{host}:{port}"
    try:
        yield base_url, state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        state.cleanup()


def _request(
    base_url: str,
    path: str,
    *,
    method: str = "GET",
    token: str | None = None,
    json_body: dict[str, Any] | None = None,
    raw_body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    hdrs = dict(headers or {})
    if token is not None:
        hdrs["X-Session-Token"] = token
    data = raw_body
    if json_body is not None:
        hdrs["Content-Type"] = "application/json"
        data = json.dumps(json_body).encode("utf-8")
    req = urllib.request.Request(base_url + path, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as err:
        return err.code, dict(err.headers.items()), err.read()


class TestSecurityAndAssets:
    def test_index_injects_session_token_and_static_assets_serve(self, web_server) -> None:
        base_url, state = web_server

        code, _hdrs, body = _request(base_url, "/")
        html = body.decode("utf-8")
        assert code == 200
        assert state.session_token in html
        assert "__SESSION_TOKEN__" not in html

        css_code, _, css = _request(base_url, "/static/style.css")
        js_code, _, js = _request(base_url, "/static/app.js")
        assert css_code == 200 and b"--accent" in css
        assert js_code == 200 and b"SESSION_TOKEN" in js

    def test_mutating_endpoints_require_csrf_token(self, web_server) -> None:
        base_url, _state = web_server

        code, _, body = _request(base_url, "/api/settings", method="POST", json_body={})
        assert code == 403
        assert "token" in json.loads(body)["error"].lower()

        del_code, _, _ = _request(base_url, "/api/gifs/anything.gif", method="DELETE")
        assert del_code == 403

    def test_an_upload_that_ends_early_is_rejected(self, web_server) -> None:
        import http.client  # noqa: PLC0415

        base_url, state = web_server
        parsed = urllib.parse.urlsplit(base_url)
        conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
        try:
            conn.putrequest("POST", "/api/upload")
            conn.putheader("X-Session-Token", state.session_token)
            conn.putheader("X-Filename", "clip.mp4")
            conn.putheader("Content-Length", "100")
            conn.endheaders()
            conn.send(b"x" * 10)
            conn.sock.shutdown(1)  # close the write half: the server sees EOF early
            resp = conn.getresponse()
            assert resp.status == 400
            assert "incomplete" in resp.read().decode("utf-8").lower()
        finally:
            conn.close()

    def test_path_traversal_on_static_and_gifs_is_rejected(self, web_server) -> None:
        base_url, state = web_server

        code1, _, _ = _request(base_url, "/static/%2e%2e/server.py")
        code2, _, _ = _request(base_url, "/api/gifs/%2e%2e%2fconfig.json")
        code3, _, _ = _request(
            base_url, "/api/gifs/%2e%2e%2fconfig.json", method="DELETE", token=state.session_token
        )
        assert code1 in (400, 403, 404)
        assert code2 in (400, 403)
        assert code3 in (400, 403)


class TestStatusSettingsAndAudit:
    def test_status_and_settings_update_roundtrip(self, web_server, tmp_path: Path) -> None:
        base_url, state = web_server

        code, _, body = _request(base_url, "/api/status")
        assert code == 200
        payload = json.loads(body)
        assert "tools" in payload
        assert len(payload["choices"]["gif_presets"]) == 3

        new_vdir = tmp_path / "CustomVideos"
        post_code, _, post_body = _request(
            base_url,
            "/api/settings",
            method="POST",
            token=state.session_token,
            json_body={
                "folders": {"videos_dir": str(new_vdir)},
                "settings": {
                    "audio": {"audio_format": "opus"},
                    "gif": {"fps": 20, "width": 640, "keep_source": True},
                },
            },
        )
        assert post_code == 200
        res = json.loads(post_body)
        assert res["ok"] is True
        assert res["issues"] == []
        assert state.user_config.videos_dir == new_vdir
        assert state.settings.audio.audio_format == "opus"
        assert state.settings.gif.fps == 20
        assert state.settings.gif.width == 640
        assert state.paths.config_file.is_file()

    def test_audit_and_repair_endpoints(self, web_server, tmp_path: Path) -> None:
        base_url, state = web_server
        state.paths.archives_dir.mkdir(parents=True, exist_ok=True)
        archive = state.paths.archives_dir / "single_videos_mp4.txt"
        archive.write_text("youtube gone123\n", encoding="utf-8")
        archive.with_name("single_videos_mp4.files.tsv").write_text(
            f"gone123\t{tmp_path / 'Videos' / 'missing.mp4'}\n", encoding="utf-8"
        )

        (tmp_path / "Videos" / "another.mp4").write_bytes(b"x")

        code, _, body = _request(base_url, "/api/audit")
        assert code == 200
        archives = json.loads(body)["archives"]
        assert len(archives) == 1 and archives[0]["missing"] == 1

        rep_code, _, rep_body = _request(
            base_url, "/api/audit/repair", method="POST", token=state.session_token, json_body={}
        )
        assert rep_code == 200
        repaired = json.loads(rep_body)["repaired"]
        assert repaired[0]["removed"] == 1
        assert "gone123" not in archive.read_text(encoding="utf-8")

    def test_repair_changes_nothing_while_the_download_drive_is_away(
        self, web_server, tmp_path: Path
    ) -> None:
        base_url, state = web_server
        state.paths.archives_dir.mkdir(parents=True, exist_ok=True)
        archive = state.paths.archives_dir / "single_videos_mp4.txt"
        archive.write_text("youtube v1\n", encoding="utf-8")
        archive.with_name("single_videos_mp4.files.tsv").write_text(
            f"v1\t{tmp_path / 'Videos' / 'T [v1].mp4'}\n", encoding="utf-8"
        )
        (tmp_path / "Videos").rmdir()

        _, _, body = _request(base_url, "/api/audit")
        row = json.loads(body)["archives"][0]
        code, _, rep_body = _request(
            base_url, "/api/audit/repair", method="POST", token=state.session_token, json_body={}
        )

        assert (row["missing"], row["unavailable"]) == (0, 1)
        assert code == 200
        assert json.loads(rep_body)["repaired"] == []
        assert archive.read_text(encoding="utf-8") == "youtube v1\n"


@pytest.mark.skipif(not HAS_FFMPEG, reason="requires ffmpeg and ffprobe")
class TestWebLocalGifEndToEnd:
    def test_upload_convert_preview_gallery_and_delete(self, web_server, tmp_path: Path) -> None:
        base_url, state = web_server
        sample = _make_sample_video(tmp_path / "my clip.mp4")

        # 1) Stream binary upload
        up_code, _, up_body = _request(
            base_url,
            "/api/upload",
            method="POST",
            token=state.session_token,
            raw_body=sample.read_bytes(),
            headers={"X-Filename": urllib.parse.quote("my clip.mp4")},
        )
        assert up_code == 200
        uploaded = json.loads(up_body)
        assert uploaded["info"]["width"] == 320
        assert uploaded["preview_url"].startswith("/api/preview/")

        # Range request on preview video works (206 Partial Content)
        r_code, r_hdrs, r_bytes = _request(
            base_url, uploaded["preview_url"], headers={"Range": "bytes=0-15"}
        )
        assert r_code == 206
        assert len(r_bytes) == 16
        assert "Content-Range" in r_hdrs

        # 2) Start local GIF conversion job
        job_code, _, job_body = _request(
            base_url,
            "/api/jobs/local-gif",
            method="POST",
            token=state.session_token,
            json_body={
                "upload_id": uploaded["upload_id"],
                "gif": {"preset": "custom", "fps": 10, "width": 200, "start": "0.1", "end": "0.7"},
            },
        )
        assert job_code == 202
        job_id = json.loads(job_body)["job"]["id"]

        # 3) Wait for completion
        deadline = time.monotonic() + 20.0
        final_job: dict[str, Any] = {}
        while time.monotonic() < deadline:
            c, _, b = _request(base_url, f"/api/jobs/{job_id}")
            assert c == 200
            final_job = json.loads(b)["job"]
            if final_job["status"] not in ("queued", "running"):
                break
            time.sleep(0.1)

        assert final_job["status"] == "completed", final_job
        assert len(final_job["output_files"]) == 1
        gif_out = final_job["output_files"][0]
        assert gif_out["width"] == 200
        assert gif_out["filename"].startswith("my clip_")

        # 4) Gallery lists it, preview serves real GIF bytes, delete removes it
        g_code, _, g_body = _request(base_url, "/api/gifs")
        assert g_code == 200
        gifs = json.loads(g_body)["gifs"]
        assert any(g["name"] == gif_out["filename"] for g in gifs)

        img_code, img_hdrs, img_bytes = _request(base_url, gif_out["url"])
        assert img_code == 200
        assert img_hdrs.get("Content-Type") == "image/gif"
        assert img_bytes[:6] in (b"GIF89a", b"GIF87a")

        del_code, _, _ = _request(
            base_url, gif_out["url"], method="DELETE", token=state.session_token
        )
        assert del_code == 200

        _, _, g_after = _request(base_url, "/api/gifs")
        assert json.loads(g_after)["gifs"] == []

    def test_url_gif_job_and_sse_stream_end_to_end(
        self, monkeypatch, web_server, tmp_path: Path
    ) -> None:
        from pathlib import Path as RuntimePath  # noqa: PLC0415

        import ytdlp_app.web.jobs as jobs_mod  # noqa: PLC0415

        base_url, state = web_server
        sample = _make_sample_video(tmp_path / "url_src.mp4")

        monkeypatch.setattr(jobs_mod, "yt_dlp_available", lambda: True)
        monkeypatch.setattr(jobs_mod, "ytdlp_version", lambda: "2026.01.01")
        monkeypatch.setattr(jobs_mod, "deno_available", lambda: True)

        def fake_run_cmd_tee(cmd: list[str], log_path: Path, **kwargs: Any) -> int:
            if cmd[0] == "yt-dlp":
                out_template = cmd[cmd.index("-o") + 1]
                work_dir = RuntimePath(out_template).parent
                work_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(sample, work_dir / "Clip [dQw4w9WgXcQ].mp4")
                sink = kwargs.get("sink")
                if sink is not None:
                    sink.progress("[download]  50.0% of 1.0MiB at 1.0MiB/s ETA 00:01")
                    sink.progress("[download] 100.0% of 1.0MiB at 1.0MiB/s ETA 00:00")
                return 0
            return jobs_mod.run_cmd_tee(cmd, log_path, **kwargs)

        real_tee = jobs_mod.run_cmd_tee

        def dispatch(cmd: list[str], log_path: Path, **kwargs: Any) -> int:
            if cmd[0] == "yt-dlp":
                return fake_run_cmd_tee(cmd, log_path, **kwargs)
            return real_tee(cmd, log_path, **kwargs)

        monkeypatch.setattr(jobs_mod, "run_cmd_tee", dispatch)

        code, _, body = _request(
            base_url,
            "/api/jobs/download",
            method="POST",
            token=state.session_token,
            json_body={
                "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                "mode": "gif",
                "gif": {"preset": "small", "keep_source": True},
            },
        )
        assert code == 202
        job_id = json.loads(body)["job"]["id"]

        # Read SSE stream until job completes
        events: list[dict[str, Any]] = []
        req = urllib.request.Request(f"{base_url}/api/jobs/{job_id}/events")
        with urllib.request.urlopen(req, timeout=20) as resp:
            for raw_line in resp:
                line = raw_line.decode("utf-8").strip()
                if line.startswith("data: "):
                    evt = json.loads(line[6:])
                    events.append(evt)
                    if evt.get("type") == "done" or (
                        evt.get("type") == "snapshot"
                        and evt["job"]["status"] not in ("queued", "running")
                    ):
                        break

        assert events
        final_job = events[-1]["job"]
        assert final_job["status"] == "completed", final_job
        assert len(final_job["output_files"]) == 1
        assert list((state.user_config.videos_dir / "Downloaded Videos").glob("*.mp4"))


class TestShortcutAndSingleInstance:
    def test_is_gui_running_detects_live_server(self, web_server) -> None:
        from ytdlp_app.web.server import is_gui_running  # noqa: PLC0415

        base_url, _state = web_server
        parsed = urllib.parse.urlsplit(base_url)
        assert parsed.hostname is not None and parsed.port is not None
        assert is_gui_running(parsed.hostname, parsed.port) is True
        assert is_gui_running("127.0.0.1", 0) is False

    def test_icon_builders_emit_valid_png_and_ico_headers(self) -> None:
        from ytdlp_app.shortcut import build_app_icon_ico, build_app_icon_png  # noqa: PLC0415

        png = build_app_icon_png(32)
        ico = build_app_icon_ico(32)
        assert png.startswith(b"\x89PNG\r\n\x1a\n")
        assert ico[:4] == b"\x00\x00\x01\x00"
        assert b"\x89PNG\r\n\x1a\n" in ico

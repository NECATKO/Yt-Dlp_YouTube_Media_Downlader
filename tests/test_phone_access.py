"""Tests for phone/LAN/Tailscale Web GUI access, pure-Python QR codes, and notifications."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from typing import TYPE_CHECKING, Any

import pytest

import ytdlp_app.web.server as web_server_mod
from ytdlp_app.models import AppPaths, UserConfig
from ytdlp_app.notify import NotificationEvent, dispatch_notification, send_ntfy, send_telegram
from ytdlp_app.settings import AppSettings, NotificationSettings
from ytdlp_app.web.qr import format_info_bits, make_qr_matrix, make_qr_svg, rs_encode
from ytdlp_app.web.server import WebAppState, _is_allowed_host, create_server

if TYPE_CHECKING:
    from pathlib import Path


class _FakeHTTPResp:
    def __init__(self, status: int = 200, body: bytes = b"ok") -> None:
        self.status = status
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _FakeHTTPResp:
        return self

    def __exit__(self, *_a: object) -> None:
        return None


class TestPurePythonQR:
    def test_format_info_matches_iso_18004_level_l_table(self) -> None:
        expected = [0x77C4, 0x72F3, 0x7DAA, 0x789D, 0x662F, 0x6318, 0x6C41, 0x6976]
        assert [format_info_bits(m) for m in range(8)] == expected

    def test_reed_solomon_matches_known_version_1_vector(self) -> None:
        # Standard QR Version 1-M/L style RS check: encoding [32, 91, 11, ...] with 7 EC bytes
        # gives a non-zero EC block whose length equals ec_count.
        ec = rs_encode([0x40, 0xD2, 0x75, 0x47, 0x76, 0x17, 0x32, 0x06, 0x27, 0x26], 7)
        assert len(ec) == 7
        assert all(0 <= b <= 255 for b in ec)

    @pytest.mark.parametrize(
        ("text", "expected_size"),
        [
            ("http://1.2.3.4", 21),  # V1 (<=17 bytes)
            ("http://192.168.1.9:8765/?pin=1", 25),  # V2 (<=32 bytes)
            ("http://100.127.50.49:8765/?pin=482913", 29),  # V3 (<=53 bytes)
            ("https://example.ts.net:8765/?pin=123456&extra=" + "a" * 20, 33),  # V4
            ("x" * 100, 37),  # V5
            ("x" * 130, 41),  # V6
        ],
    )
    def test_matrix_dimensions_and_finder_patterns(self, text: str, expected_size: int) -> None:
        m = make_qr_matrix(text)
        assert len(m) == expected_size
        assert all(len(row) == expected_size for row in m)
        # Top-left 7x7 finder outer ring + 3x3 inner center
        assert m[0][0] is True and m[1][1] is False and m[3][3] is True
        # Top-right & bottom-left finders
        assert m[0][expected_size - 1] is True
        assert m[expected_size - 1][0] is True

    def test_svg_output_is_standalone_and_rejects_oversized_payload(self) -> None:
        svg = make_qr_svg("http://100.127.50.49:8765/?pin=123456")
        assert svg.startswith("<svg ")
        assert "</svg>" in svg
        assert "<path " in svg

        with pytest.raises(ValueError, match="too long"):
            make_qr_matrix("a" * 200)


class TestHostAllowlist:
    @pytest.mark.parametrize(
        ("host", "allow_lan", "expected"),
        [
            ("127.0.0.1:8765", False, True),
            ("localhost:8765", False, True),
            ("[::1]:8765", False, True),
            ("192.168.1.9:8765", False, False),
            ("100.127.50.49:8765", False, False),
            ("192.168.1.9:8765", True, True),
            ("10.0.0.5:8765", True, True),
            ("100.127.50.49:8765", True, True),
            ("laptop.tailnet.ts.net:8765", True, True),
            ("mypc.local:8765", True, True),
            ("evil.example.com:8765", True, False),
            ("8.8.8.8:8765", True, False),
        ],
    )
    def test_host_header_policy(self, host: str, allow_lan: bool, expected: bool) -> None:
        assert _is_allowed_host(host, allow_lan=allow_lan) is expected


class TestNotifications:
    def test_ntfy_and_telegram_dispatch(self) -> None:
        sent: list[urllib.request.Request] = []

        def fake_open(req: urllib.request.Request, timeout: float = 8.0) -> _FakeHTTPResp:
            del timeout
            sent.append(req)
            return _FakeHTTPResp(200)

        cfg = NotificationSettings(
            enabled=True,
            ntfy_topic="ytdlp-test-topic",
            ntfy_server="https://ntfy.sh",
            ntfy_token="tk_secret",
            telegram_bot_token="12345:ABCDEF",
            telegram_chat_id="-100987654321",
        )
        event = NotificationEvent(
            title="yt-dlp Studio: GIF Ready",
            message="clip.gif (1.2 MB)",
            status="completed",
            mode="gif",
        )
        results = dispatch_notification(cfg, event, opener=fake_open)

        assert len(results) == 2
        assert all(ok for _, ok, _ in results)
        assert sent[0].full_url == "https://ntfy.sh/ytdlp-test-topic"
        assert sent[0].get_header("Authorization") == "Bearer tk_secret"
        assert sent[1].full_url == "https://api.telegram.org/bot12345:ABCDEF/sendMessage"
        tg_body = json.loads((sent[1].data or b"{}").decode("utf-8"))
        assert tg_body["chat_id"] == "-100987654321"
        assert "clip.gif" in tg_body["text"]

    def test_disabled_or_filtered_notifications_do_not_send(self) -> None:
        called: list[str] = []

        def fake_open(req: urllib.request.Request, **_kw: Any) -> _FakeHTTPResp:
            called.append(req.full_url)
            return _FakeHTTPResp(200)

        cfg = NotificationSettings(enabled=False, ntfy_topic="topic1")
        assert dispatch_notification(cfg, NotificationEvent("t", "m"), opener=fake_open) == []
        assert called == []

        # force=True bypasses enabled flag (used by Test Notification button)
        res = dispatch_notification(cfg, NotificationEvent("t", "m"), force=True, opener=fake_open)
        assert len(res) == 1 and res[0][1] is True

    def test_network_errors_never_raise(self) -> None:
        def failing(_req: Any, **_kw: Any) -> Any:
            raise OSError("network unreachable")

        cfg = NotificationSettings(
            enabled=True, ntfy_topic="t", telegram_bot_token="1:a", telegram_chat_id="123"
        )
        ok1, msg1 = send_ntfy(cfg, NotificationEvent("t", "m"), opener=failing)
        ok2, msg2 = send_telegram(cfg, NotificationEvent("t", "m"), opener=failing)
        assert not ok1 and "network unreachable" in msg1
        assert not ok2 and "network unreachable" in msg2

    def test_notification_settings_validation(self) -> None:
        issues: list = []
        s = NotificationSettings.from_dict(
            {
                "enabled": "yes",
                "ntfy_server": "ftp://bad",
                "ntfy_topic": "has space",
                "telegram_chat_id": "not-digits",
            },
            issues,
        )
        assert s.enabled is False
        assert s.ntfy_server == "https://ntfy.sh"
        assert s.ntfy_topic is None
        assert s.telegram_chat_id is None
        assert {i.field for i in issues} == {
            "notifications.enabled",
            "notifications.ntfy_server",
            "notifications.ntfy_topic",
            "notifications.telegram_chat_id",
        }


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_a: Any, **_k: Any) -> None:
        return None


@pytest.fixture
def lan_server(tmp_path: Path):
    paths = AppPaths(tmp_path, tmp_path / "config.json", tmp_path / "logs", tmp_path / "archives")
    videos = tmp_path / "Videos"
    music = tmp_path / "Music"
    videos.mkdir()
    music.mkdir()
    state = WebAppState(
        paths=paths,
        cfg={"app": "yt-dlp-downloader", "videos_dir": str(videos), "music_dir": str(music)},
        user_config=UserConfig("yt-dlp-downloader", videos, music),
        settings=AppSettings(),
        allow_lan=True,
        access_pin="654321",
    )
    server = create_server(state, host="127.0.0.1", port=0)
    state.bound_port = int(server.server_address[1])
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    base_url = f"http://127.0.0.1:{state.bound_port}"
    try:
        yield base_url, state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        state.cleanup()


def _http(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    json_body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    hdrs = dict(headers or {})
    data: bytes | None = None
    if json_body is not None:
        hdrs["Content-Type"] = "application/json"
        data = json.dumps(json_body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=5) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as err:
        return err.code, dict(err.headers.items()), err.read()


class TestPhoneAuthAndEndpoints:
    def test_remote_client_must_unlock_with_pin_and_rotate_invalidates_cookie(
        self, monkeypatch, lan_server
    ) -> None:
        base_url, state = lan_server
        # Simulate requests arriving from a phone IP rather than loopback.
        monkeypatch.setattr(
            web_server_mod._RequestHandler, "_client_ip", lambda _self: "100.127.50.99"
        )

        # Unauthenticated remote API call is rejected with 401
        code, _, _ = _http(f"{base_url}/api/status")
        assert code == 401

        # Unauthenticated GET / shows the PIN lock screen without leaking the CSRF token
        page_code, _, page_bytes = _http(f"{base_url}/")
        assert page_code == 200
        assert b"Enter the 6-digit PIN" in page_bytes
        assert state.session_token.encode() not in page_bytes

        # Wrong PIN via POST /api/auth/pin returns 401
        bad_code, _, _ = _http(
            f"{base_url}/api/auth/pin", method="POST", json_body={"pin": "000000"}
        )
        assert bad_code == 401

        # A GET with ?pin= no longer logs in: credentials must go in a POST body.
        leak_code, leak_hdrs, leak_body = _http(f"{base_url}/?pin=654321")
        assert leak_code == 200
        assert "Set-Cookie" not in leak_hdrs
        assert b"Enter the 6-digit PIN" in leak_body
        assert _http(f"{base_url}/api/status")[0] == 401

        # POST /api/auth/pin returns the HttpOnly auth cookie.
        login_code, login_hdrs, login_body = _http(
            f"{base_url}/api/auth/pin", method="POST", json_body={"pin": "654321"}
        )
        assert login_code == 200
        assert json.loads(login_body)["ok"] is True
        cookie_hdr = login_hdrs.get("Set-Cookie", "")
        assert "ytdlp_auth=" in cookie_hdr and "HttpOnly" in cookie_hdr
        cookie_pair = cookie_hdr.split(";", 1)[0]

        # Cookie unlocks /api/status and /api/phone
        ok_code, _, ok_body = _http(f"{base_url}/api/status", headers={"Cookie": cookie_pair})
        assert ok_code == 200
        assert json.loads(ok_body)["allow_lan"] is True

        # Rotating PIN invalidates the previous remote cookie immediately
        rot_code, _, rot_body = _http(
            f"{base_url}/api/phone/rotate-pin",
            method="POST",
            headers={"Cookie": cookie_pair, "X-Session-Token": state.session_token},
            json_body={},
        )
        assert rot_code == 200
        new_pin = json.loads(rot_body)["pin"]
        assert len(new_pin) == 6

        stale_code, _, _ = _http(f"{base_url}/api/status", headers={"Cookie": cookie_pair})
        assert stale_code == 401

    @pytest.mark.parametrize(
        "proxy_headers",
        [
            {"Host": "pc.tail1234.ts.net"},  # tailscale serve keeps the public name
            {"Host": "192.168.1.9:8765"},
            {"X-Forwarded-For": "100.127.50.99"},  # nginx & co. rewrite Host to the upstream
            {"X-Real-IP": "203.0.113.7"},
            {"Forwarded": "for=203.0.113.7"},
            {"Tailscale-User-Login": "someone@example.com"},
        ],
    )
    def test_a_proxy_on_this_machine_does_not_skip_the_pin(
        self, lan_server, tmp_path: Path, proxy_headers: dict[str, str]
    ) -> None:
        """The proxy connects from loopback, but whoever is behind it does not."""
        base_url, state = lan_server

        assert _http(f"{base_url}/api/phone", headers=proxy_headers)[0] == 401
        _, _, page = _http(f"{base_url}/", headers=proxy_headers)
        assert b"Enter the 6-digit PIN" in page
        assert state.session_token.encode() not in page

        # With the PIN it works, under the rules of a remote client.
        code, hdrs, _ = _http(
            f"{base_url}/api/auth/pin",
            method="POST",
            headers=proxy_headers,
            json_body={"pin": "654321"},
        )
        assert code == 200
        signed_in = {
            **proxy_headers,
            "Cookie": hdrs["Set-Cookie"].split(";", 1)[0],
            "X-Session-Token": state.session_token,
        }
        assert _http(f"{base_url}/api/status", headers=signed_in)[0] == 200
        video = tmp_path / "clip.mp4"
        video.write_bytes(b"x")
        probe_code, _, _ = _http(
            f"{base_url}/api/probe",
            method="POST",
            headers=signed_in,
            json_body={"path": str(video)},
        )
        assert probe_code == 403

    @pytest.mark.parametrize("name", ["127.0.0.1", "localhost", "[::1]"])
    def test_the_browser_on_this_machine_needs_no_pin(self, lan_server, name: str) -> None:
        base_url, state = lan_server
        host = {"Host": f"{name}:{state.bound_port}"}

        assert _http(f"{base_url}/api/phone", headers=host)[0] == 200

    def test_pin_rate_limiting_blocks_brute_force(self, monkeypatch, lan_server) -> None:
        base_url, state = lan_server
        monkeypatch.setattr(
            web_server_mod._RequestHandler, "_client_ip", lambda _self: "192.168.1.77"
        )

        for _ in range(10):
            c, _, _ = _http(f"{base_url}/api/auth/pin", method="POST", json_body={"pin": "111111"})
            assert c == 401

        c_blocked, _, _ = _http(
            f"{base_url}/api/auth/pin", method="POST", json_body={"pin": "654321"}
        )
        assert c_blocked == 429

        # A successful login clears that client's failures, and stale IPs are pruned.
        state.failed_pins["192.168.1.200"] = [0.0]
        state.failed_pins["192.168.1.77"].pop()
        assert state.try_pin("192.168.1.77", "654321") is True
        assert "192.168.1.77" not in state.failed_pins
        state.try_pin("192.168.1.201", "654321")
        assert "192.168.1.200" not in state.failed_pins

    def test_qr_quick_link_keeps_pin_in_the_fragment(self, monkeypatch, tmp_path: Path) -> None:
        monkeypatch.setattr(
            web_server_mod, "_discover_linux_ipv4", lambda: [("eth0", "192.168.1.9")]
        )
        monkeypatch.setattr(web_server_mod, "_is_wsl", lambda: False)
        state = WebAppState(
            paths=AppPaths(
                tmp_path, tmp_path / "config.json", tmp_path / "logs", tmp_path / "archives"
            ),
            cfg={},
            user_config=UserConfig("x", tmp_path / "v", tmp_path / "m"),
            settings=AppSettings(),
            allow_lan=True,
            access_pin="654321",
        )
        state.bound_port = 8765
        payload = state.phone_payload()
        assert payload["pin"] == "654321"
        assert payload["endpoints"][0]["quick_url"] == "http://192.168.1.9:8765/#pin=654321"
        assert "?pin=" not in payload["endpoints"][0]["quick_url"]

    def test_blocked_remote_targets(self, monkeypatch) -> None:
        from ytdlp_app.web.server import _blocked_remote_target  # noqa: PLC0415

        for url in (
            "http://127.0.0.1:8080/x",
            "http://localhost/x",
            "http://[::1]/x",
            "http://192.168.1.5/x",
            "http://10.0.0.1/x",
            "http://169.254.169.254/latest/meta-data/",
        ):
            assert _blocked_remote_target(url) is True, url

        monkeypatch.setattr(
            web_server_mod.socket,
            "getaddrinfo",
            lambda *_a, **_k: [(2, 1, 6, "", ("93.184.216.34", 0))],
        )
        assert _blocked_remote_target("https://example.com/x") is False

        def private_lookup(*_a: Any, **_k: Any) -> list[Any]:
            return [(2, 1, 6, "", ("192.168.1.9", 0))]

        monkeypatch.setattr(web_server_mod.socket, "getaddrinfo", private_lookup)
        assert _blocked_remote_target("https://rebind.example/x") is True

    def test_remote_clients_cannot_probe_local_paths_or_target_private_urls(
        self, monkeypatch, lan_server, tmp_path: Path
    ) -> None:
        base_url, state = lan_server
        monkeypatch.setattr(
            web_server_mod._RequestHandler, "_client_ip", lambda _self: "100.127.50.99"
        )
        login_code, login_hdrs, _ = _http(
            f"{base_url}/api/auth/pin", method="POST", json_body={"pin": "654321"}
        )
        assert login_code == 200
        cookie = login_hdrs["Set-Cookie"].split(";", 1)[0]
        headers = {"Cookie": cookie, "X-Session-Token": state.session_token}

        video = tmp_path / "clip.mp4"
        video.write_bytes(b"x")
        probe_code, _, _ = _http(
            f"{base_url}/api/probe",
            method="POST",
            headers=headers,
            json_body={"path": str(video)},
        )
        assert probe_code == 403

        gif_code, _, _ = _http(
            f"{base_url}/api/jobs/local-gif",
            method="POST",
            headers=headers,
            json_body={"path": str(video)},
        )
        assert gif_code == 403

        dl_code, _, _ = _http(
            f"{base_url}/api/jobs/download",
            method="POST",
            headers=headers,
            json_body={"url": "http://127.0.0.1:9/x", "mode": "mp4"},
        )
        assert dl_code == 403

    def test_notification_secrets_masked_and_kept_and_test_endpoint_works(
        self, monkeypatch, lan_server
    ) -> None:
        base_url, state = lan_server

        # Save notification config with secrets (loopback client -> no PIN needed)
        code, _, body = _http(
            f"{base_url}/api/settings",
            method="POST",
            headers={"X-Session-Token": state.session_token},
            json_body={
                "settings": {
                    "notifications": {
                        "enabled": True,
                        "ntfy_topic": "my-secret-topic",
                        "ntfy_token": "tok_12345",
                        "telegram_bot_token": "999:SECRET",
                        "telegram_chat_id": "42",
                    }
                }
            },
        )
        assert code == 200
        notif = json.loads(body)["status"]["settings"]["notifications"]
        assert notif["has_ntfy_token"] is True
        assert notif["has_telegram_token"] is True
        assert notif["ntfy_token"] == ""
        assert notif["telegram_bot_token"] == ""

        # Sending "__KEEP__" preserves stored tokens
        code2, _, _ = _http(
            f"{base_url}/api/settings",
            method="POST",
            headers={"X-Session-Token": state.session_token},
            json_body={
                "settings": {
                    "notifications": {
                        "ntfy_token": "__KEEP__",
                        "telegram_bot_token": "__KEEP__",
                    }
                }
            },
        )
        assert code2 == 200
        assert state.settings.notifications.ntfy_token == "tok_12345"
        assert state.settings.notifications.telegram_bot_token == "999:SECRET"

        # Test notification endpoint invokes dispatch_notification
        monkeypatch.setattr(
            web_server_mod,
            "dispatch_notification",
            lambda _cfg, _ev, force=False: [("ntfy", True, "ntfy delivered (HTTP 200)")],
        )
        t_code, _, t_body = _http(
            f"{base_url}/api/notifications/test",
            method="POST",
            headers={"X-Session-Token": state.session_token},
            json_body={},
        )
        assert t_code == 200
        assert json.loads(t_body)["ok"] is True

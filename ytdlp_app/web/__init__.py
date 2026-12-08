"""Browser-based local Web GUI for ytdlp_app (zero external dependencies)."""

from __future__ import annotations

from .server import WebAppState, create_server, serve_web_gui

__all__ = ["WebAppState", "create_server", "serve_web_gui"]

"""Desktop shortcut generator for Windows, WSL, and Linux.

Creates a one-click "yt-dlp Studio" launcher on the user's desktop with a
bundled PNG-in-ICO icon (generated purely with stdlib, no external packages).
"""

from __future__ import annotations

import os
import platform
import shutil
import struct
import subprocess
import sys
import zlib
from pathlib import Path

SHORTCUT_NAME = "yt-dlp Studio"


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def build_app_icon_png(size: int = 64) -> bytes:
    """Render a crisp rounded-square cyan-to-violet play icon as RGBA PNG bytes."""
    radius = size * 0.24
    # Play triangle vertices in normalized [0..1] coordinates.
    ax, ay = 0.37, 0.28
    bx, by = 0.37, 0.72
    cx, cy = 0.73, 0.50

    def _in_triangle(nx: float, ny: float) -> bool:
        d1 = (nx - bx) * (ay - by) - (ax - bx) * (ny - by)
        d2 = (nx - cx) * (by - cy) - (bx - cx) * (ny - cy)
        d3 = (nx - ax) * (cy - ay) - (cx - ax) * (ny - ay)
        has_neg = (d1 < 0) or (d2 < 0) or (d3 < 0)
        has_pos = (d1 > 0) or (d2 > 0) or (d3 > 0)
        return not (has_neg and has_pos)

    rows = bytearray()
    for y in range(size):
        rows.append(0)  # PNG filter type 0 (None)
        ny = (y + 0.5) / size
        for x in range(size):
            nx = (x + 0.5) / size
            # Rounded-rect signed distance from corner arcs.
            dx = max(radius - x - 0.5, x + 0.5 - (size - radius), 0.0)
            dy = max(radius - y - 0.5, y + 0.5 - (size - radius), 0.0)
            dist = (dx * dx + dy * dy) ** 0.5
            if dist > radius + 0.75:
                rows.extend((0, 0, 0, 0))
                continue

            alpha = (
                255 if dist <= radius - 0.5 else int(max(0.0, min(1.0, radius + 0.5 - dist)) * 255)
            )
            if _in_triangle(nx, ny):
                rows.extend((255, 255, 255, alpha))
            else:
                t = (nx + ny) * 0.5
                r = int(56 + (129 - 56) * t)
                g = int(189 + (140 - 189) * t)
                b = int(248 + (248 - 248) * t)
                rows.extend((r, g, b, alpha))

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(rows), level=9)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def build_app_icon_ico(size: int = 64) -> bytes:
    """Wrap the RGBA PNG icon inside a standard Windows ICO container."""
    png = build_app_icon_png(size)
    dim = 0 if size >= 256 else size
    header = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png), 22)
    return header + entry + png


def _is_wsl() -> bool:
    if os.name != "posix":
        return False
    if os.environ.get("WSL_DISTRO_NAME") or os.environ.get("WSL_INTEROP"):
        return True
    return "microsoft" in platform.release().lower()


def _ps_quote(value: str) -> str:
    """Single-quote a string safely for PowerShell."""
    return "'" + value.replace("'", "''") + "'"


def _run_powershell(script: str) -> str:
    ps = shutil.which("powershell.exe") or shutil.which("powershell")
    if not ps:
        raise RuntimeError("powershell.exe was not found; cannot create Windows shortcut.")
    res = subprocess.run(
        [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if res.returncode != 0:
        detail = (res.stderr or res.stdout).strip()
        raise RuntimeError(f"PowerShell shortcut creation failed: {detail}")
    return res.stdout.strip()


def _create_windows_shortcut(
    *,
    name: str,
    target_path: str,
    arguments: str,
    working_dir: str,
    icon_win_path: str | None,
) -> Path:
    icon_stmt = f"$s.IconLocation = {_ps_quote(icon_win_path + ',0')};" if icon_win_path else ""
    script = (
        "$desktop = [Environment]::GetFolderPath('Desktop'); "
        f"$lnk = Join-Path $desktop {_ps_quote(name + '.lnk')}; "
        "$ws = New-Object -ComObject WScript.Shell; "
        "$s = $ws.CreateShortcut($lnk); "
        f"$s.TargetPath = {_ps_quote(target_path)}; "
        f"$s.Arguments = {_ps_quote(arguments)}; "
        f"$s.WorkingDirectory = {_ps_quote(working_dir)}; "
        f"$s.Description = {_ps_quote(SHORTCUT_NAME + ' — YouTube Downloader & GIF Converter')}; "
        f"{icon_stmt} "
        "$s.Save(); "
        "Write-Output $lnk"
    )
    out = _run_powershell(script)
    win_lnk = out.splitlines()[-1].strip()
    if _is_wsl() and shutil.which("wslpath"):
        conv = subprocess.run(
            ["wslpath", "-u", win_lnk], capture_output=True, text=True, check=False
        )
        if conv.returncode == 0 and conv.stdout.strip():
            return Path(conv.stdout.strip())
    return Path(win_lnk)


def _install_windows_icon_from_wsl() -> str | None:
    """Save the .ico under Windows %LOCALAPPDATA% so Explorer always renders it cleanly."""
    try:
        win_local = _run_powershell("[Environment]::GetFolderPath('LocalApplicationData')")
        if not win_local:
            return None
        conv = subprocess.run(
            ["wslpath", "-u", win_local], capture_output=True, text=True, check=False
        )
        if conv.returncode != 0 or not conv.stdout.strip():
            return None
        ico_dir = Path(conv.stdout.strip()) / "ytdlp-downloader"
        ico_dir.mkdir(parents=True, exist_ok=True)
        ico_file = ico_dir / "ytdlp-studio.ico"
        ico_file.write_bytes(build_app_icon_ico(64))
        return win_local.rstrip("\\") + "\\ytdlp-downloader\\ytdlp-studio.ico"
    except OSError:
        return None


def create_desktop_shortcut(app_dir: Path, *, name: str = SHORTCUT_NAME) -> Path:
    """Create a one-click Desktop shortcut launching the Web GUI.

    Supports native Windows, WSL2 (creates a real Windows Desktop ``.lnk`` calling
    ``wsl.exe``), and Linux desktops (creates a ``.desktop`` launcher).
    """
    resolved = app_dir.resolve()
    launchers = ("Run_GUI.bat", "Run.bat") if sys.platform == "win32" else ("run-gui.sh", "run.sh")
    if not any((resolved / launcher).is_file() for launcher in launchers):
        raise FileNotFoundError(
            f"No launcher ({' or '.join(launchers)}) in {resolved}; a shortcut needs the "
            "portable app folder. Run 'downloader.py shortcut' from that folder."
        )

    if sys.platform == "win32":
        launcher = resolved / "Run_GUI.bat"
        if not launcher.exists():
            launcher = resolved / "Run.bat"
            args = "gui"
        else:
            args = ""
        local_app = os.environ.get("LOCALAPPDATA")
        ico_win: str | None = None
        if local_app:
            ico_dir = Path(local_app) / "ytdlp-downloader"
            ico_dir.mkdir(parents=True, exist_ok=True)
            ico_path = ico_dir / "ytdlp-studio.ico"
            ico_path.write_bytes(build_app_icon_ico(64))
            ico_win = str(ico_path)
        return _create_windows_shortcut(
            name=name,
            target_path=str(launcher),
            arguments=args,
            working_dir=str(resolved),
            icon_win_path=ico_win,
        )

    if _is_wsl() and shutil.which("powershell.exe"):
        distro = os.environ.get("WSL_DISTRO_NAME", "").strip()
        script_path = resolved / "run-gui.sh"
        if not script_path.exists():
            script_path = resolved / "run.sh"
            bash_cmd = f'env YTDLP_PAUSE_ON_ERROR=1 bash "{script_path}" gui'
        else:
            bash_cmd = f'env YTDLP_PAUSE_ON_ERROR=1 bash "{script_path}"'
        wsl_args = f"-d {distro} -- {bash_cmd}" if distro else f"-- {bash_cmd}"
        win_root = _run_powershell("$env:SystemRoot") or r"C:\Windows"
        win_profile = _run_powershell("$env:USERPROFILE") or r"C:\Users"
        icon_win = _install_windows_icon_from_wsl()
        return _create_windows_shortcut(
            name=name,
            target_path=win_root.rstrip("\\") + r"\System32\wsl.exe",
            arguments=wsl_args,
            working_dir=win_profile,
            icon_win_path=icon_win,
        )

    # Native Linux desktop (.desktop file)
    desktop_dir = Path.home() / "Desktop"
    target_dir = (
        desktop_dir if desktop_dir.is_dir() else Path.home() / ".local" / "share" / "applications"
    )
    target_dir.mkdir(parents=True, exist_ok=True)
    icon_dir = Path.home() / ".local" / "share" / "icons"
    icon_dir.mkdir(parents=True, exist_ok=True)
    icon_file = icon_dir / "ytdlp-studio.png"
    icon_file.write_bytes(build_app_icon_png(64))

    launcher_sh = resolved / "run-gui.sh"
    exec_cmd = (
        f'bash "{launcher_sh}"' if launcher_sh.exists() else f'bash "{resolved / "run.sh"}" gui'
    )
    desktop_file = target_dir / "ytdlp-studio.desktop"
    desktop_file.write_text(
        "\n".join(
            [
                "[Desktop Entry]",
                "Version=1.0",
                "Type=Application",
                f"Name={name}",
                "Comment=YouTube Media Downloader & GIF Converter",
                f"Exec={exec_cmd}",
                f"Icon={icon_file}",
                "Terminal=true",
                "Categories=AudioVideo;Utility;",
                "",
            ]
        ),
        encoding="utf-8",
    )
    desktop_file.chmod(0o755)
    return desktop_file


__all__ = [
    "SHORTCUT_NAME",
    "build_app_icon_ico",
    "build_app_icon_png",
    "create_desktop_shortcut",
]

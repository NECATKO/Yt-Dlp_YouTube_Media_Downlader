"""Run.bat under the real cmd.exe, with stand-ins for the runtime and the installer.

The "portable Python" is a copy of Windows' Robocopy.exe: started as
``python.exe -s <downloader.py> ...`` it finds no source folder called "-s", copies nothing
and exits with 16, a code Run.bat itself never uses, so the test can tell the app's exit
code from the launcher's own. See tests/windows.py for how cmd.exe is reached.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

from tests.windows import IS_WINDOWS, requires_windows_scripts, run_batch, win

ROOT = Path(__file__).resolve().parent.parent

pytestmark = requires_windows_scripts

NO_UPDATE = {"YTDLP_NO_AUTO_UPDATE": "1"}


def robocopy() -> Path:
    system = Path(r"C:\Windows\System32") if IS_WINDOWS else Path("/mnt/c/Windows/System32")
    return system / "Robocopy.exe"


@pytest.fixture
def folder(windows_scratch: Path) -> Path:
    shutil.copy(ROOT / "Run.bat", windows_scratch / "Run.bat")
    (windows_scratch / "install.ps1").write_text("exit 0\r\n", encoding="utf-8")
    (windows_scratch / "downloader.py").write_text("print('app')\n", encoding="utf-8")
    python = windows_scratch / "runtime" / "python" / "python.exe"
    python.parent.mkdir(parents=True)
    shutil.copy(robocopy(), python)
    return windows_scratch


def app_code(folder: Path, *args: str) -> int:
    """The exit code the stand-in app gives for these arguments, started directly."""
    python = folder / "runtime" / "python" / "python.exe"
    command = [str(python), "-s", win(folder / "downloader.py")]
    code = subprocess.run(
        [*command, *args], capture_output=True, cwd=folder, timeout=60, check=False
    ).returncode
    assert code not in (0, 1)
    return code


def test_a_command_line_run_returns_the_apps_exit_code_without_waiting(folder: Path) -> None:
    result = run_batch(folder / "Run.bat", "audit", env=NO_UPDATE)

    assert result.returncode == app_code(folder, "audit"), result.stdout + result.stderr
    assert "Press any key" not in result.stdout


def test_a_double_click_run_waits_and_still_returns_the_code(folder: Path) -> None:
    result = run_batch(folder / "Run.bat", env=NO_UPDATE)

    assert result.returncode == app_code(folder), result.stdout + result.stderr
    assert "Press any key" in result.stdout


def test_quoted_arguments_with_spaces_reach_the_app(folder: Path) -> None:
    result = run_batch(folder / "Run.bat", "audit", "--archive", '"a b.txt"', env=NO_UPDATE)

    assert result.returncode == app_code(folder, "audit", "--archive", "a b.txt")
    assert "Press any key" not in result.stdout


#: Run.bat of v0.3.1, the last release before 0.5.0, as its users have it (CRLF in the
#: ZIP). At every launch it runs update.ps1, which copies a new release over the app
#: folder, Run.bat included, while cmd.exe is still running this file.
RUN_BAT_0_3_1 = r"""@echo off
REM Ensure console and Python output uses UTF-8
chcp 65001 > nul
setlocal
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
title YouTube Downloader - One Click Launcher

REM --- Move to this directory ---
cd /d "%~dp0"

REM --- Silent update check ---
powershell -ExecutionPolicy Bypass -File "%~dp0update.ps1" -Quiet

echo ==========================================
echo   YouTube Downloader - One Click Launch
echo ==========================================
echo.

REM --- Install check ---
if not exist ".venv\Scripts\python.exe" (
    echo [1/2] Running first-time setup...
    echo.
    powershell -ExecutionPolicy Bypass -File "%~dp0install.ps1"
    if errorlevel 1 (
        echo.
        echo ERROR: Setup failed.
        echo Please review install.ps1 output.
        pause
        exit /b 1
    )
) else (
    echo [1/2] Setup already present, skipping.
)

echo.
echo [2/2] Starting app...
echo.

REM --- Run program ---
".venv\Scripts\python.exe" "%~dp0downloader.py"

echo.
echo Application closed.
pause
endlocal
"""


@pytest.mark.parametrize("newline", ["\r\n", "\n"], ids=["crlf-as-in-the-zip", "lf"])
def test_the_0_3_1_updater_hands_over_to_the_new_run_bat(folder: Path, newline: str) -> None:
    """The 0.3.1 Run.bat updates itself into this one and the app still starts.

    cmd.exe reads on from the byte after the old update line, in the new file; see
    test_scripts_static.test_run_bat_skips_the_line_a_0_3_1_update_resumes_in.
    """
    shutil.copy(folder / "Run.bat", folder / "Run.new.bat")
    (folder / "Run.bat").write_bytes(RUN_BAT_0_3_1.replace("\n", newline).encode("ascii"))
    # Stands in for the 0.3.1 update.ps1: it removes Run.bat and copies the release's.
    (folder / "update.ps1").write_bytes(
        b'Remove-Item -LiteralPath "$PSScriptRoot\\Run.bat" -Force\r\n'
        b'Copy-Item -LiteralPath "$PSScriptRoot\\Run.new.bat" '
        b'-Destination "$PSScriptRoot\\Run.bat"\r\n'
    )

    result = run_batch(folder / "Run.bat")
    output = result.stdout + result.stderr

    # The rest of the run is the new Run.bat: its runtime check, then the app.
    assert "Checking the portable runtime" in output
    assert "Running first-time setup" not in output  # the 0.3.1 .venv setup
    assert "not recognized" not in output
    assert result.returncode == app_code(folder), output

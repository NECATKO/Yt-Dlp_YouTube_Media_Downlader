"""run.sh and install.sh, in a disposable folder with stand-ins for Python and the installer."""

import os
import platform
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

pytestmark = pytest.mark.skipif(
    os.name != "posix" or platform.system() != "Linux" or not shutil.which("bash"),
    reason="the Linux launchers",
)


def script(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/bash\n" + body, encoding="utf-8")
    path.chmod(0o755)
    return path


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    for name in ("run.sh", "install.sh"):
        shutil.copy(ROOT / name, tmp_path / name)
    (tmp_path / "downloader.py").write_text("print('app')\n", encoding="utf-8")
    return tmp_path


def fake_python(folder: Path) -> Path:
    """A "portable Python" that records how it was started."""
    return script(
        folder / "runtime" / "python" / "bin" / "python3",
        f'echo "$@" >> "{folder}/python.calls"\n'
        f'echo "PYTHONUTF8=$PYTHONUTF8" >> "{folder}/python.env"\n',
    )


class TestRunSh:
    def run(self, folder: Path, *args: str, env: dict[str, str] | None = None):
        return subprocess.run(
            ["bash", str(folder / "run.sh"), *args],
            capture_output=True,
            text=True,
            env={**os.environ, **(env or {})},
            cwd=folder,
            timeout=60,
            check=False,
        )

    def test_python_is_told_to_use_utf8(self, folder: Path) -> None:
        fake_python(folder)
        script(folder / "install.sh", "exit 0\n")

        self.run(folder)

        assert "PYTHONUTF8=1" in (folder / "python.env").read_text()

    def test_arguments_reach_the_app(self, folder: Path) -> None:
        fake_python(folder)
        script(folder / "install.sh", "exit 0\n")

        self.run(folder, "audit", "--repair")

        assert "downloader.py audit --repair" in (folder / "python.calls").read_text()

    def test_an_offline_launch_with_a_working_runtime_carries_on(self, folder: Path) -> None:
        fake_python(folder)
        script(folder / "install.sh", "exit 1\n")  # the runtime check cannot finish

        result = self.run(folder)

        assert result.returncode == 0
        assert "did not finish" in (result.stdout + result.stderr)
        assert (folder / "python.calls").exists()


class TestInstallShRecovery:
    """A run killed while swapping Python must not leave the app without one."""

    LOCK = "python linux-{arch} {sha} https://example.invalid/python.tar.gz\n"

    def machine(self) -> str:
        arch = platform.machine()
        return {
            "x86_64": "x86_64",
            "AMD64": "x86_64",
            "aarch64": "aarch64",
            "arm64": "aarch64",
        }.get(arch, "")

    def prepare(self, folder: Path, *, with_current: bool) -> str:
        sha = "a" * 64
        arch = self.machine()
        if not arch:
            pytest.skip("unsupported architecture for the portable runtime")
        (folder / "runtime.lock").write_text(self.LOCK.format(arch=arch, sha=sha), encoding="utf-8")
        old = folder / "runtime" / "python.old"
        script(old / "bin" / "python3", "exit 0\n")
        (old / ".lock-sha256").write_text(sha, encoding="utf-8")
        if with_current:
            script(folder / "runtime" / "python" / "bin" / "python3", "exit 0\n")
            (folder / "runtime" / "python" / ".lock-sha256").write_text(sha, encoding="utf-8")
        return sha

    def run_install(self, folder: Path):
        return subprocess.run(
            ["bash", str(folder / "install.sh"), "--quiet"],
            capture_output=True,
            text=True,
            cwd=folder,
            timeout=60,
            check=False,
        )

    def test_the_old_python_is_put_back_when_the_new_one_never_arrived(self, folder: Path) -> None:
        self.prepare(folder, with_current=False)

        result = self.run_install(folder)

        assert result.returncode == 0, result.stdout + result.stderr
        assert (folder / "runtime" / "python" / "bin" / "python3").exists()
        assert not (folder / "runtime" / "python.old").exists()

    def test_a_stale_backup_is_dropped_when_python_is_in_place(self, folder: Path) -> None:
        self.prepare(folder, with_current=True)

        result = self.run_install(folder)

        assert result.returncode == 0, result.stdout + result.stderr
        assert not (folder / "runtime" / "python.old").exists()
        assert (folder / "runtime" / "python" / "bin" / "python3").exists()


class TestRunGuiSh:
    """The launcher only opens a running Web GUI itself when no option was given."""

    def run(self, folder: Path, *args: str) -> tuple[str, str]:
        """What it opened and how it started the app, with a GUI answering on the port."""
        shutil.copy(ROOT / "run-gui.sh", folder / "run-gui.sh")
        bin_dir = folder / "bin"
        script(bin_dir / "curl", "exit 0\n")
        script(bin_dir / "cmd.exe", f'echo "$@" >> "{folder}/opened"\n')
        script(folder / "run.sh", f'echo "$@" >> "{folder}/started"\n')
        subprocess.run(
            ["bash", str(folder / "run-gui.sh"), *args],
            env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"},
            cwd=folder,
            timeout=60,
            check=True,
        )
        return tuple(  # type: ignore[return-value]
            (folder / name).read_text() if (folder / name).exists() else ""
            for name in ("opened", "started")
        )

    def test_it_opens_the_running_one(self, folder: Path) -> None:
        opened, started = self.run(folder)
        assert "http://127.0.0.1:8765/" in opened
        assert started == ""

    def test_options_reach_the_app(self, folder: Path) -> None:
        opened, started = self.run(folder, "--lan")
        assert opened == ""
        assert started == "gui --lan\n"

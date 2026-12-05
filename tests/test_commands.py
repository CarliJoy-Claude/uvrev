from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

import pytest

from uvrev import commands
from uvrev.commands import SubprocessRunner, TimingLog, execute, step, uv, uv_environ
from uvrev.exceptions import SubprocessFailure
from uvrev.settings import Settings

if TYPE_CHECKING:
    from pathlib import Path

    from uvrev.types import UVRevProject


class Command(Protocol):
    def __call__(self, *args: str, project: UVRevProject) -> None: ...


class TestFailing:
    @pytest.mark.parametrize(
        "cmd",
        [pytest.param(commands.git, id="git"), pytest.param(commands.uv, id="uv")],
    )
    def test_fail(self, cmd: Command, project: UVRevProject) -> None:
        project.project_path.mkdir(parents=True)
        with pytest.raises(SubprocessFailure):
            cmd("not-a-valid-command", project=project)


class TestUV:
    @pytest.mark.parametrize("settings", [Settings(compile_bytecode=False)])
    def test_environ(self, project: UVRevProject) -> None:
        """
        uv gets the environment without VIRTUAL_ENV (it confuses uv) and UV_PYTHON
        """
        environ = {
            "VIRTUAL_ENV": "/home/user/.venv",
            "UV_PYTHON": "3.8",
            "KEEP_ME": "IN",
        }
        env = uv_environ(project, environ)

        assert "VIRTUAL_ENV" not in env
        assert "UV_PYTHON" not in env
        assert env["KEEP_ME"] == "IN"
        assert env["UV_COMPILE_BYTECODE"] == "false"
        # the given environment is not changed
        assert environ["VIRTUAL_ENV"] == "/home/user/.venv"

    def test_virtual_env_ignored(
        self,
        project: UVRevProject,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capfd: pytest.CaptureFixture[str],
    ) -> None:
        """A really activated other venv is not used, uv does not warn about it"""
        other = tmp_path / "other" / ".venv"
        monkeypatch.setenv("VIRTUAL_ENV", str(other))
        project.project_path.mkdir(parents=True)
        uv("init", "--bare", "--no-workspace", ".", project=project)

        uv("sync", project=project)

        assert project.venv_path.is_dir()
        assert not other.exists()
        assert "VIRTUAL_ENV" not in capfd.readouterr().err


class TestTimings:
    def test_failure_is_recorded(self) -> None:
        log = TimingLog()

        with pytest.raises(RuntimeError), log.timed("broken()", show=False):
            raise RuntimeError

        assert [name for name, _ in log.entries()] == ["broken()"]

    def test_command(
        self,
        project: UVRevProject,
        timings: TimingLog,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """A command is recorded by its command line and shows its time"""
        project.project_path.mkdir(parents=True)

        uv("--version", project=project, capture_output=True)

        ((name, seconds),) = timings.entries()
        assert name == "$ uv --version"
        assert seconds >= 0
        assert "⮩ Executed in" in capsys.readouterr().err

    def test_step(self, capsys: pytest.CaptureFixture[str]) -> None:
        """A step is shown before it runs and timed like a command"""
        log = TimingLog()

        with step(log, "check_files()"):
            pass

        assert [name for name, _ in log.entries()] == ["check_files()"]
        err = capsys.readouterr().err
        assert err.index("check_files()") < err.index("⮩ Executed in")

    def test_untimed_command(self, capsys: pytest.CaptureFixture[str]) -> None:
        """The command of the user is shown, but not timed: its output is the last"""
        log = TimingLog()

        execute(("uv", "--version"), SubprocessRunner(), log, timed=False)

        assert log.entries() == ()
        err = capsys.readouterr().err
        assert "$ uv --version" in err
        assert "⮩ Executed in" not in err

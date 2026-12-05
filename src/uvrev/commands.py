"""Run the external commands uvrev is built on: ``uv``, ``git`` and others.

Every command goes through ``execute``: it is shown before it runs, started by
the ``Runner`` of the caller, timed with its ``Timings`` (see ``TimingLog``),
its stdout goes to stderr (so uvrev's stdout stays parseable) and a failure
becomes a ``SubprocessFailure``. What the commands are used for is decided by
the callers.
"""

import os
import shlex
import shutil
import subprocess
import time
from collections.abc import Generator, Mapping
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Protocol

import click

from . import constants
from .exceptions import CommandNotFoundError, SubprocessFailure
from .types import ElapsedSeconds, Runner, TimedName, Timings, UVRevProject


class SubprocessRunner:
    """Starts the processes with ``subprocess.run``, see ``Runner``"""

    def __call__(
        self,
        cmd: tuple[str, ...],
        *,
        cwd: Path | None,
        env: Mapping[str, str] | None,
        stdin: str | None,
        stdout: int | None,
        stderr: int | None,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            cmd,
            cwd=cwd,
            env=None if env is None else dict(env),
            input=stdin,
            stdout=stdout,
            stderr=stderr,
            text=True,
            check=False,
        )


@dataclass(frozen=True)
class TimingLog:
    """Collects the times of a call of uvrev, see ``Timings``.

    The only mutable state of a call: entries are only appended, one log per
    call (or test), ``entries()`` returns a snapshot.

    >>> log = TimingLog()
    >>> with log.timed("check_files()", show=False):
    ...     pass
    >>> [name for name, _ in log.entries()]
    ['check_files()']
    """

    _entries: list[tuple[TimedName, ElapsedSeconds]] = field(
        default_factory=list, init=False, repr=False
    )

    @contextmanager
    def timed(self, name: TimedName, show: bool = True) -> Generator[None]:
        start = time.perf_counter()
        try:
            yield
        finally:
            seconds = time.perf_counter() - start
            self._entries.append((name, seconds))
            if show:
                click.secho(
                    constants.ELAPSED_MESSAGE.format(seconds=seconds),
                    fg="cyan",
                    err=True,
                )

    def entries(self) -> tuple[tuple[TimedName, ElapsedSeconds], ...]:
        return tuple(self._entries)


def show_cmd(cmd: tuple[str, ...]) -> None:
    """Display command being executed"""
    click.echo(
        click.style("$ ", fg="red", bold=True)
        + click.style(shlex.join(cmd), fg="magenta"),
        err=True,
    )


@contextmanager
def step(timings: Timings, name: TimedName) -> Generator[None]:
    """A step of uvrev itself that takes time: shown and timed like a command.

    A step must not run commands, so no time is counted twice.

    Args:
        timings: Records the time of the step.
        name: The function doing the step, e.g. ``check_files()``.
    """
    click.echo(
        click.style("⏵ ", fg="red", bold=True) + click.style(name, fg="magenta"),
        err=True,
    )
    with timings.timed(name):
        yield


@contextmanager
def needs_command(command: str, environ: Mapping[str, str]) -> Generator[None]:
    """Raise a clear error, if the command started within the block is missing.

    Args:
        command: Name of the command.
        environ: Environment of the started process, its PATH is searched.

    Raises:
        CommandNotFoundError: If the command is not on the PATH.
    """
    try:
        yield
    except FileNotFoundError:
        # also raised for a missing working directory
        if shutil.which(command, path=environ.get("PATH")) is None:
            raise CommandNotFoundError(command) from None
        raise


@cache
def show_cwd_change(project_path: Path) -> None:
    """Show cd command once per project"""
    show_cmd(("cd", str(project_path)))


def execute(
    cmd: tuple[str, ...],
    runner: Runner,
    timings: Timings,
    *,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    stdin: str | None = None,
    stdout: int | None = constants.STDERR_FD,
    stderr: int | None = None,
    check: bool = True,
    timed: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Show a command, run it and time it.

    Args:
        cmd: Command and its arguments.
        runner: Starts the process.
        timings: Records the time of the command (as ``$ <command line>``),
            also if it fails.
        cwd: Directory to run the command in, None for the current one.
        env: Environment of the command, None for the one of uvrev.
        stdin: Text given to the command on stdin.
        stdout: Where stdout of the command goes: to stderr by default,
            ``subprocess.PIPE`` to capture it, None to keep it on stdout.
        stderr: ``subprocess.PIPE`` to capture stderr: it is still shown (when the
            command finished) and given in the ``SubprocessFailure``.
        check: Raise a ``SubprocessFailure`` if the command fails.
        timed: Time the command. Not for the command of the user (``uvrev run``,
            the tool of ``uvrev tool run``): its output would end with the time.

    Returns:
        The finished process, with the captured output.

    Raises:
        SubprocessFailure: If ``check`` is set and the command fails.
        CommandNotFoundError: If the command is not installed.
    """
    show_cmd(cmd)
    with (
        timings.timed(f"$ {shlex.join(cmd)}") if timed else nullcontext(),
        needs_command(cmd[0], os.environ if env is None else env),
    ):
        result = runner(
            cmd, cwd=cwd, env=env, stdin=stdin, stdout=stdout, stderr=stderr
        )
        if stderr == subprocess.PIPE:
            click.echo(result.stderr, err=True, nl=False)
    if check and result.returncode != 0:
        raise SubprocessFailure(
            subprocess.CalledProcessError(
                result.returncode, cmd, result.stdout, result.stderr
            )
        )
    return result


def run_in(
    project: UVRevProject,
    cmd: tuple[str, ...],
    env: Mapping[str, str] | None = None,
    stdout: int | None = constants.STDERR_FD,
) -> str:
    """Show a command and run it in the folder of a project.

    Args:
        project: Project to run the command in, with its runner and timings.
        cmd: Command and its arguments.
        env: Environment of the command, None for the one of uvrev.
        stdout: See ``execute``.

    Returns:
        The captured stdout, otherwise an empty string.

    Raises:
        SubprocessFailure: If the command fails.
        CommandNotFoundError: If the command is not installed.
    """
    show_cwd_change(project.project_path)
    result = execute(
        cmd,
        project.runner,
        project.timings,
        cwd=project.project_path,
        env=env,
        stdout=stdout,
    )
    return result.stdout or ""


def git(*args: str, project: UVRevProject, capture_output: bool = False) -> str:
    """
    Execute git command in project directory

    Args:
        *args: Git command arguments
        project: Project to run command in
        capture_output: If True, capture and return stdout

    Returns:
        Command stdout if capture_output=True, otherwise an empty string
    """
    stdout = subprocess.PIPE if capture_output else constants.STDERR_FD
    return run_in(project, ("git", *args), stdout=stdout)


def uv_environ(project: UVRevProject, environ: Mapping[str, str]) -> dict[str, str]:
    """Environment variables for uv commands of a project

    >>> from uvrev.settings import Settings
    >>> env = uv_environ(
    ...     UVRevProject(Path("/project"), Settings(), SubprocessRunner(), TimingLog()),
    ...     {"VIRTUAL_ENV": "/home/user/.venv", "UV_PYTHON": "3.8", "KEEP_ME": "IN"},
    ... )
    >>> sorted(env.items())
    [('KEEP_ME', 'IN'), ('UV_COMPILE_BYTECODE', 'true')]
    """
    # VIRTUAL_ENV: disable warning about an activated environment
    # UV_PYTHON: the project uses the Python version pinned in .python-version,
    # otherwise uv would recreate the environment with another interpreter
    env = {k: v for k, v in environ.items() if k not in {"VIRTUAL_ENV", "UV_PYTHON"}}
    env["UV_COMPILE_BYTECODE"] = str(project.settings.compile_bytecode).lower()
    return env


def uv(*args: str, project: UVRevProject, capture_output: bool = False) -> str:
    """
    Execute uv command in project directory

    Args:
        *args: UV command arguments
        project: Project to run command in
        capture_output: If True, capture and return stdout

    Returns:
        Command stdout if capture_output=True, otherwise an empty string
    """
    stdout = subprocess.PIPE if capture_output else constants.STDERR_FD
    return run_in(project, ("uv", *args), uv_environ(project, os.environ), stdout)


def uv_run(*args: str, project: UVRevProject) -> int:
    """Run a command of the user with ``uv run`` in the folder of a project.

    The command writes to stdout, and its failure is no failure of uvrev:
    its exit code is returned, so ``uvrev run`` can exit with it.

    Args:
        *args: Arguments of ``uv run``, e.g. ``--no-sync pytest``.
        project: Project to run the command in.

    Returns:
        The exit code of the command (or of uv, if uv fails).
    """
    show_cwd_change(project.project_path)
    return execute(
        ("uv", "run", *args),
        project.runner,
        project.timings,
        cwd=project.project_path,
        env=uv_environ(project, os.environ),
        stdout=None,
        check=False,
        timed=False,
    ).returncode


class UvRunner(Protocol):
    """Runs uv for ``uvrev tool``, which is not bound to a project (see ``UvTool``)"""

    def __call__(
        self,
        *args: str,
        env: Mapping[str, str],
        stdin: str | None = None,
        capture_stdout: bool = False,
        capture_stderr: bool = False,
    ) -> str: ...


@dataclass(frozen=True)
class UvTool:
    """Runs uv for ``uvrev tool``, which is not bound to a project"""

    runner: Runner
    timings: Timings

    def __call__(
        self,
        *args: str,
        env: Mapping[str, str],
        stdin: str | None = None,
        capture_stdout: bool = False,
        capture_stderr: bool = False,
    ) -> str:
        """
        Execute uv

        Args:
            *args: UV command arguments
            env: Complete environment of the uv process
            stdin: Text given to uv on stdin
            capture_stdout: If True, capture and return stdout, otherwise write
                to stderr
            capture_stderr: If True, capture stderr, it is still shown after uv
                finished and given in the SubprocessFailure, so the caller can
                inspect it

        Returns:
            Command stdout if capture_stdout=True, otherwise an empty string

        Raises:
            SubprocessFailure: If uv fails
        """
        result = execute(
            ("uv", *args),
            self.runner,
            self.timings,
            env=env,
            stdin=stdin,
            stdout=subprocess.PIPE if capture_stdout else constants.STDERR_FD,
            stderr=subprocess.PIPE if capture_stderr else None,
        )
        return result.stdout or ""

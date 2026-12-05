"""The Python of an environment: the pinned request and the interpreter used.

``.python-version`` holds the *request* given to ``uv python pin`` (a version,
range, implementation or path), ``.python-version.lock`` the exact version of
the interpreter of the venv, which is asked directly.

Pinning a request is a step of a change (``operations.py``).
"""

import subprocess
from pathlib import Path

from packaging.version import InvalidVersion, Version

from . import constants
from .commands import execute, uv
from .exceptions import CommandNotFoundError, SubprocessFailure
from .types import Runner, Timings, UVRevProject


def get_python_version(project: UVRevProject) -> Version | None:
    """Get the exact version of the Python interpreter of the virtual environment.

    The interpreter is asked directly, as the linked interpreter can change
    without uv or uvrev noticing (e.g. a patch update of a managed Python).

    Args:
        project: Project to inspect.

    Returns:
        Version of the interpreter, None if the virtual environment does not exist.
    """
    python = project.interpreter
    return interpreter_version(python, project) if python else None


def interpreter_version(python: Path, project: UVRevProject) -> Version:
    """Ask a Python interpreter for its exact version.

    Args:
        python: The interpreter.
        project: Its runner and timings are used.

    Raises:
        SubprocessFailure: If the interpreter fails.
    """
    output = execute(
        (str(python), "-c", constants.PRINT_PYTHON_VERSION),
        project.runner,
        project.timings,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ).stdout
    return Version(output.strip())


def pinnable_interpreter(python: Path, runner: Runner, timings: Timings) -> Path:
    """The interpreter to pin for the path of an interpreter: its ``sys.executable``.

    A launcher (e.g. the trampoline of pixi) starts another interpreter. If
    the launcher is pinned, uv finds that the venv uses another interpreter and
    creates it again, reinstalling all packages, on every ``uv sync``.
    Symlinks are kept: Python reports the path it was started by.

    Args:
        python: Absolute path of an interpreter.
        runner: Starts the interpreter.
        timings: Records the time it took.

    Returns:
        The path the interpreter reports, unchanged if it is no file or fails
        (uv reports a wrong request).
    """
    if not python.is_file():
        return python
    try:
        output = execute(
            (str(python), "-c", constants.PRINT_EXECUTABLE),
            runner,
            timings,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ).stdout.strip()
    except (SubprocessFailure, CommandNotFoundError, OSError):
        return python
    return Path(output) if output else python


def update_python_lock(project: UVRevProject) -> None:
    """Write the exact Python version of the environment to the lock file.

    Kept unchanged if the virtual environment does not exist.
    """
    if version := get_python_version(project):
        project.python_lock_path.write_text(f"{version}\n")


def python_request(project: UVRevProject) -> str | None:
    """The Python request pinned for the environment (``.python-version``).

    It is what was given to ``uv python pin``: a version, but also a range,
    an implementation or a path. None if nothing is pinned.
    """
    if not project.python_version_path.is_file():
        return None
    return project.python_version_path.read_text().strip() or None


def pinned_minor_version(project: UVRevProject) -> str:
    """The minor version (e.g. "3.14") of the interpreter the pinned request selects.

    A request that is a version gives it directly, also if the interpreter
    is not installed yet (uv installs it with the next sync). Any other
    request (a range, an implementation, a path, or none pinned) is resolved
    by uv in the folder of the environment, like the following uv commands.

    Raises:
        SubprocessFailure: If uv finds no interpreter for the request.
    """
    request = python_request(project)
    if request is not None:
        version = minor_version(request)
        if version is not None:
            return version
    found = Version(
        uv("python", "find", "--show-version", project=project, capture_output=True)
    )
    return f"{found.major}.{found.minor}"


def minor_version(request: str) -> str | None:
    """The minor version of a request that is a version, None for other requests

    >>> minor_version("3.14"), minor_version("3.14.1"), minor_version("3.15.0a1")
    ('3.14', '3.14', '3.15')
    >>> minor_version("3"), minor_version(">=3.12"), minor_version("pypy@3.11")
    (None, None, None)
    """
    try:
        version = Version(request)
    except InvalidVersion:
        return None
    if len(version.release) < 2:  # noqa: PLR2004 - major.minor
        return None
    return f"{version.major}.{version.minor}"


def python_message(
    request: str | None,
    old: tuple[str | None, Version | None],
    new: tuple[str | None, Version | None],
) -> str:
    """Part of the revision message about a pinned Python request.

    Args:
        request: The Python request given by the user, None if none was given.
        old: Pinned request and exact interpreter version before the change.
        new: The same after the change.

    Returns:
        Empty if neither the pinned request nor the interpreter changed.

    Examples:
        >>> old = ("3.13", Version("3.13.9"))
        >>> python_message("3.14", old, ("3.14", Version("3.14.1")))
        'Upgraded Python: 3.13.9 → 3.14.1 (pinned 3.14)'
        >>> python_message("3.12", old, ("3.12", Version("3.12.3")))
        'Downgraded Python: 3.13.9 → 3.12.3 (pinned 3.12)'
        >>> python_message("cpython-3.13", old, ("cpython-3.13", Version("3.13.9")))
        'Pinned Python cpython-3.13'
        >>> python_message("3.13", (None, None), ("3.13", Version("3.13.9")))
        'Pinned Python 3.13'
        >>> python_message("3.13", old, old)
        ''
        >>> python_message(None, old, ("3.13", Version("3.13.10")))
        ''
    """
    if request is None or old == new:
        return ""
    old_version, new_version = old[1], new[1]
    if old_version is None or new_version is None or old_version == new_version:
        return f"Pinned Python {request}"
    action = "Upgraded" if new_version > old_version else "Downgraded"
    return f"{action} Python: {old_version} → {new_version} (pinned {request})"


def preview_python(project: UVRevProject, scratch: UVRevProject) -> str:
    """The exact Python version the environment would get, as lock file content.

    Only predicted if the pinned version changed and uv finds an interpreter
    for it. Otherwise the recorded version is kept: a newer patch version or an
    interpreter uv would download is only seen by the real command.
    """
    recorded = (
        project.python_lock_path.read_text()
        if project.python_lock_path.exists()
        else ""
    )
    if python_request(project) == python_request(scratch):
        return recorded
    try:
        python = uv("python", "find", project=scratch, capture_output=True).strip()
    except SubprocessFailure:
        return recorded
    return f"{interpreter_version(Path(python), scratch)}\n"

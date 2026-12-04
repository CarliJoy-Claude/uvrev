"""Basic types used by all modules: the project of an environment and its paths.

``UVRevProject`` knows where the files of an environment are, not what is in
them. This module only imports ``constants`` of uvrev. Also home of ``Revision``
and of the protocols of the services a project carries (``Runner``, ``Timings``),
which are implemented in ``commands.py``.
"""

import subprocess
import tomllib
from collections.abc import Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, NewType, Protocol, override

from packaging.requirements import Requirement
from packaging.utils import NormalizedName, canonicalize_name

from . import constants

if TYPE_CHECKING:
    # only for type checkers: this module must only import constants of uvrev
    from .settings import Settings

Revision = NewType("Revision", int)

# what was timed: "$ <command line>" for a command, "<function>()" for a step
type TimedName = str
type ElapsedSeconds = float


class Runner(Protocol):
    """Starts a process and waits for it, tests can give another one.

    Only starts processes: showing, timing and checking the command is done by
    ``commands.execute``.
    """

    def __call__(
        self,
        cmd: tuple[str, ...],
        *,
        cwd: Path | None,
        env: Mapping[str, str] | None,
        stdin: str | None,
        stdout: int | None,
        stderr: int | None,
    ) -> subprocess.CompletedProcess[str]: ...


class Timings(Protocol):
    """The times of the commands and steps of a call of uvrev"""

    def timed(self, name: TimedName, show: bool = True) -> AbstractContextManager[None]:
        """Measure the block and record it, also if it raises.

        Args:
            name: What is timed, see ``TimedName``.
            show: Show the time on stderr.
        """
        ...

    def entries(self) -> tuple[tuple[TimedName, ElapsedSeconds], ...]:
        """All recorded times, in the order the blocks ended"""
        ...


@dataclass(frozen=True)
class UVRevProject:
    """Represents a UV project with revision tracking"""

    project_path: Path
    # always the loaded settings: the caller does not have to know who uses them
    settings: "Settings" = field(compare=False)
    # starts the commands of the project
    runner: Runner = field(compare=False)
    # the times of the commands and steps, shown in the JSON report
    timings: Timings = field(compare=False)

    @property
    def pyproject_path(self) -> Path:
        return self.project_path / constants.PYPROJECT_FILE

    @property
    def lock_path(self) -> Path:
        return self.project_path / constants.LOCK_FILE

    @property
    def python_version_path(self) -> Path:
        """The pinned Python request (e.g. a version, range or path), used by uv"""
        return self.project_path / constants.PYTHON_VERSION_FILE

    @property
    def python_lock_path(self) -> Path:
        """Exact version of the Python interpreter of the environment"""
        return self.project_path / constants.PYTHON_VERSION_LOCK_FILE

    @property
    def source_paths(self) -> tuple[Path, ...]:
        """The files that define the environment, changed by uv and uvrev"""
        return (self.pyproject_path, self.lock_path, self.python_version_path)

    @property
    def tracked_paths(self) -> tuple[Path, ...]:
        """The files whose state is tracked in the revisions"""
        return (*self.source_paths, self.python_lock_path)

    @property
    def venv_path(self) -> Path:
        return self.project_path / ".venv"

    @property
    def site_packages(self) -> tuple[Path, ...]:
        """The site-packages directories of the venv (empty if not created yet)

        lib64 is usually a symlink to lib, so the real paths are deduplicated.
        """
        found = (
            *self.venv_path.glob("lib*/python*/site-packages"),
            *self.venv_path.glob("Lib/site-packages"),
        )
        return tuple(dict.fromkeys(path.resolve() for path in found))

    @property
    def interpreter(self) -> Path | None:
        """The Python interpreter of the venv, None if the venv does not exist"""
        for python in (
            self.venv_path / "bin" / "python",
            self.venv_path / "Scripts" / "python.exe",
        ):
            if python.exists():
                return python
        return None

    @property
    def created_marker_path(self) -> Path:
        """Exists if the environment was created completely"""
        return self.project_path / constants.CREATED_MARKER_FILE

    @property
    def unprotected_marker_path(self) -> Path:
        """Exists while the venv is unprotected by ``uvrev unprotect``"""
        return self.project_path / constants.UNPROTECTED_MARKER_FILE

    def created_successfully(self) -> bool:
        return self.created_marker_path.exists()

    def exists(self) -> bool:
        """
        Check if project exists

        >>> import tempfile
        >>> from uvrev.commands import SubprocessRunner, TimingLog
        >>> from uvrev.settings import Settings
        >>> with tempfile.TemporaryDirectory() as td:
        ...     p = UVRevProject(Path(td), Settings(), SubprocessRunner(), TimingLog())
        ...     p.exists()
        False
        """
        if not self.project_path.exists() or not self.pyproject_path.exists():
            return False
        data = tomllib.loads(self.pyproject_path.read_text())
        return data.get("tool", {}).get("uv", {}).get("package") is False


class NormalizedRequirement(Requirement):
    """Requirement with normalized name

    The name is normalized whenever it is set (``Requirement.__init__`` sets
    it as well), so it is a ``NormalizedName`` and still accepts any ``str``.
    """

    _normalized_name: NormalizedName

    # mypy does not see @override on a property with a setter:
    # https://github.com/python/mypy/issues/15900
    @property  # type: ignore[explicit-override]
    @override
    def name(self) -> NormalizedName:
        return self._normalized_name

    @name.setter
    @override
    def name(self, value: str) -> None:
        self._normalized_name = canonicalize_name(value)

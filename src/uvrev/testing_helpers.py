"""Helpers for the tests of uvrev: never imported by uvrev itself.

Plain functions, types and constants that several test modules share.
Fixtures stay in ``tests/conftest.py`` (they can use these helpers); a helper
used by only one test module stays in it.

They are part of the package, as pytest runs the tests with
``--import-mode=importlib``: the folder of the tests is not on ``sys.path``,
so a test module can not import another one (see
https://docs.pytest.org/en/stable/explanation/pythonpath.html).
``tests/test_layers.py`` checks that no other module of uvrev imports this one.
"""

import json
import subprocess
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final, Protocol, override

from click.testing import CliRunner, Result
from packaging.utils import NormalizedName

from . import cli, constants
from .commands import SubprocessRunner, git
from .reporting import Services
from .settings import load_settings
from .types import UVRevProject
from .verify import Problem, Verifier, VerifyResult

# the package installed in the sample project (tests/data/sample)
SAMPLE: Final[NormalizedName] = NormalizedName("sampleproject")

# the fields of every JSON report that come first
REPORT_HEADER: Final[tuple[str, ...]] = (
    "schema_version",
    "status",
    "command",
    "arguments",
    "options",
)

# the changes of a report without any change
NO_CHANGES: Final[Mapping[str, list[str]]] = MappingProxyType(
    {
        "added": [],
        "updated": [],
        "downgraded": [],
        "removed": [],
    }
)


class Invoker(Protocol):
    """Runs the cli with the given arguments (the fixture ``invoke``)"""

    def __call__(self, *args: str) -> Result: ...


class FailingChmod(SubprocessRunner):
    """Starts the processes, but chmod fails (e.g. a file system that refuses it)"""

    @override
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
        if cmd[0] == constants.CHMOD_COMMAND:
            return subprocess.CompletedProcess(cmd, 1, "", "")
        return super().__call__(
            cmd, cwd=cwd, env=env, stdin=stdin, stdout=stdout, stderr=stderr
        )


def invoke_cli(*args: str) -> Result:
    """Run the cli with the given arguments"""
    return CliRunner().invoke(cli.cli, args=args)


def invoke_with_verify(verify: Verifier, *args: str) -> Result:
    """Run the cli with another verify, e.g. one that fails"""
    services = Services(load_settings(), verify=verify)
    return CliRunner().invoke(cli.cli, args=args, obj=services)


def unfixable(project: UVRevProject, fix: bool) -> VerifyResult:
    """A verify that always leaves a problem"""
    problems = (Problem("modified", Path("broken.py"), None),)
    return VerifyResult(problems, problems)


def writable_paths(venv: Path) -> tuple[Path, ...]:
    """All files and directories of the venv with any write permission.

    Without the files that stay writable in a protected venv (the lock file of
    uv and pyvenv.cfg).
    """
    paths = (venv, *venv.rglob("*")) if venv.is_dir() else ()
    return tuple(
        path
        for path in paths
        if not path.is_symlink()
        and path.lstat().st_mode & 0o222
        and path.relative_to(venv).as_posix() not in constants.WRITABLE_VENV_FILES
    )


def sample_module(project: UVRevProject) -> Path:
    """A file of sampleproject in the venv of the project"""
    return project.site_packages[0] / "sample" / "simple.py"


def create_fake_env(path: Path, is_package: bool = False) -> None:
    """The files that make a folder an environment, without running uv"""
    path.mkdir(parents=True, exist_ok=True)
    (path / constants.LOCK_FILE).touch()
    if is_package:
        (path / constants.PYPROJECT_FILE).touch()
    else:
        (path / constants.PYPROJECT_FILE).write_text("[tool.uv]\npackage = false\n")


def uncommitted(project: UVRevProject) -> str:
    """The changes in the folder of the project since the last commit (git status)"""
    return git("status", "--porcelain", project=project, capture_output=True)


def json_report(result: Result, exit_code: int = 0) -> dict[str, Any]:
    """Parse the report: nothing else is on stdout, the common fields come first.

    The timings (last, the whole command main() at the end) are checked and
    removed, as their values change with every run.
    """
    assert result.exit_code == exit_code, result.output
    data: dict[str, Any] = json.loads(result.stdout)
    assert tuple(data)[: len(REPORT_HEADER)] == REPORT_HEADER
    assert tuple(data)[-2:] == ("error_message", "timings")
    timings = data.pop("timings")
    assert all(set(entry) == {"cmd", "seconds"} for entry in timings)
    assert all(entry["seconds"] >= 0 for entry in timings)
    assert timings[-1]["cmd"] == "main()"
    assert data["schema_version"] == 2
    assert data["status"] == ("error" if exit_code else "success")
    assert (data["error_message"] is None) is (exit_code == 0)
    return data

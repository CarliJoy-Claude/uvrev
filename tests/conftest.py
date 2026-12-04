import json
import os
import shutil
import subprocess
from collections.abc import Generator, Mapping
from pathlib import Path
from textwrap import dedent
from types import MappingProxyType
from typing import Any, Final, Protocol

import pytest
from click.testing import CliRunner, Result
from packaging.utils import NormalizedName
from platformdirs import user_cache_path, user_data_path

import uvrev.cli
from uvrev import constants, environment, operations, revisions
from uvrev.commands import SubprocessRunner, TimingLog, git
from uvrev.reporting import Services
from uvrev.settings import Settings, load_settings
from uvrev.types import Runner, UVRevProject
from uvrev.verify import Problem, Verifier, VerifyResult

# platformdirs folders of uvrev, isolated in tmp_path by isolate_settings
XDG_FOLDERS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "XDG_CONFIG_HOME": "config",
        "XDG_DATA_HOME": "data",
        "XDG_CACHE_HOME": "cache",
    }
)


@pytest.fixture
def fake_basedir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    base_dir = tmp_path / "fake_basedir"
    monkeypatch.setenv("UVREV_BASE", str(base_dir))
    return base_dir


@pytest.fixture(autouse=True)
def fix_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Fix environemnt to deliver the same test results everywhere
    """
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    monkeypatch.delenv("UV_FROZEN", raising=False)
    monkeypatch.delenv("UV_LOCKED", raising=False)
    monkeypatch.setenv("UV_LINK_MODE", "copy")


# folders of uv that are kept while the XDG folders are isolated
UV_FOLDERS: Final[Mapping[str, tuple[str, ...]]] = MappingProxyType(
    {
        "UV_CACHE_DIR": ("cache", "dir"),
        "UV_PYTHON_INSTALL_DIR": ("python", "dir"),
    }
)


@pytest.fixture(scope="session")
def uv_folders() -> dict[str, str]:
    """The cache and the managed Pythons of uv, before the XDG folders are isolated"""
    return {
        name: subprocess.run(
            ("uv", *args), capture_output=True, text=True, check=True
        ).stdout.strip()
        for name, args in UV_FOLDERS.items()
    }


@pytest.fixture(autouse=True)
def isolate_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, uv_folders: dict[str, str]
) -> Path:
    """
    Never use the settings and folders of the user running the tests

    All ``UVREV_*`` variables are removed (autouse fixtures are set up before
    the others, so ``fake_basedir`` sets ``UVREV_BASE`` afterwards) and the
    folders of platformdirs (``constants.config_file()``, ``get_base_dir()``,
    ``get_cache_dir()``) point into ``tmp_path``.

    uv derives its cache and the folder of its managed Pythons from the XDG
    folders as well: they are kept, so the tests use the cache (tests that
    need a private one set ``UV_CACHE_DIR`` themselves) and find the same
    Pythons as the user.

    Returns:
        Path of the (not yet existing) settings file
    """
    for name in os.environ:
        if name.startswith("UVREV_"):
            monkeypatch.delenv(name)
    for name, folder in uv_folders.items():
        monkeypatch.setenv(name, folder)
    # platformdirs uses the XDG variables on Linux (CI), not on Windows
    for name, folder in XDG_FOLDERS.items():
        monkeypatch.setenv(name, str(tmp_path / folder))
    paths = (constants.config_file(), user_data_path("uvrev"), user_cache_path("uvrev"))
    for path in paths:
        assert path.is_relative_to(tmp_path), f"{path} is not isolated"
    return constants.config_file()


@pytest.fixture(scope="session", autouse=True)
def configure_git(
    tmp_path_factory: pytest.TempPathFactory,
) -> Generator[None, None, None]:
    """
    Configure git to run tests everywhere identical and without user interaction
    """
    git_conf_dir = tmp_path_factory.mktemp("git")
    git_conf = git_conf_dir / "config"
    config = dedent(
        """
        [user]
        name = Testuser
        email = test@example.com

        [init]
        defaultBranch = main

        [commit]
        gpgsign = false
        """
    )
    git_conf.write_text(config)
    mp = pytest.MonkeyPatch()
    mp.setenv("GIT_CONFIG_NOSYSTEM", "true")
    mp.setenv("GIT_CONFIG_GLOBAL", str(git_conf))
    yield
    mp.undo()


@pytest.fixture
def data_dir() -> Path:
    return Path(__file__).parent / "data"


class Invoker(Protocol):
    def __call__(self, *args: str) -> Result: ...


def invoke_cli(*args: str) -> Result:
    """Run the cli with the given arguments"""
    return CliRunner().invoke(uvrev.cli.cli, args=args)


@pytest.fixture
def invoke() -> Invoker:
    """Run the cli with the given arguments"""
    return invoke_cli


def invoke_with_verify(verify: Verifier, *args: str) -> Result:
    """Run the cli with another verify, e.g. one that fails"""
    services = Services(load_settings(), verify=verify)
    return CliRunner().invoke(uvrev.cli.cli, args=args, obj=services)


def unfixable(project: UVRevProject, fix: bool) -> VerifyResult:
    """A verify that always leaves a problem"""
    problems = (Problem("modified", Path("broken.py"), None),)
    return VerifyResult(problems, problems)


@pytest.fixture
def project_path(fake_basedir: Path) -> Path:
    """Folder of the project: the default environment.

    Override it in a module or class, or with ``pytest.mark.parametrize``.
    """
    return fake_basedir / constants.DEFAULT_ENV


@pytest.fixture
def settings() -> Settings:
    """Settings of the project.

    Override it in a module or class, or with ``pytest.mark.parametrize``.
    """
    return Settings()


@pytest.fixture
def timings() -> TimingLog:
    """The times of the commands and steps of the test"""
    return TimingLog()


@pytest.fixture
def runner() -> Runner:
    """Starts the commands: the real processes"""
    return SubprocessRunner()


@pytest.fixture
def project(
    project_path: Path, settings: Settings, runner: Runner, timings: TimingLog
) -> UVRevProject:
    """The project in ``project_path``, it is not created"""
    return UVRevProject(project_path, settings, runner, timings)


@pytest.fixture
def sample_project(project: UVRevProject, data_dir: Path) -> UVRevProject:
    """Create a project with a lock file that is not yet installed"""
    environment.create_env(project)
    shutil.copytree(data_dir / "sample", project.project_path, dirs_exist_ok=True)
    revisions.create_revision(project, "Add sampleproject")
    return project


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


@pytest.fixture
def synced_project(sample_project: UVRevProject) -> UVRevProject:
    """The sample project with installed packages and a protected venv"""
    operations.sync_packages(sample_project)
    return sample_project


@pytest.fixture
def upgradeable_project(project: UVRevProject, data_dir: Path) -> UVRevProject:
    """Project with sampleproject 3.0.0 (upgradeable to 4.0.0) and peppercorn 0.5

    The packages are locked, but not installed: the lock file of the test data
    can not be synced with every Python version.
    """
    environment.create_env(project)
    shutil.copytree(data_dir / "upgradeable", project.project_path, dirs_exist_ok=True)
    revisions.create_revision(project, "Add sampleproject")
    return project


def permissions(venv: Path) -> dict[Path, int]:
    """The mode of all files and folders of a venv (links are skipped)"""
    paths = (venv, *venv.rglob("*")) if venv.is_dir() else ()
    return {path: path.lstat().st_mode for path in paths if not path.is_symlink()}


SAMPLE: Final[NormalizedName] = NormalizedName("sampleproject")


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

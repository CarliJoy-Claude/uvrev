from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from textwrap import dedent
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

import pytest
from platformdirs import user_cache_path, user_data_path

from uvrev import constants, environment, operations, revisions
from uvrev.commands import SubprocessRunner, TimingLog
from uvrev.settings import Settings
from uvrev.testing_helpers import invoke_cli
from uvrev.types import UVRevProject

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping

    from uvrev.testing_helpers import Invoker
    from uvrev.types import Runner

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
def uv_folders(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    """The cache and the managed Pythons of uv, before the XDG folders are isolated

    Every worker of pytest-xdist gets its own cache: a repair removes the
    package it reinstalls from the cache (``uv cache clean --force``), also
    while another worker installs it.
    """
    folders = {
        name: subprocess.run(
            ("uv", *args), capture_output=True, text=True, check=True
        ).stdout.strip()
        for name, args in UV_FOLDERS.items()
    }
    # set in the workers of pytest-xdist (its fixture worker_id is missing
    # if the tests run without the plugin: -p no:xdist)
    if os.environ.get("PYTEST_XDIST_WORKER", ""):
        folders["UV_CACHE_DIR"] = str(tmp_path_factory.getbasetemp() / "uv-cache")
    return folders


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


@pytest.fixture
def invoke() -> Invoker:
    """Run the cli with the given arguments"""
    return invoke_cli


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

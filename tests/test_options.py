"""The options shared by the commands: --env and the base folder"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import click
import pytest

from uvrev import constants
from uvrev._testing_helpers import create_fake_env
from uvrev.options import env_option_callback, get_base_dir

if TYPE_CHECKING:
    from pathlib import Path


class TestEnvOptionCallback:
    @pytest.mark.parametrize(
        "project_name",
        [
            "simple",
            "with-dashes",
            "with_underscores",
            "MixedCase",
        ],
    )
    def test_various_names(self, project_name: str, fake_basedir: Path) -> None:
        """Handles various naming conventions."""
        create_fake_env(fake_basedir / project_name)
        project = env_option_callback(None, None, project_name)

        assert project.project_path.name == project_name

    def test_selected_missing(self, fake_basedir: Path) -> None:
        """Raise exception if the selected env is missing"""
        with pytest.raises(click.BadParameter, match=r"'foobar' does not exist"):
            env_option_callback(None, None, "foobar")

    def test_default_missing(self, fake_basedir: Path) -> None:
        """Raise exception if default env is missing"""
        with pytest.raises(click.BadParameter, match=r"'base' does not exist"):
            env_option_callback(None, None, None)

    def test_default_is_existing(self, fake_basedir: Path) -> None:
        """Give default correctly, if existing"""
        create_fake_env(fake_basedir / constants.DEFAULT_ENV)
        project = env_option_callback(None, None, None)
        assert project.project_path.name == constants.DEFAULT_ENV

    def test_default_use_venv(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """An activated uvrev env is the default"""
        create_fake_env(tmp_path)
        monkeypatch.setenv("VIRTUAL_ENV", str(tmp_path / ".venv"))
        project = env_option_callback(None, None, None)
        assert project.project_path == tmp_path

    def test_default_ignore_own_venv(
        self, monkeypatch: pytest.MonkeyPatch, fake_basedir: Path
    ) -> None:
        """The venv running uvrev itself is ignored"""
        create_fake_env(fake_basedir / constants.DEFAULT_ENV)
        monkeypatch.setenv("VIRTUAL_ENV", sys.prefix)
        project = env_option_callback(None, None, None)
        assert project.project_path.name == constants.DEFAULT_ENV

    def test_ignore_if_env_is_package(
        self, fake_basedir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A package is most likely no uvrev env, but a normal uv project"""
        active_env = tmp_path / "active"
        create_fake_env(active_env, is_package=True)
        create_fake_env(fake_basedir / "base", is_package=False)
        monkeypatch.setenv("VIRTUAL_ENV", str(active_env / ".venv"))

        project = env_option_callback(None, None, None)
        assert project.project_path.name == constants.DEFAULT_ENV


class TestGetBaseDir:
    def test_env_undefined(self, tmp_path: Path) -> None:
        """If UVREV_BASE is not defined, use user_data_path (XDG_DATA_HOME)"""
        result = get_base_dir()

        assert result == tmp_path / "data" / "uvrev"
        assert result.is_dir()

    def test_env_defined(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        """UVREV_BASE defines the base_dir"""
        target = tmp_path / "base_dir"
        monkeypatch.setenv("UVREV_BASE", str(target))

        result = get_base_dir()

        assert result == target
        assert result.is_dir()
        assert result.is_absolute()

"""Revisions: the files of an environment are reset to the ones of a revision"""

from __future__ import annotations

from typing import TYPE_CHECKING

import click
import pytest

from uvrev.commands import git
from uvrev.revisions import reset_on_failure, restore_files
from uvrev.types import Revision

if TYPE_CHECKING:
    from uvrev.types import UVRevProject


def without_pin(project: UVRevProject) -> None:
    """Create revision 99 without .python-version, like environments of old uvrev versions"""
    git("rm", "--quiet", ".python-version", project=project)
    git("commit", "--quiet", "-m", "(rev 99) without pin", project=project)
    git("tag", "-m", "(rev 99)", "--annotate", "rev_99", project=project)


def test_restore_removes_files_not_in_revision(sample_project: UVRevProject) -> None:
    without_pin(sample_project)
    git("checkout", "rev_0", "--", ".python-version", project=sample_project)

    restore_files(sample_project, sample_project, Revision(99))

    assert not sample_project.python_version_path.exists()
    assert sample_project.pyproject_path.exists()


def test_reset_removes_files_not_in_revision(sample_project: UVRevProject) -> None:
    without_pin(sample_project)
    sample_project.python_version_path.write_text("3.99\n")

    with pytest.raises(click.ClickException), reset_on_failure(sample_project):
        raise click.ClickException("uv failed")

    assert not sample_project.python_version_path.exists()
    assert sample_project.pyproject_path.exists()

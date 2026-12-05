"""Unprotect an environment for a hotfix and repair it afterwards.

``uvrev unprotect`` is meant for hotfixes: it must be fast and always work.
So it only makes the venv writable and marks the environment as unprotected
(``.unprotected``, its content does not matter).

The next command that protects the environment brings the venv back into a
valid state first, like ``uvrev verify --fix``: it only contains the files of
the packages locked in uv.lock, with the content of their wheels, and the
files of the venv itself as uv creates them. The venv and the uv cache are
kept, so running processes are not disturbed.
"""

from dataclasses import dataclass
from pathlib import Path

import click
from packaging.utils import NormalizedName

from . import constants
from .io import exclude_from_git
from .protection import unprotect
from .types import UVRevProject
from .verify import find_problems, fix_problems


@dataclass(frozen=True)
class RepairResult:
    """What was done to bring an unprotected venv into a valid state"""

    # reinstalled packages
    packages: tuple[NormalizedName, ...]
    # removed files that no package installed
    removed_files: tuple[Path, ...]
    # True if the files of the venv itself were created again
    regenerated: bool = False


def mark_unprotected(project: UVRevProject) -> bool:
    """Make the venv writable for a hotfix and mark the environment.

    Nothing is scanned, so it is fast. The mark is written first: if uvrev is
    stopped while the venv is made writable, the environment is repaired
    anyway. The venv is made writable also if it is marked already, so an
    unprotect that did not finish can be repeated.

    Returns:
        True if the environment was not marked before.
    """
    path = project.unprotected_marker_path
    changed = not path.exists()
    exclude_from_git(project, constants.UNPROTECTED_MARKER_FILE)
    path.touch()
    unprotect(project)
    return changed


def repair(project: UVRevProject) -> RepairResult | None:
    """Bring the venv of an unprotected environment into a valid state.

    Every file is compared with the hash of its package like
    ``uvrev verify --fix``, and the files of the venv itself are created again.
    A package that was replaced by another build of the same version (with a
    matching RECORD) is found by ``uv sync``, which reinstalls it from the
    source in ``uv.lock``.

    Afterwards the venv is protected (if enabled) and the mark is removed.
    If it fails, the environment stays marked.

    Returns:
        What was done, None if the environment is not marked as unprotected.
    """
    path = project.unprotected_marker_path
    if not path.exists():
        return None
    click.echo("Repairing the unprotected environment", err=True)
    result = RepairResult(
        *fix_problems(project, find_problems(project), regenerate=True)
    )
    path.unlink()
    return result

from __future__ import annotations

import os
import stat
import subprocess
from typing import TYPE_CHECKING, Final

import pytest

from uvrev import constants
from uvrev.commands import uv, uv_environ
from uvrev.exceptions import ChmodNotFoundError, SubprocessFailure
from uvrev.protection import protect, unprotect, writable_venv
from uvrev.settings import Settings
from uvrev.testing_helpers import writable_paths

if TYPE_CHECKING:
    from pathlib import Path

    from uvrev.testing_helpers import Invoker
    from uvrev.types import UVRevProject


def mode(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


@pytest.fixture
def fake_venv_project(project: UVRevProject, tmp_path: Path) -> UVRevProject:
    """A project with a fake venv: a file, a script and a symlink to an outside file"""
    venv = project.venv_path
    (venv / "lib").mkdir(parents=True)
    (venv / "bin").mkdir()
    (venv / "lib" / "module.py").write_text("x = 1")
    (venv / "lib" / "module.py").chmod(0o640)
    (venv / "bin" / "script").write_text("#!/bin/sh")
    (venv / "bin" / "script").chmod(0o755)

    outside = tmp_path / "python"
    outside.write_text("interpreter")
    outside.chmod(0o755)
    (venv / "bin" / "python").symlink_to(outside)
    return project


MISSING_CHMOD: Final[str] = "uvrev-test-missing-chmod"


class TestProtect:
    def test_removes_write_keeps_rest(self, fake_venv_project: UVRevProject) -> None:
        protect(fake_venv_project)

        venv = fake_venv_project.venv_path
        assert mode(venv) == 0o555
        # read permissions are kept as they are (not readable for others)
        assert mode(venv / "lib" / "module.py") == 0o440
        assert mode(venv / "bin" / "script") == 0o555
        assert writable_paths(venv) == ()

    @pytest.mark.parametrize("name", constants.WRITABLE_VENV_FILES)
    def test_stays_writable_for_owner(
        self, fake_venv_project: UVRevProject, name: str
    ) -> None:
        """uv opens the lock of the venv for writing, also to only read the venv,
        and rewrites pyvenv.cfg"""
        path = fake_venv_project.venv_path / name
        path.touch()
        path.chmod(0o664)

        protect(fake_venv_project)

        assert mode(path) == 0o644
        assert mode(fake_venv_project.venv_path) == 0o555

    @pytest.mark.parametrize("name", constants.WRITABLE_VENV_FILES)
    def test_linked_writable_untouched(
        self, fake_venv_project: UVRevProject, tmp_path: Path, name: str
    ) -> None:
        """A link is not followed: its target stays as it is"""
        outside = tmp_path / "outside"
        outside.touch()
        outside.chmod(0o444)
        (fake_venv_project.venv_path / name).symlink_to(outside)

        protect(fake_venv_project)

        assert mode(outside) == 0o444

    def test_symlink_target_untouched(
        self, fake_venv_project: UVRevProject, tmp_path: Path
    ) -> None:
        """The interpreter the venv links to must not be changed"""
        protect(fake_venv_project)

        assert mode(tmp_path / "python") == 0o755

    def test_unprotect(self, fake_venv_project: UVRevProject) -> None:
        protect(fake_venv_project)

        unprotect(fake_venv_project)

        venv = fake_venv_project.venv_path
        assert mode(venv / "lib") == 0o755
        assert mode(venv / "lib" / "module.py") == 0o640
        assert mode(venv / "bin" / "script") == 0o755

    @pytest.mark.parametrize(
        "settings", [Settings(protect_mode="go-w", unprotect_mode="g+w")]
    )
    def test_configured_modes(self, fake_venv_project: UVRevProject) -> None:
        (fake_venv_project.venv_path / "lib" / "module.py").chmod(0o666)

        protect(fake_venv_project)
        assert mode(fake_venv_project.venv_path / "lib" / "module.py") == 0o644

        unprotect(fake_venv_project)
        assert mode(fake_venv_project.venv_path / "lib" / "module.py") == 0o664

    @pytest.mark.parametrize("settings", [Settings(chmod_command=MISSING_CHMOD)])
    def test_missing_venv(self, project: UVRevProject) -> None:
        """Nothing happens if the venv does not exist (yet), chmod is not needed"""

        protect(project)
        unprotect(project)

    @pytest.mark.parametrize("settings", [Settings(protect_mode="bogus")])
    def test_invalid_mode(self, fake_venv_project: UVRevProject) -> None:

        with pytest.raises(SubprocessFailure, match=r"chmod -R bogus \.venv"):
            protect(fake_venv_project)

    @pytest.mark.parametrize("settings", [Settings(chmod_command=MISSING_CHMOD)])
    def test_chmod_missing(self, fake_venv_project: UVRevProject) -> None:

        with pytest.raises(ChmodNotFoundError) as exc_info:
            protect(fake_venv_project)

        message = exc_info.value.format_message()
        assert f"'{MISSING_CHMOD}' command was not found" in message
        assert "protect = false" in message
        assert "UVREV_PROTECT=false" in message


@pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0,
    reason="root ignores file permissions (CI runs the tests as a normal user)",
)
class TestDenied:
    """The protection really denies changes"""

    def test_write(self, fake_venv_project: UVRevProject) -> None:
        protect(fake_venv_project)

        with pytest.raises(PermissionError):
            (fake_venv_project.venv_path / "lib" / "module.py").write_text("x = 2")

    def test_create_and_delete(self, fake_venv_project: UVRevProject) -> None:
        protect(fake_venv_project)

        with pytest.raises(PermissionError):
            (fake_venv_project.venv_path / "lib" / "new.py").touch()
        with pytest.raises(PermissionError):
            (fake_venv_project.venv_path / "lib" / "module.py").unlink()

    def test_writable_again(self, fake_venv_project: UVRevProject) -> None:
        protect(fake_venv_project)

        with writable_venv(fake_venv_project):
            (fake_venv_project.venv_path / "lib" / "module.py").write_text("x = 2")
            (fake_venv_project.venv_path / "lib" / "new.py").touch()


class TestWritableVenv:
    def test_protected_afterwards(self, fake_venv_project: UVRevProject) -> None:
        protect(fake_venv_project)

        with writable_venv(fake_venv_project):
            assert mode(fake_venv_project.venv_path / "lib" / "module.py") == 0o640

        assert writable_paths(fake_venv_project.venv_path) == ()

    def test_protected_after_failure(self, fake_venv_project: UVRevProject) -> None:
        with pytest.raises(RuntimeError), writable_venv(fake_venv_project):
            raise RuntimeError("uv failed")

        assert writable_paths(fake_venv_project.venv_path) == ()

    def test_venv_created_within(self, project: UVRevProject) -> None:
        """uv may create the venv within the block, it is protected anyway"""
        project.project_path.mkdir(parents=True)

        with writable_venv(project):
            project.venv_path.mkdir()

        assert mode(project.venv_path) == 0o555

    @pytest.mark.parametrize(
        "settings", [Settings(protect=False, chmod_command=MISSING_CHMOD)]
    )
    def test_protection_disabled(self, fake_venv_project: UVRevProject) -> None:
        """Without protection nothing is changed, chmod is not needed"""

        with writable_venv(fake_venv_project):
            pass

        assert mode(fake_venv_project.venv_path / "lib" / "module.py") == 0o640


class TestCli:
    def test_changes_keep_protection(self, synced_project: UVRevProject) -> None:
        assert writable_paths(synced_project.venv_path) == ()

    def test_protect_unprotect(
        self, invoke: Invoker, synced_project: UVRevProject
    ) -> None:
        result = invoke("unprotect")

        assert result.exit_code == 0
        assert "chmod -R u+w .venv" in result.output
        assert "next change of the environment repairs and protects it" in result.output
        assert writable_paths(synced_project.venv_path) != ()

        result = invoke("protect")

        assert result.exit_code == 0
        assert "chmod -R a-w .venv" in result.output
        assert writable_paths(synced_project.venv_path) == ()

    def test_protection_disabled(
        self,
        invoke: Invoker,
        synced_project: UVRevProject,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("UVREV_PROTECT", "false")

        result = invoke("protect")

        assert result.exit_code == 0
        assert "Run 'uvrev unprotect' before changing" in result.output

        result = invoke("unprotect")

        assert result.exit_code == 0
        assert "The next change of the environment repairs it again." in result.output

    def test_chmod_missing(
        self,
        invoke: Invoker,
        synced_project: UVRevProject,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("UVREV_CHMOD_COMMAND", MISSING_CHMOD)

        result = invoke("sync")

        assert result.exit_code == 1
        assert f"'{MISSING_CHMOD}' command was not found" in result.output
        assert "UVREV_PROTECT=false" in result.output

    def test_run_syncs_first(
        self, invoke: Invoker, sample_project: UVRevProject
    ) -> None:
        """A venv not in sync is synced before running, the run itself is protected"""
        # the lock file of the test data is not up to date with its pyproject.toml
        uv("lock", project=sample_project)

        result = invoke("run", "python", "-c", "import sample")

        assert result.exit_code == 0
        assert "uv sync --locked\n" in result.output
        assert writable_paths(sample_project.venv_path) == ()

    def test_run_exit_code(self, invoke: Invoker, sample_project: UVRevProject) -> None:
        """uvrev run exits with the exit code of the command, it is no failure of uvrev"""
        uv("lock", project=sample_project)

        result = invoke("run", "python", "-c", "raise SystemExit(3)")

        assert result.exit_code == 3, result.output
        assert "Error" not in result.output
        # the command of the user is shown, but not timed: no time after its output
        assert result.stderr.splitlines()[-1].endswith("raise SystemExit(3)'")


def test_uv_locks_protected_venv(synced_project: UVRevProject) -> None:
    """uv can take its lock to read a protected venv (it only warns if it can not)"""
    assert writable_paths(synced_project.venv_path) == ()

    result = subprocess.run(
        ("uv", "--verbose", "sync", "--frozen", "--check"),
        cwd=synced_project.project_path,
        env=uv_environ(synced_project, os.environ),
        capture_output=True,
        text=True,
        check=True,
    )

    assert "Failed to acquire environment lock" not in result.stderr

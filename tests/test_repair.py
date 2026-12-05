"""uvrev unprotect for a hotfix, and the repair by the next protecting command"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from uvrev.exceptions import SubprocessFailure
from uvrev.protection import protect, unprotect, writable_venv
from uvrev.repair import RepairResult, mark_unprotected, repair
from uvrev.settings import Settings
from uvrev.testing_helpers import (
    SAMPLE,
    json_report,
    sample_module,
    uncommitted,
    writable_paths,
)
from uvrev.types import UVRevProject
from uvrev.verify import Problem, find_problems, verify

if TYPE_CHECKING:
    from uvrev.commands import TimingLog
    from uvrev.testing_helpers import Invoker
    from uvrev.types import Runner


def marked(project: UVRevProject) -> bool:
    return project.unprotected_marker_path.exists()


@pytest.fixture
def unprotected(synced_project: UVRevProject) -> UVRevProject:
    mark_unprotected(synced_project)
    return synced_project


class TestUnprotect:
    def test_marks_and_makes_writable(self, synced_project: UVRevProject) -> None:
        assert mark_unprotected(synced_project)

        assert marked(synced_project)
        assert writable_paths(synced_project.venv_path) != ()
        # the marker is ignored by git
        assert uncommitted(synced_project) == ""

    def test_again(self, unprotected: UVRevProject) -> None:
        """Marked already: the venv is made writable again (an unprotect that
        did not finish can be repeated)"""
        protect(unprotected)

        assert not mark_unprotected(unprotected)

        assert marked(unprotected)
        assert writable_paths(unprotected.venv_path) != ()

    def test_chmod_fails(
        self, synced_project: UVRevProject, runner: Runner, timings: TimingLog
    ) -> None:
        """The mark is written first: the venv is repaired anyway"""
        broken = UVRevProject(
            synced_project.project_path,
            Settings(unprotect_mode="bogus"),
            runner,
            timings,
        )

        with pytest.raises(Exception, match="chmod"):
            mark_unprotected(broken)

        assert marked(synced_project)

    def test_writable_venv_keeps_marker(self, unprotected: UVRevProject) -> None:
        """Changes by uvrev itself neither create nor change the mark"""
        with writable_venv(unprotected):
            pass

        assert marked(unprotected)

    def test_writable_venv_creates_no_marker(
        self, synced_project: UVRevProject
    ) -> None:
        with writable_venv(synced_project):
            pass
        unprotect(synced_project)
        protect(synced_project)

        assert not marked(synced_project)


class TestRepair:
    def test_not_marked(self, synced_project: UVRevProject) -> None:
        assert repair(synced_project) is None

    def test_repair(self, unprotected: UVRevProject) -> None:
        site = unprotected.site_packages[0]
        sample_module(unprotected).write_text("print('hotfix')")
        (unprotected.venv_path / "bin" / "sample").unlink()
        extra = site / "extra.py"
        extra.write_text("")
        orphan = site / "sample" / "__pycache__" / "gone.cpython-399.pyc"
        orphan.parent.mkdir(exist_ok=True)
        orphan.write_bytes(b"")

        result = repair(unprotected)

        assert result is not None
        assert result.packages == (SAMPLE,)
        assert set(result.removed_files) == {extra, orphan}
        # valid, protected and no longer marked
        assert "hotfix" not in sample_module(unprotected).read_text()
        assert find_problems(unprotected) == ()
        assert writable_paths(unprotected.venv_path) == ()
        assert not marked(unprotected)

    def test_nothing_changed(self, unprotected: UVRevProject) -> None:
        result = repair(unprotected)

        assert result is not None
        assert result == RepairResult((), (), regenerated=True)
        assert writable_paths(unprotected.venv_path) == ()
        assert not marked(unprotected)

    def test_bytecode_in_sync(self, unprotected: UVRevProject) -> None:
        """The bytecode is compiled again before the venv is read-only"""
        pycache = sample_module(unprotected).parent / "__pycache__"
        compiled = list(pycache.glob("simple.*.pyc"))
        assert compiled, "uv compiles the bytecode on install"
        sample_module(unprotected).write_text("print('hotfix')")
        for path in compiled:
            path.unlink()

        repair(unprotected)

        assert all(path.exists() for path in compiled)
        # up to date: the bytecode is newer than the restored source
        newest_source = sample_module(unprotected).stat().st_mtime_ns
        assert all(path.stat().st_mtime_ns >= newest_source for path in compiled)

    @pytest.mark.parametrize("settings", [Settings(compile_bytecode=False)])
    def test_no_bytecode_if_disabled(self, synced_project: UVRevProject) -> None:
        mark_unprotected(synced_project)
        pycache = sample_module(synced_project).parent / "__pycache__"
        shutil.rmtree(pycache, ignore_errors=True)

        repair(synced_project)

        assert not pycache.exists()

    def test_venv_files_created_again(self, unprotected: UVRevProject) -> None:
        """In place: the packages and the venv are kept"""
        venv = unprotected.venv_path
        config = venv / "pyvenv.cfg"
        original_config = config.read_text()
        activate = venv / "bin" / "activate"
        original_activate = activate.read_text()
        activate.write_text(original_activate + "\n# changed")
        (venv / "bin" / "python").unlink()
        added = venv / "bin" / "python3.99"
        added.symlink_to("python3")
        # older versions of uv create it, newer ones not
        pth = unprotected.site_packages[0] / "_virtualenv.pth"
        pth.write_text("import os")
        package_inode = sample_module(unprotected).stat().st_ino

        result = repair(unprotected)

        assert result is not None
        assert result.regenerated
        assert added.parent.resolve() / added.name in result.removed_files
        assert not os.path.lexists(added)
        assert activate.read_text() == original_activate
        # the prompt (the name of the project) and the interpreter are kept
        assert config.read_text() == original_config
        assert unprotected.interpreter is not None
        assert not pth.exists() or "import os" not in pth.read_text()
        assert sample_module(unprotected).stat().st_ino == package_inode
        assert find_problems(unprotected) == ()
        assert writable_paths(venv) == ()
        assert not marked(unprotected)

    def test_config_created_again(self, unprotected: UVRevProject) -> None:
        """Without pyvenv.cfg the prompt is the name of the project"""
        config = unprotected.venv_path / "pyvenv.cfg"
        config.unlink()

        result = repair(unprotected)

        assert result is not None
        assert result.regenerated
        assert "prompt = uvrev-venv-sample\n" in config.read_text()
        assert find_problems(unprotected) == ()

    def test_failure_keeps_mark(
        self, unprotected: UVRevProject, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """No interpreter for the pinned request"""
        monkeypatch.setenv("UV_PYTHON_DOWNLOADS", "never")
        unprotected.python_version_path.write_text("3.0.1\n")
        (unprotected.venv_path / "bin" / "python").unlink()

        with pytest.raises(SubprocessFailure, match="uv venv"):
            repair(unprotected)

        assert marked(unprotected)


class TestCli:
    def test_unprotect_and_protect(
        self, invoke: Invoker, synced_project: UVRevProject
    ) -> None:
        result = invoke("unprotect")

        assert result.exit_code == 0
        assert "is writable" in result.stderr
        assert "chmod -R u+w .venv" in result.stderr
        # only one environment: no warning about shared files
        assert "other environments" not in result.stderr

        result = invoke("unprotect")

        assert "is already unprotected" in result.stderr

        sample_module(synced_project).write_text("print('hotfix')")
        result = invoke("protect")

        assert result.exit_code == 0
        assert "1 package(s) reinstalled (sampleproject), 0 file(s) removed" in (
            result.stderr
        )
        assert not marked(synced_project)

    def test_json(self, invoke: Invoker, synced_project: UVRevProject) -> None:
        result = invoke("unprotect", "--json")

        assert json_report(result)["state"] == "forced"

        result = invoke("protect", "--json")

        repaired = json_report(result)["repair"]
        assert (repaired["mode"], repaired["regenerated"]) == ("full", True)
        assert "files of the venv itself created again" in result.stderr

    def test_other_environments_warning(
        self, invoke: Invoker, synced_project: UVRevProject, fake_basedir: Path
    ) -> None:
        assert invoke("env", "create", "other").exit_code == 0

        result = invoke("unprotect")

        assert "There are other environments: other." in result.stderr
        assert "uvrev verify --fix" in result.stderr

    def test_change_repairs_first(
        self, invoke: Invoker, synced_project: UVRevProject
    ) -> None:
        """A command that changes the environment repairs it first"""
        invoke("unprotect")
        sample_module(synced_project).write_text("print('hotfix')")

        result = invoke("add", "six", "--json")

        report = json_report(result)
        assert report["repair"] == {
            "mode": "full",
            "packages": [SAMPLE],
            "removed_files": [],
            "regenerated": True,
        }
        assert report["all_changed_dependencies"] == ["six"]
        # repaired before the packages were added
        assert result.stderr.index("Repairing") < result.stderr.index("uv add")
        assert "hotfix" not in sample_module(synced_project).read_text()
        assert not marked(synced_project)
        assert writable_paths(synced_project.venv_path) == ()

    def test_not_marked_no_repair(
        self, invoke: Invoker, synced_project: UVRevProject
    ) -> None:
        report = json_report(invoke("sync", "--json"))

        assert report["repair"] is None

    def test_run_keeps_hotfix(
        self, invoke: Invoker, synced_project: UVRevProject
    ) -> None:
        """uvrev run neither repairs nor syncs nor protects"""
        invoke("unprotect")
        sample_module(synced_project).write_text("print('hotfix')")
        # not in sync with uv.lock: uvrev run would sync a protected environment
        shutil.rmtree(synced_project.site_packages[0] / "peppercorn")

        result = invoke("run", "python", "-c", "import sample")

        assert result.exit_code == 0
        assert "uv sync" not in result.stderr
        assert "chmod" not in result.stderr
        assert "uv run --no-sync python" in result.stderr
        assert "hotfix" in sample_module(synced_project).read_text()
        assert marked(synced_project)

    def test_repair_fails(
        self,
        invoke: Invoker,
        synced_project: UVRevProject,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The environment stays marked and the command fails"""
        monkeypatch.setenv("UV_PYTHON_DOWNLOADS", "never")
        invoke("unprotect")
        # no interpreter for the pinned request
        synced_project.python_version_path.write_text("3.0.1\n")
        (synced_project.venv_path / "bin" / "python").unlink()

        result = invoke("sync", "--json")

        report = json_report(result, exit_code=1)
        assert "uv venv" in report["error_message"]
        assert marked(synced_project)

    def test_venv_file_repaired(
        self, invoke: Invoker, synced_project: UVRevProject
    ) -> None:
        invoke("unprotect")
        activate = synced_project.venv_path / "bin" / "activate"
        original = activate.read_text()
        activate.write_text(original + "\n# changed")

        result = invoke("sync", "--json")

        assert result.exit_code == 0, result.output
        assert json_report(result)["repair"]["regenerated"] is True
        assert activate.read_text() == original
        assert not marked(synced_project)

    def test_verify_fix_creates_venv_files_again(
        self, invoke: Invoker, synced_project: UVRevProject
    ) -> None:
        """verify can not find changes of the files of the venv itself"""
        invoke("unprotect")
        activate = synced_project.venv_path / "bin" / "activate"
        original = activate.read_text()
        activate.write_text(original + "\n# changed")

        assert invoke("verify").exit_code == 0
        assert invoke("verify", "--fix").exit_code == 0

        assert activate.read_text() == original
        assert writable_paths(synced_project.venv_path) == ()

    def test_verify_fix_removes_mark(
        self, invoke: Invoker, synced_project: UVRevProject
    ) -> None:
        invoke("unprotect")
        sample_module(synced_project).write_text("print('hotfix')")

        assert invoke("verify", "--fix").exit_code == 0

        assert not marked(synced_project)
        assert writable_paths(synced_project.venv_path) == ()

    def test_verify_fix_keeps_mark_if_problems_remain(
        self, unprotected: UVRevProject
    ) -> None:

        def unfixable(project: UVRevProject) -> tuple[Problem, ...]:
            return (Problem("modified", Path("broken.py")),)

        result = verify(unprotected, fix=True, find=unfixable)

        assert result.remaining
        assert marked(unprotected)

    def test_verify_keeps_mark(
        self, invoke: Invoker, synced_project: UVRevProject
    ) -> None:
        """Only checking changes nothing"""
        invoke("unprotect")

        assert invoke("verify").exit_code == 0

        assert marked(synced_project)


class TestSyncClean:
    @pytest.fixture(autouse=True)
    def private_cache(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        """--clean deletes the complete uv cache: never the one of the developer"""
        cache = tmp_path / "uv-cache"
        monkeypatch.setenv("UV_CACHE_DIR", str(cache))
        return cache

    def test_clean(
        self, invoke: Invoker, synced_project: UVRevProject, private_cache: Path
    ) -> None:
        # the way out of a state that can not be repaired
        invoke("unprotect")
        config = synced_project.venv_path / "pyvenv.cfg"
        original = config.read_text()
        config.write_text(original + "\n# changed")
        sample_module(synced_project).write_text("print('hotfix')")
        extra = synced_project.site_packages[0] / "extra.py"
        extra.write_text("")
        (private_cache / "left-over").mkdir(parents=True, exist_ok=True)

        result = invoke("sync", "--clean", "--json")

        report = json_report(result)
        assert report["options"] == {"clean": True}
        assert report["repair"] is None
        # the versions are the same, so no package changed
        assert report["all_changed_packages"] == []
        assert "uv cache clean --force\n" in result.stderr
        assert "Repairing" not in result.stderr
        assert not (private_cache / "left-over").exists()
        # the venv is new, valid, protected and not marked
        assert "changed" not in config.read_text()
        assert not extra.exists()
        assert find_problems(synced_project) == ()
        assert writable_paths(synced_project.venv_path) == ()
        assert not marked(synced_project)

    def test_clean_without_venv(
        self, invoke: Invoker, synced_project: UVRevProject
    ) -> None:
        unprotect(synced_project)
        shutil.rmtree(synced_project.venv_path)

        result = invoke("sync", "--clean")

        assert result.exit_code == 0, result.output
        assert find_problems(synced_project) == ()

    def test_sync_option_in_report(
        self, invoke: Invoker, synced_project: UVRevProject
    ) -> None:
        report = json_report(invoke("sync", "--json"))

        assert report["options"] == {"clean": False}

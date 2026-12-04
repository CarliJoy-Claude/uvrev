"""uvrev unprotect for a hotfix, and the repair by the next protecting command"""

import json
import os
import shutil
import signal
from pathlib import Path
from typing import Any

import pytest
from conftest import SAMPLE, Invoker, sample_module, writable_paths

from uvrev.commands import TimingLog, git
from uvrev.exceptions import SubprocessFailure
from uvrev.marker import Marker, MarkerState, read_marker, write_marker
from uvrev.protection import protect, unprotect, writable_venv
from uvrev.repair import (
    RepairResult,
    changed_since,
    mark_unprotected,
    repair,
)
from uvrev.settings import Settings
from uvrev.types import Runner, UVRevProject
from uvrev.verify import Problem, find_problems, verify


def marker(synced_project: UVRevProject) -> Marker | None:
    return read_marker(synced_project.unprotected_marker_path)


def ctimes(synced_project: UVRevProject) -> dict[Path, int]:
    venv = synced_project.venv_path
    return {path: path.lstat().st_ctime_ns for path in (venv, *venv.rglob("*"))}


@pytest.fixture
def unprotected(synced_project: UVRevProject) -> UVRevProject:
    mark_unprotected(synced_project)
    return synced_project


class TestUnprotect:
    def test_marks_and_makes_writable(self, synced_project: UVRevProject) -> None:
        changed, mark = mark_unprotected(synced_project)

        assert changed
        assert mark == marker(synced_project)
        assert mark.state == "post-chmod"
        assert writable_paths(synced_project.venv_path) != ()
        # the time is taken after chmod: nothing counts as changed
        assert max(ctimes(synced_project).values()) <= mark.stamp
        assert changed_since(synced_project, mark.stamp) == ()
        # the marker is ignored by git
        status = git(
            "status", "--porcelain", project=synced_project, capture_output=True
        )
        assert status == ""

    def test_again_changes_nothing(self, unprotected: UVRevProject) -> None:
        """Neither the time nor the files, chmod would change their ctime"""
        mark = marker(unprotected)
        before = ctimes(unprotected)

        changed, again = mark_unprotected(unprotected)

        assert not changed
        assert again == mark == marker(unprotected)
        assert ctimes(unprotected) == before

    @pytest.mark.parametrize("content", ["", "5\npre-chmod\n", "garbage"])
    def test_undefined_becomes_forced(
        self, synced_project: UVRevProject, content: str
    ) -> None:
        """An unprotect that did not finish, or a damaged marker"""
        synced_project.unprotected_marker_path.write_text(content)

        changed, mark = mark_unprotected(synced_project)

        assert changed
        assert mark.state == "forced"
        assert marker(synced_project) == mark
        assert writable_paths(synced_project.venv_path) != ()

        # forced is a defined state: nothing is done again
        assert mark_unprotected(synced_project) == (False, mark)

    def test_hotfix_right_after_is_found(self, synced_project: UVRevProject) -> None:
        """Also directly after unprotecting, see wait_for_clock"""
        for _ in range(20):
            _, mark = mark_unprotected(synced_project)

            sample_module(synced_project).write_text("print('hotfix')")

            problems = changed_since(synced_project, mark.stamp)
            assert problems == (
                Problem("modified", sample_module(synced_project), SAMPLE),
            )
            assert repair(synced_project) is not None

    def test_not_interrupted(self, synced_project: UVRevProject) -> None:
        """Ctrl+C is ignored while the venv is made writable"""
        handled: list[int] = []
        previous = signal.signal(
            signal.SIGINT, lambda number, _: handled.append(number)
        )
        try:
            os.kill(os.getpid(), signal.SIGINT)
            assert handled == [signal.SIGINT]
            # afterwards the handler is active again
            mark_unprotected(synced_project)
            assert signal.getsignal(signal.SIGINT) is not signal.SIG_IGN
        finally:
            signal.signal(signal.SIGINT, previous)

    def test_chmod_fails(
        self, synced_project: UVRevProject, runner: Runner, timings: TimingLog
    ) -> None:
        """If the venv can not be made writable, the state stays undefined"""
        broken = UVRevProject(
            synced_project.project_path,
            Settings(unprotect_mode="bogus"),
            runner,
            timings,
        )

        with pytest.raises(Exception, match="chmod"):
            mark_unprotected(broken)

        mark = marker(synced_project)
        assert mark is not None
        assert mark.state == "pre-chmod"
        assert not mark.is_defined

    def test_writable_venv_keeps_marker(self, unprotected: UVRevProject) -> None:
        """Changes by uvrev itself neither create nor change the mark"""
        mark = marker(unprotected)

        with writable_venv(unprotected):
            pass

        assert marker(unprotected) == mark

    def test_writable_venv_creates_no_marker(
        self, synced_project: UVRevProject
    ) -> None:
        with writable_venv(synced_project):
            pass
        unprotect(synced_project)
        protect(synced_project)

        assert marker(synced_project) is None


class TestChangedSince:
    def test_modified(self, unprotected: UVRevProject) -> None:
        mark = marker(unprotected)
        assert mark is not None
        sample_module(unprotected).write_text("print('hotfix')")

        problems = changed_since(unprotected, mark.stamp)

        assert [(p.kind, p.package) for p in problems] == [("modified", SAMPLE)]

    def test_mtime_set_back(self, unprotected: UVRevProject) -> None:
        """The ctime counts: it can not be set back like the mtime"""
        mark = marker(unprotected)
        assert mark is not None
        before = sample_module(unprotected).stat()
        sample_module(unprotected).write_text("print('hotfix')")
        os.utime(
            sample_module(unprotected), ns=(before.st_atime_ns, before.st_mtime_ns)
        )

        assert sample_module(unprotected).stat().st_mtime_ns == before.st_mtime_ns
        assert len(changed_since(unprotected, mark.stamp)) == 1

    def test_replaced_file(self, unprotected: UVRevProject, tmp_path: Path) -> None:
        """Editors often write a new file and rename it"""
        mark = marker(unprotected)
        assert mark is not None
        new = tmp_path / "simple.py"
        new.write_text("print('hotfix')")
        shutil.move(new, sample_module(unprotected))

        problems = changed_since(unprotected, mark.stamp)

        assert Problem("modified", sample_module(unprotected), SAMPLE) in problems

    def test_deleted_file_and_folder(self, unprotected: UVRevProject) -> None:
        mark = marker(unprotected)
        assert mark is not None
        sample_module(unprotected).unlink()
        shutil.rmtree(unprotected.site_packages[0] / "peppercorn")

        problems = changed_since(unprotected, mark.stamp)

        assert {(p.kind, p.package) for p in problems} == {
            ("missing", SAMPLE),
            ("missing", "peppercorn"),
        }
        assert Problem("missing", sample_module(unprotected), SAMPLE) in problems

    def test_untracked_and_bytecode(self, unprotected: UVRevProject) -> None:
        mark = marker(unprotected)
        assert mark is not None
        site = unprotected.site_packages[0]
        extra = site / "sample" / "extra.py"
        extra.write_text("")
        script = unprotected.venv_path / "bin" / "my-script"
        script.write_text("")
        pycache = site / "sample" / "__pycache__"
        pycache.mkdir(exist_ok=True)
        # bytecode of an existing source is fine, without source it is not
        (pycache / "simple.cpython-399.pyc").write_bytes(b"")
        orphan = pycache / "gone.cpython-399.pyc"
        orphan.write_bytes(b"")

        problems = changed_since(unprotected, mark.stamp)

        assert set(problems) == {
            Problem("untracked", extra),
            Problem("untracked", script),
            Problem("untracked", orphan),
            # the folder of the interpreter changed
            Problem("venv_file", script.parent.resolve()),
        }

    @pytest.mark.parametrize("name", [".lock", "pyvenv.cfg"])
    def test_volatile_venv_file(self, unprotected: UVRevProject, name: str) -> None:
        """uv creates and uses .venv/.lock and rewrites pyvenv.cfg (it stays
        writable in a protected venv), that is no change of the venv"""
        mark = marker(unprotected)
        assert mark is not None
        path = unprotected.venv_path / name
        path.write_text(path.read_text() + "\n# changed")

        assert changed_since(unprotected, mark.stamp) == ()

    @pytest.mark.parametrize("name", ["bin/activate", "bin/python"])
    def test_venv_file_changed(self, unprotected: UVRevProject, name: str) -> None:
        """The files of the venv itself are created again"""
        mark = marker(unprotected)
        assert mark is not None
        path = unprotected.venv_path / name
        if path.is_symlink():
            target = path.readlink()
            path.unlink()
            path.symlink_to(target)
        else:
            path.write_text(path.read_text() + "\n# changed")

        problems = changed_since(unprotected, mark.stamp)

        assert Problem("venv_file", unprotected.venv_path.resolve() / name) in problems

    @pytest.mark.parametrize("name", ["bin/python", "bin/activate"])
    def test_scripts_folder_changed(self, unprotected: UVRevProject, name: str) -> None:
        """Which files are next to the interpreter depends on the version of uv"""
        mark = marker(unprotected)
        assert mark is not None
        path = unprotected.venv_path.resolve() / name
        path.unlink()

        problems = changed_since(unprotected, mark.stamp)

        assert Problem("venv_file", path.parent) in problems

    def test_config_missing(self, unprotected: UVRevProject) -> None:
        mark = marker(unprotected)
        assert mark is not None
        path = unprotected.venv_path.resolve() / "pyvenv.cfg"
        path.unlink()

        problems = changed_since(unprotected, mark.stamp)

        assert problems == (Problem("venv_file", path),)


class TestRepair:
    def test_not_marked(self, synced_project: UVRevProject) -> None:
        assert repair(synced_project) is None

    def test_fast(self, unprotected: UVRevProject) -> None:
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
        assert result.mode == "fast"
        assert result.packages == (SAMPLE,)
        assert set(result.removed_files) == {extra, orphan}
        # valid, protected and no longer marked
        assert "hotfix" not in sample_module(unprotected).read_text()
        assert find_problems(unprotected) == ()
        assert writable_paths(unprotected.venv_path) == ()
        assert marker(unprotected) is None

    def test_nothing_changed(self, unprotected: UVRevProject) -> None:
        result = repair(unprotected)

        assert result is not None
        assert result == RepairResult("fast", (), (), regenerated=False)
        assert writable_paths(unprotected.venv_path) == ()
        assert marker(unprotected) is None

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
        # the prompt (the name of the synced_project) and the interpreter are kept
        assert config.read_text() == original_config
        assert unprotected.interpreter is not None
        assert not pth.exists() or "import os" not in pth.read_text()
        assert sample_module(unprotected).stat().st_ino == package_inode
        assert find_problems(unprotected) == ()
        assert writable_paths(venv) == ()
        assert marker(unprotected) is None

    def test_config_created_again(self, unprotected: UVRevProject) -> None:
        """Without pyvenv.cfg the prompt is the name of the synced_project"""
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
        mark = marker(unprotected)
        unprotected.python_version_path.write_text("3.0.1\n")
        (unprotected.venv_path / "bin" / "python").unlink()

        with pytest.raises(SubprocessFailure, match="uv venv"):
            repair(unprotected)

        assert marker(unprotected) == mark

    @pytest.mark.parametrize("state", ["forced", "pre-chmod", "undefined"])
    def test_full(
        self,
        unprotected: UVRevProject,
        state: MarkerState,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Without a reliable time every file is compared with its hash"""
        # changes BEFORE the stamp: the fast repair would not see them
        sample_module(unprotected).write_text("print('hotfix')")
        activate = unprotected.venv_path / "bin" / "activate"
        original_activate = activate.read_text()
        activate.write_text(original_activate + "\n# changed")
        extra = unprotected.site_packages[0] / "extra.py"
        extra.write_text("")
        path = unprotected.unprotected_marker_path
        if state == "undefined":
            path.chmod(0o644)
            path.write_text("garbage")
        else:
            newest = max(ctimes(unprotected).values())
            write_marker(path, Marker(state, newest + 10**9))

        result = repair(unprotected)

        assert result is not None
        assert result.mode == "full"
        assert result.packages == (SAMPLE,)
        assert result.removed_files == (extra,)
        assert result.regenerated
        assert "hotfix" not in sample_module(unprotected).read_text()
        assert activate.read_text() == original_activate
        assert marker(unprotected) is None
        assert writable_paths(unprotected.venv_path) == ()
        assert "uvrev sync --clean" not in capsys.readouterr().err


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
        assert "chmod" not in result.stderr

        sample_module(synced_project).write_text("print('hotfix')")
        result = invoke("protect")

        assert result.exit_code == 0
        assert "1 package(s) reinstalled (sampleproject), 0 file(s) removed" in (
            result.stderr
        )
        assert marker(synced_project) is None

    def test_forced_warns(self, invoke: Invoker, synced_project: UVRevProject) -> None:
        synced_project.unprotected_marker_path.write_text("")

        result = invoke("unprotect", "--json")

        assert result.exit_code == 0
        assert "not known since when the venv is writable" in result.stderr
        assert json.loads(result.stdout)["state"] == "forced"

        result = invoke("protect", "--json")

        repaired = json.loads(result.stdout)["repair"]
        assert (repaired["mode"], repaired["regenerated"]) == ("full", True)
        assert "files of the venv itself created again" in result.stderr
        assert "uvrev sync --clean" not in result.stderr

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

        assert result.exit_code == 0, result.output
        report: dict[str, Any] = json.loads(result.stdout)
        assert report["repair"] == {
            "mode": "fast",
            "packages": [SAMPLE],
            "removed_files": [],
            "regenerated": False,
        }
        assert report["all_changed_dependencies"] == ["six"]
        # repaired before the packages were added
        assert result.stderr.index("Repairing") < result.stderr.index("uv add")
        assert "hotfix" not in sample_module(synced_project).read_text()
        assert marker(synced_project) is None
        assert writable_paths(synced_project.venv_path) == ()

    def test_not_marked_no_repair(
        self, invoke: Invoker, synced_project: UVRevProject
    ) -> None:
        report = json.loads(invoke("sync", "--json").stdout)

        assert report["repair"] is None

    def test_dry_run_does_not_repair(
        self, invoke: Invoker, synced_project: UVRevProject
    ) -> None:
        invoke("unprotect")
        mark = marker(synced_project)
        sample_module(synced_project).write_text("print('hotfix')")

        result = invoke("add", "six", "--dry-run", "--json")

        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["repair"] is None
        assert "hotfix" in sample_module(synced_project).read_text()
        assert marker(synced_project) == mark

    def test_run_keeps_hotfix(
        self, invoke: Invoker, synced_project: UVRevProject
    ) -> None:
        """uvrev run neither repairs nor syncs nor protects"""
        invoke("unprotect")
        mark = marker(synced_project)
        sample_module(synced_project).write_text("print('hotfix')")
        # not in sync with uv.lock: uvrev run would sync a protected environment
        shutil.rmtree(synced_project.site_packages[0] / "peppercorn")

        result = invoke("run", "python", "-c", "import sample")

        assert result.exit_code == 0
        assert "uv sync" not in result.stderr
        assert "chmod" not in result.stderr
        assert "uv run --no-sync python" in result.stderr
        assert "hotfix" in sample_module(synced_project).read_text()
        assert marker(synced_project) == mark

    def test_repair_fails(
        self,
        invoke: Invoker,
        synced_project: UVRevProject,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The environment stays marked and the command fails"""
        monkeypatch.setenv("UV_PYTHON_DOWNLOADS", "never")
        invoke("unprotect")
        mark = marker(synced_project)
        # no interpreter for the pinned request
        synced_project.python_version_path.write_text("3.0.1\n")
        (synced_project.venv_path / "bin" / "python").unlink()

        result = invoke("sync", "--json")

        assert result.exit_code == 1
        report: dict[str, Any] = json.loads(result.stdout)
        assert report["status"] == "error"
        assert "uv venv" in report["error_message"]
        assert marker(synced_project) == mark

    def test_venv_file_repaired(
        self, invoke: Invoker, synced_project: UVRevProject
    ) -> None:
        invoke("unprotect")
        activate = synced_project.venv_path / "bin" / "activate"
        original = activate.read_text()
        activate.write_text(original + "\n# changed")

        result = invoke("sync", "--json")

        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["repair"]["regenerated"] is True
        assert activate.read_text() == original
        assert marker(synced_project) is None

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

        assert marker(synced_project) is None
        assert writable_paths(synced_project.venv_path) == ()

    def test_verify_fix_keeps_mark_if_problems_remain(
        self, unprotected: UVRevProject
    ) -> None:
        mark = marker(unprotected)

        def unfixable(synced_project: UVRevProject) -> tuple[Problem, ...]:
            return (Problem("modified", Path("broken.py")),)

        result = verify(unprotected, fix=True, find=unfixable)

        assert result.remaining
        assert marker(unprotected) == mark

    def test_verify_keeps_mark(
        self, invoke: Invoker, synced_project: UVRevProject
    ) -> None:
        """Only checking changes nothing"""
        invoke("unprotect")
        mark = marker(synced_project)

        assert invoke("verify").exit_code == 0

        assert marker(synced_project) == mark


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

        assert result.exit_code == 0, result.output
        report: dict[str, Any] = json.loads(result.stdout)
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
        assert marker(synced_project) is None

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
        report = json.loads(invoke("sync", "--json").stdout)

        assert report["options"] == {"clean": False}

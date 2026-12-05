from __future__ import annotations

import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pytest

from uvrev import operations
from uvrev.protection import unprotect
from uvrev.testing_helpers import (
    SAMPLE,
    invoke_with_verify,
    json_report,
    sample_module,
    unfixable,
    writable_paths,
)
from uvrev.verify import (
    Problem,
    VerifyResult,
    file_hash,
    find_problems,
    touch,
    verify,
    wait_for_clock,
)

if TYPE_CHECKING:
    from uvrev.commands import TimingLog
    from uvrev.testing_helpers import Invoker
    from uvrev.types import UVRevProject


def kinds(problems: tuple[Problem, ...]) -> set[tuple[str, str | None]]:
    return {(problem.kind, problem.package) for problem in problems}


def link_folder(venv: Path, link: str, target: str) -> None:
    """Make the folder ``link`` of a venv a link to ``target`` (e.g. lib64 → lib).

    A link that exists is removed first. If both are folders, the files of
    ``link`` are copied into ``target``: a file that exists in both is an error.

    Raises:
        FileExistsError: If a file would be overwritten.
    """
    for name in (link, target):
        if (venv / name).is_symlink():
            (venv / name).unlink()
    source, destination = venv / link, venv / target
    if not destination.exists():
        source.rename(destination)
    elif source.exists():
        for file in sorted(path for path in source.rglob("*") if not path.is_dir()):
            copy = destination / file.relative_to(source)
            if copy.exists() or copy.is_symlink():
                raise FileExistsError(copy)
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file, copy, follow_symlinks=False)
        shutil.rmtree(source)
    source.symlink_to(target)


# (link, target): uv links lib64 to lib, other venvs the other way round
LINKED_FOLDERS: Final[tuple[pytest.ParameterSet, ...]] = (
    pytest.param("lib64", "lib", id="lib64->lib"),
    pytest.param("lib", "lib64", id="lib->lib64"),
)


def add_library_via_link(project: UVRevProject, link: str, target: str) -> Path:
    """Install a file like blosc does: RECORD lists it in the folder that is a link.

    Returns:
        The real path of the file.
    """
    unprotect(project)
    venv = project.venv_path
    link_folder(venv, link, target)
    library = venv / target / "libsample.so"
    library.write_bytes(b"library")
    record = next(project.site_packages[0].glob("sampleproject-*.dist-info")) / "RECORD"
    digest = file_hash(library, "sha256")
    with record.open("a") as file:
        file.write(f"../../../{link}/libsample.so,sha256={digest},7\n")
    return library


class TestLinkFolder:
    """The helper of the tests that link lib and lib64"""

    @pytest.mark.parametrize(("link", "target"), LINKED_FOLDERS)
    def test_merge(self, tmp_path: Path, link: str, target: str) -> None:
        (tmp_path / link / "sub").mkdir(parents=True)
        (tmp_path / link / "sub" / "a").write_text("a")
        (tmp_path / target).mkdir()
        (tmp_path / target / "b").write_text("b")

        link_folder(tmp_path, link, target)

        assert (tmp_path / link).readlink() == Path(target)
        assert sorted(p.name for p in (tmp_path / target).rglob("*")) == [
            "a",
            "b",
            "sub",
        ]

    @pytest.mark.parametrize(("link", "target"), LINKED_FOLDERS)
    def test_reverse_link(self, tmp_path: Path, link: str, target: str) -> None:
        (tmp_path / link).mkdir()
        (tmp_path / link / "a").write_text("a")
        (tmp_path / target).symlink_to(link)

        link_folder(tmp_path, link, target)

        assert (tmp_path / link).readlink() == Path(target)
        assert (tmp_path / target / "a").read_text() == "a"

    def test_no_overwrite(self, tmp_path: Path) -> None:
        for name in ("lib", "lib64"):
            (tmp_path / name).mkdir()
            (tmp_path / name / "a").write_text(name)

        with pytest.raises(FileExistsError):
            link_folder(tmp_path, "lib64", "lib")

        assert (tmp_path / "lib" / "a").read_text() == "lib"


class TestFindProblems:
    def test_fine(self, synced_project: UVRevProject, timings: TimingLog) -> None:
        assert find_problems(synced_project) == ()
        assert "check_files()" in [name for name, _ in timings.entries()]

    def test_modified(self, synced_project: UVRevProject) -> None:
        unprotect(synced_project)
        sample_module(synced_project).write_text("print('changed')")

        problems = find_problems(synced_project)

        assert problems == (Problem("modified", sample_module(synced_project), SAMPLE),)

    def test_same_size_modified(self, synced_project: UVRevProject) -> None:
        """A change keeping the size is found by the hash"""
        path = sample_module(synced_project)
        content = path.read_bytes()
        unprotect(synced_project)
        path.write_bytes(content.swapcase())

        assert ("modified", "sampleproject") in kinds(find_problems(synced_project))

    def test_missing(self, synced_project: UVRevProject) -> None:
        unprotect(synced_project)
        sample_module(synced_project).unlink()

        problems = find_problems(synced_project)

        assert Problem("missing", sample_module(synced_project), SAMPLE) in problems

    def test_missing_script(self, synced_project: UVRevProject) -> None:
        """Entries outside of site-packages like ../../../bin/sample are checked"""
        unprotect(synced_project)
        (synced_project.venv_path / "bin" / "sample").unlink()

        problems = find_problems(synced_project)

        script = synced_project.site_packages[0].parents[2] / "bin" / "sample"
        assert Problem("missing", script, SAMPLE) in problems

    @pytest.mark.parametrize(("link", "target"), LINKED_FOLDERS)
    def test_file_in_linked_folder(
        self, synced_project: UVRevProject, link: str, target: str
    ) -> None:
        """A file in a folder that is a link (e.g. lib64 → lib) is the same file as in the target"""
        add_library_via_link(synced_project, link, target)

        assert find_problems(synced_project) == ()

    def test_missing_without_hash(self, synced_project: UVRevProject) -> None:
        """A file listed without hash is still checked for existence"""
        unprotect(synced_project)
        record = (
            next(synced_project.site_packages[0].glob("sampleproject-*.dist-info"))
            / "RECORD"
        )
        with record.open("a") as file:
            file.write("sample/gone.txt,,\n")

        problems = find_problems(synced_project)

        gone = synced_project.site_packages[0] / "sample" / "gone.txt"
        assert problems == (Problem("missing", gone, SAMPLE),)

    @pytest.mark.parametrize(("link", "target"), LINKED_FOLDERS)
    def test_missing_in_linked_folder(
        self, synced_project: UVRevProject, link: str, target: str
    ) -> None:
        """A missing file is reported by its real path"""
        library = add_library_via_link(synced_project, link, target)
        library.unlink()

        problems = find_problems(synced_project)

        assert problems == (Problem("missing", library.resolve(), SAMPLE),)

    def test_untracked(self, synced_project: UVRevProject) -> None:
        unprotect(synced_project)
        extra = synced_project.site_packages[0] / "sample" / "extra.py"
        extra.write_text("")
        # bytecode is not part of RECORD: allowed if its source exists
        pycache = synced_project.site_packages[0] / "sample" / "__pycache__"
        pycache.mkdir(exist_ok=True)
        (pycache / "extra.cpython-312.pyc").write_bytes(b"")
        orphan = pycache / "gone.cpython-312.pyc"
        orphan.write_bytes(b"")
        # the whole venv is checked, not only site-packages
        script = synced_project.venv_path / "bin" / "my-script"
        script.write_text("")

        problems = find_problems(synced_project)

        assert set(problems) == {
            Problem("untracked", extra),
            Problem("untracked", orphan),
            Problem("untracked", script),
        }

    def test_not_synced(self, synced_project: UVRevProject) -> None:
        unprotect(synced_project)
        for path in synced_project.site_packages[0].glob("peppercorn*"):
            shutil.rmtree(path)

        problems = find_problems(synced_project)

        assert Problem("not_synced", synced_project.lock_path) in problems


@pytest.fixture
def hardlinked_project(
    sample_project: UVRevProject, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> UVRevProject:
    """The sample project installed with uv's default hardlinks from its cache

    A private cache is used, as the tests poison it on purpose.
    """
    monkeypatch.setenv("UV_LINK_MODE", "hardlink")
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "uv-cache"))
    operations.sync_packages(sample_project)
    assert sample_module(sample_project).stat().st_nlink > 1, "not hardlinked"
    return sample_project


class TestPoisonedCache:
    """A file changed in the venv changes the hardlinked file in the uv cache

    See https://github.com/astral-sh/uv/issues/22979
    """

    def test_fix(self, hardlinked_project: UVRevProject) -> None:
        unprotect(hardlinked_project)
        sample_module(hardlinked_project).write_text("print('poisoned')")

        result = verify(hardlinked_project, fix=True)

        assert result.remaining == ()
        assert result.fixed
        assert "poisoned" not in sample_module(hardlinked_project).read_text()


class TestVerifyFix:
    def test_fix(self, synced_project: UVRevProject) -> None:
        unprotect(synced_project)
        sample_module(synced_project).write_text("print('changed')")
        (synced_project.venv_path / "bin" / "sample").unlink()
        for path in synced_project.site_packages[0].glob("peppercorn*"):
            shutil.rmtree(path)
        extra = synced_project.site_packages[0] / "extra.py"
        extra.write_text("")

        result = verify(synced_project, fix=True)

        # the venv is valid again, the untracked file is removed
        assert result.remaining == ()
        assert not extra.exists()
        assert result.fixed
        assert (
            Problem("modified", sample_module(synced_project), SAMPLE)
            in result.problems
        )
        assert "changed" not in sample_module(synced_project).read_text()
        assert writable_paths(synced_project.venv_path) == ()

    @pytest.mark.parametrize(
        ("left", "fixed"),
        [
            pytest.param(0, True, id="all_fixed"),
            pytest.param(1, True, id="one_fixed"),
            pytest.param(2, False, id="none_fixed"),
            pytest.param(3, False, id="other_found"),
        ],
    )
    def test_fixed(
        self, synced_project: UVRevProject, tmp_path: Path, left: int, fixed: bool
    ) -> None:
        """fixed: at least one of the problems found is gone afterwards"""
        problems = tuple(Problem("untracked", tmp_path / name) for name in "abc")
        remaining = {0: (), 1: problems[1:2], 2: problems[:2], 3: problems}[left]
        found = iter((problems[:2], remaining))

        result = verify(synced_project, fix=True, find=lambda _: next(found))

        assert result.fixed is fixed

    @pytest.mark.parametrize(("link", "target"), LINKED_FOLDERS)
    def test_keeps_file_in_linked_folder(
        self, synced_project: UVRevProject, link: str, target: str
    ) -> None:
        """--fix keeps files that RECORD lists in a folder that is a link"""
        library = add_library_via_link(synced_project, link, target)

        result = verify(synced_project, fix=True)

        assert result.problems == ()
        assert result.remaining == ()
        assert library.read_bytes() == b"library"

    def test_nothing_to_fix(self, synced_project: UVRevProject) -> None:
        """--fix protects the venv again in any case"""
        unprotect(synced_project)

        assert verify(synced_project, fix=True) == VerifyResult()
        assert writable_paths(synced_project.venv_path) == ()


class TestCli:
    def test_fine(self, invoke: Invoker, synced_project: UVRevProject) -> None:
        result = invoke("verify")

        assert result.exit_code == 0
        assert "Environment is fine" in result.output

    def test_problems(self, invoke: Invoker, synced_project: UVRevProject) -> None:
        unprotect(synced_project)
        sample_module(synced_project).unlink()

        result = invoke("verify")

        assert result.exit_code == 1
        assert "simple.py (sampleproject): missing" in result.output
        assert "uvrev verify --fix" in result.output

    def test_untracked(self, invoke: Invoker, synced_project: UVRevProject) -> None:
        """A file that no package installed makes the venv invalid, --fix removes it"""
        unprotect(synced_project)
        extra = synced_project.site_packages[0] / "extra.py"
        extra.write_text("")

        result = invoke("verify")

        assert result.exit_code == 1
        assert "extra.py: not installed by any package" in result.output

        assert invoke("verify", "--fix").exit_code == 0
        assert not extra.exists()
        assert writable_paths(synced_project.venv_path) == ()

    def test_fix(self, invoke: Invoker, synced_project: UVRevProject) -> None:
        unprotect(synced_project)
        sample_module(synced_project).unlink()

        result = invoke("verify", "--fix")

        assert result.exit_code == 0
        # the cache entry might be poisoned as well, it is removed first
        assert "uv cache clean --force sampleproject" in result.output
        assert "--reinstall-package=sampleproject" in result.output
        assert sample_module(synced_project).exists()

    def test_fix_fails(self, synced_project: UVRevProject) -> None:
        result = invoke_with_verify(unfixable, "verify", "--fix")

        assert result.exit_code == 1
        assert "broken.py: modified" in result.output
        assert "1 problem(s) could not be fixed" in result.output


class TestVerifyAfterChange:
    def test_option(self, invoke: Invoker, synced_project: UVRevProject) -> None:
        unprotect(synced_project)
        sample_module(synced_project).write_text("print('changed')")

        result = invoke("sync", "--verify", "--json")

        assert result.exit_code == 0
        # stdout only contains the report
        report = json_report(result)
        assert "--reinstall-package=sampleproject" in result.stderr
        assert "changed" not in sample_module(synced_project).read_text()
        # the report shows what verify found and repaired
        assert report["verify"] == {
            "problems": [
                {
                    "kind": "modified",
                    "path": str(sample_module(synced_project)),
                    "package": "sampleproject",
                    "is_warning": False,
                }
            ],
            "remaining_problems": [],
            "fixed": True,
        }

    def test_nothing_to_fix(
        self, invoke: Invoker, synced_project: UVRevProject
    ) -> None:
        report = json_report(invoke("sync", "--verify", "--json"))

        assert report["verify"] == {
            "problems": [],
            "remaining_problems": [],
            "fixed": False,
        }

    def test_setting(
        self,
        invoke: Invoker,
        synced_project: UVRevProject,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("UVREV_VERIFY_AFTER_CHANGE", "true")
        unprotect(synced_project)
        sample_module(synced_project).unlink()

        result = invoke("sync")

        assert result.exit_code == 0
        assert sample_module(synced_project).exists()

    def test_disabled(
        self,
        invoke: Invoker,
        synced_project: UVRevProject,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """--no-verify wins over the setting"""
        monkeypatch.setenv("UVREV_VERIFY_AFTER_CHANGE", "true")
        unprotect(synced_project)
        sample_module(synced_project).unlink()

        result = invoke("sync", "--no-verify", "--json")

        assert result.exit_code == 0
        assert not sample_module(synced_project).exists()
        # null: verify did not run
        assert json_report(result)["verify"] is None

    def test_fails(self, synced_project: UVRevProject) -> None:
        """Problems that remain fail the command, the report still shows the change"""
        result = invoke_with_verify(
            unfixable, "add", "peppercorn", "--verify", "--json"
        )

        report = json_report(result, exit_code=1)
        assert "1 problem(s) could not be fixed" in result.stderr
        assert report["error_message"] == "1 problem(s) could not be fixed"
        # the revision was created before verifying
        assert (report["previous_revision"], report["revision"]) == (1, 2)
        assert report["all_changed_dependencies"] == ["peppercorn"]
        assert report["verify"]["fixed"] is False
        assert [p["path"] for p in report["verify"]["remaining_problems"]] == [
            "broken.py"
        ]


class TestClock:
    @pytest.fixture
    def path(self, tmp_path: Path) -> Path:
        return tmp_path / ".lock"

    def test_touch_creates(self, path: Path) -> None:
        stamp = touch(path)

        assert path.exists()
        assert stamp == path.lstat().st_ctime_ns

    def test_wait_on_real_filesystem(self, path: Path) -> None:
        """After waiting, a change is later than the stamp (strictly)"""
        other = path.with_name("module.py")
        other.write_text("x = 1")
        for _ in range(50):
            stamp = touch(path)

            wait_for_clock(path, stamp)
            other.write_text("x = 2")

            assert other.lstat().st_ctime_ns > stamp

    def test_wait_coarse_clock(self, path: Path) -> None:
        """A filesystem storing only seconds: wait until the next second"""
        clock = iter((7, 7, 7, 8))
        waited: list[float] = []

        rounds = wait_for_clock(path, 7, lambda _: next(clock), waited.append)

        assert rounds == 3
        assert waited == [0.1, 0.1, 0.1]

    def test_no_wait_fine_clock(self, path: Path) -> None:
        waited: list[float] = []

        assert wait_for_clock(path, 7, lambda _: 8, waited.append) == 0
        assert waited == []

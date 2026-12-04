from __future__ import annotations

import os
import platform
import sys
from importlib.metadata import version
from itertools import chain
from typing import TYPE_CHECKING, Any

import click
import pytest
from packaging.utils import canonicalize_name
from packaging.version import Version

from uvrev import constants, environment
from uvrev.cli import cli
from uvrev.commands import git
from uvrev.io import read_pyproject
from uvrev.parser import parse_uv_lock_packages
from uvrev.revisions import show_history
from uvrev.settings import Settings
from uvrev.testing_helpers import (
    NO_CHANGES,
    create_fake_env,
    json_report,
    sample_module,
    uncommitted,
    writable_paths,
)
from uvrev.types import UVRevProject

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from click.testing import Result

    from uvrev.commands import TimingLog
    from uvrev.testing_helpers import (
        Invoker,
    )
    from uvrev.types import Runner


def parse_report(result: Result, exit_code: int = 0) -> dict[str, Any]:
    """Parse the report of a change (see json_report)"""
    report = json_report(result, exit_code)
    # the flat list is the union of all detailed changes
    for changes, all_changed in (
        ("changes", "all_changed_packages"),
        ("dependency_changes", "all_changed_dependencies"),
    ):
        assert (
            sorted(chain.from_iterable(report[changes].values()))
            == (report[all_changed])
        )
    return report


def command_paths(
    command: click.Command, path: tuple[str, ...] = ()
) -> Iterator[tuple[str, ...]]:
    """The names of the command and of all its subcommands"""
    yield path
    if isinstance(command, click.Group):
        for name, sub in command.commands.items():
            yield from command_paths(sub, (*path, name))


class TestCLIDefinition:
    @pytest.mark.parametrize(
        "command", [["add"], ["remove"], ["restore"], ["run"]], ids=" ".join
    )
    def test_requires_arguments(self, invoke: Invoker, command: list[str]) -> None:
        """A missing argument is a usage error"""
        result = invoke(*command)

        assert result.exit_code == 2
        assert "Missing argument" in result.stderr

    @pytest.mark.parametrize("command", list(command_paths(cli)), ids=" ".join)
    def test_help(self, invoke: Invoker, command: tuple[str, ...]) -> None:
        """Every command has a help text"""
        result = invoke(*command, "--help")

        assert result.exit_code == 0
        assert result.stdout.startswith(f"Usage: cli {' '.join(command)}".rstrip())


class TestEnvCreate:
    """uvrev env create"""

    def test_base_env_already_exists(self, invoke: Invoker, fake_basedir: Path) -> None:
        fake_basedir.joinpath(constants.DEFAULT_ENV).mkdir(parents=True)
        result = invoke("env", "create")
        assert result.exit_code == 1
        assert constants.DEFAULT_ENV in result.output
        assert "already exists" in result.output

    def test_named_env_already_exists(
        self, invoke: Invoker, fake_basedir: Path
    ) -> None:
        fake_basedir.joinpath("foobar").mkdir(parents=True)
        result = invoke("env", "create", "foobar")
        assert result.exit_code == 1
        assert "foobar" in result.output
        assert "already exists" in result.output

    def test_create_list_path(
        self,
        invoke: Invoker,
        project: UVRevProject,
        fake_basedir: Path,
        subtests: pytest.Subtests,
        runner: Runner,
        timings: TimingLog,
    ) -> None:
        """Created environments are listed, the default one is the path"""
        for cmd, folder in (
            (["env", "create"], constants.DEFAULT_ENV),
            (["env", "create", "foobar"], "foobar"),
        ):
            with subtests.test(" ".join(cmd)):
                result = invoke(*cmd)
                target = fake_basedir / folder
                assert result.exit_code == 0
                proj = UVRevProject(target, Settings(), runner, timings)
                assert proj.exists()

                # Output tells the user what where exactly thing were created
                assert f"created at {target}" in result.output

                # pyproject.toml has been modified
                pyproj: Any = read_pyproject(proj)
                assert pyproj["project"]["version"] == "0"
                assert pyproj["tool"]["uv"]["package"] is False

                # correct name has been used, otherwise there could be collision with pkgs on pypi
                assert pyproj["project"]["name"] == f"uvrev-venv-{folder}"

                # There is only one commit which is tagged
                commits = git(
                    "log", "--all", "--format=%s", project=proj, capture_output=True
                ).splitlines(keepends=False)
                tags = git(
                    "log", "--tags", "--format=%s", project=proj, capture_output=True
                ).splitlines(keepends=False)
                assert commits == tags == [constants.INITIAL_COMMIT_MSG]

                # folder contains all wanted files but no more
                accepted_files = {
                    "pyproject.toml",
                    "uv.lock",
                    ".gitignore",
                    ".python-version",
                    ".python-version.lock",
                    constants.CREATED_MARKER_FILE,
                    ".git",
                    ".venv",
                }
                created_files = {f.name for f in target.iterdir()}
                assert created_files == accepted_files

                # the venv is protected
                assert writable_paths(proj.venv_path) == ()

        with subtests.test("env list"):
            result = invoke("env", "list")
            assert result.exit_code == 0
            assert constants.DEFAULT_ENV in result.output
            assert "foobar" in result.output

        with subtests.test("path"):
            result = invoke("path")
            assert result.exit_code == 0
            assert str(project.project_path) in result.output


class TestEnvCreateIdempotent:
    """uvrev env create on existing environments and uvrev env fix"""

    def test_create_again(self, invoke: Invoker, project: UVRevProject) -> None:
        assert invoke("env", "create").exit_code == 0
        head = git("rev-parse", "HEAD", project=project, capture_output=True)

        result = invoke("env", "create", "--python", "3.99")

        # nothing is done, the Python version is not checked
        assert result.exit_code == 0, result.output
        assert "already exists" in result.output
        assert git("rev-parse", "HEAD", project=project, capture_output=True) == head
        # also the function itself is idempotent
        environment.create_env(project)
        assert git("rev-parse", "HEAD", project=project, capture_output=True) == head

    def test_created_marker(self, invoke: Invoker, project: UVRevProject) -> None:
        assert invoke("env", "create").exit_code == 0

        assert project.created_marker_path.read_text().strip() == version("uvrev")
        # the marker is ignored by git
        assert uncommitted(project) == ""
        # the initial revision is an annotated tag as well
        tag_type = git("cat-file", "-t", "rev_0", project=project, capture_output=True)
        assert tag_type.strip() == "tag"

    def test_force(self, invoke: Invoker, project: UVRevProject) -> None:
        """--force deletes environments that were not created successfully"""
        target = project.project_path
        create_fake_env(target)
        target.joinpath("leftover").touch()

        result = invoke("env", "create")
        assert result.exit_code == 1
        assert "uvrev env fix" in result.output
        assert "--force" in result.output

        result = invoke("env", "create", "--force")
        assert result.exit_code == 0, result.output
        assert not target.joinpath("leftover").exists()
        assert project.created_successfully()

    def test_warning_and_fix(
        self,
        invoke: Invoker,
        project: UVRevProject,
        fake_basedir: Path,
        runner: Runner,
        timings: TimingLog,
    ) -> None:
        old = UVRevProject(fake_basedir / "old", Settings(), runner, timings)
        target = old.project_path
        create_fake_env(target)

        result = invoke("path", "-e", "old")
        assert result.exit_code == 0
        assert "was not created successfully" in result.output
        assert "uvrev env fix old" in result.output
        assert "uvrev env fix old" in invoke("env", "list").output

        # .git/info/exclude is created if needed
        result = invoke("env", "fix", "old")
        assert result.exit_code == 0
        assert "is not a git repository" in result.output
        assert old.created_successfully()
        exclude = target / ".git" / "info" / "exclude"
        ignored = (
            f"{constants.CREATED_MARKER_FILE}\n{constants.UNPROTECTED_MARKER_FILE}\n"
        )
        assert exclude.read_text() == ignored

        # existing ignores are kept and the marker is added only once
        exclude.write_text("*.log")
        assert invoke("env", "fix", "old").exit_code == 0
        assert invoke("env", "fix", "old").exit_code == 0
        assert exclude.read_text() == f"*.log\n{ignored}"

        result = invoke("path", "-e", "old")
        assert "was not created successfully" not in result.output
        assert "uvrev env fix" not in invoke("env", "list").output

    def test_fix_missing(self, invoke: Invoker, fake_basedir: Path) -> None:
        result = invoke("env", "fix", "missing")
        assert result.exit_code == 1
        assert "does not exist" in result.output


class TestEnvironments:
    """tool.uv.environments"""

    def environments(self, proj: UVRevProject) -> list[str]:
        uv_table: Any = read_pyproject(proj)["tool"]["uv"]
        return list(uv_table.get("environments", []))

    def test_created(self, invoke: Invoker, project: UVRevProject) -> None:
        """Resolved for the pinned Python and the platform running uvrev"""
        assert invoke("env", "create").exit_code == 0
        pinned = project.python_version_path.read_text().strip()

        markers = self.environments(project)
        assert len(markers) == 1
        assert markers[0].startswith(f"python_version == '{pinned}' and")
        assert all(
            f"sys_platform == '{sys.platform}'" in m
            and f"os_name == '{os.name}'" in m
            and f"platform_system == '{platform.system()}'" in m
            and f"platform_machine == '{platform.machine()}'" in m
            and f"implementation_name == '{sys.implementation.name}'" in m
            and f"platform_python_implementation == "
            f"'{platform.python_implementation()}'"
            in m
            for m in markers
        )

    def test_extra_versions(
        self,
        invoke: Invoker,
        project: UVRevProject,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """By default only the pinned Python, python_versions_extra prepares others"""
        assert invoke("env", "create").exit_code == 0
        pinned = project.python_version_path.read_text().strip()
        major, minor = map(int, pinned.split("."))
        # not installed: the resolution needs no interpreter
        upcoming = f"{major}.{minor + 1}"
        assert self.environments(project) == list(
            environment.environment_markers((pinned,))
        )

        # versions below requires-python are not used
        monkeypatch.setenv(constants.PYTHON_VERSIONS_EXTRA_ENV, f"3.0, {upcoming}")
        result = invoke("add", "peppercorn", "--json")

        report = parse_report(result)
        assert report["revision"] == 1
        prepared = list(environment.environment_markers((pinned, upcoming)))
        assert report["environments"] == {
            "old": list(environment.environment_markers((pinned,))),
            "new": prepared,
        }
        assert self.environments(project) == prepared
        message = git("log", "-1", "--format=%B", project=project, capture_output=True)
        assert "Environments:" in message

        # nothing to update anymore
        report = parse_report(invoke("remove", "peppercorn", "--json"))
        assert report["revision"] == 2
        assert report["environments"] is None

        # without the setting, the next change resolves for the pinned Python only
        monkeypatch.delenv(constants.PYTHON_VERSIONS_EXTRA_ENV)
        report = parse_report(invoke("upgrade", "--json"))
        assert report["revision"] == 3
        assert report["environments"]["new"] == list(
            environment.environment_markers((pinned,))
        )

        # sync and restore don't update the environments
        assert invoke("sync").exit_code == 0
        assert invoke("restore", "1").exit_code == 0
        assert self.environments(project) == prepared

    def test_no_version_left(self, invoke: Invoker, project: UVRevProject) -> None:
        """If no version matches requires-python, tool.uv.environments is removed"""
        assert invoke("env", "create").exit_code == 0
        project.python_version_path.write_text("3.0\n")

        environment.update_environments(project)

        assert self.environments(project) == []

    def test_invalid_setting(
        self,
        invoke: Invoker,
        upgradeable_project: UVRevProject,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv(constants.PYTHON_VERSIONS_EXTRA_ENV, "3.12,abc")

        result = invoke("upgrade")

        assert result.exit_code == 1
        assert constants.PYTHON_VERSIONS_EXTRA_ENV in result.output


class TestEnvList:
    """uvrev env list"""

    def test_env_list_empty(self, invoke: Invoker, fake_basedir: Path) -> None:
        """Tell user if no projects are found"""
        result = invoke("env", "list")

        assert result.exit_code == 0
        assert "No projects found" in result.output

    def test_envs_found(self, invoke: Invoker, fake_basedir: Path) -> None:
        create_fake_env(fake_basedir / "foo")
        create_fake_env(fake_basedir / "bar")
        create_fake_env(fake_basedir / "bar_blub")

        result = invoke("env", "list")

        assert result.exit_code == 0
        lines = result.stdout.splitlines()
        assert lines[0] == "Projects:"
        # sorted, the fake environments are incomplete (no revision)
        assert [line.split()[:2] for line in lines[1:]] == [
            ["•", "bar"],
            ["•", "bar_blub"],
            ["•", "foo"],
        ]


class TestPath:
    """uvrev path"""

    def test_manually_created(self, fake_basedir: Path, invoke: Invoker) -> None:
        """The path of the selected env shall be return"""
        target = fake_basedir / "foo"
        create_fake_env(target)

        result = invoke("path", "-e", "foo")

        assert result.exit_code == 0
        assert str(target) in result.output


class TestSync:
    def test_sample(self, sample_project: UVRevProject, invoke: Invoker) -> None:
        assert not sample_module(sample_project).exists()

        result = invoke("sync")

        assert result.exit_code == 0
        assert "uv sync --frozen" in result.output
        assert "Sync complete" in result.output
        assert sample_module(sample_project).is_file()

    def test_json(self, sample_project: UVRevProject, invoke: Invoker) -> None:
        """The changes of the installed packages are reported"""
        result = invoke("sync", "--json")

        assert result.exit_code == 0
        # logs are still shown, but on stderr
        assert "uv sync --frozen" in result.stderr
        report = parse_report(result)
        assert report["command"] == "sync"
        assert report["arguments"] == []
        assert report["revision"] == report["previous_revision"] == 1
        assert report["changes"] == {
            "added": ["peppercorn", "sampleproject"],
            "updated": [],
            "downgraded": [],
            "removed": [],
        }
        assert report["all_changed_packages"] == ["peppercorn", "sampleproject"]
        assert report["versions"]["packages"] == {
            "peppercorn": {"old": None, "new": "0.6"},
            "sampleproject": {"old": None, "new": "4.0.0"},
        }
        assert report["dependency_changes"] == NO_CHANGES
        assert report["error_message"] is None

        # Syncing again does not change anything
        result = invoke("sync", "--json")

        report = parse_report(result)
        assert report["revision"] == 1
        assert report["changes"] == NO_CHANGES
        assert report["all_changed_packages"] == []

    def test_json_error(self, fake_basedir: Path, invoke: Invoker) -> None:
        """A failure is reported as JSON, even if no revision can be determined"""
        create_fake_env(fake_basedir / constants.DEFAULT_ENV)

        result = invoke("sync", "--json")

        report = parse_report(result, exit_code=1)
        assert report["revision"] is None
        assert "uv sync --frozen" in report["error_message"]
        assert report["all_changed_packages"] == []


class TestUpgrade:
    @pytest.mark.parametrize(
        ("args", "upgraded", "message", "subject"),
        [
            pytest.param(
                (),
                {"sampleproject", "peppercorn"},
                "Upgraded all packages",
                "Upgraded all packages",
                id="all",
            ),
            pytest.param(
                ("sampleproject",),
                {"sampleproject"},
                "Upgraded 1 package(s)",
                "Upgraded: sampleproject",
                id="package",
            ),
            pytest.param(
                ("peppercorn",),
                {"peppercorn"},
                "Upgraded 1 package(s)",
                "Upgraded: peppercorn",
                id="dependency",
            ),
        ],
    )
    def test_upgrade(
        self,
        invoke: Invoker,
        upgradeable_project: UVRevProject,
        args: tuple[str, ...],
        upgraded: set[str],
        message: str,
        subject: str,
    ) -> None:
        """Only the given packages are upgraded, all without arguments"""
        lock = upgradeable_project.lock_path
        before = parse_uv_lock_packages(lock.read_text())
        assert before == {
            "sampleproject": Version("3.0.0"),
            "peppercorn": Version("0.5"),
            f"uvrev-venv-{constants.DEFAULT_ENV}": Version("1"),
        }

        result = invoke("upgrade", *args)

        assert result.exit_code == 0, result.output
        assert message in result.output
        assert "created revision 2" in result.output
        after = parse_uv_lock_packages(lock.read_text())
        # the virtual package of the environment is never upgraded
        assert {name for name in before if after[name] != before[name]} == upgraded
        assert all(
            after[name] > before[name] for name in map(canonicalize_name, upgraded)
        )
        # the history describes the upgrade
        history = show_history(upgradeable_project)
        assert subject in history
        for name in ("sampleproject", "peppercorn"):
            line = f"^{name}=={before[canonicalize_name(name)]} →"
            assert (line in history) is (name in upgraded)

    def test_upgrade_json(
        self, invoke: Invoker, upgradeable_project: UVRevProject
    ) -> None:
        result = invoke("upgrade", "--json")

        report = parse_report(result)
        assert report["command"] == "upgrade"
        assert report["previous_revision"] == 1
        assert report["revision"] == 2
        assert report["changes"] == {
            "added": [],
            "updated": ["peppercorn", "sampleproject"],
            "downgraded": [],
            "removed": [],
        }
        assert report["versions"]["packages"]["sampleproject"]["old"] == "3.0.0"
        # the constraints in pyproject.toml are untouched
        assert report["dependency_changes"] == NO_CHANGES

        # Nothing left to upgrade
        result = invoke("upgrade", "--json")

        assert result.exit_code == 0
        assert "already up to date" in result.stderr
        report = parse_report(result)
        assert report["revision"] == report["previous_revision"] == 2
        assert report["all_changed_packages"] == []

    def test_downgrade_json(
        self, invoke: Invoker, upgradeable_project: UVRevProject
    ) -> None:
        """Pinning an older version reports it as downgraded"""
        assert invoke("upgrade").exit_code == 0

        result = invoke("add", "sampleproject==3.0.0", "--json")

        report = parse_report(result)
        assert report["changes"]["downgraded"] == ["sampleproject"]
        assert "sampleproject" not in report["changes"]["updated"]
        assert report["versions"]["packages"]["sampleproject"]["new"] == "3.0.0"
        # a changed constraint can not be a downgrade
        assert report["dependency_changes"] == {
            "added": [],
            "updated": ["sampleproject"],
            "downgraded": [],
            "removed": [],
        }
        history = show_history(upgradeable_project)
        assert "vsampleproject==" in history
        assert "→ sampleproject==3.0.0" in history


class TestAddUpgradeAll:
    def test_add_upgrade_json(
        self, invoke: Invoker, upgradeable_project: UVRevProject
    ) -> None:
        """Adding with --upgrade-all adds the package and upgrades everything"""
        result = invoke("add", "--upgrade-all", "peppercorn", "--json")

        assert result.exit_code == 0
        assert "Created revision 2" in result.output
        # added with --upgrade, so locked versions don't block the new package
        assert "uv add --raw --upgrade 'peppercorn>=0'" in result.output
        assert "uv sync --upgrade" in result.output
        report = parse_report(result)
        assert report["command"] == "add"
        assert report["arguments"] == ["peppercorn"]
        assert report["options"] == {
            "upgrade_all": True,
            "python": None,
            "dry_run": False,
        }
        assert report["revision"] == 2
        assert report["changes"] == {
            "added": [],
            "updated": ["peppercorn", "sampleproject"],
            "downgraded": [],
            "removed": [],
        }
        assert report["dependency_changes"] == {
            "added": ["peppercorn"],
            "updated": [],
            "downgraded": [],
            "removed": [],
        }

        history = show_history(upgradeable_project)
        assert "Added: peppercorn; upgraded all packages" in history

    def test_add_without_upgrade_json(
        self, invoke: Invoker, upgradeable_project: UVRevProject
    ) -> None:
        """Without --upgrade-all the other packages keep their version"""
        result = invoke("add", "peppercorn", "--json")

        report = parse_report(result)
        assert report["options"] == {
            "upgrade_all": False,
            "python": None,
            "dry_run": False,
        }
        assert report["changes"] == NO_CHANGES
        assert report["all_changed_dependencies"] == ["peppercorn"]

    def test_add_failing_json(
        self, invoke: Invoker, upgradeable_project: UVRevProject
    ) -> None:
        """The error report contains the options as well"""
        result = invoke("add", "--upgrade-all", "uvrev-does-not-exist", "--json")

        report = parse_report(result, exit_code=1)
        assert report["options"] == {
            "upgrade_all": True,
            "python": None,
            "dry_run": False,
        }
        assert report["revision"] == report["previous_revision"] == 1


def step_add(invoke: Invoker, project: UVRevProject) -> None:
    """uvrev add creates revision 1 with both packages"""
    result = invoke("add", "cowsay", "sampleproject")
    assert result.exit_code == 0
    assert "Created revision 1" in result.output

    installed = parse_uv_lock_packages(project.lock_path.read_text())
    assert "cowsay" in installed
    assert "sampleproject" in installed


def step_add_again(invoke: Invoker, project: UVRevProject) -> None:
    """Adding again does not change the revision"""
    result = invoke("add", "cowsay", "sampleproject", "--json")
    assert result.exit_code == 0
    assert "Created revision" not in result.output

    report = parse_report(result)
    assert report["command"] == "add"
    assert report["arguments"] == ["cowsay", "sampleproject"]
    assert report["revision"] == report["previous_revision"] == 1
    assert report["all_changed_packages"] == []
    assert report["all_changed_dependencies"] == []

    installed = parse_uv_lock_packages(project.lock_path.read_text())
    assert "cowsay" in installed
    assert "sampleproject" in installed


def step_list(invoke: Invoker, project: UVRevProject) -> None:
    """uvrev list shows the added packages"""
    result = invoke("list")
    assert result.exit_code == 0
    assert "cowsay" in result.output
    assert "sampleproject" in result.output


def step_run(invoke: Invoker, project: UVRevProject) -> None:
    """uvrev run checks the venv and runs the tool without syncing it"""
    result = invoke("run", "cowsay", "-t", "This is actually working")
    assert result.exit_code == 0
    assert "uv sync --locked --check" in result.output
    assert "uv run --no-sync cowsay" in result.output
    assert "This is actually working" in result.output


def step_remove(invoke: Invoker, project: UVRevProject) -> None:
    """uvrev remove creates revision 2 without sampleproject"""
    result = invoke("remove", "sampleproject")
    assert result.exit_code == 0
    assert "Removed sampleproject" in result.output
    assert "Created revision 2" in result.output

    installed = parse_uv_lock_packages(project.lock_path.read_text())

    # still installed
    assert "cowsay" in installed
    # removed
    assert "sampleproject" not in installed


def step_remove_failing(invoke: Invoker, project: UVRevProject) -> None:
    """Removing a package that is no dependency fails without a revision"""
    result = invoke("remove", "not-installed", "--json")
    report = parse_report(result, exit_code=1)
    assert report["command"] == "remove"
    assert report["revision"] == report["previous_revision"] == 2
    assert "uv remove not-installed" in report["error_message"]
    assert report["changes"] == NO_CHANGES


def step_restore(invoke: Invoker, project: UVRevProject) -> None:
    """uvrev restore 1 creates revision 3 with both packages again"""
    result = invoke("restore", "1")
    assert result.exit_code == 0
    assert "Restored to revision 1" in result.output
    tag = git("describe", "--tags", project=project, capture_output=True)
    assert tag.strip() == "rev_3"

    installed = parse_uv_lock_packages(project.lock_path.read_text())
    # now both again install
    assert "cowsay" in installed
    assert "sampleproject" in installed


def step_restore_failing(invoke: Invoker, project: UVRevProject) -> None:
    """Restoring a revision that does not exist fails"""
    result = invoke("restore", "10")
    assert result.exit_code == 1
    assert "Revision 10 does not exist" in result.output


def step_restore_failing_json(invoke: Invoker, project: UVRevProject) -> None:
    """Restoring a revision that does not exist is reported in JSON"""
    result = invoke("restore", "10", "--json")
    report = parse_report(result, exit_code=1)
    assert report["arguments"] == ["10"]
    assert report["revision"] == 3
    assert report["error_message"] == "Revision 10 does not exist"


def step_history(invoke: Invoker, project: UVRevProject) -> None:
    """uvrev history shows the revisions"""
    result = invoke("history")
    assert result.exit_code == 0
    for revision in range(4):
        assert f"(rev {revision})" in result.output


def step_add_transitive_json(invoke: Invoker, project: UVRevProject) -> None:
    """Adding an already locked transitive package only changes the dependencies"""
    result = invoke("add", "peppercorn", "--json")
    report = parse_report(result)
    assert report["previous_revision"] == 3
    assert report["revision"] == 4
    assert report["dependency_changes"] == {
        "added": ["peppercorn"],
        "updated": [],
        "downgraded": [],
        "removed": [],
    }
    assert report["versions"]["dependencies"] == {
        "peppercorn": {"old": None, "new": ""}
    }
    assert report["all_changed_packages"] == []


class TestCliIntegration:
    """Integrations of adding/deleting and restoring packages"""

    def test_revision_flow(
        self, invoke: Invoker, project: UVRevProject, subtests: pytest.Subtests
    ) -> None:
        """Each step works on the revisions of the steps before"""
        assert invoke("env", "create").exit_code == 0
        steps = (
            (step_add, "add"),
            (step_add_again, "add again"),
            (step_list, "list"),
            (step_run, "run"),
            (step_remove, "remove"),
            (step_remove_failing, "remove failing"),
            (step_restore, "restore"),
            (step_restore_failing, "restore failing"),
            (step_restore_failing_json, "restore failing json"),
            (step_history, "history"),
            (step_add_transitive_json, "add transitive json"),
        )
        for step, label in steps:
            with subtests.test(label):
                step(invoke, project)


class TestRemoveIgnoreMissing:
    def test_fails_without_option(
        self, invoke: Invoker, upgradeable_project: UVRevProject
    ) -> None:
        """Without --ignore-missing nothing is removed, if one package is missing"""
        result = invoke("remove", "sampleproject", "not-installed")

        assert result.exit_code == 1
        deps = parse_uv_lock_packages(upgradeable_project.lock_path.read_text())
        assert "sampleproject" in deps

    def test_skips_missing(
        self, invoke: Invoker, upgradeable_project: UVRevProject
    ) -> None:
        # the names are compared normalized
        result = invoke(
            "remove", "--ignore-missing", "SampleProject", "not-installed", "--json"
        )

        assert result.exit_code == 0, result.output
        assert "Not a dependency, skipped: not-installed" in result.stderr
        assert "uv remove SampleProject\n" in result.stderr
        report = parse_report(result)
        assert report["arguments"] == ["SampleProject", "not-installed"]
        assert report["options"] == {"ignore_missing": True, "dry_run": False}
        assert report["revision"] == 2
        assert report["dependency_changes"]["removed"] == ["sampleproject"]

    def test_nothing_left(
        self, invoke: Invoker, upgradeable_project: UVRevProject
    ) -> None:
        """If no package is a dependency, nothing happens and no revision is created"""
        result = invoke("remove", "--ignore-missing", "not-installed", "--json")

        assert result.exit_code == 0, result.output
        assert "Nothing to remove" in result.stderr
        assert "uv remove" not in result.stderr
        report = parse_report(result)
        assert report["revision"] == report["previous_revision"] == 1
        assert report["all_changed_dependencies"] == []


class TestEnvVariable:
    """UVREV_ENV selects the environment, if --env is not given"""

    @pytest.fixture
    def envs(self, fake_basedir: Path) -> Path:
        for name in ("base", "foo", "bar"):
            create_fake_env(fake_basedir / name)
        return fake_basedir

    def test_default(self, invoke: Invoker, envs: Path) -> None:
        assert invoke("path").stdout.strip() == str(envs / "base")

    def test_variable(
        self, invoke: Invoker, envs: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(constants.ENV_VARIABLE, "foo")

        assert invoke("path").stdout.strip() == str(envs / "foo")
        # the option wins
        assert invoke("path", "-e", "bar").stdout.strip() == str(envs / "bar")

    def test_wins_over_activated(
        self, invoke: Invoker, envs: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("VIRTUAL_ENV", str(envs / "bar" / ".venv"))
        assert invoke("path").stdout.strip() == str(envs / "bar")

        monkeypatch.setenv(constants.ENV_VARIABLE, "foo")

        assert invoke("path").stdout.strip() == str(envs / "foo")

    def test_missing(
        self, invoke: Invoker, envs: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(constants.ENV_VARIABLE, "nope")

        result = invoke("path")

        assert result.exit_code == 2
        assert "Project 'nope' does not exist" in result.output


class TestCommon:
    @pytest.mark.parametrize(
        "cmd",
        [
            ["add", "pandas"],
            ["remove", "pandas"],
            ["sync"],
            ["list"],
            ["history"],
            ["restore", "2"],
            ["path"],
            ["run", "pytest"],
            ["upgrade"],
            ["upgrade-python", "3.14"],
            ["protect"],
            ["unprotect"],
            ["verify"],
        ],
        ids=" ".join,
    )
    def test_missing_env(
        self,
        cmd: list[str],
        invoke: Invoker,
        fake_basedir: Path,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        """Fail if env is missing and also warn if VIRTUAL_ENV is not uvrev env"""
        venv = str(tmp_path / "missing" / ".venv")
        monkeypatch.setenv("VIRTUAL_ENV", venv)
        result = invoke(*cmd)
        assert result.exit_code == 2
        assert f" VIRTUAL_ENV ({venv}) is not a uvrev env. Ignoring." in result.output

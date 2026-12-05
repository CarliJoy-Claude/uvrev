"""The differences between two states and the changelog of a revision"""

from packaging.specifiers import SpecifierSet
from packaging.utils import NormalizedName, canonicalize_name
from packaging.version import Version

from uvrev.differ import Changes, Diff, VersionChange, create_changelog


def deps(**specifiers: str) -> dict[NormalizedName, SpecifierSet | None]:
    """Dependencies by name, "" is a dependency without constraint"""
    return {
        canonicalize_name(name): SpecifierSet(spec) if spec else None
        for name, spec in specifiers.items()
    }


def pins(**versions: str) -> dict[NormalizedName, Version]:
    """Locked versions by name"""
    return {canonicalize_name(name): Version(v) for name, v in versions.items()}


class TestDiffLines:
    def test_added(self) -> None:
        diff = Diff(deps(pandas=">=1.0"), deps(pandas=">=1.0", numpy="", scipy=">=1.5"))

        assert diff.lines() == ("    +numpy", "    +scipy>=1.5")

    def test_removed(self) -> None:
        diff = Diff(deps(pandas=">=1.0", numpy="", scipy=">=1.5"), deps(pandas=">=1.0"))

        assert diff.lines() == ("    -numpy", "    -scipy>=1.5")

    def test_updated(self) -> None:
        diff = Diff(
            deps(pandas=">=1.0", numpy=">=1.20"), deps(pandas=">=2.0", numpy=">=1.24")
        )

        assert diff.lines() == (
            "    ^numpy>=1.20 → numpy>=1.24",
            "    ^pandas>=1.0 → pandas>=2.0",
        )

    def test_sorted(self) -> None:
        """Grouped by the kind of the change (+, -, ^, v), then by name"""
        diff = Diff(
            deps(pandas=">=1.0", numpy="", six=""),
            deps(pandas=">=2.0", scipy="", attrs=""),
        )

        assert diff.lines() == (
            "    +attrs",
            "    +scipy",
            "    -numpy",
            "    -six",
            "    ^pandas>=1.0 → pandas>=2.0",
        )

    def test_unchanged(self) -> None:
        state = deps(pandas=">=1.0", numpy="")

        assert Diff(state, state).lines() == ()
        assert Diff().lines() == ()


class TestCreateChangelog:
    def test_mixed_changes(self) -> None:
        changelog = create_changelog(
            Diff(deps(pandas=""), deps(pandas="", numpy="")),
            Diff(pins(pandas="1.0.0"), pins(pandas="2.0.0", numpy="1.24.0")),
        )

        assert changelog == (
            "\n  Dependencies:\n"
            "    +numpy\n"
            "  Pinned Versions:\n"
            "    +numpy==1.24.0\n"
            "    ^pandas==1.0.0 → pandas==2.0.0\n"
        )

    def test_only_dependencies_changed(self) -> None:
        changelog = create_changelog(
            Diff(deps(pandas=""), deps(pandas="", numpy="")), Diff()
        )

        assert changelog == "\n  Dependencies:\n    +numpy\n"

    def test_only_packages_changed(self) -> None:
        changelog = create_changelog(
            Diff(), Diff(pins(pandas="1.0.0"), pins(pandas="2.0.0"))
        )

        assert changelog == "\n  Pinned Versions:\n    ^pandas==1.0.0 → pandas==2.0.0\n"

    def test_no_changes(self) -> None:
        """A placeholder, also if the states are not empty"""
        changelog = create_changelog(
            Diff(deps(pandas=""), deps(pandas="")),
            Diff(pins(pandas="1.0.0"), pins(pandas="1.0.0")),
        )

        assert changelog == "(no changes)"
        assert create_changelog(Diff(), Diff()) == "(no changes)"


class TestDiff:
    """Tests for the structured Diff."""

    def test_kinds(self) -> None:
        old = pins(pandas="1.0", numpy="1.0", six="1")
        new = pins(pandas="2.0", scipy="1.5", six="1")

        diff = Diff(old, new)

        assert diff.changes() == Changes(
            added=(NormalizedName("scipy"),),
            updated=(NormalizedName("pandas"),),
            downgraded=(),
            removed=(NormalizedName("numpy"),),
        )
        assert diff.all_changed == ("numpy", "pandas", "scipy")
        assert diff.versions() == {
            "numpy": VersionChange(old="1.0", new=None),
            "pandas": VersionChange(old="1.0", new="2.0"),
            "scipy": VersionChange(old=None, new="1.5"),
        }

    def test_downgrade_is_update_and_downgrade(self) -> None:
        diff = Diff(pins(pandas="2.0"), pins(pandas="1.0"))

        assert diff.updated == ("pandas",)
        assert diff.downgraded == ("pandas",)

    def test_specifier_none_is_empty_string(self) -> None:
        """An unconstrained dependency is "", an absent one None"""
        diff = Diff(deps(numpy=">=1"), deps(numpy="", pandas=""))

        assert diff.versions() == {
            "numpy": VersionChange(old=">=1", new=""),
            "pandas": VersionChange(old=None, new=""),
        }

    def test_empty(self) -> None:
        diff: Diff[Version] = Diff()

        assert not diff
        assert diff.changes() == Changes(
            added=(), updated=(), downgraded=(), removed=()
        )
        assert diff.all_changed == ()
        assert diff.versions() == {}

    def test_immutable(self) -> None:
        """Changing the given states does not change the diff"""
        old = pins(pandas="1.0")
        diff = Diff(old, {})

        old.update(pins(numpy="1.0"))

        assert diff.removed == ("pandas",)


class TestDowngrade:
    """Downgraded versions are shown separately from upgrades"""

    def test_downgraded(self) -> None:
        diff = Diff(pins(pandas="2.0", numpy="1.0"), pins(pandas="1.0", numpy="2.0"))

        assert diff.downgraded == ("pandas",)
        assert diff.upgraded == ("numpy",)
        assert diff.updated == ("numpy", "pandas")
        # in the report every name is in one group only
        assert diff.changes() == Changes(
            added=(),
            updated=(NormalizedName("numpy"),),
            downgraded=(NormalizedName("pandas"),),
            removed=(),
        )
        assert diff.lines() == (
            "    ^numpy==1.0 → numpy==2.0",
            "    vpandas==2.0 → pandas==1.0",
        )

    def test_specifiers_are_no_downgrades(self) -> None:
        """Specifiers can not be compared, so they are always updated"""
        diff = Diff(deps(pandas=">=2", numpy=""), deps(pandas=">=1", numpy=">=1"))

        assert diff.downgraded == ()
        assert diff.upgraded == ("numpy", "pandas")

    def test_changelog(self) -> None:
        changelog = create_changelog(
            Diff(),
            Diff(pins(pandas="2.0"), pins(pandas="1.0")),
        )

        assert "vpandas==2.0 → pandas==1.0" in changelog
        assert "^" not in changelog

    def test_changelog_python(self) -> None:
        changelog = create_changelog(
            Diff(),
            Diff(),
            Diff(pins(python="3.12.3"), pins(python="3.12.9")),
        )

        assert changelog == "\n  Python:\n    ^python==3.12.3 → python==3.12.9\n"

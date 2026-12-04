"""Reading the dependencies of pyproject.toml and the versions of uv.lock"""

from __future__ import annotations

from textwrap import dedent
from typing import TYPE_CHECKING

import pytest

from uvrev.parser import parse_pyproject_deps, parse_uv_lock_packages

if TYPE_CHECKING:
    from collections.abc import Mapping

    from packaging.utils import NormalizedName


class TestParsePyprojectDeps:
    """Tests for parse_pyproject_deps function."""

    @pytest.mark.parametrize(
        ("content", "expected_deps"),
        [
            # Basic dependencies
            (
                dedent(
                    """
                    [project]
                    dependencies = ["pandas>=2.0", "numpy"]
                    """
                ),
                {"pandas": ">=2.0", "numpy": None},
            ),
            # Complex specifiers
            (
                dedent(
                    """
                    [project]
                    dependencies = [
                        "pandas>=2.0,<3.0",
                        "numpy~=1.24.0",
                        "scipy==1.10.1"
                    ]
                    """
                ),
                {"pandas": "<3.0,>=2.0", "numpy": "~=1.24.0", "scipy": "==1.10.1"},
            ),
            # Single dependency
            (
                dedent("""
                [project]
                dependencies = ["requests"]
            """),
                {"requests": None},
            ),
        ],
    )
    def test_valid_dependencies(
        self, content: str, expected_deps: dict[NormalizedName, str | None]
    ) -> None:
        """Parse valid dependency specifications."""
        deps = parse_pyproject_deps(content)

        assert {
            name: spec and str(spec) for name, spec in deps.items()
        } == expected_deps

    @pytest.mark.parametrize(
        ("content", "expected"),
        [
            ("", {}),
            ('[project]\nname = "test"', {}),
            ("[project]\ndependencies = []", {}),
            ("   \n\n  ", {}),
        ],
    )
    def test_empty_or_missing(
        self, content: str, expected: Mapping[str, object]
    ) -> None:
        """Handle missing or empty dependencies."""
        assert parse_pyproject_deps(content) == expected

    def test_name_canonicalization(self) -> None:
        """Package names are canonicalized."""
        content = dedent("""
            [project]
            dependencies = ["Scikit-Learn>=1.0", "NumPy>=1.20"]
        """)

        assert set(parse_pyproject_deps(content)) == {"scikit-learn", "numpy"}


class TestParseUvLockPackages:
    """Tests for parse_uv_lock_packages function."""

    @pytest.mark.parametrize(
        ("content", "expected_pkgs"),
        [
            (
                dedent(
                    """
                    [[package]]
                    name = "pandas"
                    version = "2.0.0"

                    [[package]]
                    name = "numpy"
                    version = "1.24.3"
                     """
                ),
                {"pandas": "2.0.0", "numpy": "1.24.3"},
            ),
            (
                dedent(
                    """
                    [[package]]
                    name = "requests"
                    version = "2.31.0"
                    """
                ),
                {"requests": "2.31.0"},
            ),
        ],
    )
    def test_valid_packages(
        self, content: str, expected_pkgs: dict[NormalizedName, str]
    ) -> None:
        """Parse valid package entries."""
        pkgs = parse_uv_lock_packages(content)

        assert {name: str(version) for name, version in pkgs.items()} == expected_pkgs

    @pytest.mark.parametrize(
        ("content", "expected"),
        [
            ("", {}),
            ('[metadata]\nversion = "1.0"', {}),
            ("   \n\n  ", {}),
        ],
    )
    def test_empty_or_missing(
        self, content: str, expected: Mapping[str, object]
    ) -> None:
        """Handle missing or empty packages."""
        assert parse_uv_lock_packages(content) == expected

    def test_name_canonicalization(self) -> None:
        """Package names are canonicalized."""
        content = dedent("""
            [[package]]
            name = "NumPy"
            version = "1.24.3"

            [[package]]
            name = "Scikit-Learn"
            version = "1.3.0"
        """)

        pkgs = parse_uv_lock_packages(content)

        assert {name: str(version) for name, version in pkgs.items()} == {
            "numpy": "1.24.3",
            "scikit-learn": "1.3.0",
        }

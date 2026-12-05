"""Rules for the imports between the modules of uvrev and its tests.

- The lowest modules stay free of imports of other uvrev modules.
- ``_testing_helpers`` is only imported by the tests.
- The tests run with ``--import-mode=importlib``: a test module imports nothing
  of the tests at runtime, only types for type checkers (relative imports
  behind ``if TYPE_CHECKING:``). Shared helpers are in ``uvrev._testing_helpers``,
  fixtures in ``conftest.py``.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Final

import pytest

import uvrev

PACKAGE: Final[Path] = Path(uvrev.__file__).parent
TESTS: Final[Path] = Path(__file__).parent
TESTING_HELPERS: Final[str] = "_testing_helpers"


def is_type_checking(node: ast.stmt) -> bool:
    """``if TYPE_CHECKING:`` (or ``typing.TYPE_CHECKING``)"""
    if not isinstance(node, ast.If):
        return False
    test = node.test
    if isinstance(test, ast.Attribute):
        return test.attr == "TYPE_CHECKING"
    return isinstance(test, ast.Name) and test.id == "TYPE_CHECKING"


def runtime_imports(
    source: str, top_level: bool = True
) -> list[ast.Import | ast.ImportFrom]:
    """The imports that run when the module is imported.

    Imports under ``TYPE_CHECKING`` never run. Imports within functions run
    only when they are called: they count only if ``top_level`` is False.
    """
    found: list[ast.Import | ast.ImportFrom] = []
    pending: list[ast.stmt] = list(ast.parse(source).body)
    while pending:
        node = pending.pop(0)
        if isinstance(node, ast.Import | ast.ImportFrom):
            found.append(node)
        elif is_type_checking(node):
            pending.extend(getattr(node, "orelse", []))
        elif not top_level or not isinstance(
            node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
        ):
            pending.extend(
                child
                for child in ast.iter_child_nodes(node)
                if isinstance(child, ast.stmt)
            )
    return found


def uvrev_modules(source: str, top_level: bool = True) -> list[str]:
    """The uvrev modules a module of uvrev imports at runtime"""
    found: list[str] = []
    for node in runtime_imports(source, top_level):
        if isinstance(node, ast.ImportFrom) and node.level:
            found.extend(
                [node.module]
                if node.module is not None
                else [a.name for a in node.names]
            )
        elif isinstance(node, ast.ImportFrom) and str(node.module).startswith("uvrev"):
            module = str(node.module).removeprefix("uvrev").lstrip(".")
            found.extend([module] if module else [a.name for a in node.names])
        elif isinstance(node, ast.Import):
            found.extend(
                a.name.removeprefix("uvrev").lstrip(".")
                for a in node.names
                if a.name.startswith("uvrev")
            )
    return sorted(found)


def imported_test_modules(source: str) -> list[str]:
    """The modules of the tests a test module imports at runtime.

    A relative import, ``conftest``, ``tests`` or a ``test_*`` module.
    """
    found: list[str] = []
    for node in runtime_imports(source, top_level=False):
        if isinstance(node, ast.ImportFrom):
            names = [f"{'.' * node.level}{node.module or ''}"]
            if node.level:
                found.extend(names)
                continue
        else:
            names = [a.name for a in node.names]
        found.extend(
            name
            for name in names
            if name.split(".")[0] in {"conftest", "tests"}
            or name.split(".")[0].startswith("test_")
        )
    return found


@pytest.mark.parametrize(
    ("module", "allowed"),
    [
        ("constants", []),
        ("exceptions", []),
        ("types", ["constants"]),
    ],
)
def test_allowed_uvrev_imports(module: str, allowed: list[str]) -> None:
    source = (PACKAGE / f"{module}.py").read_text()
    assert uvrev_modules(source) == allowed


@pytest.mark.parametrize(
    "module",
    sorted(path for path in PACKAGE.glob("*.py") if path.stem != TESTING_HELPERS),
    ids=lambda path: path.stem,
)
def test_testing_helpers_not_imported(module: Path) -> None:
    assert TESTING_HELPERS not in uvrev_modules(module.read_text(), top_level=False)


@pytest.mark.parametrize(
    "module", sorted(TESTS.glob("*.py")), ids=lambda path: path.stem
)
def test_tests_not_imported(module: Path) -> None:
    assert imported_test_modules(module.read_text()) == []


@pytest.mark.parametrize(
    ("source", "found"),
    [
        pytest.param(
            "from . import a, b\nfrom .c import d", ["a", "b", "c"], id="relative"
        ),
        pytest.param(
            "from uvrev.a import b\nfrom uvrev import c", ["a", "c"], id="absolute"
        ),
        pytest.param("import uvrev.a\nimport os", ["a"], id="import"),
        pytest.param("def f():\n    from . import a", [], id="function"),
        pytest.param(
            "if TYPE_CHECKING:\n    from . import a\nelse:\n    from . import b",
            ["b"],
            id="type_checking",
        ),
        pytest.param(
            "if typing.TYPE_CHECKING:\n    from . import a", [], id="typing_attribute"
        ),
        pytest.param(
            "try:\n    from . import a\nexcept ImportError:\n    pass", ["a"], id="try"
        ),
    ],
)
def test_uvrev_modules(source: str, found: list[str]) -> None:
    assert uvrev_modules(source) == found


@pytest.mark.parametrize(
    ("source", "found"),
    [
        pytest.param("from conftest import a", ["conftest"], id="conftest"),
        pytest.param("from .conftest import a", [".conftest"], id="relative"),
        pytest.param("from . import conftest", ["."], id="package"),
        pytest.param("import tests.test_cli", ["tests.test_cli"], id="tests"),
        pytest.param("import test_cli", ["test_cli"], id="test_module"),
        pytest.param(
            "def f():\n    from conftest import a", ["conftest"], id="function"
        ),
        pytest.param("if TYPE_CHECKING:\n    from .conftest import a", [], id="types"),
        pytest.param("from uvrev._testing_helpers import a\nimport os", [], id="other"),
    ],
)
def test_imported_test_modules(source: str, found: list[str]) -> None:
    assert imported_test_modules(source) == found

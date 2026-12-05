"""Rules for the constants of uvrev and its tests that no linter checks (ruff has no rule for them)"""

import ast
from pathlib import Path
from typing import Final

import pytest

import uvrev

# the modules of uvrev and of its tests
MODULES: Final[tuple[Path, ...]] = (
    *sorted(Path(uvrev.__file__).parent.glob("*.py")),
    *sorted(Path(__file__).parent.glob("*.py")),
)


def is_final(annotation: ast.expr) -> bool:
    """``Final`` or ``Final[...]``"""
    if isinstance(annotation, ast.Subscript):
        annotation = annotation.value
    return isinstance(annotation, ast.Name) and annotation.id == "Final"


def constants_without_final(source: str) -> list[str]:
    """The module-level names in UPPER_CASE that are not annotated with Final"""
    found: list[str] = []
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign):
            # X, Y = ... can not be annotated with Final: it is found as well
            targets = [
                name.id
                for target in node.targets
                for name in ast.walk(target)
                if isinstance(name, ast.Name)
            ]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            targets = [] if is_final(node.annotation) else [node.target.id]
        else:
            continue
        found.extend(name for name in targets if name.isupper())
    return found


@pytest.mark.parametrize(
    "module", MODULES, ids=lambda path: f"{path.parent.name}/{path.stem}"
)
def test_constants_are_final(module: Path) -> None:
    assert constants_without_final(module.read_text()) == []


@pytest.mark.parametrize(
    ("source", "found"),
    [
        pytest.param("A = 1", ["A"], id="assigned"),
        pytest.param("A: int = 1", ["A"], id="annotated"),
        pytest.param("A: Final[int] = 1\nB: Final = 2", [], id="final"),
        pytest.param("X, Y = 1, 2", ["X", "Y"], id="unpacked"),
        pytest.param("lower = 1", [], id="no_constant"),
        pytest.param("Camel: TypeAlias = int", [], id="type_alias"),
    ],
)
def test_found(source: str, found: list[str]) -> None:
    assert constants_without_final(source) == found

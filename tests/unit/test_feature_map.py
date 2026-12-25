"""feature-map.json lists the behaviours of the connector and its overlay with the tests that hold them."""

from __future__ import annotations

import ast
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FEATURES = json.loads((ROOT / "feature-map.json").read_text(encoding="utf-8"))["features"]


def _feature(node: ast.expr) -> str:
    if isinstance(node, ast.Call) and ast.unparse(node.func) == "pytest.mark.feature":
        return str(ast.literal_eval(node.args[0]))
    return ""


def _marked() -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    roots = (ROOT / "tests", ROOT / "services" / "mcp" / "tests")
    for path in sorted(path for root in roots for path in root.rglob("test_*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = f"{path.relative_to(ROOT).as_posix()}::{node.name}"
                for feature in filter(None, map(_feature, node.decorator_list)):
                    found.setdefault(feature, set()).add(name)
    return found


def test_the_map_and_the_marks_name_the_same_tests() -> None:
    assert {row["id"]: set(row["tests"]) for row in FEATURES} == _marked()


def test_every_feature_says_what_it_does_and_where_it_is_seen() -> None:
    assert len({row["id"] for row in FEATURES}) == len(FEATURES)
    for row in FEATURES:
        assert row["origin"] in ("operator", "regression", "inventory"), row["id"]
        assert row["behaviour"].strip() and row["seam"].strip(), row["id"]

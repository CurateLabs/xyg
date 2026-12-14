from __future__ import annotations

import ast
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE_PACKAGE = ROOT / "python" / "xyg"


def _dependency_name(requirement: str) -> str:
    requirement = requirement.split(";", 1)[0].strip()
    match = re.match(r"([A-Za-z0-9_.-]+)", requirement)
    assert match is not None, requirement
    return match.group(1).replace("_", "-").lower()


def test_core_runtime_dependencies_do_not_include_reflex() -> None:
    data = tomllib.loads(ROOT.joinpath("pyproject.toml").read_text(encoding="utf-8"))
    dependencies = (data.get("project") or {}).get("dependencies") or []

    runtime_names = {_dependency_name(requirement) for requirement in dependencies}

    assert runtime_names == {"numpy", "anywidget"}


def test_consumer_frameworks_are_dev_only() -> None:
    data = tomllib.loads(ROOT.joinpath("pyproject.toml").read_text(encoding="utf-8"))
    project = data["project"]
    groups = data["dependency-groups"]
    # The one optional extra is the local MCP server (#1125); no framework extra.
    assert project.get("optional-dependencies") == {"mcp": ["mcp>=2.3,<3"]}
    assert {"dev", "codspeed", "consumers"} <= groups.keys()
    requirements = [
        requirement
        for values in groups.values()
        for requirement in values
        if isinstance(requirement, str)
    ]
    names = {_dependency_name(requirement) for requirement in requirements}
    assert not any(name == "reflex" or name.startswith("reflex-") for name in names)
    assert groups["consumers"] == ["streamlit>=1.56,<2"]
    assert not {"streamlit", "pandas"} & {
        _dependency_name(requirement) for requirement in groups["dev"]
    }
    assert "plotly" not in names


def test_core_package_does_not_import_consumer_frameworks() -> None:
    forbidden = ("reflex", "reflex_core", "reflex_base", "streamlit")
    violations: list[str] = []
    for path in sorted(CORE_PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".", 1)[0]
                    if root in forbidden or root.startswith("reflex_"):
                        violations.append(f"{path.relative_to(ROOT)} imports {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                root = node.module.split(".", 1)[0]
                if root in forbidden or root.startswith("reflex_"):
                    violations.append(f"{path.relative_to(ROOT)} imports from {node.module}")

    assert violations == [], f"python/xyg must stay framework-free: {violations}"


def _sdk_imports(nodes: list[ast.stmt]) -> list[str]:
    names: list[str] = []
    for node in nodes:
        for child in ast.walk(node):
            if isinstance(child, ast.Import):
                names.extend(alias.name for alias in child.names)
            elif isinstance(child, ast.ImportFrom) and child.level == 0 and child.module:
                names.append(child.module)
    return [name for name in names if name.split(".", 1)[0] in {"mcp", "mcp_types"}]


def test_only_the_mcp_server_imports_the_mcp_sdk() -> None:
    # `xyg.mcp._server` is the single module that imports the optional SDK at
    # load. `xyg.mcp/__init__` may import it only inside a function (lazily)
    # or under `if TYPE_CHECKING:`; every other module never imports it
    # (spec/design/mcp-server.md §5; runtime proof in tests/test_mcp_optional.py).
    server = CORE_PACKAGE / "mcp" / "_server.py"
    init = CORE_PACKAGE / "mcp" / "__init__.py"
    violations: list[str] = []
    for path in sorted(CORE_PACKAGE.rglob("*.py")):
        if path == server:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        body = tree.body
        if path == init:
            body = [
                node
                for node in tree.body
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and not (
                    isinstance(node, ast.If)
                    and isinstance(node.test, ast.Name)
                    and node.test.id == "TYPE_CHECKING"
                )
            ]
        violations.extend(f"{path.relative_to(ROOT)} imports {name}" for name in _sdk_imports(body))
    assert violations == []

"""The project keeps the promises its documentation makes.

Structure drifts quietly: a module nobody listed, a version bumped in one
place, an import pointing the wrong way. These fail the build instead.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from rigmon import version

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "rigmon"

# What each layer may import from the package. docs/ARCHITECTURE.md, "Layers".
SHARED = {"constants", "settings", "version"}
ALLOWED = {
    "domain": {"domain", "constants"},
    "infra": {"infra", "constants"},
    "services": {"services", "infra", "domain"} | SHARED,
    "bot": {"bot", "services", "infra", "domain"} | SHARED,
}


def _imported_layers(path: Path) -> set[str]:
    layers: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module == "rigmon":
                names = [f"rigmon.{alias.name}" for alias in node.names]
            else:
                names = [node.module]
        layers |= {name.split(".")[1] for name in names if name.startswith("rigmon.")}
    return layers


@pytest.mark.parametrize("layer", sorted(ALLOWED))
def test_dependencies_flow_one_way(layer):
    offenders = {
        str(path.relative_to(ROOT)): sorted(_imported_layers(path) - ALLOWED[layer])
        for path in (PACKAGE / layer).rglob("*.py")
        if _imported_layers(path) - ALLOWED[layer]
    }
    assert not offenders, f"{layer}/ imports from a layer above it: {offenders}"


def test_the_changelog_starts_with_the_current_version():
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert re.search(r"^## (\S+)", text, re.MULTILINE).group(1) == version.__version__


def test_the_version_is_written_in_one_place():
    project = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'dynamic = ["version"]' in project
    assert version.__version__ not in project
    assert version.__version__ not in (ROOT / "README.md").read_text(encoding="utf-8")


def test_every_module_is_in_the_readme_layout():
    layout = (ROOT / "README.md").read_text(encoding="utf-8").split("## Layout", 1)[1]
    missing = [
        str(path.relative_to(ROOT))
        for path in PACKAGE.rglob("*.py")
        if not path.name.startswith("__")
        and not re.search(rf"\b{re.escape(path.stem)}\b", layout)
    ]
    assert not missing, f"not in the README layout: {missing}"


def test_batch_files_keep_windows_line_endings():
    """cmd.exe can miss a label in a file with bare line feeds."""
    for path in ROOT.glob("*.bat"):
        data = path.read_bytes()
        assert data.count(b"\n") == data.count(b"\r\n"), path.name

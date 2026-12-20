"""The scorer must not import enforcement or runtime code (CONTRACTS.md §1)."""

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src" / "agentrevoke"
ALLOWED_INTERNAL = {"agentrevoke.models", "agentrevoke.catalog", "agentrevoke.fixtures",
                    "agentrevoke.events", "agentrevoke.textrules"}
ALLOWED_EXTERNAL = {"pydantic", "yaml"}
SCORER_FILES = ["scorer.py", "metrics.py", "textrules.py"]


def _imports(path: Path) -> set[str]:
    mods = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            mods |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = "agentrevoke"
                mods.add(f"{base}.{node.module}" if node.module else base)
            else:
                mods.add(node.module)
                if node.module == "agentrevoke":
                    mods |= {f"agentrevoke.{a.name}" for a in node.names}
    return mods


@pytest.mark.parametrize("name", SCORER_FILES)
def test_scorer_imports_only_allowed_modules(name):
    import sys

    path = SRC / name
    if not path.exists():
        pytest.skip(f"{name} not written yet")
    for mod in _imports(path):
        top = mod.split(".")[0]
        if top == "agentrevoke":
            assert mod in ALLOWED_INTERNAL, f"{name} imports {mod}"
        else:
            assert top in sys.stdlib_module_names or top in ALLOWED_EXTERNAL, (
                f"{name} imports {mod}")

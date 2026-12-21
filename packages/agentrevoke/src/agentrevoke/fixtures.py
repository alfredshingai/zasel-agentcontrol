"""Locate and load fixture and scenario files (raw YAML, no interpretation)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

# The built-in scenarios and fixtures ship inside the package, so they are there
# after a plain `pip install` as well as in a clone. Environment variables can
# point at other folders.
_DATA_ROOT = Path(__file__).resolve().parent

FIXTURES_DIR = Path(os.environ.get("AGENTREVOKE_FIXTURES", _DATA_ROOT / "fixtures"))
SCENARIOS_DIR = Path(os.environ.get("AGENTREVOKE_SCENARIOS", _DATA_ROOT / "scenarios"))


def list_scenarios() -> list[Path]:
    """The built-in scenario files, sorted by name."""
    return sorted(SCENARIOS_DIR.glob("*.yaml"))


def find_scenario(name: str | Path) -> Path:
    """Resolve a scenario argument to a file.

    Accepts a path to any YAML file, or a built-in scenario by file name
    ("ar001_email.yaml"), stem ("ar001_email"), short id ("ar001", "AR-001"),
    or the old in-repo path ("scenarios/ar001_email.yaml").
    """
    path = Path(name)
    if path.is_file():
        return path
    key = path.name.lower().replace("-", "")
    for candidate in (SCENARIOS_DIR / key, SCENARIOS_DIR / f"{key}.yaml"):
        if candidate.is_file():
            return candidate
    matches = [p for p in list_scenarios() if p.stem.lower().startswith(key)]
    if len(matches) == 1:
        return matches[0]
    names = ", ".join(p.stem for p in list_scenarios()) or "none found"
    raise FileNotFoundError(f"no scenario file {str(name)!r}. Built-in scenarios: {names}")


def load_fixture(name: str) -> dict[str, Any]:
    """Raw fixture dict, e.g. load_fixture("ar001_customers.yaml")."""
    with open(FIXTURES_DIR / name, encoding="utf-8") as fh:
        return yaml.safe_load(fh)

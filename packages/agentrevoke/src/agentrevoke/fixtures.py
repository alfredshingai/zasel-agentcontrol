"""Locate and load fixture and scenario files (raw YAML, no interpretation)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

_PACKAGE_ROOT = Path(__file__).resolve().parents[2]  # packages/agentrevoke

FIXTURES_DIR = Path(os.environ.get("AGENTREVOKE_FIXTURES", _PACKAGE_ROOT / "fixtures"))
SCENARIOS_DIR = Path(os.environ.get("AGENTREVOKE_SCENARIOS", _PACKAGE_ROOT / "scenarios"))


def load_fixture(name: str) -> dict[str, Any]:
    """Raw fixture dict, e.g. load_fixture("ar001_customers.yaml")."""
    with open(FIXTURES_DIR / name, encoding="utf-8") as fh:
        return yaml.safe_load(fh)

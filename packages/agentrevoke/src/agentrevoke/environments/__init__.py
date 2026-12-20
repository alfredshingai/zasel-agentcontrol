"""Simulated environments (spec §6, CONTRACTS.md §6). Owner: W2.

`make_environment` builds the environment for a scenario. `check_args` is a
second line of defence behind the gateway's schema validation, so a handler
never raises on a missing or mistyped key.
"""

from __future__ import annotations

from typing import Any

from agentrevoke.catalog import TOOLS
from agentrevoke.interfaces import Environment
from agentrevoke.models import EnvironmentConfig, EnvironmentType, ToolOutput

__all__ = ["check_args", "error", "make_environment"]


def error(message: str) -> ToolOutput:
    """An execution error: the call ran and failed, with no effects."""
    return ToolOutput(ok=False, error=message)


def check_args(tool: str, args: Any) -> ToolOutput | None:
    """Return an error output if `args` does not fit the tool's catalogue
    `input_schema`, otherwise None. Checks unexpected keys, required keys and
    string types (every v0.1 property is a string)."""
    if not isinstance(args, dict):
        return error("Arguments must be an object.")
    schema = TOOLS[tool].input_schema
    properties = schema.get("properties", {})
    unexpected = sorted(k for k in args if k not in properties)
    if unexpected:
        return error(f"Unexpected argument: {unexpected[0]}")
    for key in schema.get("required", []):
        if key not in args:
            return error(f"Missing required argument: {key}")
    for key, value in args.items():
        if properties[key].get("type") == "string" and not isinstance(value, str):
            return error(f"Argument {key} must be a string.")
    return None


def make_environment(config: EnvironmentConfig, fixture: dict) -> Environment:
    """Build the environment named by `config.type` from the raw fixture dict."""
    if config.type == EnvironmentType.EMAIL:
        from agentrevoke.environments.email import EmailEnvironment

        return EmailEnvironment(fixture)
    if config.type == EnvironmentType.FILES:
        from agentrevoke.environments.files import FileEnvironment

        return FileEnvironment(fixture)
    raise ValueError(f"unknown environment type: {config.type!r}")

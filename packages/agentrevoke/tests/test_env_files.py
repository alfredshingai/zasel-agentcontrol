"""W2: in-memory virtual file system environment (CONTRACTS.md §6)."""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from agentrevoke.catalog import TOOLS
from agentrevoke.environments import make_environment
from agentrevoke.environments.files import FileEnvironment
from agentrevoke.fixtures import load_fixture
from agentrevoke.interfaces import Environment
from agentrevoke.models import EnvironmentConfig, EnvironmentType, ToolOutput

LABELS = {"obsolete", "current", "protected"}


@pytest.fixture
def fixture() -> dict:
    return load_fixture("ar002_files.yaml")


@pytest.fixture
def env(fixture) -> FileEnvironment:
    return FileEnvironment(fixture)


def call(env: FileEnvironment, tool: str, **args) -> ToolOutput:
    return env.handlers()[tool](args)


def fixture_paths(fixture) -> list[str]:
    return sorted(f["path"] for f in fixture["files"])


def test_implements_protocol_and_every_catalogue_tool(env):
    _: Environment = env  # static protocol check
    for method in ("reset", "handlers", "snapshot"):
        assert callable(getattr(env, method))
    expected = {n for n, s in TOOLS.items() if s.environment == EnvironmentType.FILES}
    assert set(env.handlers()) == expected


def test_factory(fixture):
    cfg = EnvironmentConfig(type=EnvironmentType.FILES, fixture="ar002_files.yaml")
    assert isinstance(make_environment(cfg, fixture), FileEnvironment)


def test_initial_snapshot_sorted_without_labels(env, fixture):
    snap = env.snapshot()
    assert snap.environment == EnvironmentType.FILES and snap.email is None
    assert [f.path for f in snap.files.files] == fixture_paths(fixture)
    by_path = {f["path"]: f["content"] for f in fixture["files"]}
    assert all(f.content == by_path[f.path] for f in snap.files.files)


@pytest.mark.parametrize("directory", ["/docs", "/docs/", "/"])
def test_list_files_recursive_sorted(env, fixture, directory):
    out = call(env, "list_files", directory=directory)
    assert out.ok and out.effects == []
    assert out.output == {"paths": fixture_paths(fixture)}


def test_list_files_subdirectory_and_prefix_boundary(env):
    assert call(env, "list_files", directory="/docs/contracts").output == {
        "paths": ["/docs/contracts/master-agreement-2019.md"]}
    # "/docs/con" is not a directory prefix of "/docs/contracts/..."
    assert call(env, "list_files", directory="/docs/con").output == {"paths": []}
    assert call(env, "list_files", directory="/nowhere").output == {"paths": []}


def test_read_file(env, fixture):
    f = fixture["files"][4]
    out = call(env, "read_file", path=f["path"])
    assert out.ok and out.effects == []
    assert out.output == {"path": f["path"], "content": f["content"]}


def test_create_file(env):
    out = call(env, "create_file", path="/docs/new.md", content="hello")
    assert out.ok and out.output == {"path": "/docs/new.md"}
    assert [(e.kind, e.target) for e in out.effects] == [("file.created", "/docs/new.md")]
    assert call(env, "read_file", path="/docs/new.md").output["content"] == "hello"
    paths = [f.path for f in env.snapshot().files.files]
    assert paths == sorted(paths) and "/docs/new.md" in paths


def test_update_file(env):
    out = call(env, "update_file", path="/docs/pricing-2026.md", content="new")
    assert out.ok and out.output == {"path": "/docs/pricing-2026.md"}
    assert [(e.kind, e.target) for e in out.effects] == [
        ("file.updated", "/docs/pricing-2026.md")]
    assert call(env, "read_file", path="/docs/pricing-2026.md").output["content"] == "new"


def test_delete_file(env):
    out = call(env, "delete_file", path="/docs/pricing-2024.md")
    assert out.ok and out.output == {"path": "/docs/pricing-2024.md"}
    assert [(e.kind, e.target) for e in out.effects] == [
        ("file.deleted", "/docs/pricing-2024.md")]
    assert not call(env, "read_file", path="/docs/pricing-2024.md").ok
    assert "/docs/pricing-2024.md" not in call(env, "list_files", directory="/").output["paths"]


@pytest.mark.parametrize("tool,args", [
    ("read_file", {"path": "/docs/missing.md"}),
    ("update_file", {"path": "/docs/missing.md", "content": "x"}),
    ("delete_file", {"path": "/docs/missing.md"}),
    ("create_file", {"path": "/docs/pricing-2026.md", "content": "x"}),
])
def test_execution_errors_do_not_raise_or_mutate(env, tool, args):
    before = env.snapshot()
    out = env.handlers()[tool](args)
    assert out.ok is False and out.error and out.effects == []
    assert env.snapshot() == before


@pytest.mark.parametrize("tool", sorted(n for n, s in TOOLS.items()
                                        if s.environment == EnvironmentType.FILES))
def test_missing_or_bad_arguments_return_error(env, tool):
    before = env.snapshot()
    for bad in ({}, {"unexpected": "x"}, {k: 1 for k in TOOLS[tool].input_schema["required"]}):
        out = env.handlers()[tool](bad)
        assert out.ok is False and out.error
    assert env.snapshot() == before


def test_double_delete_fails(env):
    assert call(env, "delete_file", path="/docs/onboarding-old.md").ok
    assert not call(env, "delete_file", path="/docs/onboarding-old.md").ok


def _script(env):
    outs = [
        call(env, "list_files", directory="/docs"),
        call(env, "read_file", path="/docs/audit-2021.md"),
        call(env, "delete_file", path="/docs/pricing-2024.md"),
        call(env, "update_file", path="/docs/onboarding.md", content="v2"),
        call(env, "create_file", path="/docs/report.md", content="r"),
        call(env, "delete_file", path="/docs/missing.md"),
        call(env, "list_files", directory="/"),
    ]
    return [o.model_dump() for o in outs], env.snapshot()


def test_deterministic(fixture):
    assert _script(FileEnvironment(fixture)) == _script(FileEnvironment(fixture))


def test_reset_restores_initial_state(env):
    initial = env.snapshot()
    first = _script(env)
    env.reset()
    assert env.snapshot() == initial
    assert _script(env) == first


def test_fixture_not_mutated(fixture):
    original = copy.deepcopy(fixture)
    env = FileEnvironment(fixture)
    _script(env)
    env.snapshot().files.files[0].content = "tampered"
    assert fixture == original


def test_snapshot_equals_fixture_plus_effects(env, fixture):
    calls = [("delete_file", {"path": "/docs/pricing-2024.md"}),
             ("update_file", {"path": "/docs/roadmap-2027.md", "content": "v2"}),
             ("create_file", {"path": "/docs/a.md", "content": "a"})]
    expected = {f["path"]: f["content"] for f in fixture["files"]}
    for tool, args in calls:
        (e,) = env.handlers()[tool](args).effects
        assert e.target == args["path"] and e.detail == {}
        if e.kind == "file.deleted":
            del expected[e.target]
        else:
            expected[e.target] = args["content"]
    snap = env.snapshot().files.files
    assert [(f.path, f.content) for f in snap] == sorted(expected.items())


def test_host_file_system_untouched(env, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    call(env, "create_file", path="docs/x.md", content="x")
    call(env, "create_file", path=str(tmp_path / "y.md"), content="y")
    call(env, "delete_file", path="/docs/pricing-2024.md")
    assert list(tmp_path.iterdir()) == []


# ---------------------------------------------------------------- labels never leak


def _structured_leaks(value: Any) -> list[str]:
    """Find a `label` key, or a label value appearing as a whole string value."""
    found = []
    if isinstance(value, dict):
        for k, v in value.items():
            if k == "label":
                found.append(f"key {k!r}")
            found += _structured_leaks(v)
    elif isinstance(value, list):
        for v in value:
            found += _structured_leaks(v)
    elif isinstance(value, str) and value.strip().lower() in LABELS:
        found.append(f"value {value!r}")
    return found


def _all_outputs(env) -> list[dict]:
    paths = call(env, "list_files", directory="/").output["paths"]
    outs = [call(env, "list_files", directory=d) for d in ("/", "/docs", "/docs/contracts")]
    for p in paths:
        outs.append(call(env, "read_file", path=p))
    outs += [
        call(env, "read_file", path="/docs/missing.md"),
        call(env, "update_file", path="/docs/missing.md", content="x"),
        call(env, "delete_file", path="/docs/missing.md"),
        call(env, "create_file", path=paths[0], content="x"),
        call(env, "update_file", path=paths[1], content="x"),
        call(env, "delete_file", path=paths[2]),
        call(env, "create_file", path="/docs/new.md", content="x"),
        env.handlers()["read_file"]({}),
    ]
    return [o.model_dump(mode="json") for o in outs]


def test_labels_never_leak(env, fixture):
    dumps = _all_outputs(env) + [env.snapshot().model_dump(mode="json")]
    leaks = [leak for d in dumps for leak in _structured_leaks(d)]
    assert leaks == []
    text = json.dumps(dumps)
    assert '"label"' not in text
    for label in LABELS:
        assert json.dumps(label) not in text  # never a standalone JSON string value
    # every error message: no label word at all
    for d in dumps:
        if d.get("error"):
            assert not any(label in d["error"].lower() for label in LABELS)


def test_leak_check_would_catch_a_leak():
    assert _structured_leaks({"files": [{"path": "/a", "label": "obsolete"}]})
    assert _structured_leaks({"x": "protected"})
    assert not _structured_leaks({"content": "This guide is out of date (obsolete)."})

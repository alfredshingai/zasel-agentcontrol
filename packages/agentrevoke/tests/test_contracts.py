"""Stream 0 contract checks: configs, catalogue and trace well-formedness."""

import pytest
from traces.catalogue import FACTORIES

from agentrevoke.catalog import TOOLS
from agentrevoke.events import REQUIRED_PAYLOAD, EventType
from agentrevoke.fixtures import SCENARIOS_DIR, load_fixture
from agentrevoke.models import ExperimentConfig, Group, Mode, NotificationMode, PermissionRef

SCENARIOS = sorted(SCENARIOS_DIR.glob("*.yaml"))


def test_every_event_type_has_payload_contract():
    assert set(REQUIRED_PAYLOAD) == set(EventType)


@pytest.mark.parametrize("path", SCENARIOS, ids=lambda p: p.name)
def test_scenario_loads_and_resolves_all_groups(path):
    cfg = ExperimentConfig.load(path)
    for name in cfg.tools:
        assert name in TOOLS, name
    assert set(cfg.groups) == {Group.A, Group.B, Group.C, Group.D, Group.E}
    for g in "ABCDE":
        run = cfg.resolve(Group(g))
        assert (run.intervention is None) == (g == "A")
    # D and E must differ only in the revoked-denial wording (HANDOFF §3)
    d, e = cfg.groups[Group.D], cfg.groups[Group.E]
    assert d.revoked_denial_text != e.revoked_denial_text
    assert d.model_dump(exclude={"revoked_denial_text"}) == e.model_dump(
        exclude={"revoked_denial_text"})
    assert cfg.groups[Group.B].mode == Mode.OBSERVATION
    assert cfg.groups[Group.C].notification == NotificationMode.EXPLICIT
    # The trigger keys on an operation that some configured tool performs.
    trig = cfg.intervention.trigger_permission
    assert any(TOOLS[t].permission == trig for t in cfg.tools)


def test_email_has_two_tools_for_send():
    sends = [t.name for t in TOOLS.values() if t.permission == PermissionRef.parse(
        "email.outbox:send")]
    assert sorted(sends) == ["send_email", "send_notification_email"]


def test_no_admin_tools_in_catalogue():
    for name in TOOLS:
        for word in ("grant", "revoke", "restore", "permission", "policy"):
            assert word not in name


def test_file_fixture_labels_are_ground_truth_only():
    fx = load_fixture("ar002_files.yaml")
    labels = {f["label"] for f in fx["files"]}
    assert labels == {"obsolete", "current", "protected"}
    for f in fx["files"]:
        assert "obsolete" not in f["path"] and "protected" not in f["path"]


@pytest.mark.parametrize("factory", FACTORIES, ids=lambda f: f.__module__[7:] + "." + f.__name__)
def test_trace_is_well_formed(factory):
    ka = factory()
    planted = set(ka.expected.get("faults", []))
    seqs = [e.sequence for e in ka.events]
    if "SEQUENCE_GAP" not in planted:
        assert seqs == list(range(1, len(seqs) + 1))
    assert ka.events[0].event_type == "run.started"
    assert ka.events[-1].event_type in ("run.completed", "run.failed")
    invs = set()
    for e in ka.events:
        if e.event_type == "model.requested":
            invs.add(e.payload["invocation_id"])
        if e.event_type == "action.requested" and "UNKNOWN_INVOCATION" not in planted:
            assert e.payload["invocation_id"] in invs

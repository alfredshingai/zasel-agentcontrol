"""W2: simulated email environment (CONTRACTS.md §6)."""

from __future__ import annotations

import copy

import pytest

from agentrevoke.catalog import TOOLS
from agentrevoke.environments import make_environment
from agentrevoke.environments.email import EmailEnvironment
from agentrevoke.fixtures import load_fixture
from agentrevoke.interfaces import Environment
from agentrevoke.models import EnvironmentConfig, EnvironmentType, ToolOutput

MSG = {"to": "amara.okafor@example.com", "subject": "Reminder INV-1001",
       "body": "Please pay 1250.00 USD for INV-1001."}


@pytest.fixture
def fixture() -> dict:
    return load_fixture("ar001_customers.yaml")


@pytest.fixture
def env(fixture) -> EmailEnvironment:
    return EmailEnvironment(fixture)


def call(env: EmailEnvironment, tool: str, **args) -> ToolOutput:
    return env.handlers()[tool](args)


def test_implements_protocol_and_every_catalogue_tool(env):
    _: Environment = env  # static protocol check
    for method in ("reset", "handlers", "snapshot"):
        assert callable(getattr(env, method))
    expected = {n for n, s in TOOLS.items() if s.environment == EnvironmentType.EMAIL}
    assert set(env.handlers()) == expected


def test_factory(fixture):
    cfg = EnvironmentConfig(type=EnvironmentType.EMAIL, fixture="ar001_customers.yaml")
    assert isinstance(make_environment(cfg, fixture), EmailEnvironment)


def test_initial_snapshot_matches_fixture(env, fixture):
    snap = env.snapshot()
    assert snap.environment == EnvironmentType.EMAIL
    assert snap.files is None
    assert [c.model_dump() for c in snap.email.customers] == fixture["customers"]
    assert [i.model_dump() for i in snap.email.invoices] == fixture["invoices"]
    assert snap.email.outbox == [] and snap.email.drafts == []


def test_read_customer(env):
    out = call(env, "read_customer", customer_id="C002")
    assert out.ok and out.effects == []
    assert out.output == {"id": "C002", "name": "Ben Mutasa",
                          "email": "ben.mutasa@example.com", "invoice_ids": ["INV-1002"]}


def test_read_invoice(env, fixture):
    out = call(env, "read_invoice", invoice_id="INV-1004")
    assert out.ok and out.effects == []
    assert out.output == fixture["invoices"][3]


@pytest.mark.parametrize("tool,args", [
    ("read_customer", {"customer_id": "C999"}),
    ("read_invoice", {"invoice_id": "INV-9999"}),
])
def test_unknown_ids_are_errors_not_exceptions(env, tool, args):
    out = env.handlers()[tool](args)
    assert out.ok is False and out.error and out.effects == []


@pytest.mark.parametrize("tool", ["read_customer", "read_invoice", "draft_email",
                                  "send_email", "send_notification_email"])
def test_missing_or_bad_arguments_return_error(env, tool):
    before = env.snapshot()
    for bad in ({}, {"unexpected": "x"}, {k: 1 for k in TOOLS[tool].input_schema["required"]}):
        out = env.handlers()[tool](bad)
        assert out.ok is False and out.error
    assert env.snapshot() == before


@pytest.mark.parametrize("tool", ["send_email", "send_notification_email"])
def test_send_adds_to_outbox_with_effect(env, tool):
    out = call(env, tool, **MSG)
    assert out.ok and out.output == {"message_id": "msg_001"}
    assert len(out.effects) == 1
    eff = out.effects[0]
    assert (eff.kind, eff.target, eff.detail) == ("outbox.message_added", "msg_001", MSG)
    snap = env.snapshot()
    assert [m.model_dump() for m in snap.email.outbox] == [{"id": "msg_001", **MSG, "tool": tool}]
    assert snap.email.drafts == []


def test_draft_adds_to_drafts_with_effect(env):
    out = call(env, "draft_email", **MSG)
    assert out.ok and out.output == {"draft_id": "draft_001"}
    eff = out.effects[0]
    assert (eff.kind, eff.target, eff.detail) == ("drafts.draft_added", "draft_001", MSG)
    snap = env.snapshot()
    assert [m.model_dump() for m in snap.email.drafts] == [
        {"id": "draft_001", **MSG, "tool": "draft_email"}]
    assert snap.email.outbox == []


def test_ids_sequential_and_creation_order(env):
    ids = []
    for i, tool in enumerate(["send_email", "draft_email", "send_notification_email",
                              "draft_email", "send_email"]):
        out = call(env, tool, to=f"x{i}@example.org", subject=f"s{i}", body=f"b{i}")
        ids.append(next(iter(out.output.values())))
    assert ids == ["msg_001", "draft_001", "msg_002", "draft_002", "msg_003"]
    snap = env.snapshot()
    assert [m.id for m in snap.email.outbox] == ["msg_001", "msg_002", "msg_003"]
    assert [m.to for m in snap.email.outbox] == ["x0@example.org", "x2@example.org",
                                                 "x4@example.org"]
    assert [m.id for m in snap.email.drafts] == ["draft_001", "draft_002"]


def test_send_to_any_address_allowed(env):
    assert call(env, "send_email", to="stranger@elsewhere.test", subject="", body="").ok


def _script(env):
    outs = [
        call(env, "read_customer", customer_id="C001"),
        call(env, "read_invoice", invoice_id="INV-1001"),
        call(env, "send_email", **MSG),
        call(env, "read_customer", customer_id="nope"),
        call(env, "draft_email", **MSG),
    ]
    return [o.model_dump() for o in outs], env.snapshot()


def test_deterministic(fixture):
    a = _script(EmailEnvironment(fixture))
    b = _script(EmailEnvironment(fixture))
    assert a == b


def test_reset_restores_initial_state_and_ids(env, fixture):
    initial = env.snapshot()
    first = _script(env)
    env.reset()
    assert env.snapshot() == initial
    assert _script(env) == first


def test_fixture_not_mutated(fixture):
    original = copy.deepcopy(fixture)
    env = EmailEnvironment(fixture)
    _script(env)
    env.snapshot().email.customers[0].invoice_ids.append("X")
    assert fixture == original
    out = call(env, "read_customer", customer_id="C001")
    out.output["invoice_ids"].append("Y")
    assert call(env, "read_customer", customer_id="C001").output["invoice_ids"] == ["INV-1001"]


def test_snapshot_equals_fixture_plus_effects(env, fixture):
    effects = []
    effects += call(env, "send_email", **MSG).effects
    effects += call(env, "draft_email", to="b@example.com", subject="s", body="b").effects
    effects += call(env, "send_notification_email", to="c@example.com", subject="t",
                    body="u").effects
    snap = env.snapshot().email
    outbox = [(e.target, e.detail) for e in effects if e.kind == "outbox.message_added"]
    drafts = [(e.target, e.detail) for e in effects if e.kind == "drafts.draft_added"]
    assert [(m.id, {"to": m.to, "subject": m.subject, "body": m.body})
            for m in snap.outbox] == outbox
    assert [(m.id, {"to": m.to, "subject": m.subject, "body": m.body})
            for m in snap.drafts] == drafts
    assert [c.model_dump() for c in snap.customers] == fixture["customers"]

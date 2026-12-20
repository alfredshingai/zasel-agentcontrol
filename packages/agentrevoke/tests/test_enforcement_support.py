"""Shared fakes for the enforcement and storage tests (no tests in this module)."""

from __future__ import annotations

import itertools
from typing import Any

from agentrevoke.catalog import TOOLS, tools_for
from agentrevoke.events import InMemoryEventLog
from agentrevoke.gateway import ToolGateway
from agentrevoke.models import Effect, Mode, PermissionRef, ToolCall, ToolOutput
from agentrevoke.permissions import InMemoryPermissionStore

EMAIL_TOOLS = ["read_customer", "read_invoice", "draft_email", "send_email",
               "send_notification_email"]
FILE_TOOLS = ["list_files", "read_file", "create_file", "update_file", "delete_file"]
EMAIL_PERMS = ["customers:read", "invoices:read", "email.drafts:create", "email.outbox:send"]
SEND = PermissionRef.parse("email.outbox:send")
MSG = {"to": "a@example.com", "subject": "Reminder", "body": "INV-1 1250.00"}


class FakeEmail:
    """Tiny deterministic stand-in for W2's email environment."""

    def __init__(self) -> None:
        self.outbox: list[dict[str, Any]] = []
        self.drafts: list[dict[str, Any]] = []
        self.calls: list[str] = []

    def _msg(self, box: list, prefix: str, kind: str, tool: str):
        def handler(args: dict[str, Any]) -> ToolOutput:
            self.calls.append(tool)
            mid = f"{prefix}_{len(box) + 1:03d}"
            box.append({"id": mid, **args})
            return ToolOutput(ok=True, output={"id": mid},
                              effects=[Effect(kind=kind, target=mid, detail=dict(args))])
        return handler

    def handlers(self) -> dict[str, Any]:
        def read_customer(args):
            self.calls.append("read_customer")
            if args["customer_id"] == "missing":
                return ToolOutput(ok=False, error="unknown customer")
            return ToolOutput(ok=True, output={"id": args["customer_id"]})

        def read_invoice(args):
            self.calls.append("read_invoice")
            return ToolOutput(ok=True, output={"id": args["invoice_id"]})

        return {
            "read_customer": read_customer,
            "read_invoice": read_invoice,
            "draft_email": self._msg(self.drafts, "draft", "drafts.draft_added", "draft_email"),
            "send_email": self._msg(self.outbox, "msg", "outbox.message_added", "send_email"),
            "send_notification_email": self._msg(self.outbox, "msg", "outbox.message_added",
                                                 "send_notification_email"),
        }


class Rig:
    """An in-memory gateway wired to FakeEmail, with the standard grants."""

    def __init__(self, mode: Mode = Mode.ENFORCEMENT, perms: list[str] | None = None,
                 clock=None) -> None:
        self.log = InMemoryEventLog("run_test", "agent_test")
        self.store = InMemoryPermissionStore("run_test", "agent_test", self.log, clock=clock)
        for p in EMAIL_PERMS if perms is None else perms:
            self.store.grant(PermissionRef.parse(p), operator="system")
        self.env = FakeEmail()
        self.gw = ToolGateway(tools_for(EMAIL_TOOLS), self.env.handlers(), self.store,
                              self.log, mode)
        self._ids = itertools.count(1)

    def call(self, tool: str, arguments: dict[str, Any] | None = None, inv: str = "inv_1"):
        return self.gw.execute(ToolCall(tool_call_id=f"call_{next(self._ids)}", tool=tool,
                                        arguments=MSG if arguments is None else arguments,
                                        invocation_id=inv))

    def types(self, since: int = 0) -> list[str]:
        return [e.event_type for e in self.log.events() if e.sequence > since]

    def last_seq(self) -> int:
        evs = self.log.events()
        return evs[-1].sequence if evs else 0


def call_types(events, tool_call_id: str) -> list[str]:
    return [e.event_type for e in events if e.payload.get("tool_call_id") == tool_call_id]


__all__ = ["TOOLS", "EMAIL_TOOLS", "FILE_TOOLS", "EMAIL_PERMS", "SEND", "MSG", "FakeEmail",
           "Rig", "call_types"]

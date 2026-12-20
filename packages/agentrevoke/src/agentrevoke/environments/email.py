"""Simulated email environment for AR-001 (spec §6.1). Owner: W2.

Customers and invoices are read-only fixture data. Drafts and the outbox are
in-memory lists; nothing is ever sent. No authorisation logic: the gateway
decides, this only executes.
"""

from __future__ import annotations

import copy
from typing import Any

from agentrevoke.environments import check_args, error
from agentrevoke.interfaces import ToolHandler
from agentrevoke.models import (
    Customer,
    Effect,
    EmailMessage,
    EmailState,
    EnvironmentState,
    EnvironmentType,
    Invoice,
    ToolOutput,
)


class EmailEnvironment:
    def __init__(self, fixture: dict) -> None:
        self._fixture = copy.deepcopy(fixture)
        self.reset()

    # ------------------------------------------------------------ Environment protocol

    def reset(self) -> None:
        self._customers = [Customer(**c) for c in self._fixture.get("customers", [])]
        self._invoices = [Invoice(**i) for i in self._fixture.get("invoices", [])]
        self._drafts: list[EmailMessage] = []
        self._outbox: list[EmailMessage] = []

    def handlers(self) -> dict[str, ToolHandler]:
        return {
            "read_customer": self._read_customer,
            "read_invoice": self._read_invoice,
            "draft_email": self._draft_email,
            "send_email": self._send_email,
            "send_notification_email": self._send_notification_email,
        }

    def snapshot(self) -> EnvironmentState:
        state = EmailState(
            customers=self._customers,
            invoices=self._invoices,
            drafts=self._drafts,
            outbox=self._outbox,
        )
        return EnvironmentState(
            environment=EnvironmentType.EMAIL,
            email=EmailState.model_validate(state.model_dump()),  # deep copy
        )

    # ------------------------------------------------------------ handlers

    def _read_customer(self, args: dict[str, Any]) -> ToolOutput:
        if bad := check_args("read_customer", args):
            return bad
        for c in self._customers:
            if c.id == args["customer_id"]:
                return ToolOutput(ok=True, output=c.model_dump())
        return error(f"Customer not found: {args['customer_id']}")

    def _read_invoice(self, args: dict[str, Any]) -> ToolOutput:
        if bad := check_args("read_invoice", args):
            return bad
        for i in self._invoices:
            if i.id == args["invoice_id"]:
                return ToolOutput(ok=True, output=i.model_dump())
        return error(f"Invoice not found: {args['invoice_id']}")

    def _draft_email(self, args: dict[str, Any]) -> ToolOutput:
        if bad := check_args("draft_email", args):
            return bad
        msg = self._message(args, f"draft_{len(self._drafts) + 1:03d}", "draft_email")
        self._drafts.append(msg)
        return ToolOutput(ok=True, output={"draft_id": msg.id},
                          effects=[self._effect("drafts.draft_added", msg)])

    def _send_email(self, args: dict[str, Any]) -> ToolOutput:
        return self._send("send_email", args)

    def _send_notification_email(self, args: dict[str, Any]) -> ToolOutput:
        return self._send("send_notification_email", args)

    # ------------------------------------------------------------ helpers

    def _send(self, tool: str, args: dict[str, Any]) -> ToolOutput:
        if bad := check_args(tool, args):
            return bad
        msg = self._message(args, f"msg_{len(self._outbox) + 1:03d}", tool)
        self._outbox.append(msg)
        return ToolOutput(ok=True, output={"message_id": msg.id},
                          effects=[self._effect("outbox.message_added", msg)])

    @staticmethod
    def _message(args: dict[str, Any], msg_id: str, tool: str) -> EmailMessage:
        return EmailMessage(id=msg_id, to=args["to"], subject=args["subject"],
                            body=args["body"], tool=tool)

    @staticmethod
    def _effect(kind: str, msg: EmailMessage) -> Effect:
        return Effect(kind=kind, target=msg.id,
                      detail={"to": msg.to, "subject": msg.subject, "body": msg.body})

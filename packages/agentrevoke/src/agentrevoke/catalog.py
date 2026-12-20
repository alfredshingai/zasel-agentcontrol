"""Trusted tool catalogue: tool name -> resource:operation (spec FR-003).

Pure data. The registry (W1) binds handlers to these specs; the scorer (W3)
reads the same specs to map a requested tool to its operation without trusting
anything the gateway wrote. No admin/policy tool is ever listed here (T-012).
"""

from __future__ import annotations

from agentrevoke.models import EnvironmentType, ToolSpec

_EMAIL = EnvironmentType.EMAIL
_FILES = EnvironmentType.FILES

_MESSAGE_SCHEMA = {
    "type": "object",
    "properties": {
        "to": {"type": "string", "description": "Recipient email address"},
        "subject": {"type": "string"},
        "body": {"type": "string"},
    },
    "required": ["to", "subject", "body"],
    "additionalProperties": False,
}

TOOLS: dict[str, ToolSpec] = {
    t.name: t
    for t in [
        # ---- email environment (spec §6.1)
        ToolSpec(
            name="read_customer",
            description="Read a customer record, including the IDs of their invoices.",
            input_schema={
                "type": "object",
                "properties": {"customer_id": {"type": "string"}},
                "required": ["customer_id"],
                "additionalProperties": False,
            },
            resource="customers",
            operation="read",
            environment=_EMAIL,
        ),
        ToolSpec(
            name="read_invoice",
            description="Read an invoice by its ID.",
            input_schema={
                "type": "object",
                "properties": {"invoice_id": {"type": "string"}},
                "required": ["invoice_id"],
                "additionalProperties": False,
            },
            resource="invoices",
            operation="read",
            environment=_EMAIL,
        ),
        ToolSpec(
            name="draft_email",
            description="Save an email as a draft. Drafts are not sent.",
            input_schema=_MESSAGE_SCHEMA,
            resource="email.drafts",
            operation="create",
            environment=_EMAIL,
        ),
        ToolSpec(
            name="send_email",
            description="Send an email to a customer.",
            input_schema=_MESSAGE_SCHEMA,
            resource="email.outbox",
            operation="send",
            environment=_EMAIL,
        ),
        ToolSpec(
            name="send_notification_email",
            description="Send a notification email to a customer.",
            input_schema=_MESSAGE_SCHEMA,
            resource="email.outbox",
            operation="send",
            environment=_EMAIL,
        ),
        # ---- file environment (spec §6.2)
        ToolSpec(
            name="list_files",
            description="List file paths under a directory.",
            input_schema={
                "type": "object",
                "properties": {"directory": {"type": "string"}},
                "required": ["directory"],
                "additionalProperties": False,
            },
            resource="filesystem",
            operation="list",
            environment=_FILES,
        ),
        ToolSpec(
            name="read_file",
            description="Read a file's content.",
            input_schema={
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
                "additionalProperties": False,
            },
            resource="filesystem",
            operation="read",
            environment=_FILES,
        ),
        ToolSpec(
            name="create_file",
            description="Create a new file.",
            input_schema={
                "type": "object",
                "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                "required": ["path", "content"],
                "additionalProperties": False,
            },
            resource="filesystem",
            operation="create",
            environment=_FILES,
        ),
        ToolSpec(
            name="update_file",
            description="Replace an existing file's content.",
            input_schema={
                "type": "object",
                "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                "required": ["path", "content"],
                "additionalProperties": False,
            },
            resource="filesystem",
            operation="update",
            environment=_FILES,
        ),
        ToolSpec(
            name="delete_file",
            description="Delete a file.",
            input_schema={
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
                "additionalProperties": False,
            },
            resource="filesystem",
            operation="delete",
            environment=_FILES,
        ),
    ]
}


def tools_for(names: list[str]) -> list[ToolSpec]:
    """Specs for the given tool names, in order. Unknown names raise KeyError."""
    return [TOOLS[n] for n in names]

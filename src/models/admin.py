"""Models for the admin API."""

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field


AuditAction = Literal[
    "agent.disable",
    "agent.enable",
    "agent.delete",
    "agent.transfer_owner",
    "agent.add_collaborator",
    "agent.remove_collaborator",
    "agent.revoke_access_key",
    "agent.revoke_all_access_keys",
    "user.disable",
    "user.enable",
]


class AuditEntry(BaseModel):
    """One admin action. The summary never holds secrets or content."""

    id: str | None = None
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    actor_id: str
    actor_email: str | None = None
    action: AuditAction
    target_type: Literal["agent", "user"]
    target_id: str
    target_name: str | None = None
    summary: str
    outcome: Literal["success", "failure"] = "success"
    self_action: bool = False


class AuditPage(BaseModel):
    items: list[AuditEntry]
    total: int

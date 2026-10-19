"""Models for the admin API."""

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field

from src.models.accesskey import AccessKeyPublic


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


# Read views. Every model is an allowlist: prompts, role and function text,
# document text, progress entries and secrets are never fields here.


class AdminUserRef(BaseModel):
    id: str
    name: str | None = None
    email: str | None = None


class AdminAgentRef(BaseModel):
    id: str
    name: str | None = None
    disabled: bool = False


class AdminDocument(BaseModel):
    id: str
    name: str
    kind: str
    size_bytes: int
    created_at: datetime | None = None
    updated_at: datetime | None = None
    chunk_count: int = 0


class AdminAgentSummary(BaseModel):
    id: str
    name: str
    description: str
    owner: AdminUserRef | None = None
    collaborator_count: int = 0
    disabled: bool = False
    llm_provider: str
    llm_model: str
    document_count: int = 0
    last_updated: str | None = None


class AdminAgentDetail(AdminAgentSummary):
    collaborators: list[AdminUserRef] = Field(default_factory=list)
    role_names: list[str] = Field(default_factory=list)
    embedding_model: str
    knowledge_scope: str
    on_retrieval_error: str
    has_llm_api_key: bool = False
    has_embedding_api_key: bool = False
    llm_api_key_invalid: bool = False
    embedding_api_key_invalid: bool = False
    uses_stored_llm_key: bool = False
    uses_stored_embedding_key: bool = False
    documents: list[AdminDocument] = Field(default_factory=list)
    access_keys: list[AccessKeyPublic] = Field(default_factory=list)


class AdminUserSummary(BaseModel):
    id: str
    name: str | None = None
    email: str | None = None
    auth_provider: str
    disabled: bool = False
    owned_agent_count: int = 0
    collaborating_agent_count: int = 0


class AdminUserDetail(AdminUserSummary):
    owned_agents: list[AdminAgentRef] = Field(default_factory=list)
    collaborating_agents: list[AdminAgentRef] = Field(default_factory=list)


class AdminUserActionResult(AdminUserDetail):
    """The user after a disable or enable.

    ``keycloak_updated`` is True when the login was also blocked or allowed
    in Keycloak; False for users of other providers (RAGdoll flag only).
    """

    keycloak_updated: bool = False


class AdminAgentPage(BaseModel):
    items: list[AdminAgentSummary]
    total: int


class AdminUserPage(BaseModel):
    items: list[AdminUserSummary]
    total: int


class AdminTransferOwnerRequest(BaseModel):
    user_id: str
    keep_previous_owner_as_collaborator: bool = True


class AdminCollaboratorRequest(BaseModel):
    user_id: str

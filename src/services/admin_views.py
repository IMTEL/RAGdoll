"""Read views of all agents and users for the admin API.

Every view is built field by field into an allowlist model from
``src.models.admin``: prompts, role and function text, document text,
progress entries and secrets are never copied.
"""

from functools import cache

from fastapi import HTTPException

from src.auth.auth_provider.keycloak_auth_provider import KeycloakAuthProvider
from src.globals import agent_dao, user_dao
from src.models.accesskey import AccessKeyPublic
from src.models.admin import (
    AdminAgentDetail,
    AdminAgentPage,
    AdminAgentRef,
    AdminAgentSummary,
    AdminDocument,
    AdminUserDetail,
    AdminUserPage,
    AdminUserRef,
    AdminUserSummary,
)
from src.models.agent import Agent
from src.models.users.user import User
from src.rag_service.dao.context.base import ContextDAO
from src.rag_service.dao.document.base import DocumentDAO
from src.rag_service.dao.factory import get_context_dao, get_document_dao
from src.utils.provider_keys import resolve_provider_keys


@cache
def _document_dao() -> DocumentDAO:
    return get_document_dao()


@cache
def _context_dao() -> ContextDAO:
    return get_context_dao()


def _agent_disabled(agent: Agent) -> bool:
    return agent.disabled_by_admin


def user_ref(user: User) -> AdminUserRef:
    return AdminUserRef(id=str(user.id), name=user.name, email=user.email)


def _members(agent_id: str) -> tuple[User | None, list[User]]:
    """The agent's owner (None if no user owns it) and its collaborators."""
    owner = None
    collaborators = []
    for user in user_dao.get_users_with_agent(agent_id):
        if agent_id in user.owned_agents:
            owner = owner or user
        elif agent_id in user.collaborating_agents:
            collaborators.append(user)
    return owner, collaborators


def _summary_fields(agent: Agent, owner, collaborators, document_count) -> dict:
    return {
        "id": str(agent.id),
        "name": agent.name,
        "description": agent.description,
        "owner": user_ref(owner) if owner else None,
        "collaborator_count": len(collaborators),
        "disabled": _agent_disabled(agent),
        "llm_provider": agent.llm_provider,
        "llm_model": agent.llm_model,
        "document_count": document_count,
        "last_updated": agent.last_updated,
    }


def list_agents(search: str | None, skip: int, limit: int) -> AdminAgentPage:
    """A page of agents whose name contains ``search`` (case-insensitive)."""
    needle = (search or "").strip().casefold()
    agents = [a for a in agent_dao.get_agents() if needle in a.name.casefold()]
    agents.sort(key=lambda a: (a.name.casefold(), str(a.id)))
    items = []
    for agent in agents[skip : skip + limit]:
        owner, collaborators = _members(str(agent.id))
        document_count = len(_document_dao().get_by_agent_id(str(agent.id)))
        items.append(
            AdminAgentSummary(
                **_summary_fields(agent, owner, collaborators, document_count)
            )
        )
    return AdminAgentPage(items=items, total=len(agents))


def get_agent_detail(agent_id: str) -> AdminAgentDetail:
    """Everything an admin may see about one agent.

    Raises:
        HTTPException: 404 if the agent does not exist
    """
    agent = agent_dao.get_agent_by_id(agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="Agent not found")
    owner, collaborators = _members(str(agent.id))
    # A stored-key reference only resolves for the agent's current owner, so
    # the invalid flags come from resolution, not the stored (stale) values.
    resolved = resolve_provider_keys(agent, user_dao)
    chunk_counts = _context_dao().count_chunks_by_document(str(agent.id))
    documents = [
        AdminDocument(
            id=str(doc.id),
            name=doc.name,
            kind=doc.kind,
            size_bytes=doc.size_bytes,
            created_at=doc.created_at,
            updated_at=doc.updated_at,
            chunk_count=chunk_counts.get(str(doc.id), 0),
        )
        for doc in _document_dao().get_by_agent_id(str(agent.id))
    ]
    return AdminAgentDetail(
        **_summary_fields(agent, owner, collaborators, len(documents)),
        collaborators=[user_ref(u) for u in collaborators],
        role_names=[role.name for role in agent.roles],
        embedding_model=agent.embedding_model,
        knowledge_scope=agent.knowledge_scope,
        on_retrieval_error=agent.on_retrieval_error,
        # Same rule as AgentPublic.from_agent.
        has_llm_api_key=bool(agent.llm_api_key or agent.llm_api_key_id),
        has_embedding_api_key=bool(
            agent.embedding_api_key or agent.embedding_api_key_id
        ),
        llm_api_key_invalid=resolved.llm_api_key_invalid,
        embedding_api_key_invalid=resolved.embedding_api_key_invalid,
        uses_stored_llm_key=bool(agent.llm_api_key_id),
        uses_stored_embedding_key=bool(agent.embedding_api_key_id),
        documents=documents,
        access_keys=[
            AccessKeyPublic.model_validate(key.model_dump()) for key in agent.access_key
        ],
    )


def _user_summary_fields(user: User) -> dict:
    return {
        "id": str(user.id),
        "name": user.name,
        "email": user.email,
        "auth_provider": user.auth_provider,
        "disabled": user.disabled,
        "owned_agent_count": len(user.owned_agents),
        "collaborating_agent_count": len(user.collaborating_agents),
    }


def list_users(search: str | None, skip: int, limit: int) -> AdminUserPage:
    """A page of users whose name or email contains ``search``."""
    users, total = user_dao.list_users(search, skip, limit)
    return AdminUserPage(
        items=[AdminUserSummary(**_user_summary_fields(u)) for u in users],
        total=total,
    )


def _agent_ref(agent_id: str) -> AdminAgentRef:
    agent = agent_dao.get_agent_by_id(agent_id)
    if agent is None:
        # A dangling reference: show the id so the admin can see it.
        return AdminAgentRef(id=agent_id)
    return AdminAgentRef(
        id=str(agent.id), name=agent.name, disabled=_agent_disabled(agent)
    )


def get_user_detail(user_id: str) -> AdminUserDetail:
    """One user with the agents they own and collaborate on.

    Raises:
        HTTPException: 404 if the user does not exist
    """
    user = user_dao.get_user_by_id(user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    return AdminUserDetail(
        **_user_summary_fields(user),
        owned_agents=[_agent_ref(a) for a in user.owned_agents],
        collaborating_agents=[_agent_ref(a) for a in user.collaborating_agents],
    )


def admins_from_keycloak_ids(keycloak_user_ids: list[str]) -> list[AdminUserRef]:
    """The RAGdoll users behind Keycloak user ids, sorted by name and email.

    Ids of people who have never logged in to RAGdoll have no user and are
    left out.
    """
    provider = KeycloakAuthProvider.get_provider()
    users = [
        user
        for user in (
            user_dao.get_user_by_provider(provider, kc_id)
            for kc_id in dict.fromkeys(keycloak_user_ids)
        )
        if user is not None
    ]
    users.sort(key=lambda u: ((u.name or "").casefold(), (u.email or "").casefold()))
    return [user_ref(u) for u in users]

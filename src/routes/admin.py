"""Admin routes. Every route requires the ``ragdoll-admin`` realm role."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel

from src.globals import agent_dao, audit_dao
from src.models.admin import (
    AdminAgentDetail,
    AdminAgentPage,
    AdminUserDetail,
    AdminUserPage,
    AuditAction,
    AuditEntry,
    AuditPage,
)
from src.models.users.user import User
from src.services import admin_views, agent_deletion
from src.utils.path_dependencies import (
    ADMIN_ROLE,
    get_user_with_roles,
    require_admin,
)


router = APIRouter(prefix="/admin", tags=["Admin"])

MAX_PAGE_SIZE = 200


def _page(skip: int, limit: int) -> tuple[int, int]:
    """Clamp paging: skip >= 0, 1 <= limit <= MAX_PAGE_SIZE."""
    return max(skip, 0), min(max(limit, 1), MAX_PAGE_SIZE)


class AdminMe(BaseModel):
    user_id: str
    name: str | None
    email: str | None
    is_admin: bool


@router.get("/me", response_model=AdminMe)
def get_me(
    user_and_roles: Annotated[
        tuple[User, frozenset[str]], Depends(get_user_with_roles)
    ],
) -> AdminMe:
    """Tells the admin app whether the caller is an admin.

    Answers ``is_admin=false`` instead of 403 for non-admin users, so the app
    can ask before showing anything. Access keys still get 403.
    """
    user, roles = user_and_roles
    return AdminMe(
        user_id=str(user.id),
        name=user.name,
        email=user.email,
        is_admin=ADMIN_ROLE in roles,
    )


def record_audit(
    actor: User,
    action: AuditAction,
    target_type: Literal["agent", "user"],
    target_id: str,
    target_name: str | None,
    summary: str,
    outcome: Literal["success", "failure"] = "success",
    self_action: bool | None = None,
) -> AuditEntry:
    """Write the audit entry for one admin action.

    ``self_action`` defaults to whether the admin acted on their own user.
    The summary must not hold secrets or content.
    """
    if self_action is None:
        self_action = target_type == "user" and target_id == actor.id
    return audit_dao.add_entry(
        AuditEntry(
            actor_id=str(actor.id),
            actor_email=actor.email,
            action=action,
            target_type=target_type,
            target_id=target_id,
            target_name=target_name,
            summary=summary,
            outcome=outcome,
            self_action=self_action,
        )
    )


@router.get("/audit", response_model=AuditPage)
def list_audit(
    _admin: Annotated[User, Depends(require_admin)],
    actor_id: str | None = None,
    action: str | None = None,
    target_id: str | None = None,
    skip: Annotated[int, Query()] = 0,
    limit: Annotated[int, Query()] = 50,
) -> AuditPage:
    """Audit entries, newest first. Read-only: entries are never changed."""
    skip, limit = _page(skip, limit)
    items, total = audit_dao.list_entries(
        actor_id=actor_id,
        action=action,
        target_id=target_id,
        skip=skip,
        limit=limit,
    )
    return AuditPage(items=items, total=total)


@router.get("/agents", response_model=AdminAgentPage)
def list_agents(
    _admin: Annotated[User, Depends(require_admin)],
    search: str | None = None,
    skip: Annotated[int, Query()] = 0,
    limit: Annotated[int, Query()] = 50,
) -> AdminAgentPage:
    """All agents, by name, filtered by a case-insensitive name search."""
    return admin_views.list_agents(search, *_page(skip, limit))


@router.get("/agents/{agent_id}", response_model=AdminAgentDetail)
def get_agent(
    agent_id: str, _admin: Annotated[User, Depends(require_admin)]
) -> AdminAgentDetail:
    """One agent's metadata, members, documents and access keys; no content."""
    return admin_views.get_agent_detail(agent_id)


def _set_agent_disabled(admin: User, agent_id: str, disabled: bool) -> AdminAgentDetail:
    agent = agent_dao.get_agent_by_id(agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="Agent not found")
    verb = "Disabled" if disabled else "Enabled"
    if agent.disabled_by_admin == disabled:
        summary = f"{verb} agent (it already was {verb.lower()})"
    else:
        summary = f"{verb} agent"
    agent_dao.set_disabled(str(agent.id), disabled)
    record_audit(
        admin,
        "agent.disable" if disabled else "agent.enable",
        "agent",
        str(agent.id),
        agent.name,
        summary,
    )
    return admin_views.get_agent_detail(str(agent.id))


@router.post("/agents/{agent_id}/disable", response_model=AdminAgentDetail)
def disable_agent(
    agent_id: str, admin: Annotated[User, Depends(require_admin)]
) -> AdminAgentDetail:
    """Blocks all use of the agent (chat, access keys, new and revealed keys).

    Owners and collaborators can still edit, fix and delete it, but cannot
    re-enable it.
    """
    return _set_agent_disabled(admin, agent_id, True)


@router.post("/agents/{agent_id}/enable", response_model=AdminAgentDetail)
def enable_agent(
    agent_id: str, admin: Annotated[User, Depends(require_admin)]
) -> AdminAgentDetail:
    """Lets the agent be used again."""
    return _set_agent_disabled(admin, agent_id, False)


class AdminDeleteAgentRequest(BaseModel):
    confirm_name: str


@router.delete("/agents/{agent_id}", status_code=204, response_class=Response)
def delete_agent(
    agent_id: str,
    body: AdminDeleteAgentRequest,
    admin: Annotated[User, Depends(require_admin)],
) -> Response:
    """Deletes the agent with its documents, vectors, progress and memberships.

    The caller must type the agent's exact name as ``confirm_name``.
    """
    agent = agent_dao.get_agent_by_id(agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="Agent not found")
    if body.confirm_name != agent.name:
        raise HTTPException(
            status_code=400, detail="Type the agent's name exactly to confirm"
        )
    try:
        deleted = agent_deletion.delete_agent_completely(agent_id)
    except Exception:
        record_audit(
            admin,
            "agent.delete",
            "agent",
            agent_id,
            agent.name,
            "Deleting agent failed",
            outcome="failure",
        )
        raise
    if not deleted:
        raise HTTPException(status_code=404, detail="Agent not found")
    record_audit(
        admin,
        "agent.delete",
        "agent",
        agent_id,
        agent.name,
        "Deleted agent with its documents, vectors and progress",
    )
    return Response(status_code=204)


@router.get("/users", response_model=AdminUserPage)
def list_users(
    _admin: Annotated[User, Depends(require_admin)],
    search: str | None = None,
    skip: Annotated[int, Query()] = 0,
    limit: Annotated[int, Query()] = 50,
) -> AdminUserPage:
    """All users, filtered by a case-insensitive name or email search."""
    return admin_views.list_users(search, *_page(skip, limit))


@router.get("/users/{user_id}", response_model=AdminUserDetail)
def get_user(
    user_id: str, _admin: Annotated[User, Depends(require_admin)]
) -> AdminUserDetail:
    """One user with the agents they own and collaborate on."""
    return admin_views.get_user_detail(user_id)

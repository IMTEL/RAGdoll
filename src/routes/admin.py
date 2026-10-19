"""Admin routes.

Every route requires the ``ragdoll-admin`` realm role except ``GET /admin/me``,
which any logged-in user may call to learn whether they are an admin.
"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel

from src.auth.auth_provider.keycloak_auth_provider import KeycloakAuthProvider
from src.auth.keycloak_admin import KeycloakAdminError, get_keycloak_admin_client
from src.globals import agent_dao, audit_dao, user_dao
from src.models.admin import (
    AdminAgentDetail,
    AdminAgentPage,
    AdminCollaboratorRequest,
    AdminTransferOwnerRequest,
    AdminUserActionResult,
    AdminUserDetail,
    AdminUserPage,
    AdminUserRef,
    AuditAction,
    AuditEntry,
    AuditPage,
)
from src.models.users.user import User
from src.services import admin_membership, admin_views, agent_deletion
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


def _who(user: User | None) -> str:
    return (user.email or str(user.id)) if user else "none"


@router.post("/agents/{agent_id}/owner", response_model=AdminAgentDetail)
def transfer_owner(
    agent_id: str,
    body: AdminTransferOwnerRequest,
    admin: Annotated[User, Depends(require_admin)],
) -> AdminAgentDetail:
    """Makes another user the owner.

    Provider keys the agent references from the old owner's stored keys stop
    resolving; the detail shows ``llm_api_key_invalid`` until a new key is set.
    """
    agent, previous, new_owner = admin_membership.transfer_owner(
        agent_id, body.user_id, body.keep_previous_owner_as_collaborator
    )
    record_audit(
        admin,
        "agent.transfer_owner",
        "agent",
        agent_id,
        agent.name,
        f"owner {_who(previous)} → {_who(new_owner)}",
        self_action=body.user_id == admin.id,
    )
    return admin_views.get_agent_detail(agent_id)


@router.post("/agents/{agent_id}/collaborators", response_model=AdminAgentDetail)
def add_collaborator(
    agent_id: str,
    body: AdminCollaboratorRequest,
    admin: Annotated[User, Depends(require_admin)],
) -> AdminAgentDetail:
    """Adds a collaborator. Admins may add themselves; the audit flags it."""
    agent, user = admin_membership.add_collaborator(agent_id, body.user_id)
    record_audit(
        admin,
        "agent.add_collaborator",
        "agent",
        agent_id,
        agent.name,
        f"added collaborator {_who(user)}",
        self_action=body.user_id == admin.id,
    )
    return admin_views.get_agent_detail(agent_id)


@router.delete(
    "/agents/{agent_id}/collaborators/{user_id}", response_model=AdminAgentDetail
)
def remove_collaborator(
    agent_id: str, user_id: str, admin: Annotated[User, Depends(require_admin)]
) -> AdminAgentDetail:
    """Removes a collaborator."""
    agent, user = admin_membership.remove_collaborator(agent_id, user_id)
    record_audit(
        admin,
        "agent.remove_collaborator",
        "agent",
        agent_id,
        agent.name,
        f"removed collaborator {_who(user)}",
        self_action=user_id == admin.id,
    )
    return admin_views.get_agent_detail(agent_id)


@router.delete(
    "/agents/{agent_id}/access-keys/{key_id}", response_model=AdminAgentDetail
)
def revoke_access_key(
    agent_id: str, key_id: str, admin: Annotated[User, Depends(require_admin)]
) -> AdminAgentDetail:
    """Revokes one access key."""
    agent, key_name = admin_membership.revoke_key(agent_id, key_id)
    record_audit(
        admin,
        "agent.revoke_access_key",
        "agent",
        agent_id,
        agent.name,
        f"revoked access key {key_name!r}",
    )
    return admin_views.get_agent_detail(agent_id)


@router.delete("/agents/{agent_id}/access-keys", response_model=AdminAgentDetail)
def revoke_all_access_keys(
    agent_id: str, admin: Annotated[User, Depends(require_admin)]
) -> AdminAgentDetail:
    """Revokes every access key of the agent."""
    agent, count = admin_membership.revoke_all_keys(agent_id)
    record_audit(
        admin,
        "agent.revoke_all_access_keys",
        "agent",
        agent_id,
        agent.name,
        f"revoked {count} access key(s)",
    )
    return admin_views.get_agent_detail(agent_id)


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


_not_configured = HTTPException(
    status_code=503, detail="User disabling is not configured on this server"
)


def _set_user_disabled(
    admin: User, user_id: str, disabled: bool
) -> AdminUserActionResult:
    """Block or allow the user in Keycloak first, then set the RAGdoll flag.

    If Keycloak fails, the RAGdoll flag is left unchanged so both stay in
    step, and the failure is audited.
    """
    user = user_dao.get_user_by_id(user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    if disabled and user.id == admin.id:
        raise HTTPException(
            status_code=400, detail="You can't disable your own account"
        )
    action = "user.disable" if disabled else "user.enable"
    verb = "Disabled" if disabled else "Enabled"
    doing = "Disabling" if disabled else "Enabling"
    is_keycloak_user = user.auth_provider == KeycloakAuthProvider.get_provider()

    if is_keycloak_user:
        client = get_keycloak_admin_client()
        if client is None:
            raise _not_configured
        try:
            client.set_user_enabled(user.provider_user_id, not disabled)
        except KeycloakAdminError as e:
            record_audit(
                admin,
                action,
                "user",
                str(user.id),
                user.email or user.name,
                f"{doing} user failed in Keycloak: {e.message}",
                outcome="failure",
            )
            raise HTTPException(status_code=502, detail=e.message) from e

    summary = f"{verb} user"
    if user.disabled == disabled:
        summary += f" (it already was {verb.lower()})"
    summary += (
        " in Keycloak and RAGdoll"
        if is_keycloak_user
        else f" in RAGdoll only ({user.auth_provider} login)"
    )
    user_dao.set_disabled(str(user.id), disabled)
    record_audit(admin, action, "user", str(user.id), user.email or user.name, summary)
    return AdminUserActionResult(
        **admin_views.get_user_detail(str(user.id)).model_dump(),
        keycloak_updated=is_keycloak_user,
    )


@router.post("/users/{user_id}/disable", response_model=AdminUserActionResult)
def disable_user(
    user_id: str, admin: Annotated[User, Depends(require_admin)]
) -> AdminUserActionResult:
    """Locks the user out of RAGdoll and, for Keycloak users, out of login.

    Their tokens get 403 at once. Access keys of agents they own keep
    working until an admin transfers or disables those agents.
    """
    return _set_user_disabled(admin, user_id, True)


@router.post("/users/{user_id}/enable", response_model=AdminUserActionResult)
def enable_user(
    user_id: str, admin: Annotated[User, Depends(require_admin)]
) -> AdminUserActionResult:
    """Lets the user log in and use RAGdoll again."""
    return _set_user_disabled(admin, user_id, False)


@router.get("/admins", response_model=list[AdminUserRef])
def list_admins(_admin: Annotated[User, Depends(require_admin)]) -> list[AdminUserRef]:
    """Read-only: the members of the ``ragdoll-admin`` role in Keycloak.

    Membership is managed in Keycloak only; RAGdoll cannot change it.
    """
    client = get_keycloak_admin_client()
    if client is None:
        raise _not_configured
    try:
        member_ids = client.list_role_members(ADMIN_ROLE)
    except KeycloakAdminError as e:
        raise HTTPException(status_code=502, detail=e.message) from e
    return admin_views.admins_from_keycloak_ids(member_ids)

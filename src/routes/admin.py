"""Admin routes. Every route requires the ``ragdoll-admin`` realm role."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from src.globals import audit_dao
from src.models.admin import AuditAction, AuditEntry, AuditPage
from src.models.users.user import User
from src.utils.path_dependencies import (
    ADMIN_ROLE,
    get_user_with_roles,
    require_admin,
)


router = APIRouter(prefix="/admin", tags=["Admin"])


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
    items, total = audit_dao.list_entries(
        actor_id=actor_id,
        action=action,
        target_id=target_id,
        skip=max(skip, 0),
        limit=min(max(limit, 1), 200),
    )
    return AuditPage(items=items, total=total)

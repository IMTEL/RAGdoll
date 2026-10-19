"""Admin routes. Every route requires the ``ragdoll-admin`` realm role."""

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from src.models.users.user import User
from src.utils.path_dependencies import ADMIN_ROLE, get_user_with_roles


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

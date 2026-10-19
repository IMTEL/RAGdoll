import logging
from collections.abc import Callable

from fastapi import HTTPException

from src.auth.auth_provider.base import AuthProvider
from src.auth.auth_service.base import BaseAuthService
from src.config import Config
from src.constants import USER_DISABLED_DETAIL
from src.models.users.user import User
from src.rag_service.dao.user.base import UserDao


logger = logging.getLogger(__name__)


def _reject_disabled(user: User) -> None:
    """403 for a user an admin has disabled.

    Checked on every token, so a disabled user is locked out at once and not
    only when their token expires. 403, not 401: the admin app answers 401
    with a new login, which would loop.
    """
    if user.disabled:
        logger.info(f"Rejected token of disabled user {user.id}")
        raise HTTPException(status_code=403, detail=USER_DISABLED_DETAIL)


class AuthService(BaseAuthService):
    def __init__(
        self,
        user_db: UserDao,
        auth_provider_factory: Callable[[str, UserDao], AuthProvider],
    ):
        self.user_db = user_db
        self.auth_provider_factory = auth_provider_factory
        self.config = Config()

    def login_user(self, token: str, provider: str = "keycloak") -> User:
        logger.info("Logging in user")
        auth_provider: AuthProvider = self.auth_provider_factory(provider, self.user_db)
        user = auth_provider.get_authenticated_user(token)
        if user is None:
            logger.error("Did not manage to find or create user")
            raise ValueError("Login failed")
        if user.id is None:
            raise ValueError("Login failed: user has no local id")
        _reject_disabled(user)
        return user

    def get_authenticated_user_with_roles(
        self, authorize: str, provider: str = "keycloak"
    ) -> tuple[User, frozenset[str]]:
        if authorize is None:
            logger.warning("No authorization provided")
            raise HTTPException(status_code=401, detail="Unauthorized")
        auth_provider: AuthProvider = self.auth_provider_factory(provider, self.user_db)
        user, roles = auth_provider.get_authenticated_user_with_roles(authorize)
        if user is None:
            logger.error("Did not manage to find or create user")
            raise ValueError("Login failed")
        if user.id is None:
            raise ValueError("Login failed: user has no local id")
        _reject_disabled(user)
        return user, roles

    def auth(self, authorize: str | None, agent_id: str):
        if authorize is None:
            logger.warning("No authorization provided")
            raise HTTPException(status_code=401, detail="Unauthorized edit of agent")
        user = self.get_authenticated_user(authorize)
        if (
            agent_id not in user.owned_agents
            and agent_id not in user.collaborating_agents
        ):
            logger.warning(
                f"User tried to access agent they dont own user: {user.id}, agent : {agent_id}"
            )
            raise HTTPException(status_code=401, detail="Unnauthorized edit of agent")

    def get_authenticated_user(self, authorize: str | None) -> User:
        if authorize is None:
            logger.warning("No authorization provided")
            raise HTTPException(status_code=401, detail="Unauthorized edit of agent")
        user = self.login_user(authorize)
        if user is None:
            logger.warning("User does not exist")
            raise HTTPException(
                status_code=404, detail="Invalid user, could not find user"
            )
        return user

    def _get_or_create_demo_user(self) -> User:
        demo_user = self.user_db.get_user_by_provider("demo", "demo")
        if not demo_user:
            demo_user = User(
                email="demo@example.com",
                name="Demo User",
                auth_provider="demo",
                provider_user_id="demo",
                api_keys=[],
            )
            demo_user = self.user_db.set_user(demo_user)
        return demo_user

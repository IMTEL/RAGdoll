from src.auth.auth_service.base import BaseAuthService
from src.constants import ADMIN_ROLE
from src.models.users.user import User
from src.rag_service.dao.agent.base import AgentDAO
from src.rag_service.dao.user.base import UserDao


"""Ignores Authentication, gives auth to every agent"""


class OpenAuthService(BaseAuthService):
    def __init__(self, user_db: UserDao, agent_db: AgentDAO):
        self.user_db = user_db
        self.agent_db = agent_db

    def get_mock_user(self) -> User:
        user = self.user_db.get_user_by_provider("mock", "mock")
        agents = self.agent_db.get_agents()
        agent_ids = [agent.id for agent in agents]
        if user is None:
            user = User(
                name="mock",
                auth_provider="mock",
                provider_user_id="mock",
                owned_agents=[],
            )
        user.owned_agents = [agent_id for agent_id in agent_ids if agent_id is not None]
        user = self.user_db.set_user(user)
        return user

    def login_user(self, token: str, provider: str) -> User:
        return self.get_mock_user()

    """ Always pass """

    def auth(self, authorize: str | None, agent_id: str):
        return

    def get_authenticated_user(self, authorize: str | None) -> User:
        return self.get_mock_user()

    def get_authenticated_user_with_roles(
        self, authorize: str
    ) -> tuple[User, frozenset[str]]:
        """With auth disabled everyone already has full access, so the mock user is admin."""
        return self.get_mock_user(), frozenset({ADMIN_ROLE})

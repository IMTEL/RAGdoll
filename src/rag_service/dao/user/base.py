from abc import ABC, abstractmethod

from src.models.users.user import User


class UserDao(ABC):
    @abstractmethod
    def set_user(self, agent: User) -> User:
        """Store a new agent configuration and updates if the agent already exists.

        On update the stored ``disabled`` flag is left as it is; only
        set_disabled changes it, so a save from an older read (a login
        refreshing the name) cannot re-enable a disabled user.
        """

    @abstractmethod
    def get_user_by_id(self, agent_id: str) -> User | None:
        """Retrieve a specific agent by ID."""

    @abstractmethod
    def get_user_by_provider(
        self, auth_provider: str, provider_user_id: str
    ) -> User | None:
        """Retrieve a specific agent by provider and provider given ID."""

    @abstractmethod
    def get_user_by_email(self, email: str) -> User | None:
        """Retrieve a specific user by email."""

    @abstractmethod
    def search_users(self, query: str, limit: int = 10) -> list[User]:
        """Search users by name, email, or provider user id."""

    @abstractmethod
    def list_users(
        self, search: str | None, skip: int, limit: int
    ) -> tuple[list[User], int]:
        """A page of users and the total number of matches.

        Matches users whose name or email contains ``search``,
        case-insensitively; None or blank matches all users.
        """

    @abstractmethod
    def get_users_with_agent(self, agent_id: str) -> list[User]:
        """Retrieve users that own or collaborate on an agent."""

    @abstractmethod
    def set_disabled(self, user_id: str, disabled: bool) -> bool:
        """Set the user's ``disabled`` flag with a targeted update.

        Returns:
            bool: False if the user does not exist
        """

    @abstractmethod
    def is_reachable(self) -> bool:
        """Check if the DAO backend is accessible."""

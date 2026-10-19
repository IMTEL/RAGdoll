from abc import abstractmethod

from src.models.users.user import User


class AuthProvider:
    @abstractmethod
    def get_authenticated_user(self, token: str) -> User | None:
        """Authenticates a token and return a user."""

    def get_authenticated_user_with_roles(
        self, token: str
    ) -> tuple[User | None, frozenset[str]]:
        """Authenticates a token and returns the user and the token's realm roles.

        Providers without realm roles grant none.
        """
        return self.get_authenticated_user(token), frozenset()

    @staticmethod
    @abstractmethod
    def get_provider() -> str:
        """Returns the name of a spesific provider."""

import base64
import logging
from dataclasses import dataclass
from typing import Any

import jwt
import requests
from jwt import PyJWKClient

from src.auth.auth_provider.base import AuthProvider
from src.models.users.user import User
from src.rag_service.dao.user.base import UserDao


logger = logging.getLogger(__name__)

# How long to wait for Keycloak's discovery document at startup. Without a limit an
# unreachable Keycloak makes the backend hang on startup instead of failing.
OIDC_CONFIG_TIMEOUT_SECONDS = 10


@dataclass
class KeycloakUserData:
    id: str
    name: str | None
    email: str | None
    picture: str | None
    roles: frozenset[str] = frozenset()


class KeycloakAuthProvider(AuthProvider):
    def __init__(
        self,
        issuer: str,
        allowed_issuers: list[str] | None,
        client_id: str,
        user_db: UserDao,
    ):
        self.allowed_issuers = {
            issuer.rstrip("/"),
            *(item.rstrip("/") for item in (allowed_issuers or [])),
        }
        self.issuer = issuer.rstrip("/")
        if self.issuer not in self.allowed_issuers:
            raise ValueError("This is not a valid issuer")
        response = requests.get(
            f"{issuer}/.well-known/openid-configuration",
            timeout=OIDC_CONFIG_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        oidc_config = response.json()
        self.signing_algos = oidc_config["id_token_signing_alg_values_supported"]
        # This should be fetched trough the oidc_config instead, however docker connection issues is causing some issues with
        # Localhost development testing
        self.jwks_client = PyJWKClient(f"{issuer}/protocol/openid-connect/certs")
        self.client_id = client_id
        self.user_db = user_db

    def get_authenticated_user(self, token: str) -> User | None:
        return self._upsert_user(self.authenticate_user(token))

    def get_authenticated_user_with_roles(
        self, token: str
    ) -> tuple[User | None, frozenset[str]]:
        user_data = self.authenticate_user(token)
        return self._upsert_user(user_data), user_data.roles

    def _upsert_user(self, user_data: KeycloakUserData) -> User | None:
        user = self.user_db.get_user_by_provider(
            KeycloakAuthProvider.get_provider(), user_data.id
        )
        if user is not None:
            user.name = user_data.name or user.name
            user.email = user_data.email or user.email
            user.picture = user_data.picture or user.picture
            return self.user_db.set_user(user)

        return self.user_db.set_user(
            User(
                auth_provider=KeycloakAuthProvider.get_provider(),
                provider_user_id=user_data.id,
                name=user_data.name,
                email=user_data.email,
                picture=user_data.picture,
                owned_agents=[],
            )
        )

    def authenticate_user(self, token: str) -> KeycloakUserData:
        claims = self._decode_token(token)
        provider_user_id = claims.get("sub")
        if not provider_user_id:
            raise ValueError("Keycloak token is missing subject")

        name = claims.get("name") or claims.get("preferred_username")
        email = claims.get("email")
        picture = claims.get("picture")
        return KeycloakUserData(
            provider_user_id, name, email, picture, self._realm_roles(claims)
        )

    @staticmethod
    def _realm_roles(claims: dict[str, Any]) -> frozenset[str]:
        """The token's realm_access.roles; none when the claim is absent or malformed."""
        realm_access = claims.get("realm_access")
        if not isinstance(realm_access, dict):
            return frozenset()
        roles = realm_access.get("roles", [])
        if not isinstance(roles, list):
            return frozenset()
        return frozenset(role for role in roles if isinstance(role, str))

    def _decode_token(self, token: str) -> dict[str, Any]:
        signing_key = self.jwks_client.get_signing_key_from_jwt(token)
        data = jwt.decode(
            token,
            key=signing_key,
            audience=self.client_id,
            algorithms=self.signing_algos,
        )
        return data

    @staticmethod
    def _base64url_decode(value: str) -> bytes:
        padding = "=" * (-len(value) % 4)
        return base64.urlsafe_b64decode(value + padding)

    @staticmethod
    def get_provider() -> str:
        return "keycloak"

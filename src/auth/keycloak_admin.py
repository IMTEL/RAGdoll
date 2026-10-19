"""Calls to the Keycloak admin REST API through a service-account client.

The client (``ragdoll-admin-api``) only holds the realm-management roles
``view-users``, ``manage-users`` and ``view-realm`` (Keycloak requires
``view-realm`` to list a role's members). It is used to block or allow a user's
login and to read the members of the ``ragdoll-admin`` role.
"""

import logging
from urllib.parse import quote

import requests

from src.config import Config


logger = logging.getLogger(__name__)

_PAGE_SIZE = 100


class KeycloakAdminError(Exception):
    """A Keycloak admin call failed. ``message`` is safe to show an admin."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class KeycloakAdminClient:
    def __init__(
        self,
        base_url: str,
        realm: str,
        client_id: str,
        client_secret: str,
        timeout: float,
    ):
        self.base_url = base_url.rstrip("/")
        self.realm = realm
        self.client_id = client_id
        self._client_secret = client_secret
        self.timeout = timeout

    def _realm_path(self) -> str:
        return quote(self.realm, safe="")

    def _send(self, method: str, url: str, **kwargs) -> requests.Response:
        """One HTTP call; transport failures become ``KeycloakAdminError``."""
        try:
            return getattr(requests, method)(url, timeout=self.timeout, **kwargs)
        except requests.Timeout as e:
            logger.warning(f"Keycloak admin call timed out: {method.upper()} {url}")
            raise KeycloakAdminError("Keycloak did not answer in time") from e
        except requests.RequestException as e:
            logger.warning(
                f"Keycloak admin call failed: {method.upper()} {url}: "
                f"{type(e).__name__}"
            )
            raise KeycloakAdminError("Could not reach Keycloak") from e

    def _token(self) -> str:
        """A client-credentials access token for the service account."""
        response = self._send(
            "post",
            f"{self.base_url}/realms/{self._realm_path()}"
            "/protocol/openid-connect/token",
            data={
                "grant_type": "client_credentials",
                "client_id": self.client_id,
                "client_secret": self._client_secret,
            },
        )
        if response.status_code in (400, 401):
            raise KeycloakAdminError("Keycloak rejected the admin client credentials")
        if response.status_code >= 300:
            raise KeycloakAdminError(
                f"Keycloak returned HTTP {response.status_code} for the admin token"
            )
        try:
            token = response.json().get("access_token")
        except (ValueError, AttributeError):
            token = None
        if not token:
            raise KeycloakAdminError("Keycloak did not return an admin token")
        return token

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token()}"}

    @staticmethod
    def _check(response: requests.Response, not_found: str) -> None:
        if response.status_code == 404:
            raise KeycloakAdminError(not_found)
        if response.status_code in (401, 403):
            raise KeycloakAdminError(
                f"Keycloak refused the request (HTTP {response.status_code}); "
                "check the admin client's view-users, manage-users and view-realm roles"
            )
        if response.status_code >= 300:
            raise KeycloakAdminError(f"Keycloak returned HTTP {response.status_code}")

    def set_user_enabled(self, keycloak_user_id: str, enabled: bool) -> None:
        """Allow or block the user's login in Keycloak.

        Raises:
            KeycloakAdminError: on timeout, connection or HTTP error, or when
                Keycloak has no such user
        """
        headers = self._headers()
        response = self._send(
            "put",
            f"{self.base_url}/admin/realms/{self._realm_path()}"
            f"/users/{quote(keycloak_user_id, safe='')}",
            json={"enabled": enabled},
            headers=headers,
        )
        self._check(response, "User not found in Keycloak")

    def list_role_members(self, role: str) -> list[str]:
        """Keycloak user ids of the realm role's direct members.

        Raises:
            KeycloakAdminError: on timeout, connection or HTTP error, or when
                the role does not exist
        """
        headers = self._headers()
        url = (
            f"{self.base_url}/admin/realms/{self._realm_path()}"
            f"/roles/{quote(role, safe='')}/users"
        )
        ids: list[str] = []
        first = 0
        while True:
            response = self._send(
                "get",
                url,
                params={"first": first, "max": _PAGE_SIZE},
                headers=headers,
            )
            self._check(response, f"Role {role!r} not found in Keycloak")
            try:
                page = response.json()
            except ValueError as e:
                raise KeycloakAdminError("Keycloak returned an invalid answer") from e
            ids.extend(str(member["id"]) for member in page if "id" in member)
            if len(page) < _PAGE_SIZE:
                return ids
            first += _PAGE_SIZE


def get_keycloak_admin_client() -> KeycloakAdminClient | None:
    """The configured client, or None when its id or secret is not set."""
    config = Config()
    if not config.KEYCLOAK_ADMIN_CLIENT_ID or not config.KEYCLOAK_ADMIN_CLIENT_SECRET:
        return None
    return KeycloakAdminClient(
        base_url=config.KEYCLOAK_ADMIN_BASE_URL,
        realm=config.KEYCLOAK_REALM,
        client_id=config.KEYCLOAK_ADMIN_CLIENT_ID,
        client_secret=config.KEYCLOAK_ADMIN_CLIENT_SECRET,
        timeout=config.KEYCLOAK_ADMIN_TIMEOUT_SECONDS,
    )

"""RAGdoll's Keycloak code against a real Keycloak.

The unit tests fake Keycloak (signed test tokens, FakeKeycloakAdmin). These run the real
token check (KeycloakAuthProvider) and admin client (KeycloakAdminClient) against a running
Keycloak, in a throwaway realm set up like the production one: client ``ragdoll-config``
with its audience mapper, the ``ragdoll-admin`` realm role, and the service-account client
``ragdoll-admin-api`` holding only view-users, manage-users and view-realm.

Skipped unless KEYCLOAK_TEST_URL points to a Keycloak with a master-realm admin
(KEYCLOAK_TEST_ADMIN_USER / KEYCLOAK_TEST_ADMIN_PASSWORD, default admin / admin). CI starts one:

    docker run -d -p 8081:8080 -e KC_BOOTSTRAP_ADMIN_USERNAME=admin
      -e KC_BOOTSTRAP_ADMIN_PASSWORD=admin quay.io/keycloak/keycloak:26.0 start-dev
      (one line)
    KEYCLOAK_TEST_URL=http://localhost:8081 uv run pytest tests/integration -m integration
"""

import base64
import json
import os
import uuid

import jwt
import pytest
import requests

from src.auth.auth_provider.keycloak_auth_provider import KeycloakAuthProvider
from src.auth.keycloak_admin import KeycloakAdminClient, KeycloakAdminError
from tests.mocks.mock_user_dao import MockUserDao


BASE_URL = os.getenv("KEYCLOAK_TEST_URL", "").rstrip("/")
ADMIN_ROLE = "ragdoll-admin"
CLIENT_ID = "ragdoll-config"
ADMIN_CLIENT_ID = "ragdoll-admin-api"
PASSWORD = "integration-password"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not BASE_URL, reason="KEYCLOAK_TEST_URL is not set"),
]


class Realm:
    """A throwaway realm, deleted after the module's tests."""

    def __init__(self):
        self.name = f"ragdoll-it-{uuid.uuid4().hex[:8]}"
        self.issuer = f"{BASE_URL}/realms/{self.name}"
        self.client_secret = uuid.uuid4().hex
        self.admin_client_secret = uuid.uuid4().hex
        self.user_ids: dict[str, str] = {}
        token = requests.post(
            f"{BASE_URL}/realms/master/protocol/openid-connect/token",
            data={
                "grant_type": "password",
                "client_id": "admin-cli",
                "username": os.getenv("KEYCLOAK_TEST_ADMIN_USER", "admin"),
                "password": os.getenv("KEYCLOAK_TEST_ADMIN_PASSWORD", "admin"),
            },
            timeout=30,
        )
        token.raise_for_status()
        self._headers = {"Authorization": f"Bearer {token.json()['access_token']}"}

    def admin(self, method: str, path: str, **kwargs) -> requests.Response:
        response = requests.request(
            method,
            f"{BASE_URL}/admin/realms{path}",
            headers=self._headers,
            timeout=30,
            **kwargs,
        )
        response.raise_for_status()
        return response

    def create(self) -> None:
        self.admin(
            "post",
            "",
            json={
                "realm": self.name,
                "enabled": True,
                "roles": {"realm": [{"name": ADMIN_ROLE}]},
                "clients": [
                    {
                        "clientId": CLIENT_ID,
                        "publicClient": False,
                        "secret": self.client_secret,
                        "standardFlowEnabled": True,
                        # Only so these tests can log in without a browser.
                        "directAccessGrantsEnabled": True,
                        "redirectUris": ["http://localhost:3000/*"],
                        "protocolMappers": [
                            {
                                "name": "ragdoll-config-audience",
                                "protocol": "openid-connect",
                                "protocolMapper": "oidc-audience-mapper",
                                "config": {
                                    "included.client.audience": CLIENT_ID,
                                    "access.token.claim": "true",
                                    "id.token.claim": "false",
                                },
                            }
                        ],
                    },
                    {
                        "clientId": ADMIN_CLIENT_ID,
                        "publicClient": False,
                        "secret": self.admin_client_secret,
                        "serviceAccountsEnabled": True,
                        "standardFlowEnabled": False,
                        "directAccessGrantsEnabled": False,
                    },
                ],
            },
        )
        clients = self.admin("get", f"/{self.name}/clients").json()
        realm_management = next(
            c for c in clients if c["clientId"] == "realm-management"
        )
        admin_client = next(c for c in clients if c["clientId"] == ADMIN_CLIENT_ID)
        account = self.admin(
            "get", f"/{self.name}/clients/{admin_client['id']}/service-account-user"
        ).json()
        roles = [
            self.admin(
                "get", f"/{self.name}/clients/{realm_management['id']}/roles/{name}"
            ).json()
            for name in ("view-users", "manage-users", "view-realm")
        ]
        self.admin(
            "post",
            f"/{self.name}/users/{account['id']}/role-mappings/clients/{realm_management['id']}",
            json=roles,
        )

        for username in ("alice", "bob"):
            self.admin(
                "post",
                f"/{self.name}/users",
                json={
                    "username": username,
                    "email": f"{username}@example.com",
                    "emailVerified": True,
                    "enabled": True,
                    "firstName": username.title(),
                    "lastName": "Test",
                    "credentials": [
                        {"type": "password", "value": PASSWORD, "temporary": False}
                    ],
                },
            )
            found = self.admin(
                "get",
                f"/{self.name}/users",
                params={"username": username, "exact": "true"},
            ).json()
            self.user_ids[username] = found[0]["id"]
        role = self.admin("get", f"/{self.name}/roles/{ADMIN_ROLE}").json()
        self.admin(
            "post",
            f"/{self.name}/users/{self.user_ids['alice']}/role-mappings/realm",
            json=[role],
        )

    def delete(self) -> None:
        requests.delete(
            f"{BASE_URL}/admin/realms/{self.name}", headers=self._headers, timeout=30
        )

    def login(self, username: str) -> requests.Response:
        return requests.post(
            f"{self.issuer}/protocol/openid-connect/token",
            data={
                "grant_type": "password",
                "client_id": CLIENT_ID,
                "client_secret": self.client_secret,
                "username": username,
                "password": PASSWORD,
                "scope": "openid",
            },
            timeout=30,
        )

    def access_token(self, username: str) -> str:
        response = self.login(username)
        response.raise_for_status()
        return response.json()["access_token"]

    def admin_client(self, secret: str | None = None) -> KeycloakAdminClient:
        return KeycloakAdminClient(
            base_url=BASE_URL,
            realm=self.name,
            client_id=ADMIN_CLIENT_ID,
            client_secret=secret or self.admin_client_secret,
            timeout=10,
        )


@pytest.fixture(scope="module")
def realm():
    realm = Realm()
    realm.create()
    yield realm
    realm.delete()


@pytest.fixture
def provider(realm):
    return KeycloakAuthProvider(realm.issuer, None, CLIENT_ID, user_db=MockUserDao())


# --- token check ----------------------------------------------------------------


def test_accepts_a_real_token_and_reads_identity_and_roles(realm, provider):
    data = provider.authenticate_user(realm.access_token("alice"))

    assert data.id == realm.user_ids["alice"]
    assert data.email == "alice@example.com"
    assert ADMIN_ROLE in data.roles


def test_user_without_the_role_is_not_admin(realm, provider):
    data = provider.authenticate_user(realm.access_token("bob"))

    assert data.id == realm.user_ids["bob"]
    assert ADMIN_ROLE not in data.roles


def test_first_login_creates_the_ragdoll_user_and_the_next_finds_it(realm, provider):
    first, roles = provider.get_authenticated_user_with_roles(
        realm.access_token("alice")
    )
    again = provider.get_authenticated_user(realm.access_token("alice"))

    assert first is not None and again is not None
    assert first.provider_user_id == realm.user_ids["alice"]
    assert again.id == first.id
    assert ADMIN_ROLE in roles


def test_rejects_a_token_with_a_changed_payload(realm, provider):
    header, payload, signature = realm.access_token("bob").split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    claims["realm_access"] = {"roles": [ADMIN_ROLE]}
    forged = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()

    with pytest.raises(jwt.InvalidSignatureError):
        provider.authenticate_user(f"{header}.{forged}.{signature}")


def test_rejects_a_token_issued_to_another_client(realm, provider):
    # The service account's token is signed by the same realm but not meant for RAGdoll.
    other = requests.post(
        f"{realm.issuer}/protocol/openid-connect/token",
        data={
            "grant_type": "client_credentials",
            "client_id": ADMIN_CLIENT_ID,
            "client_secret": realm.admin_client_secret,
        },
        timeout=30,
    ).json()["access_token"]

    with pytest.raises(jwt.InvalidAudienceError):
        provider.authenticate_user(other)


# --- admin client -------------------------------------------------------------------


def test_lists_the_admin_role_members(realm):
    assert realm.admin_client().list_role_members(ADMIN_ROLE) == [
        realm.user_ids["alice"]
    ]


def test_disabling_a_user_blocks_their_login_until_enabled_again(realm):
    client = realm.admin_client()

    client.set_user_enabled(realm.user_ids["bob"], False)
    try:
        assert realm.login("bob").status_code in (400, 401)
    finally:
        client.set_user_enabled(realm.user_ids["bob"], True)
    assert realm.login("bob").status_code == 200


def test_unknown_user_is_reported_as_not_found(realm):
    with pytest.raises(KeycloakAdminError, match="User not found"):
        realm.admin_client().set_user_enabled(str(uuid.uuid4()), False)


def test_unknown_role_is_reported_as_not_found(realm):
    with pytest.raises(KeycloakAdminError, match="not found"):
        realm.admin_client().list_role_members("no-such-role")


def test_wrong_secret_is_reported(realm):
    with pytest.raises(
        KeycloakAdminError, match="rejected the admin client credentials"
    ):
        realm.admin_client(secret="wrong").list_role_members(ADMIN_ROLE)


def test_admin_client_cannot_change_the_realm(realm):
    # Guards the permissions the deploy guide prescribes: users only, no realm settings.
    token = requests.post(
        f"{realm.issuer}/protocol/openid-connect/token",
        data={
            "grant_type": "client_credentials",
            "client_id": ADMIN_CLIENT_ID,
            "client_secret": realm.admin_client_secret,
        },
        timeout=30,
    ).json()["access_token"]

    response = requests.put(
        f"{BASE_URL}/admin/realms/{realm.name}",
        json={"registrationAllowed": True},
        headers={"Authorization": f"Bearer {token}"},
        timeout=30,
    )

    assert response.status_code == 403

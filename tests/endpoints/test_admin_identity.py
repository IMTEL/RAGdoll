"""Admin identity: the ``ragdoll-admin`` realm role, ``require_admin`` and ``/admin/me``."""

import json
from pathlib import Path
from typing import Annotated

import pytest
from fastapi import Depends

from src.main import app
from src.models.users.user import User
from src.utils.path_dependencies import ADMIN_ROLE, require_admin
from tests.endpoints.conftest import AuthEnv, make_jwt, sample_agent


ME = "/admin/me"
# Test-only route guarded by require_admin, until a real admin route exists.
GUARDED = "/admin/_test-require-admin"
REALM_FILE = Path(__file__).resolve().parents[2] / "keycloak" / "realm-ragdoll.json"


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(scope="module", autouse=True)
def _guarded_route():
    async def guarded(user: Annotated[User, Depends(require_admin)]) -> dict:
        return {"user_id": user.id}

    app.add_api_route(GUARDED, guarded, methods=["GET"])
    yield
    app.router.routes[:] = [
        route for route in app.router.routes if getattr(route, "path", None) != GUARDED
    ]


def test_admin_role_name():
    assert ADMIN_ROLE == "ragdoll-admin"


def test_me_reports_admin_for_role_holder(auth_env: AuthEnv):
    user, token = auth_env.add_user(
        "admin-user", roles=[ADMIN_ROLE], name="Ada", email="ada@example.com"
    )

    response = auth_env.client.get(ME, headers=_bearer(token))

    assert response.status_code == 200
    assert response.json() == {
        "user_id": user.id,
        "name": "Ada",
        "email": "ada@example.com",
        "is_admin": True,
    }
    assert auth_env.client.get(GUARDED, headers=_bearer(token)).status_code == 200


def test_me_reports_not_admin_without_role(auth_env: AuthEnv):
    _, token = auth_env.add_user("plain-user", roles=["other"])

    response = auth_env.client.get(ME, headers=_bearer(token))

    assert response.status_code == 200
    assert response.json()["is_admin"] is False
    guarded = auth_env.client.get(GUARDED, headers=_bearer(token))
    assert guarded.status_code == 403
    assert guarded.json()["detail"] == "Admin role required"


def test_token_without_realm_access_is_not_admin(auth_env: AuthEnv):
    _, token = auth_env.add_user("no-claim-user")

    me = auth_env.client.get(ME, headers=_bearer(token))
    guarded = auth_env.client.get(GUARDED, headers=_bearer(token))

    assert me.status_code == 200
    assert me.json()["is_admin"] is False
    assert guarded.status_code == 403
    assert guarded.json()["detail"] == "Admin role required"


def test_access_key_rejected_on_admin_routes(auth_env: AuthEnv):
    agent = auth_env.agent_dao.add_agent(sample_agent())
    access_key = auth_env.access_service.generate_accesskey(
        "test key", None, agent.id
    ).key

    guarded = auth_env.client.get(GUARDED, headers=_bearer(access_key))
    me = auth_env.client.get(ME, headers=_bearer(access_key))

    assert guarded.status_code == 403
    assert guarded.json()["detail"] == "Admin access requires a user login"
    assert me.status_code == 403


def test_invalid_token_on_admin_route_is_401(auth_env: AuthEnv):
    from tests.endpoints.conftest import INVALID_JWT

    assert auth_env.client.get(GUARDED, headers=_bearer(INVALID_JWT)).status_code == 401
    assert auth_env.client.get(ME, headers=_bearer(INVALID_JWT)).status_code == 401


def test_role_removed_takes_effect_next_request(auth_env: AuthEnv):
    user, admin_token = auth_env.add_user("demoted-user", roles=[ADMIN_ROLE])
    plain_token = make_jwt("demoted-user", roles=[])

    first = auth_env.client.get(GUARDED, headers=_bearer(admin_token))
    second = auth_env.client.get(GUARDED, headers=_bearer(plain_token))

    assert first.status_code == 200
    assert first.json()["user_id"] == user.id
    assert second.status_code == 403
    me = auth_env.client.get(ME, headers=_bearer(plain_token)).json()
    assert me["user_id"] == user.id
    assert me["is_admin"] is False


def test_realm_file_defines_admin_role():
    realm = json.loads(REALM_FILE.read_text(encoding="utf-8"))

    role_names = {role["name"] for role in realm["roles"]["realm"]}

    assert "ragdoll-admin" in role_names


@pytest.mark.parametrize(
    ("claims", "expected"),
    [
        ({"realm_access": {"roles": ["ragdoll-admin", "x"]}}, {"ragdoll-admin", "x"}),
        ({}, set()),
        ({"realm_access": {}}, set()),
        ({"realm_access": None}, set()),
        ({"realm_access": {"roles": "ragdoll-admin"}}, set()),
        ({"realm_access": {"roles": [1, None, "ragdoll-admin"]}}, {"ragdoll-admin"}),
    ],
)
def test_keycloak_reads_realm_roles_from_one_decode(claims, expected):
    from src.auth.auth_provider.keycloak_auth_provider import KeycloakAuthProvider
    from tests.mocks.mock_user_dao import MockUserDao

    provider = KeycloakAuthProvider.__new__(KeycloakAuthProvider)
    provider.user_db = MockUserDao()
    decodes = []

    def fake_decode(token):
        decodes.append(token)
        return {"sub": "kc-user", "name": "Kim", **claims}

    provider._decode_token = fake_decode

    user, roles = provider.get_authenticated_user_with_roles("tok")

    assert roles == frozenset(expected)
    assert user.provider_user_id == "kc-user"
    assert decodes == ["tok"]


def test_noauth_mock_user_is_admin():
    from src.auth.auth_service.open_auth_service import OpenAuthService
    from tests.mocks.mock_agent_dao import MockAgentDAO
    from tests.mocks.mock_user_dao import MockUserDao

    service = OpenAuthService(MockUserDao(), MockAgentDAO())

    user, roles = service.get_authenticated_user_with_roles("anything")

    assert user.provider_user_id == "mock"
    assert ADMIN_ROLE in roles

"""Disabling and enabling users, GET /admin/admins, and what is blocked.

Spec decision 3: a disabled user's agents keep working through access keys.
"""

import json
from pathlib import Path

import pytest

from src.auth.keycloak_admin import KeycloakAdminError
from src.constants import ADMIN_ROLE
from src.models.users.user import User
from src.routes import admin as admin_routes
from tests.endpoints.conftest import sample_agent


REALM_FILE = Path(__file__).resolve().parents[2] / "keycloak" / "realm-ragdoll.json"
DISABLED_USER = "This account has been disabled"
NOT_CONFIGURED = "User disabling is not configured on this server"


def _h(token):
    return {"Authorization": f"Bearer {token}"}


class FakeKeycloakAdmin:
    def __init__(self):
        self.calls: list[tuple[str, bool]] = []
        self.error: KeycloakAdminError | None = None
        self.role_members: list[str] = []
        self.roles_asked: list[str] = []

    def set_user_enabled(self, keycloak_user_id: str, enabled: bool) -> None:
        if self.error is not None:
            raise self.error
        self.calls.append((keycloak_user_id, enabled))

    def list_role_members(self, role: str) -> list[str]:
        self.roles_asked.append(role)
        if self.error is not None:
            raise self.error
        return list(self.role_members)


@pytest.fixture
def keycloak(monkeypatch):
    fake = FakeKeycloakAdmin()
    monkeypatch.setattr(admin_routes, "get_keycloak_admin_client", lambda: fake)
    return fake


@pytest.fixture
def no_keycloak(monkeypatch):
    monkeypatch.setattr(admin_routes, "get_keycloak_admin_client", lambda: None)


@pytest.fixture
def admin(auth_env):
    user, token = auth_env.add_user("admin-sub", [ADMIN_ROLE], email="ada@x.io")
    return user, token


def _keycloak_user(env, sub="kc-sub-1", **fields) -> User:
    return env.user_dao.set_user(
        User(
            auth_provider="keycloak",
            provider_user_id=sub,
            email=f"{sub}@x.io",
            **fields,
        )
    )


def _audit():
    return admin_routes.audit_dao.entries


# --- disable / enable -------------------------------------------------------


def test_disable_keycloak_user_calls_keycloak_then_sets_flag(auth_env, admin, keycloak):
    _, admin_token = admin
    target = _keycloak_user(auth_env)

    response = auth_env.client.post(
        f"/admin/users/{target.id}/disable", headers=_h(admin_token)
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"] == target.id
    assert body["disabled"] is True
    assert body["keycloak_updated"] is True
    assert "api_keys" not in body
    assert keycloak.calls == [("kc-sub-1", False)]
    assert auth_env.user_dao.get_user_by_id(target.id).disabled is True
    (entry,) = _audit()
    assert entry.action == "user.disable"
    assert entry.target_type == "user"
    assert entry.target_id == target.id
    assert entry.outcome == "success"
    assert entry.self_action is False


def test_enable_keycloak_user(auth_env, admin, keycloak):
    _, admin_token = admin
    target = _keycloak_user(auth_env)
    auth_env.user_dao.set_disabled(target.id, True)

    response = auth_env.client.post(
        f"/admin/users/{target.id}/enable", headers=_h(admin_token)
    )

    assert response.status_code == 200, response.text
    assert response.json()["disabled"] is False
    assert response.json()["keycloak_updated"] is True
    assert keycloak.calls == [("kc-sub-1", True)]
    assert auth_env.user_dao.get_user_by_id(target.id).disabled is False
    (entry,) = _audit()
    assert entry.action == "user.enable"
    assert entry.outcome == "success"


def test_disable_other_provider_sets_flag_only(auth_env, admin, keycloak):
    _, admin_token = admin
    target, _ = auth_env.add_user("plain-sub")

    response = auth_env.client.post(
        f"/admin/users/{target.id}/disable", headers=_h(admin_token)
    )

    assert response.status_code == 200, response.text
    assert response.json()["disabled"] is True
    assert response.json()["keycloak_updated"] is False
    assert keycloak.calls == []
    assert auth_env.user_dao.get_user_by_id(target.id).disabled is True
    assert len(_audit()) == 1


def test_disable_other_provider_works_without_keycloak_client(
    auth_env, admin, no_keycloak
):
    _, admin_token = admin
    target, _ = auth_env.add_user("plain-sub")
    response = auth_env.client.post(
        f"/admin/users/{target.id}/disable", headers=_h(admin_token)
    )
    assert response.status_code == 200, response.text
    assert response.json()["keycloak_updated"] is False


def test_cannot_disable_yourself(auth_env, admin, keycloak):
    admin_user, admin_token = admin
    response = auth_env.client.post(
        f"/admin/users/{admin_user.id}/disable", headers=_h(admin_token)
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "You can't disable your own account"
    assert keycloak.calls == []
    assert auth_env.user_dao.get_user_by_id(admin_user.id).disabled is False


@pytest.mark.parametrize("action", ["disable", "enable"])
def test_unknown_user_404(auth_env, admin, keycloak, action):
    _, admin_token = admin
    response = auth_env.client.post(
        f"/admin/users/nope/{action}", headers=_h(admin_token)
    )
    assert response.status_code == 404
    assert keycloak.calls == []


@pytest.mark.parametrize("action", ["disable", "enable"])
def test_keycloak_user_without_client_503(auth_env, admin, no_keycloak, action):
    _, admin_token = admin
    target = _keycloak_user(auth_env)
    response = auth_env.client.post(
        f"/admin/users/{target.id}/{action}", headers=_h(admin_token)
    )
    assert response.status_code == 503
    assert response.json()["detail"] == NOT_CONFIGURED
    assert auth_env.user_dao.get_user_by_id(target.id).disabled is False


def test_keycloak_failure_502_flag_unchanged_failure_audit(auth_env, admin, keycloak):
    _, admin_token = admin
    target = _keycloak_user(auth_env)
    keycloak.error = KeycloakAdminError("Keycloak did not answer in time")

    response = auth_env.client.post(
        f"/admin/users/{target.id}/disable", headers=_h(admin_token)
    )

    assert response.status_code == 502
    assert response.json()["detail"] == "Keycloak did not answer in time"
    assert auth_env.user_dao.get_user_by_id(target.id).disabled is False
    (entry,) = _audit()
    assert entry.action == "user.disable"
    assert entry.outcome == "failure"
    assert entry.target_id == target.id


def test_keycloak_failure_on_enable_leaves_user_disabled(auth_env, admin, keycloak):
    _, admin_token = admin
    target = _keycloak_user(auth_env)
    auth_env.user_dao.set_disabled(target.id, True)
    keycloak.error = KeycloakAdminError("User not found in Keycloak")

    response = auth_env.client.post(
        f"/admin/users/{target.id}/enable", headers=_h(admin_token)
    )

    assert response.status_code == 502
    assert auth_env.user_dao.get_user_by_id(target.id).disabled is True
    (entry,) = _audit()
    assert entry.action == "user.enable" and entry.outcome == "failure"


@pytest.mark.parametrize("action", ["disable", "enable"])
def test_non_admin_403(auth_env, keycloak, action):
    _, token = auth_env.add_user("plain-sub")
    other, _ = auth_env.add_user("other-sub")
    response = auth_env.client.post(
        f"/admin/users/{other.id}/{action}", headers=_h(token)
    )
    assert response.status_code == 403
    assert keycloak.calls == []
    assert auth_env.user_dao.get_user_by_id(other.id).disabled is False


def test_user_list_and_detail_show_disabled(auth_env, admin, keycloak):
    _, admin_token = admin
    target, _ = auth_env.add_user("plain-sub", email="p@x.io")
    auth_env.user_dao.set_disabled(target.id, True)

    detail = auth_env.client.get(f"/admin/users/{target.id}", headers=_h(admin_token))
    assert detail.json()["disabled"] is True
    page = auth_env.client.get("/admin/users", headers=_h(admin_token)).json()
    row = next(u for u in page["items"] if u["id"] == target.id)
    assert row["disabled"] is True


# --- what a disabled user can and cannot do ---------------------------------


def test_disabled_user_token_gets_403_but_agent_key_still_chats(
    auth_env, admin, keycloak
):
    _, admin_token = admin
    agent = auth_env.agent_dao.add_agent(sample_agent("Shop"))
    owner, owner_token = auth_env.add_user("owner-sub", owned_agents=[agent.id])
    created = auth_env.access_service.generate_accesskey(
        "k", None, agent.id, view_once=False
    )
    assert auth_env.client.get("/agents", headers=_h(owner_token)).status_code == 200

    response = auth_env.client.post(
        f"/admin/users/{owner.id}/disable", headers=_h(admin_token)
    )
    assert response.status_code == 200, response.text

    blocked = auth_env.client.get("/agents", headers=_h(owner_token))
    assert blocked.status_code == 403
    assert blocked.json()["detail"] == DISABLED_USER

    # Decision 3: the agent's access key keeps working.
    ask = auth_env.client.post(
        "/api/chat/ask",
        json={
            "agent_id": agent.id,
            "chat_log": [],
            "include_progress": False,
            "access_key": created.key,
        },
    )
    assert ask.status_code == 200, ask.text
    info = auth_env.client.get(f"/agents/{agent.id}", headers=_h(created.key))
    assert info.status_code == 200, info.text


def test_disabled_admin_is_rejected_by_admin_routes(auth_env, admin, keycloak):
    admin_user, admin_token = admin
    auth_env.user_dao.set_disabled(admin_user.id, True)

    for path in ("/admin/me", "/admin/users"):
        response = auth_env.client.get(path, headers=_h(admin_token))
        assert response.status_code == 403, path
        assert response.json()["detail"] == DISABLED_USER


def test_reenabled_user_gets_access_back(auth_env, admin, keycloak):
    _, admin_token = admin
    user, token = auth_env.add_user("plain-sub")
    auth_env.client.post(f"/admin/users/{user.id}/disable", headers=_h(admin_token))
    assert auth_env.client.get("/agents", headers=_h(token)).status_code == 403
    auth_env.client.post(f"/admin/users/{user.id}/enable", headers=_h(admin_token))
    assert auth_env.client.get("/agents", headers=_h(token)).status_code == 200


def test_login_refresh_does_not_clear_disabled_flag(auth_env):
    """A whole-user save from an older read must not re-enable the user."""
    user, _ = auth_env.add_user("plain-sub", name="Old")
    stale = auth_env.user_dao.get_user_by_id(user.id)
    auth_env.user_dao.set_disabled(user.id, True)
    stale.name = "New"
    auth_env.user_dao.set_user(stale)
    stored = auth_env.user_dao.get_user_by_id(user.id)
    assert stored.name == "New"
    assert stored.disabled is True


# --- GET /admin/admins ------------------------------------------------------


def test_list_admins_matches_keycloak_members_to_users(auth_env, admin, keycloak):
    _, admin_token = admin
    a = _keycloak_user(auth_env, "kc-a", name="Ann")
    _keycloak_user(auth_env, "kc-b", name="Ben")
    keycloak.role_members = ["kc-a", "kc-never-logged-in"]

    response = auth_env.client.get("/admin/admins", headers=_h(admin_token))

    assert response.status_code == 200, response.text
    assert response.json() == [{"id": a.id, "name": "Ann", "email": "kc-a@x.io"}]
    assert keycloak.roles_asked == [ADMIN_ROLE]
    assert _audit() == []


def test_list_admins_not_configured_503(auth_env, admin, no_keycloak):
    _, admin_token = admin
    response = auth_env.client.get("/admin/admins", headers=_h(admin_token))
    assert response.status_code == 503
    assert response.json()["detail"] == NOT_CONFIGURED


def test_list_admins_keycloak_failure_502(auth_env, admin, keycloak):
    _, admin_token = admin
    keycloak.error = KeycloakAdminError("Could not reach Keycloak")
    response = auth_env.client.get("/admin/admins", headers=_h(admin_token))
    assert response.status_code == 502
    assert response.json()["detail"] == "Could not reach Keycloak"


def test_list_admins_non_admin_403(auth_env, keycloak):
    _, token = auth_env.add_user("plain-sub")
    assert auth_env.client.get("/admin/admins", headers=_h(token)).status_code == 403


# --- realm file -------------------------------------------------------------


def test_realm_defines_admin_api_client_and_service_account():
    realm = json.loads(REALM_FILE.read_text(encoding="utf-8"))

    client = next(c for c in realm["clients"] if c["clientId"] == "ragdoll-admin-api")
    assert client["publicClient"] is False
    assert client["serviceAccountsEnabled"] is True
    assert client["standardFlowEnabled"] is False
    assert client.get("directAccessGrantsEnabled") is False

    account = next(
        u
        for u in realm["users"]
        if u.get("serviceAccountClientId") == "ragdoll-admin-api"
    )
    assert account["username"] == "service-account-ragdoll-admin-api"
    assert account["enabled"] is True
    assert sorted(account["clientRoles"]["realm-management"]) == [
        "manage-users",
        "view-realm",
        "view-users",
    ]


def test_auth_service_rejects_disabled_user_for_direct_callers():
    """Routes that call auth_service directly (uploads) are covered too."""
    from fastapi import HTTPException

    from src.auth.auth_service.auth_service import AuthService
    from tests.mocks.mock_auth_provider import MockAuthProvider
    from tests.mocks.mock_user_dao import MockUserDao

    users = MockUserDao()
    service = AuthService(users, lambda _provider, db: MockAuthProvider(db))
    user = service.get_authenticated_user("sub-1")
    users.set_disabled(user.id, True)

    for call in (
        lambda: service.get_authenticated_user("sub-1"),
        lambda: service.get_authenticated_user_with_roles("sub-1"),
        lambda: service.auth("sub-1", "agent-1"),
    ):
        with pytest.raises(HTTPException) as err:
            call()
        assert err.value.status_code == 403
        assert err.value.detail == DISABLED_USER

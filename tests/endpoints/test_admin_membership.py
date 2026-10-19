"""Admin ownership transfer, collaborator management and access-key revocation."""

import pytest

from src.constants import ADMIN_ROLE
from src.models.users.api_key import UserAPIKey
from src.routes import admin as admin_routes
from src.services import admin_views
from src.utils.crypto_utils import encrypt_str
from tests.endpoints.conftest import sample_agent
from tests.mocks.mock_context_dao import MockContextDAO
from tests.mocks.mock_document_dao import MockDocumentDAO


def _h(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def env(auth_env, monkeypatch):
    document_dao = MockDocumentDAO()
    document_dao._documents.clear()
    context_dao = MockContextDAO()
    context_dao.clear()
    monkeypatch.setattr(admin_views, "_document_dao", lambda: document_dao)
    monkeypatch.setattr(admin_views, "_context_dao", lambda: context_dao)
    yield auth_env
    document_dao._documents.clear()
    context_dao.clear()


@pytest.fixture
def setup(env):
    agent = env.agent_dao.add_agent(sample_agent("Shop"))
    aid = str(agent.id)
    owner, owner_token = env.add_user("owner-sub", owned_agents=[aid], email="old@x.io")
    other, other_token = env.add_user("other-sub", email="new@x.io")
    admin, admin_token = env.add_user("admin-sub", [ADMIN_ROLE], email="ada@x.io")
    return env, aid, owner, other, admin, owner_token, other_token, admin_token


def _audit():
    return admin_routes.audit_dao.entries


def _transfer(env, aid, token, user_id, **extra):
    return env.client.post(
        f"/admin/agents/{aid}/owner",
        json={"user_id": str(user_id), **extra},
        headers=_h(token),
    )


def _add_collab(env, aid, token, user_id):
    return env.client.post(
        f"/admin/agents/{aid}/collaborators",
        json={"user_id": str(user_id)},
        headers=_h(token),
    )


def test_transfer_keeps_old_owner_as_collaborator_by_default(setup):
    env, aid, owner, other, _, _, other_token, admin_token = setup
    response = _transfer(env, aid, admin_token, other.id)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["owner"]["id"] == str(other.id)
    assert [c["id"] for c in body["collaborators"]] == [str(owner.id)]
    assert env.client.get(f"/agents/{aid}", headers=_h(other_token)).status_code == 200
    entry = _audit()[-1]
    assert entry.action == "agent.transfer_owner"
    assert entry.summary == "owner old@x.io → new@x.io"
    assert entry.self_action is False


def test_transfer_can_drop_old_owner(setup):
    env, aid, _, other, _, owner_token, other_token, admin_token = setup
    response = _transfer(
        env, aid, admin_token, other.id, keep_previous_owner_as_collaborator=False
    )
    assert response.status_code == 200, response.text
    assert response.json()["collaborators"] == []
    old = env.client.get(f"/agents/{aid}", headers=_h(owner_token))
    assert old.status_code in (403, 404)
    assert env.client.get(f"/agents/{aid}", headers=_h(other_token)).status_code == 200


def test_transfer_to_collaborator_moves_them_without_duplicates(setup):
    env, aid, owner, other, _, _, _, admin_token = setup
    other.collaborating_agents.append(aid)
    env.user_dao.set_user(other)
    assert _transfer(env, aid, admin_token, other.id).status_code == 200
    new_owner = env.user_dao.get_user_by_id(other.id)
    assert new_owner.collaborating_agents == []
    assert new_owner.owned_agents == [aid]
    old = env.user_dao.get_user_by_id(owner.id)
    assert old.owned_agents == []
    assert old.collaborating_agents == [aid]


def test_transfer_errors(setup):
    env, aid, owner, other, _, _, _, admin_token = setup
    r = _transfer(env, aid, admin_token, owner.id)
    assert r.status_code == 400
    assert r.json()["detail"] == "User already owns this agent"
    assert _transfer(env, aid, admin_token, "nope").status_code == 404
    assert _transfer(env, "nope", admin_token, other.id).status_code == 404
    assert _audit() == []


def test_admin_can_make_themselves_owner_and_it_is_flagged(setup):
    env, aid, _, _, admin, _, _, admin_token = setup
    assert _transfer(env, aid, admin_token, admin.id).status_code == 200
    assert _audit()[-1].self_action is True


def test_add_and_remove_collaborator(setup):
    env, aid, _, other, _, _, _, admin_token = setup
    r = _add_collab(env, aid, admin_token, other.id)
    assert r.status_code == 200, r.text
    assert [c["id"] for c in r.json()["collaborators"]] == [str(other.id)]
    _add_collab(env, aid, admin_token, other.id)  # no duplicate
    assert env.user_dao.get_user_by_id(other.id).collaborating_agents == [aid]
    assert _audit()[0].action == "agent.add_collaborator"
    assert _audit()[0].self_action is False

    r = env.client.delete(
        f"/admin/agents/{aid}/collaborators/{other.id}", headers=_h(admin_token)
    )
    assert r.status_code == 200
    assert r.json()["collaborators"] == []
    assert _audit()[-1].action == "agent.remove_collaborator"


def test_admin_adding_themselves_as_collaborator_is_flagged(setup):
    env, aid, _, _, admin, _, _, admin_token = setup
    assert _add_collab(env, aid, admin_token, admin.id).status_code == 200
    assert _audit()[-1].self_action is True


def test_collaborator_errors(setup):
    env, aid, owner, other, _, _, _, admin_token = setup
    assert _add_collab(env, aid, admin_token, owner.id).status_code == 400
    r = env.client.delete(
        f"/admin/agents/{aid}/collaborators/{other.id}", headers=_h(admin_token)
    )
    assert r.status_code == 400
    assert _add_collab(env, aid, admin_token, "nope").status_code == 404
    assert _add_collab(env, "nope", admin_token, other.id).status_code == 404
    assert _audit() == []


def test_transfer_invalidates_stored_provider_key_reference(env):
    stored = UserAPIKey(
        label="k",
        provider="openai",
        usage="both",
        key_encrypted=encrypt_str("sk-stored"),
        redacted_key="****",
    )
    agent = sample_agent("Ref")
    agent.llm_api_key = ""
    agent.llm_api_key_id = stored.id
    aid = str(env.agent_dao.add_agent(agent).id)
    env.add_user("owner", owned_agents=[aid], api_keys=[stored])
    new, _ = env.add_user("new-owner")
    _, admin_token = env.add_user("adm", [ADMIN_ROLE])
    before = env.client.get(f"/admin/agents/{aid}", headers=_h(admin_token)).json()
    assert before["uses_stored_llm_key"] is True
    assert before["llm_api_key_invalid"] is False
    body = _transfer(env, aid, admin_token, new.id).json()
    assert body["uses_stored_llm_key"] is True
    assert body["llm_api_key_invalid"] is True
    assert "sk-stored" not in str(body)


def _two_keys(env):
    agent = env.agent_dao.add_agent(sample_agent("Keys"))
    aid = str(agent.id)
    env.add_user("owner", owned_agents=[aid])
    a = env.access_service.generate_accesskey("first", None, aid, view_once=False)
    b = env.access_service.generate_accesskey("second", None, aid, view_once=False)
    _, admin_token = env.add_user("adm", [ADMIN_ROLE])
    return aid, a, b, admin_token


def test_revoke_one_key(env):
    aid, a, b, admin_token = _two_keys(env)
    r = env.client.delete(
        f"/admin/agents/{aid}/access-keys/{a.id}", headers=_h(admin_token)
    )
    assert r.status_code == 200, r.text
    assert [k["id"] for k in r.json()["access_keys"]] == [b.id]
    entry = _audit()[-1]
    assert entry.action == "agent.revoke_access_key"
    assert "first" in entry.summary
    assert a.key not in entry.summary
    r = env.client.delete(
        f"/admin/agents/{aid}/access-keys/{a.id}", headers=_h(admin_token)
    )
    assert r.status_code == 404


def test_revoke_all_keys(env):
    aid, a, _, admin_token = _two_keys(env)
    r = env.client.delete(f"/admin/agents/{aid}/access-keys", headers=_h(admin_token))
    assert r.status_code == 200, r.text
    assert r.json()["access_keys"] == []
    entry = _audit()[-1]
    assert entry.action == "agent.revoke_all_access_keys"
    assert "2" in entry.summary
    assert a.key not in entry.summary


def test_non_admin_gets_403(setup):
    env, aid, _, other, _, owner_token, _, _ = setup
    for method, url, body in (
        ("post", f"/admin/agents/{aid}/owner", {"user_id": str(other.id)}),
        ("post", f"/admin/agents/{aid}/collaborators", {"user_id": str(other.id)}),
        ("delete", f"/admin/agents/{aid}/collaborators/{other.id}", None),
        ("delete", f"/admin/agents/{aid}/access-keys/x", None),
        ("delete", f"/admin/agents/{aid}/access-keys", None),
    ):
        kwargs = {"json": body} if body else {}
        r = getattr(env.client, method)(url, headers=_h(owner_token), **kwargs)
        assert r.status_code == 403, (method, url)

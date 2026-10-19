"""DELETE /admin/agents/{id} and the owner's DELETE /agents/{id}: full cleanup."""

import pytest

from src.constants import ADMIN_ROLE
from src.rag_service.dao.factory import get_document_dao
from src.services import agent_deletion
from tests.endpoints.conftest import sample_agent
from tests.mocks.mock_audit_dao import MockAuditDAO
from tests.test_agent_deletion import assert_nothing_left, seed_agent_data


def _h(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def env(auth_env, monkeypatch, progress_store):
    # mongomock gives every client its own store, so share one DAO instance.
    document_dao = get_document_dao()
    monkeypatch.setattr(agent_deletion, "_document_dao", lambda: document_dao)
    auth_env.document_dao = document_dao
    auth_env.progress_dao = progress_store
    return auth_env


@pytest.fixture
def setup(env):
    agent = env.agent_dao.add_agent(sample_agent("Shop Bot"))
    owner, owner_token = env.add_user("owner-sub", owned_agents=[agent.id])
    collab, _ = env.add_user("collab-sub", collaborating_agents=[agent.id])
    _, admin_token = env.add_user("admin-sub", [ADMIN_ROLE], email="ada@x.io")
    seed_agent_data(env.document_dao, env.progress_dao, agent.id)
    return env, agent.id, owner, collab, owner_token, admin_token


def _admin_delete(env, agent_id, token, name):
    return env.client.request(
        "DELETE",
        f"/admin/agents/{agent_id}",
        headers=_h(token),
        json={"confirm_name": name},
    )


def _memberships_cleared(env, owner, collab, agent_id):
    assert agent_id not in env.user_dao.get_user(owner.id).owned_agents
    assert agent_id not in env.user_dao.get_user(collab.id).collaborating_agents


def test_admin_delete_cleans_up_and_audits(setup):
    env, agent_id, owner, collab, _, admin_token = setup

    response = _admin_delete(env, agent_id, admin_token, "Shop Bot")

    assert response.status_code == 204, response.text
    assert response.content == b""
    assert env.agent_dao.get_agent_by_id(agent_id) is None
    assert_nothing_left(env.document_dao, env.progress_dao, agent_id)
    _memberships_cleared(env, owner, collab, agent_id)
    [entry] = MockAuditDAO().entries
    assert entry.action == "agent.delete"
    assert entry.target_id == agent_id
    assert entry.target_name == "Shop Bot"
    assert entry.outcome == "success"


def test_second_admin_delete_is_404(setup):
    env, agent_id, _, _, _, admin_token = setup
    assert _admin_delete(env, agent_id, admin_token, "Shop Bot").status_code == 204

    response = _admin_delete(env, agent_id, admin_token, "Shop Bot")

    assert response.status_code == 404
    assert len(MockAuditDAO().entries) == 1


def test_admin_delete_of_agent_with_nothing_attached(env):
    agent = env.agent_dao.add_agent(sample_agent("Bare"))
    _, admin_token = env.add_user("admin-sub", [ADMIN_ROLE])

    assert _admin_delete(env, agent.id, admin_token, "Bare").status_code == 204
    assert env.agent_dao.get_agents() == []


@pytest.mark.parametrize("name", ["shop bot", "Shop Bot ", "Shop", ""])
def test_wrong_confirm_name_is_400_and_deletes_nothing(setup, name):
    env, agent_id, owner, _, _, admin_token = setup

    response = _admin_delete(env, agent_id, admin_token, name)

    assert response.status_code == 400
    assert response.json()["detail"] == "Type the agent's name exactly to confirm"
    assert env.agent_dao.get_agent_by_id(agent_id) is not None
    assert len(env.document_dao.get_by_agent_id(agent_id)) == 2
    assert agent_id in env.user_dao.get_user(owner.id).owned_agents
    assert MockAuditDAO().entries == []


def test_non_admin_cannot_delete_via_admin_route(setup):
    env, agent_id, _, _, owner_token, _ = setup

    response = _admin_delete(env, agent_id, owner_token, "Shop Bot")

    assert response.status_code == 403
    assert env.agent_dao.get_agent_by_id(agent_id) is not None


def test_owner_delete_also_cleans_up(setup):
    env, agent_id, owner, collab, owner_token, _ = setup

    response = env.client.delete(f"/agents/{agent_id}", headers=_h(owner_token))

    assert response.status_code == 200
    assert response.json() is None
    assert env.agent_dao.get_agent_by_id(agent_id) is None
    assert_nothing_left(env.document_dao, env.progress_dao, agent_id)
    _memberships_cleared(env, owner, collab, agent_id)
    assert MockAuditDAO().entries == []


def test_owner_can_delete_disabled_agent(setup):
    env, agent_id, _, _, owner_token, _ = setup
    env.agent_dao.set_disabled(agent_id, True)

    response = env.client.delete(f"/agents/{agent_id}", headers=_h(owner_token))

    assert response.status_code == 200
    assert env.agent_dao.get_agent_by_id(agent_id) is None

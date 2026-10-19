"""POST /admin/agents/{id}/disable and /enable, and what a disabled agent blocks.

Spec decision 2: owners can fix a disabled agent, but nobody can use it.
"""

import pytest
from fastapi.testclient import TestClient

from src.constants import ADMIN_ROLE
from src.main import app
from src.routes import progress as progress_routes
from src.routes import upload as upload_routes
from src.routes.agents import DISABLED_DETAIL
from src.services import admin_views
from src.utils import path_dependencies
from tests.endpoints.conftest import sample_agent
from tests.mocks.mock_audit_dao import MockAuditDAO
from tests.mocks.mock_context_dao import MockContextDAO
from tests.mocks.mock_document_dao import MockDocumentDAO


ASK = "/api/chat/ask"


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
    """An agent with an owner, a revealable key and an admin token."""
    agent = env.agent_dao.add_agent(sample_agent("Shop"))
    _, owner_token = env.add_user("owner-sub", owned_agents=[agent.id])
    _, admin_token = env.add_user("admin-sub", [ADMIN_ROLE], email="ada@x.io")
    created = env.access_service.generate_accesskey(
        "k", None, agent.id, view_once=False
    )
    return env, agent.id, owner_token, admin_token, created


def _disable(env, agent_id, admin_token):
    response = env.client.post(
        f"/admin/agents/{agent_id}/disable", headers=_h(admin_token)
    )
    assert response.status_code == 200, response.text
    return response


def _ask(env, agent_id, key=None, token=None):
    body = {"agent_id": agent_id, "chat_log": [], "include_progress": False}
    if key is not None:
        body["access_key"] = key
    return env.client.post(ASK, json=body, headers=_h(token) if token else {})


def _assert_disabled(response):
    assert response.status_code == 403, response.text
    assert response.json()["detail"] == DISABLED_DETAIL


def test_disable_returns_detail_and_sets_flag(setup):
    env, agent_id, _, admin_token, _ = setup
    body = _disable(env, agent_id, admin_token).json()
    assert body["id"] == agent_id
    assert body["disabled"] is True
    assert env.agent_dao.get_agent_by_id(agent_id).disabled_by_admin is True


def test_disabled_agent_blocks_chat_with_key_and_owner_bearer(setup):
    env, agent_id, owner_token, admin_token, created = setup
    assert _ask(env, agent_id, key=created.key).status_code == 200
    _disable(env, agent_id, admin_token)

    _assert_disabled(_ask(env, agent_id, key=created.key))
    _assert_disabled(_ask(env, agent_id, token=created.key))
    _assert_disabled(_ask(env, agent_id, token=owner_token))


def test_disabled_agent_blocks_speech_chat_routes(setup):
    env, agent_id, owner_token, admin_token, created = setup
    _disable(env, agent_id, admin_token)
    command = {"agent_id": agent_id, "chat_log": [], "include_progress": False}
    response = env.client.post(
        "/api/chat/askWithSpeech",
        json={"command": command},
        headers=_h(owner_token),
    )
    _assert_disabled(response)
    for path in ("/api/chat/askTranscribe", "/api/chat/askTranscribeWithSpeech"):
        response = env.client.post(
            path,
            data={
                "data": f'{{"agent_id": "{agent_id}", "access_key": "{created.key}"}}'
            },
            files={"audio": ("a.wav", b"RIFF")},
        )
        _assert_disabled(response)


def test_authenticate_is_false_for_disabled_agent(setup):
    env, agent_id, _, admin_token, created = setup
    assert env.access_service.authenticate(agent_id, created.key)
    _disable(env, agent_id, admin_token)
    assert not env.access_service.authenticate(agent_id, created.key)


def test_disabled_agent_blocks_access_key_info_routes(setup):
    env, agent_id, _, admin_token, created = setup
    _disable(env, agent_id, admin_token)
    _assert_disabled(
        env.client.get("/agents/agent-info-by-accesskey", headers=_h(created.key))
    )
    _assert_disabled(env.client.get(f"/agents/{agent_id}", headers=_h(created.key)))


def test_wrong_key_for_disabled_agent_does_not_learn_it_is_disabled(setup):
    env, agent_id, _, admin_token, _ = setup
    _disable(env, agent_id, admin_token)
    response = _ask(env, agent_id, key="wrong-key")
    assert response.status_code == 403
    assert response.json()["detail"] != DISABLED_DETAIL


def test_disabled_agent_blocks_progress_routes(setup, monkeypatch):
    env, agent_id, _, admin_token, created = setup
    monkeypatch.setattr(progress_routes, "agent_dao", env.agent_dao)
    monkeypatch.setattr(progress_routes, "access_service", env.access_service)
    _disable(env, agent_id, admin_token)
    response = env.client.get(
        "/api/progress/session",
        params={"agent_id": agent_id},
        headers={"access-key": created.key},
    )
    _assert_disabled(response)


def test_disabled_agent_blocks_creating_minting_and_revealing_keys(setup):
    env, agent_id, owner_token, admin_token, created = setup
    _disable(env, agent_id, admin_token)
    headers = _h(owner_token)
    _assert_disabled(
        env.client.post(
            f"/agents/{agent_id}/accesskeys/", params={"name": "x"}, headers=headers
        )
    )
    _assert_disabled(
        env.client.get(
            "/agents/new-accesskey",
            params={"name": "x", "agent_id": agent_id},
            headers=headers,
        )
    )
    _assert_disabled(env.client.post(f"/agents/{agent_id}/accesskeys", headers=headers))
    _assert_disabled(
        env.client.get(
            "/agents/chat-accesskey", params={"agent_id": agent_id}, headers=headers
        )
    )
    _assert_disabled(
        env.client.get(
            f"/agents/{agent_id}/accesskeys/{created.id}/reveal", headers=headers
        )
    )
    assert len(env.agent_dao.get_agent_by_id(agent_id).access_key) == 1


def _agent_body(**overrides):
    body = {
        "name": "Shop v2",
        "description": "d",
        "prompt": "p",
        "llm_model": "gpt-4",
        "embedding_model": "text-embedding-ada-002",
        "last_updated": "2026-10-19T00:00:00Z",
        "llm_api_key": "",
        "embedding_api_key": "",
    }
    body.update(overrides)
    return body


def test_owner_can_still_read_update_revoke_and_delete(setup):
    env, agent_id, owner_token, admin_token, created = setup
    _disable(env, agent_id, admin_token)
    headers = _h(owner_token)

    response = env.client.get(f"/agents/{agent_id}", headers=headers)
    assert response.status_code == 200
    assert response.json()["disabled_by_admin"] is True

    response = env.client.post(
        f"/agents/{agent_id}", json=_agent_body(), headers=headers
    )
    assert response.status_code == 200, response.text
    assert response.json()["name"] == "Shop v2"
    assert response.json()["disabled_by_admin"] is True

    response = env.client.delete(
        f"/agents/{agent_id}/accesskeys/{created.id}", headers=headers
    )
    assert response.status_code == 200
    assert response.json() is True

    response = env.client.delete(f"/agents/{agent_id}", headers=headers)
    assert response.status_code == 200


def test_owner_can_still_upload_documents(setup, monkeypatch, tmp_path):
    env, agent_id, owner_token, admin_token, _ = setup
    _disable(env, agent_id, admin_token)
    seen = []
    monkeypatch.setattr(upload_routes, "agent_dao", env.agent_dao)
    monkeypatch.setattr(upload_routes, "auth_service", path_dependencies.auth_service)
    monkeypatch.setattr(upload_routes, "TEMP_FILES_DIR", tmp_path / "temp_files")
    monkeypatch.setattr(
        upload_routes,
        "_process_document_background",
        lambda **kw: seen.append(kw),
    )
    response = TestClient(app).post(
        "/upload/agent",
        params={"agent_id": agent_id},
        files={"file": ("x.txt", b"hello")},
        headers=_h(owner_token),
    )
    assert response.status_code == 200, response.text
    assert len(seen) == 1


@pytest.mark.parametrize("method", ["post", "patch"])
def test_owner_cannot_clear_the_flag(setup, method):
    env, agent_id, owner_token, admin_token, _ = setup
    _disable(env, agent_id, admin_token)
    response = getattr(env.client, method)(
        f"/agents/{agent_id}",
        json=_agent_body(disabled_by_admin=False),
        headers=_h(owner_token),
    )
    assert response.status_code == 200, response.text
    assert env.agent_dao.get_agent_by_id(agent_id).disabled_by_admin is True


def test_create_agent_ignores_disabled_flag_in_body(setup):
    env, _, owner_token, _, _ = setup
    response = env.client.post(
        "/agents",
        json=_agent_body(
            disabled_by_admin=True, llm_api_key="sk", embedding_api_key="e"
        ),
        headers=_h(owner_token),
    )
    assert response.status_code == 200, response.text
    assert response.json()["disabled_by_admin"] is False
    stored = env.agent_dao.get_agent_by_id(response.json()["id"])
    assert stored.disabled_by_admin is False


def test_enable_restores_chat(setup):
    env, agent_id, owner_token, admin_token, created = setup
    _disable(env, agent_id, admin_token)
    response = env.client.post(
        f"/admin/agents/{agent_id}/enable", headers=_h(admin_token)
    )
    assert response.status_code == 200, response.text
    assert response.json()["disabled"] is False
    assert _ask(env, agent_id, key=created.key).status_code == 200
    assert _ask(env, agent_id, token=owner_token).status_code == 200


def test_disable_and_enable_are_audited(setup):
    env, agent_id, _, admin_token, _ = setup
    audit = MockAuditDAO()
    _disable(env, agent_id, admin_token)
    env.client.post(f"/admin/agents/{agent_id}/enable", headers=_h(admin_token))
    entries, total = audit.list_entries(target_id=agent_id)
    assert total == 2
    assert {e.action for e in entries} == {"agent.disable", "agent.enable"}
    for entry in entries:
        assert entry.target_type == "agent"
        assert entry.target_name == "Shop"
        assert entry.actor_email == "ada@x.io"
        assert entry.outcome == "success"
        assert entry.self_action is False


@pytest.mark.parametrize("action", ["disable", "enable"])
def test_non_admin_gets_403(setup, action):
    env, agent_id, owner_token, _, created = setup
    for token in (owner_token, created.key):
        response = env.client.post(
            f"/admin/agents/{agent_id}/{action}", headers=_h(token)
        )
        assert response.status_code == 403
    assert env.agent_dao.get_agent_by_id(agent_id).disabled_by_admin is False
    assert MockAuditDAO().list_entries(target_id=agent_id)[1] == 0


@pytest.mark.parametrize("action", ["disable", "enable"])
def test_unknown_agent_is_404(setup, action):
    env, _, _, admin_token, _ = setup
    response = env.client.post(f"/admin/agents/999/{action}", headers=_h(admin_token))
    assert response.status_code == 404

"""GET /admin/agents, /admin/agents/{id}, /admin/users, /admin/users/{id}."""

from dataclasses import dataclass

import pytest

from src.auth.auth_provider.keycloak_auth_provider import KeycloakAuthProvider
from src.constants import ADMIN_ROLE
from src.models.agent import AgentFunction, Role
from src.models.rag import Document
from src.models.users.api_key import UserAPIKey
from src.models.users.user import User
from src.rag_service.context import Context
from src.routes import admin as admin_routes
from src.services import admin_views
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
    monkeypatch.setattr(admin_views, "agent_dao", auth_env.agent_dao)
    monkeypatch.setattr(admin_views, "user_dao", auth_env.user_dao)
    monkeypatch.setattr(admin_views, "_document_dao", lambda: document_dao)
    monkeypatch.setattr(admin_views, "_context_dao", lambda: context_dao)
    auth_env.document_dao = document_dao
    auth_env.context_dao = context_dao
    yield auth_env
    document_dao._documents.clear()
    context_dao.clear()


def _admin(env):
    return env.add_user("admin-sub", [ADMIN_ROLE], name="Ada", email="ada@x.io")


def _add_agent(env, name, owner=None, collaborators=()):
    agent = env.agent_dao.add_agent(sample_agent(name))
    if owner is not None:
        owner.owned_agents.append(agent.id)
        env.user_dao.set_user(owner)
    for user in collaborators:
        user.collaborating_agents.append(agent.id)
        env.user_dao.set_user(user)
    return agent


def _add_document(env, agent_id, name, chunks=0, text="chunk"):
    doc = env.document_dao.create(
        Document(name=name, agent_id=agent_id, size_bytes=123, kind="world_lore")
    )
    for i in range(chunks):
        env.context_dao.insert_context(
            doc.id,
            agent_id,
            [0.1, 0.2],
            Context(text=f"{text} {i}", document_name=name, chunk_id=f"{doc.id}-{i}"),
        )
    return doc


# --- authorization ---------------------------------------------------------


@pytest.mark.parametrize(
    "path", ["/admin/agents", "/admin/agents/0", "/admin/users", "/admin/users/1"]
)
def test_non_admin_gets_403(env, path):
    _, token = env.add_user("plain-sub", [])
    assert env.client.get(path, headers=_h(token)).status_code == 403


# --- agents ----------------------------------------------------------------


def test_agent_list_paging_and_search(env):
    _, token = _admin(env)
    owner, _ = env.add_user("owner-sub", [], name="Olga", email="olga@x.io")
    for name in ("Gamma helper", "alpha bot", "Beta Bot"):
        _add_agent(env, name, owner=owner)

    r = env.client.get("/admin/agents", headers=_h(token))
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 3
    assert [a["name"] for a in body["items"]] == [
        "alpha bot",
        "Beta Bot",
        "Gamma helper",
    ]

    r = env.client.get("/admin/agents?search=BOT&limit=1&skip=1", headers=_h(token))
    body = r.json()
    assert body["total"] == 2
    assert [a["name"] for a in body["items"]] == ["Beta Bot"]

    r = env.client.get("/admin/agents?search=nomatch", headers=_h(token))
    assert r.json() == {"items": [], "total": 0}


def test_agent_summary_contents(env):
    _, token = _admin(env)
    owner, _ = env.add_user("owner-sub", [], name="Olga", email="olga@x.io")
    collab, _ = env.add_user("collab-sub", [], name="Carl", email="carl@x.io")
    agent = _add_agent(env, "Helper", owner=owner, collaborators=[collab])
    _add_document(env, agent.id, "a.pdf")
    _add_document(env, agent.id, "b.pdf")

    item = env.client.get("/admin/agents", headers=_h(token)).json()["items"][0]
    assert item["id"] == agent.id
    assert item["owner"] == {"id": owner.id, "name": "Olga", "email": "olga@x.io"}
    assert item["collaborator_count"] == 1
    assert item["document_count"] == 2
    assert item["disabled"] is False
    assert item["llm_provider"] == "idun" and item["llm_model"] == "gpt-4"
    assert item["last_updated"] == "2026-10-18T00:00:00Z"


def test_agent_detail_contents(env):
    _, token = _admin(env)
    owner, _ = env.add_user("owner-sub", [], name="Olga", email="olga@x.io")
    collab, _ = env.add_user("collab-sub", [], name="Carl", email="carl@x.io")
    agent = sample_agent("Helper")
    agent.roles = [Role(name="teacher", description="d")]
    agent.llm_api_key = ""
    agent.llm_api_key_id = "stored-key-1"
    agent.embedding_api_key_invalid = True
    agent.knowledge_scope = "documents_only"
    agent = env.agent_dao.add_agent(agent)
    owner.owned_agents.append(agent.id)
    env.user_dao.set_user(owner)
    collab.collaborating_agents.append(agent.id)
    env.user_dao.set_user(collab)
    doc = _add_document(env, agent.id, "lore.pdf", chunks=3)
    env.access_service.generate_accesskey("game", None, agent.id)

    r = env.client.get(f"/admin/agents/{agent.id}", headers=_h(token))
    assert r.status_code == 200
    d = r.json()
    assert d["name"] == "Helper"
    assert d["owner"]["id"] == owner.id
    assert d["collaborators"] == [
        {"id": collab.id, "name": "Carl", "email": "carl@x.io"}
    ]
    assert d["role_names"] == ["teacher"]
    assert d["embedding_model"] == "text-embedding-ada-002"
    assert d["knowledge_scope"] == "documents_only"
    assert d["on_retrieval_error"] == "fail"
    assert d["has_llm_api_key"] is True and d["uses_stored_llm_key"] is True
    assert d["has_embedding_api_key"] is True
    assert d["uses_stored_embedding_key"] is False
    # "stored-key-1" is not among the owner's stored keys, so it does not resolve.
    assert d["llm_api_key_invalid"] is True
    assert d["embedding_api_key_invalid"] is True
    assert [
        (x["id"], x["name"], x["kind"], x["size_bytes"], x["chunk_count"])
        for x in d["documents"]
    ] == [(doc.id, "lore.pdf", "world_lore", 123, 3)]
    assert d["document_count"] == 1
    assert [k["name"] for k in d["access_keys"]] == ["game"]
    assert d["access_keys"][0]["prefix"]


def test_agent_detail_without_owner(env):
    _, token = _admin(env)
    agent = _add_agent(env, "Orphan")
    d = env.client.get(f"/admin/agents/{agent.id}", headers=_h(token)).json()
    assert d["owner"] is None and d["collaborators"] == []


def test_agent_detail_404(env):
    _, token = _admin(env)
    r = env.client.get("/admin/agents/999", headers=_h(token))
    assert r.status_code == 404


# --- users -----------------------------------------------------------------


def test_user_list_paging_and_search(env):
    _, token = _admin(env)
    env.add_user("u1", [], name="Bob Builder", email="bob@x.io")
    env.add_user("u2", [], name="Alice", email="alice@BUILD.io")
    env.add_user("u3", [], name="Carol", email="carol@x.io")

    body = env.client.get("/admin/users", headers=_h(token)).json()
    assert body["total"] == 4  # includes the admin

    r = env.client.get("/admin/users?search=build", headers=_h(token))
    body = r.json()
    assert body["total"] == 2
    assert {u["name"] for u in body["items"]} == {"Bob Builder", "Alice"}

    r = env.client.get("/admin/users?search=build&limit=1&skip=1", headers=_h(token))
    body = r.json()
    assert body["total"] == 2 and len(body["items"]) == 1


def test_user_summary_and_detail(env):
    _, token = _admin(env)
    owner, _ = env.add_user("owner-sub", [], name="Olga", email="olga@x.io")
    other, _ = env.add_user("other-sub", [], name="Otto", email="otto@x.io")
    own = _add_agent(env, "Mine", owner=owner)
    shared = _add_agent(env, "Shared", owner=other, collaborators=[owner])

    items = env.client.get("/admin/users?search=olga", headers=_h(token)).json()
    s = items["items"][0]
    assert s == {
        "id": owner.id,
        "name": "Olga",
        "email": "olga@x.io",
        "auth_provider": owner.auth_provider,
        "disabled": False,
        "owned_agent_count": 1,
        "collaborating_agent_count": 1,
    }

    r = env.client.get(f"/admin/users/{owner.id}", headers=_h(token))
    assert r.status_code == 200
    d = r.json()
    assert d["owned_agents"] == [{"id": own.id, "name": "Mine", "disabled": False}]
    assert d["collaborating_agents"] == [
        {"id": shared.id, "name": "Shared", "disabled": False}
    ]


def test_user_detail_404(env):
    _, token = _admin(env)
    r = env.client.get("/admin/users/does-not-exist", headers=_h(token))
    assert r.status_code == 404


def test_list_clamps_paging(env):
    _, token = _admin(env)
    for i in range(3):
        _add_agent(env, f"A{i}")
    r = env.client.get("/admin/agents?limit=0&skip=-5", headers=_h(token))
    assert r.status_code == 200
    assert len(r.json()["items"]) == 1 and r.json()["total"] == 3
    r = env.client.get("/admin/users?limit=100000", headers=_h(token))
    assert r.status_code == 200


# --- anti-leak -------------------------------------------------------------


@dataclass
class LeakyWorld:
    admin: User
    token: str
    owner: User
    agent_id: str
    sentinels: list[str]


def _plant_sentinels(env, progress_store) -> LeakyWorld:
    """An agent, users, documents, progress and keys full of sentinel values."""
    admin, token = _admin(env)
    owner, _ = env.add_user("owner-sub", [], name="Olga", email="olga@x.io")
    owner.add_api_key(
        UserAPIKey(
            label="mine",
            provider="openai",
            usage="llm",
            key_encrypted="SENTINEL-USER-KEY-ENCRYPTED",
            redacted_key="SENTINEL-USER-KEY-REDACTED",
        )
    )
    env.user_dao.set_user(owner)

    agent = sample_agent("Leaky Agent")
    agent.prompt = "SENTINEL-PROMPT"
    agent.roles = [Role(name="visible-role", description="SENTINEL-ROLE-DESC")]
    agent.functions = [
        AgentFunction(
            name="fn",
            call_instructions="SENTINEL-CALL-INSTRUCTIONS",
            explanation="SENTINEL-EXPLANATION",
            example_output="SENTINEL-EXAMPLE-OUTPUT",
        )
    ]
    agent.llm_api_key = "SENTINEL-LLM-KEY"
    agent.embedding_api_key = "SENTINEL-EMBEDDING-KEY"
    agent = env.agent_dao.add_agent(agent)
    owner.owned_agents.append(agent.id)
    env.user_dao.set_user(owner)

    _add_document(env, agent.id, "visible-doc.pdf", chunks=2, text="SENTINEL-CHUNK")

    # The progress DAO the app's routes and agent deletion actually use.
    progress_store.add_progress(
        {
            "agent_id": agent.id,
            "session_id": "s",
            "task_name": "SENTINEL-PROGRESS-TASK",
            "description": "SENTINEL-PROGRESS-DESC",
        }
    )
    planted = progress_store.list_progress_for_agents({agent.id})
    assert [e["task_name"] for e in planted] == ["SENTINEL-PROGRESS-TASK"]

    created = [
        env.access_service.generate_accesskey(
            f"visible-key-{i}", None, agent.id, view_once=False
        )
        for i in range(2)
    ]
    stored_keys = env.agent_dao.get_agent_by_id(agent.id).access_key
    assert len(stored_keys) == 2
    assert all(k.key_hash and k.key_encrypted for k in stored_keys)

    sentinels = [
        "SENTINEL",
        *(c.key for c in created),
        *(k.key_hash for k in stored_keys),
        *(k.key_encrypted for k in stored_keys),
        '"key_hash"',
        '"key_encrypted"',
        "key_hash",
        "key_encrypted",
        '"key"',
        '"llm_api_key"',
        '"embedding_api_key"',
        '"api_keys"',
        '"prompt"',
        '"roles"',
        '"functions"',
        "call_instructions",
        "example_output",
    ]
    return LeakyWorld(admin, token, owner, str(agent.id), sentinels)


def _assert_clean(response, sentinels, label):
    for sentinel in sentinels:
        assert sentinel not in response.text, (label, sentinel)


def test_admin_responses_never_leak_content_or_secrets(env, progress_store):
    world = _plant_sentinels(env, progress_store)
    admin, token, owner = world.admin, world.token, world.owner
    agent_id = world.agent_id

    admin_routes.record_audit(
        admin, "agent.disable", "agent", agent_id, "Leaky Agent", "Disabled agent"
    )

    paths = [
        "/admin/me",
        "/admin/audit",
        "/admin/agents",
        f"/admin/agents/{agent_id}",
        "/admin/users",
        f"/admin/users/{owner.id}",
        f"/admin/users/{admin.id}",
    ]
    bodies = {}
    for path in paths:
        r = env.client.get(path, headers=_h(token))
        assert r.status_code == 200, path
        bodies[path] = r.text
        _assert_clean(r, world.sentinels, path)

    # Not vacuous: the non-secret data is there.
    detail = bodies[f"/admin/agents/{agent_id}"]
    for expected in ("Leaky Agent", "visible-role", "visible-doc.pdf", "visible-key"):
        assert expected in detail
    assert '"chunk_count":2' in detail
    assert "Leaky Agent" in bodies["/admin/agents"]
    assert "Leaky Agent" in bodies["/admin/audit"]
    assert "Leaky Agent" in bodies[f"/admin/users/{owner.id}"]
    assert "olga@x.io" in bodies["/admin/users"]
    assert "ada@x.io" in bodies["/admin/me"]


class _FakeKeycloakAdmin:
    def __init__(self, role_members: list[str]):
        self.role_members = role_members
        self.calls: list[tuple[str, bool]] = []

    def set_user_enabled(self, keycloak_user_id: str, enabled: bool) -> None:
        self.calls.append((keycloak_user_id, enabled))

    def list_role_members(self, role: str) -> list[str]:
        return list(self.role_members)


def test_admin_mutations_never_leak_content_or_secrets(
    env, progress_store, monkeypatch
):
    world = _plant_sentinels(env, progress_store)
    token, owner = world.token, world.owner
    aid = world.agent_id
    sentinels = world.sentinels

    other, _ = env.add_user("other-sub", [], name="Otto", email="otto@x.io")
    helper, _ = env.add_user("helper-sub", [], name="Hana", email="hana@x.io")
    kc_user = User(
        auth_provider=KeycloakAuthProvider.get_provider(),
        provider_user_id="kc-sub",
        name="Kim",
        email="kim@x.io",
    )
    kc_user.add_api_key(
        UserAPIKey(
            label="kc",
            provider="openai",
            usage="llm",
            key_encrypted="SENTINEL-KC-KEY-ENCRYPTED",
            redacted_key="SENTINEL-KC-KEY-REDACTED",
        )
    )
    kc_user = env.user_dao.set_user(kc_user)
    keycloak = _FakeKeycloakAdmin(role_members=["kc-sub"])
    monkeypatch.setattr(admin_routes, "get_keycloak_admin_client", lambda: keycloak)

    key_id = env.agent_dao.get_agent_by_id(aid).access_key[0].id
    calls = [
        ("POST", f"/admin/agents/{aid}/disable", None),
        ("POST", f"/admin/agents/{aid}/enable", None),
        ("POST", f"/admin/agents/{aid}/collaborators", {"user_id": str(helper.id)}),
        ("DELETE", f"/admin/agents/{aid}/collaborators/{helper.id}", None),
        (
            "POST",
            f"/admin/agents/{aid}/owner",
            {"user_id": str(other.id), "keep_previous_owner_as_collaborator": True},
        ),
        ("DELETE", f"/admin/agents/{aid}/access-keys/{key_id}", None),
        ("DELETE", f"/admin/agents/{aid}/access-keys", None),
        ("POST", f"/admin/users/{owner.id}/disable", None),
        ("POST", f"/admin/users/{owner.id}/enable", None),
        ("POST", f"/admin/users/{kc_user.id}/disable", None),
        ("POST", f"/admin/users/{kc_user.id}/enable", None),
        ("GET", "/admin/admins", None),
    ]
    bodies = {}
    for method, path, body in calls:
        r = env.client.request(method, path, json=body, headers=_h(token))
        label = f"{method} {path}"
        assert r.status_code == 200, (label, r.text)
        bodies[label] = r.text
        _assert_clean(r, sentinels, label)

    # Not vacuous: the actions happened and their answers carry real data.
    assert keycloak.calls == [("kc-sub", False), ("kc-sub", True)]
    assert env.agent_dao.get_agent_by_id(aid).access_key == []
    assert aid in env.user_dao.get_user_by_id(other.id).owned_agents
    assert "Leaky Agent" in bodies[f"POST /admin/agents/{aid}/disable"]
    assert "olga@x.io" in bodies[f"POST /admin/users/{owner.id}/disable"]
    assert "kim@x.io" in bodies["GET /admin/admins"]

    # The audit log now holds summaries written by those real actions.
    r = env.client.get("/admin/audit?limit=100", headers=_h(token))
    assert r.status_code == 200
    _assert_clean(r, sentinels, "GET /admin/audit after actions")
    actions = {item["action"] for item in r.json()["items"]}
    assert {
        "agent.disable",
        "agent.enable",
        "agent.add_collaborator",
        "agent.remove_collaborator",
        "agent.transfer_owner",
        "agent.revoke_access_key",
        "agent.revoke_all_access_keys",
        "user.disable",
        "user.enable",
    } <= actions

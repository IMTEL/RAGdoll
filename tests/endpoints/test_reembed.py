"""Re-embedding an agent's documents with its current embedding model (POST /documents/reembed).

After an agent's embedding model changes, its stored chunks keep the old model's embeddings
and retrieval fails with IndexDimensionMismatchError. Re-embedding recomputes every chunk
from its stored text and rebuilds the agent's FAISS index, without the original files.
"""

import mongomock
import pytest

from src.models.errors.embedding_error import EmbeddingAPIError
from src.rag_service.dao.context.faiss_vector_store import (
    FAISSVectorStoreManager,
    IndexDimensionMismatchError,
)
from src.routes import upload as upload_routes
from src.services import reembed as reembed_module
from src.services.reembed import NothingToReembedError, reembed_agent
from src.utils import path_dependencies
from tests.endpoints.conftest import sample_agent


AGENT = "agent-1"
OLD_DIM = 4
NEW_DIM = 6


class FakeEmbeddings:
    """A provider: embeds a text as NEW_DIM numbers derived from it, or fails on a text."""

    def __init__(self, fail_on: str | None = None):
        self.calls: list[tuple[str, str]] = []
        self.fail_on = fail_on

    def get_embedding(self, text, task="query"):
        self.calls.append((text, task))
        if text == self.fail_on:
            raise EmbeddingAPIError("idun", "new-model", "401 Unauthorized")
        return [float(len(text) + i) for i in range(NEW_DIM)]


@pytest.fixture
def chunks():
    """An agent's chunks with OLD_DIM embeddings (the old model), and another agent's."""
    collection = mongomock.MongoClient().db.context
    for i, text in enumerate(["alpha", "bravo text", "charlie"]):
        collection.insert_one(
            {
                "agent_id": AGENT,
                "document_id": "doc-1",
                "chunk_index": i,
                "chunk_id": f"doc-1_{i}",
                "text": text,
                "embedding": [0.1] * OLD_DIM,
            }
        )
    collection.insert_one(
        {
            "agent_id": "other-agent",
            "document_id": "doc-9",
            "chunk_index": 0,
            "text": "untouched",
            "embedding": [0.5] * OLD_DIM,
        }
    )
    return collection


@pytest.fixture
def fake_model(monkeypatch):
    model = FakeEmbeddings()
    monkeypatch.setattr(
        reembed_module, "create_embeddings_model", lambda name, key: model
    )
    return model


def test_reembeds_every_chunk_and_rebuilds_the_index(chunks, fake_model):
    manager = FAISSVectorStoreManager()
    progress = []

    count = reembed_agent(
        AGENT,
        "idun:new-model",
        "key",
        chunks,
        progress=lambda percent, message: progress.append((percent, message)),
        vector_store_manager=manager,
    )

    assert count == 3
    rows = list(chunks.find({"agent_id": AGENT}))
    assert all(len(row["embedding"]) == NEW_DIM for row in rows)
    assert all(row["embedding_model"] == "idun:new-model" for row in rows)
    # Chunks are embedded as documents, not as questions.
    assert {task for _text, task in fake_model.calls} == {"document"}
    # The index now has the new size: what chat failed on is gone.
    assert manager.get_store(AGENT, NEW_DIM).embedding_dim == NEW_DIM
    with pytest.raises(IndexDimensionMismatchError):
        manager.get_store(AGENT, OLD_DIM)
    assert progress[-1][0] == 95
    assert progress[0][0] == 5


def test_other_agents_chunks_are_not_touched(chunks, fake_model):
    reembed_agent(AGENT, "idun:new-model", "key", chunks)

    other = chunks.find_one({"agent_id": "other-agent"})
    assert other["embedding"] == [0.5] * OLD_DIM
    assert "embedding_model" not in other
    assert ("untouched", "document") not in fake_model.calls


def test_provider_failure_part_way_changes_nothing(chunks, monkeypatch):
    model = FakeEmbeddings(fail_on="charlie")
    monkeypatch.setattr(
        reembed_module, "create_embeddings_model", lambda name, key: model
    )
    before = {row["_id"]: row["embedding"] for row in chunks.find({"agent_id": AGENT})}

    with pytest.raises(EmbeddingAPIError):
        reembed_agent(AGENT, "idun:new-model", "bad-key", chunks)

    after = {row["_id"]: row["embedding"] for row in chunks.find({"agent_id": AGENT})}
    assert after == before


def test_agent_without_chunks_is_reported(fake_model):
    empty = mongomock.MongoClient().db.context

    with pytest.raises(NothingToReembedError):
        reembed_agent(AGENT, "idun:new-model", "key", empty)


# --- the endpoint ---------------------------------------------------------------


@pytest.fixture
def endpoint(auth_env, monkeypatch, chunks, fake_model):
    agent = auth_env.agent_dao.add_agent(sample_agent("Shop"))
    for row in chunks.find({"agent_id": AGENT}):
        chunks.update_one({"_id": row["_id"]}, {"$set": {"agent_id": agent.id}})
    _, owner_token = auth_env.add_user("owner-sub", owned_agents=[agent.id])
    _, other_token = auth_env.add_user("other-sub")

    class Context:
        collection = chunks

    monkeypatch.setattr(upload_routes, "agent_dao", auth_env.agent_dao)
    monkeypatch.setattr(upload_routes, "auth_service", path_dependencies.auth_service)
    monkeypatch.setattr(upload_routes, "get_context_dao", lambda: Context())
    return auth_env, agent, owner_token, other_token


def _h(token):
    return {"Authorization": f"Bearer {token}"}


def test_owner_reembeds_in_the_background_and_can_follow_it(
    endpoint, chunks, progress_store
):
    env, agent, owner_token, _ = endpoint

    response = env.client.post(
        "/documents/reembed", params={"agent_id": agent.id}, headers=_h(owner_token)
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["chunks"] == 3
    assert body["embedding_model"] == agent.embedding_model
    # TestClient runs background tasks before returning: the task is finished.
    status = env.client.get(
        f"/upload/status/{body['task_id']}", headers=_h(owner_token)
    ).json()
    assert status["status"] == "complete", status
    assert status["progress_percent"] == 100
    rows = list(chunks.find({"agent_id": agent.id}))
    assert all(len(row["embedding"]) == NEW_DIM for row in rows)


def test_provider_failure_is_reported_on_the_task(
    endpoint, chunks, monkeypatch, progress_store
):
    env, agent, owner_token, _ = endpoint
    failing = FakeEmbeddings(fail_on="bravo text")
    monkeypatch.setattr(
        reembed_module, "create_embeddings_model", lambda name, key: failing
    )

    body = env.client.post(
        "/documents/reembed", params={"agent_id": agent.id}, headers=_h(owner_token)
    ).json()
    status = env.client.get(
        f"/upload/status/{body['task_id']}", headers=_h(owner_token)
    ).json()

    assert status["status"] == "error"
    assert "Updating the embeddings failed" in status["message"]
    assert all(
        len(row["embedding"]) == OLD_DIM for row in chunks.find({"agent_id": agent.id})
    )


def test_other_users_cannot_reembed(endpoint):
    env, agent, _, other_token = endpoint

    response = env.client.post(
        "/documents/reembed", params={"agent_id": agent.id}, headers=_h(other_token)
    )

    assert response.status_code in (401, 403)


def test_agent_without_documents_is_404(auth_env, monkeypatch):
    agent = auth_env.agent_dao.add_agent(sample_agent("Empty"))
    _, token = auth_env.add_user("owner-sub", owned_agents=[agent.id])

    class Context:
        collection = mongomock.MongoClient().db.context

    monkeypatch.setattr(upload_routes, "agent_dao", auth_env.agent_dao)
    monkeypatch.setattr(upload_routes, "auth_service", path_dependencies.auth_service)
    monkeypatch.setattr(upload_routes, "get_context_dao", lambda: Context())

    response = auth_env.client.post(
        "/documents/reembed", params={"agent_id": agent.id}, headers=_h(token)
    )

    assert response.status_code == 404
